"""Scoped optional visual review of generated scene samples before composition."""
from copy import deepcopy
import hashlib
import json
from threading import current_thread
from uuid import UUID, uuid5

from newsflow.db.models import AppSetting, ProductionSchedule, ScheduledRun
from newsflow.scheduler.content_workflow import WorkflowError, amount, stages_for, validate_authorization
from newsflow.trend.scene_video_journal import SceneVideoJournal
from newsflow.trend.storage import TrendStorage
from newsflow.trend.generated_visual_review import INSTRUCTION, VisualReview, contact_sheet
from newsflow.intelligence.provider import Options
from .character_authoring import _REQUEST
from .character_quote_only import _unlinked


def review_generated_visuals(app, run_id, plan_id):
    scheduler=getattr(app.state,'scheduler',None)
    if not scheduler or scheduler.thread is not current_thread() or scheduler.stop.is_set() or _REQUEST.get() is not None:
        raise WorkflowError('장면 검수 실행 상태를 확인하세요.')
    with app.state.sessions() as session:
        run=session.get(ScheduledRun,run_id);schedule=session.get(ProductionSchedule,run.schedule_id) if run else None
        policy=validate_authorization(schedule,run)
        flow=deepcopy((run.options or {}).get('content_workflow')) if run else None
    try:
        source=flow['artifacts']['narration_audio'];video=flow['artifacts']['video'];prepared=flow['artifacts']['prepare_video']
        reserve=amount(prepared.get('visual_review_reserve_usd','0'))
        total=(amount(video['image_reserve_usd'])+amount(video['video_reserve_usd'])
               +amount(prepared.get('speech_review_reserve_usd','0'))
               +amount(prepared.get('cast_reference_limit','0'))+reserve)
        valid=(run.status=='running' and policy['mode']=='trend_shorts' and flow['state']=='ready'
            and stages_for(flow)[flow['stage']]=='wait_video' and video['plan_id']==plan_id
            and video['image_first_run_id']==run_id and total<=amount(flow['reserved'])<=amount(flow['limit']))
        plan=TrendStorage(app.state.sessions,policy['analysis_provider']).load_scene_plan(source['draft_id'],
            request_id=source['request_id'],expected_hash=source['plan_hash'])
        journal=SceneVideoJournal(app.state.sessions).verify(run_id,plan,model=policy['image_first_video_model'],
                                                               limit=video['video_reserve_usd'])
        valid=valid and len(journal['scenes'])==len(plan['scenes'])
    except (KeyError,TypeError,ValueError,IndexError):
        valid=False
    if not valid:raise WorkflowError('장면 검수와 제작 기록을 확인하세요.')
    key='trend.visual-review:'+run_id
    with app.state.sessions() as session:
        previous=session.get(AppSetting,key)
        if previous:
            try:
                saved=json.loads(previous.value)
                if saved.get('plan_hash')==source['plan_hash']:return saved
            except (TypeError,ValueError):pass
            raise WorkflowError('이전 장면 검수 기록을 확인하세요.')
    record={'version':1,'plan_hash':source['plan_hash'],'status':'unverified'}
    if reserve>0:
        try:
            root=_unlinked(app.state.config.data_dir);folder=_unlinked(root/'trend-scene-videos'/run_id)
            if not folder.is_dir() or not folder.is_relative_to(root):raise ValueError('scene directory')
            items=[]
            for index,(entry,scene) in enumerate(zip(journal['scenes'],plan['scenes'],strict=True)):
                filename=f'trend-{run_id}-scene-{index:03}.mp4';path=_unlinked(folder/filename)
                if entry.get('state')!='downloaded' or entry.get('filename')!=filename or not path.is_relative_to(folder):
                    raise ValueError('scene receipt')
                items.append({'path':path,'sha256':entry['sha256'],'seconds':scene['seconds']})
            image=contact_sheet(items,ffmpeg=app.state.video.engine.ffmpeg,work_dir=folder)
            payload={'story':plan['story'],'scene_count':len(items),'image_sha256':hashlib.sha256(image).hexdigest()}
            owner=app.state.character._character_authoring_connection
            request_id=uuid5(UUID(run_id),'generated-visual-review').hex
            context={'owner':owner,'action':'trend_generated_visual_review','model':policy['analysis_model'],
                     'request_id':request_id,'payload':deepcopy(payload),'limit':str(reserve),
                     'visual_image_sha256':payload['image_sha256']}
            token=_REQUEST.set(context)
            try:
                result=app.state.character_authoring.generate(INSTRUCTION,payload,VisualReview,
                    Options(model=policy['analysis_model'],max_tokens=1200,timeout=120),
                    provider=policy['analysis_provider'],request_id=request_id,consent=True,
                    image_bytes=image,kind='script',max_reserved_usd=str(reserve))
            finally:
                _REQUEST.reset(token)
            review=VisualReview.model_validate(result)
            if any(issue.scene>len(items) for issue in review.issues):raise ValueError('scene number')
            record.update(status='reviewed',review=review.model_dump())
        except Exception:
            # Keep the videos and avoid a second request when the result is unknown.
            record['reason']='review_unavailable'
    else:
        record['reason']='no_reserved_budget'
    with app.state.sessions.begin() as session:
        session.connection().exec_driver_sql('BEGIN IMMEDIATE')
        if session.get(AppSetting,key):raise WorkflowError('장면 검수 기록이 변경됐습니다.')
        session.add(AppSetting(key=key,value=json.dumps(record,ensure_ascii=False,sort_keys=True)))
    return record
