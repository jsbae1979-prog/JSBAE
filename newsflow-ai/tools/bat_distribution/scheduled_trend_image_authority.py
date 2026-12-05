"""Scope one saved trend scene image to its active scheduled run."""
from contextlib import contextmanager
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
from threading import current_thread
import time

from newsflow.db.models import ProductionSchedule, ScheduledRun
from newsflow.scheduler.content_workflow import validate_authorization, stages_for, amount, WorkflowError
from newsflow.trend.storage import TrendStorage
from newsflow.trend.keyframe_journal import KeyframeJournal
from newsflow.creation.catalog import snapshot
from newsflow.creation.image_pricing import estimate
from .studio_image_access import _REQUEST


def trend_identity_reference(app, run_id, position):
    """Reuse the verified first generated scene as an identity anchor for v4 jobs."""
    with app.state.sessions() as session:
        run = session.get(ScheduledRun, run_id)
        schedule = session.get(ProductionSchedule, run.schedule_id) if run else None
        policy = validate_authorization(schedule, run)
        flow = deepcopy(run.options['content_workflow'])
    artifact = flow['artifacts'].get('narration_audio') or flow['artifacts']['scene_directions']
    plan = TrendStorage(app.state.sessions, policy['analysis_provider']).load_scene_plan(
        artifact['draft_id'], request_id=artifact['request_id'], expected_hash=artifact['plan_hash'])
    version = (plan.get('audio_timing') or {}).get('version')
    prepared=flow['artifacts'].get('prepare_video') or {}
    if version == 8 and prepared.get('cast_reference_reserves'):
        from newsflow.trend.cast_reference_plan import build as build_cast_plan
        from newsflow.trend.cast_reference_journal import CastReferenceJournal
        from newsflow.trend.identity_selection import _mentions
        cast_plan=build_cast_plan(plan['story'],run_id)
        record=CastReferenceJournal(app.state.sessions).read(run_id,cast_plan,selection=policy['image_selection'])
        if (amount(record['limit']) != amount(prepared['cast_reference_limit']) or
                [x['reserve'] for x in record['characters']] != prepared['cast_reference_reserves']):
            raise WorkflowError('기준 이미지 비용 기록을 확인하세요.')
        if type(position) is not int or not 0 <= position < len(plan['scenes']):
            raise WorkflowError('참조 장면 순서를 확인하세요.')
        visual=plan['story']['scenes'][position]['visual'];refs=[]
        for spec,entry in zip(cast_plan['characters'],record['characters'],strict=True):
            if not _mentions(spec['name'],visual) or entry['state']!='success':continue
            raw=app.state.image_studio.asset(entry['asset']).read_bytes();digest=sha256(raw).hexdigest()
            if digest!=entry['sha256'] or entry['asset']!='studio-'+digest+'.png':
                raise WorkflowError('기준 이미지 무결성을 확인하세요.')
            refs.append(raw)
            if len(refs)==2:break
        if refs:return refs
    if position == 0:
        return None
    if version not in (4, 5, 6, 7, 8):
        return None
    if type(position) is not int or not 0 < position < len(plan['scenes']):
        raise WorkflowError('참조 장면 순서를 확인하세요.')
    journal = KeyframeJournal(app.state.sessions).verify_plan(run_id, plan, policy['image_selection'])
    if version in (5, 6, 7, 8):
        from newsflow.trend.identity_selection import choose_anchors
        positions = choose_anchors(plan, journal, position)
    else:
        positions = [0]
    result=[]
    for index in positions:
        anchor=journal['scenes'][index]
        if anchor.get('state') != 'success' or not anchor.get('asset'):
            raise WorkflowError('참조 장면 이미지를 확인하세요.')
        raw = app.state.image_studio.asset(anchor['asset']).read_bytes()
        digest = sha256(raw).hexdigest()
        if digest != anchor.get('sha256') or anchor['asset'] != 'studio-' + digest + '.png':
            raise WorkflowError('참조 이미지 무결성을 확인하세요.')
        result.append(raw)
    return (result or None) if version in (5, 6, 7, 8) else result[0]


@contextmanager
def trend_image_step(app, run_id, position, draft_id, request_id):
    scheduler = getattr(app.state, 'scheduler', None)
    if not scheduler or scheduler.thread is not current_thread() or scheduler.stop.is_set():
        raise WorkflowError('예약 실행기에서 장면 이미지를 진행하세요.')
    with app.state.sessions() as session:
        run = session.get(ScheduledRun, run_id)
        schedule = session.get(ProductionSchedule, run.schedule_id) if run else None
        policy = validate_authorization(schedule, run)
        if not run or run.status != 'running':
            raise WorkflowError('예약 실행 기록을 확인하세요.')
        flow = deepcopy(run.options['content_workflow'])
    try:
        if flow.get('audio_first_enabled') is True and not flow['artifacts'].get('narration_audio'):
            raise ValueError('음성 기반 장면 계획이 필요합니다.')
        artifact = flow['artifacts'].get('narration_audio') or flow['artifacts']['scene_directions']
        video = flow['artifacts']['video']
        valid = (policy.get('image_first_enabled') is True and flow['mode'] == 'trend_shorts'
                 and flow['state'] == 'ready' and stages_for(flow)[flow['stage']] == 'wait_video'
                 and video['image_first_run_id'] == run_id and artifact['draft_id'] == flow['artifacts']['script']['draft_id']
                 and amount(flow['reserved']) <= amount(flow['limit']))
        selection = policy['image_selection']
        plan = TrendStorage(app.state.sessions, policy['analysis_provider']).load_scene_plan(
            artifact['draft_id'], request_id=artifact['request_id'], expected_hash=artifact['plan_hash'])
        journal = KeyframeJournal(app.state.sessions).verify_plan(run_id, plan, selection)
        image_limit = amount(video['image_reserve_usd'])
        video_limit = amount(video['video_reserve_usd'])
        image = journal['scenes'][position]
        draft = app.state.image_studio.get(draft_id)
        reference = trend_identity_reference(app, run_id, position)
        refs = reference if isinstance(reference, list) else [reference] if reference else []
        names = ['studio-' + sha256(raw).hexdigest() + '.png' for raw in refs]
        expected_reference = names[0] if refs and not isinstance(reference, list) else None
        cost = Decimal(estimate(snapshot('image', selection), draft.result['prompt'], now=time.time(),
                                reference_count=len(refs))['reserveUsd'])
        valid = (valid and type(position) is int and 0 <= position < len(plan['scenes'])
                 and image_limit > 0 and video_limit > 0
                 and image_limit + video_limit + amount((flow['artifacts'].get('prepare_video') or {}).get('cast_reference_limit','0'))
                     + amount((flow['artifacts'].get('prepare_video') or {}).get('speech_review_reserve_usd','0'))
                     + amount((flow['artifacts'].get('prepare_video') or {}).get('visual_review_reserve_usd','0')) <= amount(flow['reserved'])
                 and amount(journal['limit']) == image_limit
                 and image['state'] == 'requesting' and image['request_id'] == request_id
                 and image['draft_id'] == draft_id and draft.options.get('purpose') == 'trend_scene'
                 and draft.options.get('selection') == snapshot('image', selection)
                 and draft.options.get('reference') == expected_reference
                 and (draft.options.get('references') or []) == (names if isinstance(reference, list) else [])
                 and draft.result.get('prompt') == plan['scenes'][position]['image_prompt']
                 and Decimal('0') < cost <= Decimal(image['reserve']))
    except (KeyError, IndexError, TypeError, ValueError, ArithmeticError):
        valid = False
    if not valid:
        raise WorkflowError('예약된 장면 이미지·모델·비용을 확인하세요.')
    owner = app.state.image_studio.generation.owner
    token = _REQUEST.set({'owner': owner, 'draft': draft_id, 'used': False,
                          'trend_reference_sha256': [sha256(raw).hexdigest() for raw in refs]})
    try:
        yield
    finally:
        _REQUEST.reset(token)


def trend_image_adapter(app, run_id, position):
    """Reuse ImageStudio under this run's scope, without inventing human review."""
    from newsflow.trend.studio_images import StudioSceneImages
    studio = app.state.image_studio

    def create(prompt, selection):
        reference = trend_identity_reference(app, run_id, position)
        if isinstance(reference,list):
            return studio.create(prompt, selection, purpose='trend_scene', references=reference)
        return studio.create(prompt, selection, purpose='trend_scene', reference=reference or b'')

    def validate_reference(row):
        reference = trend_identity_reference(app, run_id, position)
        refs=reference if isinstance(reference,list) else [reference] if reference else []
        names=['studio-' + sha256(raw).hexdigest() + '.png' for raw in refs]
        expected=names[0] if refs and not isinstance(reference,list) else None
        return (row.options.get('reference') == expected and
                (row.options.get('references') or []) == (names if isinstance(reference,list) else []))

    def submit(draft_id, request_id):
        with trend_image_step(app, run_id, position, draft_id, request_id):
            row = studio.get(draft_id)
            reference = trend_identity_reference(app, run_id, position)
            return studio.generation._generate(None, None, None, 'studio',
                {'image_studio_draft': draft_id}, row.result['prompt'], draft_id=draft_id,
                execution=row.options['selection'], **({'reference': reference} if reference else {}))

    return StudioSceneImages(studio, create_internal_draft=create, submit_scoped=submit,
                             validate_reference=validate_reference)
