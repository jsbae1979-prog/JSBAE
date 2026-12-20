"""Explicit local review of a real, previously retaken clip when fine motion remains disputed."""
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from newsflow.db.models import AppSetting
from .opening_layout import inspection_attempt
from .scene_inspection import motion_uncertain, request_key
from .continuity_frame import _digest


def read(session, key):
    record=session.get(AppSetting,key)
    return json.loads(record.value) if record else {}


def reviewed(session, run, pos, attempt, detail):
    receipt=read(session,'trend.editorial-motion:'+request_key(run,'detail',pos,attempt))
    return bool(receipt and receipt.get('reviewer') in ('local_editor','codex') and receipt.get('seen_seconds') is not None
                and len(str(receipt.get('observation','')))>=8 and detail.get('file') and detail.get('plan')
                and all(receipt.get(k)==detail.get(k) for k in ('file','plan','prior','verdict')))


def final_response_failed(session,job,pos,attempt):
    """A finished charged response without a usable verdict can be examined locally."""
    from sqlalchemy import select
    from newsflow.db.models import APIRequestReservation
    request=request_key(job.id,'result',pos,attempt)
    row=session.scalar(select(APIRequestReservation).where(APIRequestReservation.request_id==request))
    policy=(job.options or {}).get('content_authorization') or {}
    return bool(row and row.status=='failed' and row.finished_at and not row.test_only and row.kind=='script'
                and row.provider==policy.get('analysis_provider') and row.model==policy.get('analysis_model')
                and isinstance(row.usage,dict) and type(row.usage.get('completion_tokens')) is int
                and row.usage['completion_tokens']>0)


def candidate(session, job):
    if not job or job.status!='interrupted' or not re.fullmatch('[a-f0-9]{32}',job.id):
        return None
    flow=(job.options or {}).get('content_workflow',{})
    if flow.get('mode')!='trend_shorts' or flow.get('state')!='ready':
        return None
    arts=flow['artifacts']
    if (arts.get('video') or {}).get('image_first_run_id')!=job.id:
        return None
    prep=arts.get('prepare_video',{})
    if prep.get('motion_detail_enabled') is not True:
        return None
    images=read(session,'trend.keyframes:'+job.id); videos=read(session,'trend.videos:'+job.id)
    clips=videos.get('scenes',[])
    pos=next((i for i,c in enumerate(clips) if c['state']!='downloaded'),len(clips))-1
    if pos<0 or any(c['state']!='pending' or c.get('provider_request_id') for c in clips[pos+1:]):
        return None
    clip=clips[pos]; image=images['scenes'][pos]; attempt=inspection_attempt(image)
    if not clip.get('provider_request_id') or not re.fullmatch(
            '[a-f0-9]{64}',str(clip.get('sha256',''))):
        return None
    source=arts.get('narration_audio') or arts['scene_directions']
    if not source['plan_hash']==images['plan_hash']==videos['plan_hash']:
        return None
    details={}
    prior=clips[pos-1]['sha256'] if pos else None
    for phase in ('opening','result','detail'):
        audit=read(session,'trend.check:'+request_key(job.id,phase,pos,attempt))
        if phase=='detail' and not audit:
            break
        expected=(image.get('sha256') or (clip.get('frame_receipt') or {}).get('sha256')) if phase=='opening' else clip['sha256']
        if phase=='opening' and image.get('editorial_crop'):
            from .editorial_opening import approved
            if approved(session,job.id,pos,image,expected,source['plan_hash'],prior):
                details[phase]=audit
                continue
        if (not expected or audit.get('file')!=expected or audit.get('prior')!=prior
                or audit.get('plan')!=source['plan_hash']):
            return None
        verdict=audit.get('verdict') or {}
        if phase=='opening' and verdict.get('result')!='pass':return None
        if phase=='result' and not verdict and final_response_failed(session,job,pos,attempt):
            details[phase]=audit
            break
        if phase!='opening':
            note=verdict.get('observation','')
            if verdict.get('result') not in ('repair','insufficient') or not note:
                return None
            if re.search(r'벽을 통과|관통한 팔|신체 변형|손이 분리|다른 인물로|여분의 팔|벽이 무너|벽이 붕괴|extra limb|deformed',note,re.I):
                return None
        details[phase]=audit
    phase='detail' if 'detail' in details else 'result'
    disputed=details[phase]
    # After a failed retake, inspect fine-motion evidence; a first take may also
    # be reviewed where the remaining issue is scale, material or intensity.
    ungraded=(phase=='result' and not disputed.get('verdict') and final_response_failed(session,job,pos,attempt))
    subjective=ungraded or bool(re.search(r'굵|가늘|가는|두께|너비|줄눈|질감|광량|색감|유량|일정하|고르게|폭포 수준|too (?:thick|bright|dark)|texture|width',
                              disputed['verdict']['observation'],re.I))
    if not subjective and not (clip.get('attempts') and phase=='detail'
                                and motion_uncertain(disputed['verdict'])):
        return None
    if reviewed(session,job.id,pos,attempt,disputed):return None
    plan=read(session,'trend.keyplan:'+source['request_id']).get('plan') or {}
    from .keyframe_journal import _plan_hash
    if not plan or _plan_hash(plan)!=source['plan_hash']:return None
    return dict(position=pos+1,attempt=attempt,revision=job.revision,sha256=clip['sha256'],
                filename=clip['filename'],seconds=plan['scenes'][pos]['seconds'],audit=disputed,review_phase=phase,
                ungraded=ungraded,
                expected=plan['story']['scenes'][pos]['movement'],review_url='/api/trend/runs/'+job.id+'/remaining-scenes?inspect_clip=true')


def local_clip(data_dir,run,item):
    base=Path(data_dir)
    if item['filename']!=f"trend-{run}-scene-{item['position']-1:03}.mp4":
        raise ValueError('영상 파일 기록이 다릅니다.')
    folder=base/'trend-scene-videos'; directory=folder/run; path=directory/item['filename']
    if (any(p.is_symlink() or p.is_junction() for p in (folder,directory,path))
            or not path.is_file() or _digest(path)!=item['sha256']):
        raise ValueError('검토할 영상 파일이 변경되었습니다.')
    return path


def confirm(session,job,item,reviewer,seconds,note):
    if (reviewer not in ('codex','local_editor') or not 0<=seconds<=item['seconds']
            or not 8<=len(note.strip())<=300):
        raise ValueError('검토한 사람, 확인 시점과 실제 화면 내용을 입력하세요.')
    record={k:item['audit'].get(k) for k in ('file','plan','prior','verdict')}
    record.update(review_phase=item.get('review_phase','detail'),reviewer=reviewer,seen_seconds=seconds,observation=note.strip(),confirmed_at=datetime.now(timezone.utc).isoformat())
    key='trend.editorial-motion:'+request_key(job.id,'detail',item['position']-1,item['attempt'])
    session.add(AppSetting(key=key,value=json.dumps(record,ensure_ascii=False)))
    job.status='dispatching';job.revision+=1;job.updated_at=datetime.now(timezone.utc)
    job.message=f"{item['position']}번 장면의 실제 동작을 확인했습니다. 저장된 영상으로 제작을 이어갑니다."
