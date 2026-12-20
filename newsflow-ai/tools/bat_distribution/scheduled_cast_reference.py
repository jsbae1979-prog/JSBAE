"""Use the existing image studio for one authorized cast-reference request."""
from contextlib import contextmanager
from copy import deepcopy
from decimal import Decimal
import time
from threading import current_thread

from newsflow.db.models import ProductionSchedule, ScheduledRun
from newsflow.scheduler.content_workflow import WorkflowError, amount, stages_for, validate_authorization
from newsflow.trend.cast_reference_plan import build as build_cast_plan
from newsflow.trend.cast_reference_journal import CastReferenceJournal
from newsflow.trend.storage import TrendStorage
from newsflow.creation.catalog import snapshot
from newsflow.creation.image_pricing import estimate
from .studio_image_access import _REQUEST


@contextmanager
def cast_image_step(app,run_id,plan,position,draft_id,request_id):
    scheduler=getattr(app.state,'scheduler',None)
    if not scheduler or scheduler.thread is not current_thread() or scheduler.stop.is_set() or _REQUEST.get() is not None:
        raise WorkflowError('기준 이미지 실행 상태를 확인하세요.')
    with app.state.sessions() as session:
        run=session.get(ScheduledRun,run_id);schedule=session.get(ProductionSchedule,run.schedule_id) if run else None
        policy=validate_authorization(schedule,run)
        flow=deepcopy((run.options or {}).get('content_workflow')) if run else None
    try:
        prepared=flow['artifacts']['prepare_video'];video=flow['artifacts']['video'];source=flow['artifacts']['narration_audio']
        stored=TrendStorage(app.state.sessions,policy['analysis_provider']).load_scene_plan(source['draft_id'],
            request_id=source['request_id'],expected_hash=source['plan_hash'])
        expected_plan=build_cast_plan(stored['story'],run_id)
        journal=CastReferenceJournal(app.state.sessions).read(run_id,plan,selection=policy['image_selection'])
        entry=journal['characters'][position];spec=plan['characters'][position]
        draft=app.state.image_studio.get(draft_id)
        cost=Decimal(estimate(snapshot('image',policy['image_selection']),spec['prompt'],now=time.time(),reference_count=0)['reserveUsd'])
        valid=(run.status=='running' and policy.get('mode')=='trend_shorts' and policy.get('image_first_enabled') is True
            and flow.get('mode')=='trend_shorts' and flow['state']=='ready' and stages_for(flow)[flow['stage']]=='wait_video'
            and video['image_first_run_id']==run_id and plan==expected_plan
            and type(position) is int and 0<=position<len(plan['characters'])
            and amount(journal['limit'])==amount(prepared['cast_reference_limit'])
            and [x['reserve'] for x in journal['characters']]==prepared['cast_reference_reserves']
            and amount(video['image_reserve_usd'])+amount(video['video_reserve_usd'])+amount(journal['limit'])
                +amount(prepared.get('speech_review_reserve_usd','0'))+amount(prepared.get('visual_review_reserve_usd','0'))
                <=amount(flow['reserved'])<=amount(flow['limit'])
            and entry['state']=='requesting' and entry['request_id']==request_id==spec['request_id']
            and entry['draft_id']==draft_id and draft.options.get('purpose')=='trend_scene'
            and draft.options.get('selection')==snapshot('image',policy['image_selection'])
            and not draft.options.get('reference') and not draft.options.get('references')
            and draft.result.get('prompt')==spec['prompt'] and Decimal(0)<cost<=amount(entry['reserve']))
    except (KeyError,TypeError,ValueError,IndexError,ArithmeticError):
        valid=False
    if not valid:raise WorkflowError('기준 이미지와 작업 범위를 확인하세요.')
    owner=app.state.image_studio.generation.owner
    token=_REQUEST.set({'owner':owner,'draft':draft_id,'used':False,'trend_reference_sha256':[]})
    try:yield
    finally:_REQUEST.reset(token)


def cast_image_adapter(app,run_id,plan):
    from newsflow.trend.studio_images import StudioSceneImages
    studio=app.state.image_studio
    def create(prompt,selection):return studio.create(prompt,selection,purpose='trend_scene')
    def submit(draft_id,request_id):
        matches=[x['position'] for x in plan['characters'] if x['request_id']==request_id]
        if len(matches)!=1:raise WorkflowError('기준 이미지 요청을 확인하세요.')
        with cast_image_step(app,run_id,plan,matches[0],draft_id,request_id):
            row=studio.get(draft_id)
            return studio.generation._generate(None,None,None,'studio',{'image_studio_draft':draft_id},
                row.result['prompt'],draft_id=draft_id,execution=row.options['selection'])
    return StudioSceneImages(studio,create_internal_draft=create,submit_scoped=submit)
