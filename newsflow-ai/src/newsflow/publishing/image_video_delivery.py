"""One local approval per finished image MP4 and destination. Provider POSTs are never replayed."""
from datetime import datetime, timedelta
from threading import Event, Thread

from sqlalchemy import select

from newsflow.db.models import IntelligenceRun, utcnow
from newsflow.meta.media import resolve_content
from newsflow.publishing.calendar import local_time
from newsflow.publishing.posting_copy import Copy
from newsflow.publishing.service import PublishingError

KIND = 'image_video_publish'
IN_FLIGHT = ('sending', 'queued', 'processing')
REOPEN = ('cancelled', 'missed')


def delivery_message(row):
    # Older records used the five-minute polling deadline as evidence of rejection.
    if (row.provider == 'instagram' and row.status == 'attention' and (row.result or {}).get('metaId')
            and row.message == '파일 전송이 거절됐습니다. 바로 게시를 눌러 다시 전송하세요.'):
        return 'Instagram 게시 미확인 · 다시 승인하면 기존 접수부터 조회합니다. 처리 중이면 재전송하지 않습니다.'
    return row.message


class ImageVideoDelivery:
    def __init__(self, state, meta_services, youtube_upload):
        self.state = state
        self.meta_services = meta_services
        self.youtube_upload = youtube_upload
        self.stop = Event()
        self.thread = None

    def media(self, project):
        required = 'character' if project.startswith('character-studio:') else 'image_video'
        return resolve_content(self.state, project, required_kind=required)

    def accounts(self, *, show_expired=False):
        rows = [{'id': str(a['id']), 'platform': 'youtube', 'identity': a['channel_id'],
                 'channel_id': a['channel_id'], 'label': a['label'],
                 'channel_title': a.get('channel_title'), 'channel_handle': a.get('channel_handle'),
                 **({} if a['ready'] else {'expired': True})}
                for a in self.state.youtube.accounts() if a['channel_id'] and (a['ready'] or show_expired)]
        if getattr(self.state, 'meta_execution_enabled', False):
            for a in self.meta_services()[0].accounts():
                for platform, field in [('instagram','instagramId'), ('facebook','pageId')]:
                    if show_expired and a.get(field) and a.get('state') == 'expired':
                        rows.append({'platform': platform, 'expired': True,
                                     'label': (a.get('instagramName') if platform == 'instagram' else None) or a['label']})
                    if a[platform+'Ready']:
                        rows.append({'id':a['id'], 'platform':platform, 'identity':a[field],
                                     'label':a.get('instagramName') or a['label'] if platform=='instagram' else a['label']})
        return rows

    def jobs(self, project):
        with self.state.sessions() as db:
            rows=db.scalars(select(IntelligenceRun).where(IntelligenceRun.kind==KIND,
                IntelligenceRun.options['project'].as_string()==project).order_by(IntelligenceRun.id.desc()).limit(30))
            return [dict(id=r.id,status=r.status,platform=r.provider,due=r.options.get('due'),message=delivery_message(r),
                         account=r.options.get('account'),channel_id=r.options.get('identity') if r.provider=='youtube' else None,
                         url=(r.result or {}).get('url')) for r in rows]

    def approve(self, project, sha, platform, account, copy, due, audience, privacy, consent):
        if consent is not True:
            raise PublishingError('선택한 계정과 영상의 게시를 승인해 주세요.')
        copy=Copy.model_validate(copy)
        dest=next((a for a in self.accounts() if a['platform']==platform and a['id']==account), None)
        if not dest:
            raise PublishingError('게시 권한이 연결된 계정을 선택하세요.')
        if platform=='youtube' and (audience not in ('yes','no') or privacy not in ('private','unlisted','public')):
            raise PublishingError('YouTube 공개 범위와 아동용 여부를 선택하세요.')
        if platform=='youtube' and (any(c in copy.title+copy.description for c in '<>') or
                len((copy.description+' '+' '.join(copy.hashtags)).encode())>5000 or
                len(','.join(copy.hashtags))>500):
            raise PublishingError('YouTube 제목·설명 또는 해시태그 길이를 확인하세요.')
        caption='\n\n'.join(filter(None,(copy.title,copy.description,' '.join(copy.hashtags))))
        if platform!='youtube' and len(caption)>2200:
            raise PublishingError('게시 문구를 2,200자 이내로 줄여 주세요.')
        when=local_time(due) if due else None
        now=utcnow()
        if when and not now+timedelta(minutes=1)<=when<=now+timedelta(days=29):
            raise PublishingError('한국 시간으로 1분 이후부터 29일 이내를 선택하세요.')
        asset=self.media(project)
        if asset['sha256']!=sha:
            raise PublishingError('영상이 변경되었습니다. 다시 확인하세요.')
        options=dict(project=project,sha=sha,account=account,identity=dest['identity'],copy=copy.model_dump(),
                     caption=caption,due=when.isoformat() if when else None,privacy=privacy,audience=audience)
        if platform == "youtube" and asset.get("path"):
            from .youtube_covers import selected
            poster = selected(project, asset["path"], sha)
            if poster:
                options["thumbnail"] = poster
        meta = self.meta_services()[1] if platform == 'instagram' and not when else None
        with self.state.sessions.begin() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            previous=db.scalar(select(IntelligenceRun).where(IntelligenceRun.kind==KIND,
                IntelligenceRun.provider==platform,IntelligenceRun.options['identity'].as_string()==dest['identity'],
                IntelligenceRun.options['sha'].as_string()==sha,IntelligenceRun.status.not_in(REOPEN))
                .order_by(IntelligenceRun.id.desc()).limit(1))
            if previous:
                if previous.options!=options:
                    raise PublishingError('이 계정의 기존 게시 기록을 확인하세요. 예약 변경은 기존 예약을 취소한 뒤 가능합니다.')
                receipt = (previous.result or {}).get('metaId')
                if previous.status == 'attention' and meta and receipt:
                    post = meta.view(meta.owned(db, receipt))
                    if post['canRetry'] or post.get('canCheck') or post['state'] in ('ready', 'processing', 'published_unverified', 'published'):
                        previous.status = 'queued'
                        previous.finished_at = None
                        previous.result = dict(previous.result, retryAt=utcnow().isoformat(), retryUpload=post['canRetry'])
                        previous.message = '기존 게시 요청을 확인하고 있습니다.'
                return previous.id
            row=IntelligenceRun(kind=KIND,provider=platform,status='queued',options=options,
                result={},evidence={'userApproved':True},message='예약됨' if when else '게시 요청 접수')
            db.add(row)
            db.flush()
            return row.id

    def change(self, identifier, expected, status, message, result=None):
        with self.state.sessions.begin() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            row=db.get(IntelligenceRun,identifier)
            if not row or row.kind!=KIND or row.status!=expected:
                return False
            row.status,row.message=status,message
            if result is not None:
                row.result=result
                if status == "published" and row.provider == "youtube" and row.options.get("thumbnail"):
                    from . import youtube_covers
                    youtube_covers.enqueue(db, result.get("remoteId"), "motion", row.id)
                    row.message += " · 표지 " + youtube_covers.MESSAGES["wait"]
            if status not in IN_FLIGHT:
                row.finished_at=utcnow()
            return True

    def tick(self):
        now=utcnow()
        with self.state.sessions() as db:
            rows=list(db.scalars(select(IntelligenceRun).where(IntelligenceRun.kind==KIND,
                    IntelligenceRun.status.in_(('queued','processing'))).order_by(IntelligenceRun.id)))
        for row in rows:
            if self.stop.is_set():
                break
            due=row.options['due']
            if row.status=='queued':
                requested = due or (row.result or {}).get('retryAt')
                when=datetime.fromisoformat(requested) if requested else row.created_at
                if when>now:
                    continue
                if now-when>timedelta(minutes=2):
                    self.change(row.id,'queued','missed','예약 시각에 앱이 실행되지 않았습니다.')
                    continue
            if not self.change(row.id,row.status,'sending','게시 상태 확인 중'):
                continue
            try:
                self.dispatch(row)
            except PublishingError as error:
                self.change(row.id,'sending','attention',str(error)[:450])
            except Exception:
                self.change(row.id,'sending','attention','게시 결과 확인이 필요합니다. 같은 요청은 다시 전송하지 않습니다.')

    def dispatch(self,row):
        opt=row.options
        asset=self.media(opt['project'])
        if asset['sha256']!=opt['sha'] or not any(a['id']==opt['account'] and a['identity']==opt['identity']
                and a['platform']==row.provider for a in self.accounts()):
            self.change(row.id,'sending','blocked','영상 또는 연결 계정이 변경되었습니다.')
            return
        if row.provider=='youtube':
            result=self.youtube_upload(opt,asset)
            if result.processing_status in ('failed','rejected','deleted'):
                self.change(row.id,'sending','attention','YouTube가 영상 처리를 완료하지 못했습니다.')
            else:
                self.change(row.id,'sending','published','YouTube 업로드 완료 · '+result.privacy,
                            dict(url=result.url,remoteId=result.video_id))
            return
        publisher=self.meta_services()[1]
        meta_id=row.result.get('metaId')
        if meta_id:
            if row.result.get('retryUpload') and row.status == 'queued':
                post=publisher.send(meta_id, consent=True, retry=True)
            else:
                post=publisher.check(meta_id, recover_empty=True) if row.provider == 'instagram' else publisher.check(meta_id)
        else:
            post,=publisher.prepare(opt['project'],[{'connectionId':opt['account'],'platform':row.provider}],
                                    opt['caption'],reviewed=True)
            if post['state']=='draft':
                post=publisher.send(post['id'],consent=True)
        if post['state']=='ready':
            post=publisher.publish(post['id'],consent=True)
        result=dict(metaId=post['id'],remoteId=post.get('remoteId'))
        if row.result.get('retryAt'):
            result['retryAt'] = row.result['retryAt']
        started = opt['due'] or result.get('retryAt')
        elapsed = utcnow() - (datetime.fromisoformat(started) if started else row.created_at)
        if post['state']=='published':
            self.change(row.id,'sending','published','게시 완료',result)
        elif post['state'] == 'processing' and post.get('emptyRecovery') == 'sent':
            self.change(row.id,'sending','processing','Instagram 0바이트 오류로 같은 접수번호에 파일을 다시 전송했습니다. 처리 결과 확인 중입니다.',result)
        elif post['state'] in ('upload_failed', 'upload_unknown') and post.get('canCheck') and elapsed < timedelta(minutes=5):
            self.change(row.id,'sending','processing','Instagram의 기존 업로드를 확인 중입니다. 0바이트 수신 실패가 확인될 때만 한 번 복구합니다.',result)
        elif post['state'] == 'upload_unknown' and post.get('canCheck'):
            self.change(row.id,'sending','attention',
                        'Instagram 처리 결과 미확정 · 바로 게시를 다시 누르면 기존 업로드를 확인하고 준비된 경우에만 게시합니다.',result)
        elif post['state'] in ('processing','published_unverified') and elapsed < timedelta(hours=24):
            self.change(row.id,'sending','processing','플랫폼 처리 중',result)
        else:
            message = ('Instagram 전송 실패 · 다시 승인하면 기존 상태를 확인한 뒤 실패·만료된 파일만 재전송합니다.'
                       if post.get('canRetry') else '플랫폼 게시 기록을 확인하세요.')
            self.change(row.id,'sending','attention',message,result)

    def start(self):
        with self.state.sessions() as db:
            interrupted=list(db.scalars(select(IntelligenceRun.id).where(
                IntelligenceRun.kind==KIND,IntelligenceRun.status=='sending')))
        for identifier in interrupted:
            self.change(identifier,'sending','attention','전송 중 앱이 종료되었습니다. 플랫폼 게시 기록을 확인하세요.')
        def work():
            while not self.stop.wait(5):
                try:
                    self.tick()
                    if not self.stop.is_set() and getattr(self, "cover_tick", None):
                        self.cover_tick()
                except Exception:
                    import logging
                    logging.getLogger(__name__).warning('이미지 영상 예약 목록을 읽지 못했습니다.')
        self.thread=Thread(target=work,name='image-video-publishing',daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=20)

