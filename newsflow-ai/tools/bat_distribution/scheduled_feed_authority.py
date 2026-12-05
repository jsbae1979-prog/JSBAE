"""Narrow scheduled TOP-3 authority, only for a previously authorized run.

This module does not add a route, enable a scheduler or make a provider call.
"""
from contextlib import contextmanager
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from threading import current_thread
from uuid import UUID, uuid5

from newsflow.db.models import ProductionSchedule, ScheduledRun
from bat_distribution.feed_image_access import _REQUEST
from bat_distribution.news_analysis_access import _ACTIVE, PATH, SCRIPT_PATH


class AuthorityError(ValueError):
    pass


def validated_amount(value):
    try:
        if not isinstance(value, str): raise ValueError
        n = Decimal(value)
        if not n.is_finite() or n <= 0 or n > 10000: raise ValueError
        return n
    except (InvalidOperation, ValueError):
        raise AuthorityError('예약의 작업 한도를 확인하세요.') from None


@contextmanager
def analysis_step(owner, run_id, provider, model):
    """Scope one analysis call to the provider and model approved for this run."""
    from newsflow.intelligence.settings import read_studio_settings
    scheduler = getattr(owner.app.state, 'scheduler', None)
    if not scheduler or scheduler.thread is not current_thread() or scheduler.stop.is_set():
        raise AuthorityError('예약 실행기에서만 뉴스 분석을 진행할 수 있습니다.')
    with owner.app.state.sessions() as session:
        run = session.get(ScheduledRun, run_id)
        schedule = session.get(ProductionSchedule, run.schedule_id) if run else None
        if not schedule or schedule.status not in {'active', 'finished'} or not run or run.status != 'running':
            raise AuthorityError('활성 예약 실행을 확인하세요.')
        policy = deepcopy((schedule.options or {}).get('content_authorization'))
        saved = deepcopy((run.options or {}).get('content_authorization'))
        flow = deepcopy((run.options or {}).get('content_workflow'))
    if not isinstance(policy, dict) or not isinstance(flow, dict) or policy != saved:
        raise AuthorityError('저장된 예약 동의를 확인하세요.')
    settings = read_studio_settings(owner.app.state.sessions)
    if (policy.get('version') != 1 or policy.get('authorized') is not True
            or policy.get('mode') not in {'news_images','news_shorts'} or flow.get('mode') != policy.get('mode')
            or provider not in {'openai', 'claude_api'} or policy.get('analysis_provider') != provider
            or policy.get('analysis_model') != model or settings.get('provider') != provider
            or settings.get('model') != model or flow.get('state') != 'inflight' or flow.get('stage') != 1
            or flow.get('request_id') != uuid5(UUID(run_id), 'analyze').hex):
        raise AuthorityError('예약된 뉴스 분석과 공급사를 확인하세요.')
    ceiling = validated_amount(policy.get('limit'))
    if validated_amount(flow.get('limit')) != ceiling or validated_amount(flow.get('reserved')) > ceiling:
        raise AuthorityError('예약의 작업 한도를 확인하세요.')
    token = _ACTIVE.set((owner, provider, PATH))
    try:
        yield
    finally:
        _ACTIVE.reset(token)


@contextmanager
def script_step(owner, run_id, provider, model, analysis_id):
    """Authorize only the selected analysis's scheduled short-form script."""
    from newsflow.intelligence.settings import read_studio_settings
    scheduler = getattr(owner.app.state, 'scheduler', None)
    if not scheduler or scheduler.thread is not current_thread() or scheduler.stop.is_set():
        raise AuthorityError('예약 실행기에서만 대본을 만들 수 있습니다.')
    with owner.app.state.sessions() as session:
        run = session.get(ScheduledRun, run_id)
        schedule = session.get(ProductionSchedule, run.schedule_id) if run else None
        if not schedule or schedule.status not in {'active','finished'} or not run or run.status != 'running':
            raise AuthorityError('활성 예약 실행을 확인하세요.')
        policy = deepcopy((schedule.options or {}).get('content_authorization'))
        saved = deepcopy((run.options or {}).get('content_authorization'))
        flow = deepcopy((run.options or {}).get('content_workflow'))
    if not isinstance(policy, dict) or not isinstance(flow, dict) or policy != saved:
        raise AuthorityError('저장된 예약 동의를 확인하세요.')
    settings=read_studio_settings(owner.app.state.sessions)
    if (policy.get('version') != 1 or policy.get('authorized') is not True or policy.get('mode') != 'news_shorts'
            or flow.get('mode') != 'news_shorts' or provider not in {'openai','claude_api'}
            or policy.get('analysis_provider') != provider or policy.get('analysis_model') != model
            or settings.get('provider') != provider or settings.get('model') != model
            or flow.get('state') != 'inflight' or flow.get('stage') != 2
            or flow.get('request_id') != uuid5(UUID(run_id),'script').hex
            or type(analysis_id) is not int or (flow.get('artifacts') or {}).get('analyze',{}).get('analysis_id') != analysis_id):
        raise AuthorityError('예약된 뉴스와 대본 공급사를 확인하세요.')
    ceiling=validated_amount(policy.get('limit'))
    if validated_amount(flow.get('limit')) != ceiling or validated_amount(flow.get('reserved')) > ceiling:
        raise AuthorityError('예약의 작업 한도를 확인하세요.')
    token=_ACTIVE.set((owner,provider,SCRIPT_PATH))
    try: yield
    finally: _ACTIVE.reset(token)


@contextmanager
def news_video_step(owner, run_id, plan_id, *, phase):
    """Bound quote or submission authority for one scheduled video plan."""
    from bat_distribution.news_video_access import _REQUEST as VIDEO_REQUEST
    from newsflow.db.models import AIVideoPlan
    from newsflow.video.ai.production import read_contract
    scheduler = getattr(owner.app.state, 'scheduler', None)
    if not scheduler or scheduler.thread is not current_thread() or scheduler.stop.is_set():
        raise AuthorityError('예약 실행기에서만 영상 작업을 진행할 수 있습니다.')
    if phase not in {'quote','submit'} or type(plan_id) is not int or plan_id < 1:
        raise AuthorityError('예약된 영상 계획을 확인하세요.')
    with owner.app.state.sessions() as session:
        run=session.get(ScheduledRun,run_id)
        schedule=session.get(ProductionSchedule,run.schedule_id) if run else None
        if not schedule or schedule.status not in {'active','finished'} or not run or run.status != 'running':
            raise AuthorityError('활성 예약 실행을 확인하세요.')
        policy=deepcopy((schedule.options or {}).get('content_authorization'))
        saved=deepcopy((run.options or {}).get('content_authorization'))
        flow=deepcopy((run.options or {}).get('content_workflow'))
        plan=session.get(AIVideoPlan,plan_id)
        contract=read_contract(session,plan_id) if plan else None
    if not isinstance(policy,dict) or not isinstance(flow,dict) or policy != saved:
        raise AuthorityError('저장된 예약 동의를 확인하세요.')
    stage='prepare_video' if phase == 'quote' else 'video'
    mode = policy.get('mode')
    if mode not in {'news_shorts', 'trend_shorts'}:
        raise AuthorityError('예약된 콘텐츠 종류를 확인하세요.')
    from newsflow.scheduler.content_workflow import stages_for
    try:
        index = stages_for(flow).index(stage)
    except (KeyError, ValueError):
        raise AuthorityError('예약된 제작 단계를 확인하세요.') from None
    artifacts=flow.get('artifacts') or {}
    if (policy.get('version') != 1 or policy.get('authorized') is not True
            or flow.get('mode') != mode or policy.get('video_provider') != 'higgsfield'
            or flow.get('reference_analysis_enabled', False) != policy.get('reference_analysis_enabled', False)
            or flow.get('reference_audio_enabled', False) != policy.get('reference_audio_enabled', False)
            or policy.get('voice') != 'elevenlabs' or flow.get('state') != 'inflight' or flow.get('stage') != index
            or flow.get('request_id') != uuid5(UUID(run_id),stage).hex
            or not plan or plan.draft_id != (artifacts.get('script') or {}).get('draft_id')
            or not contract or (contract.get('model') or {}).get('path') != policy.get('video_model')
            or (contract.get('production') or {}).get('voice') != policy.get('voice')
            or (mode == 'trend_shorts' and contract.get('origin') != 'original_trend_story')
            or (phase == 'submit' and (artifacts.get('prepare_video') or {}).get('plan_id') != plan_id)):
        raise AuthorityError('예약된 영상·모델·음성을 확인하세요.')
    ceiling=validated_amount(policy.get('limit'))
    if validated_amount(flow.get('limit')) != ceiling or validated_amount(flow.get('reserved')) > ceiling:
        raise AuthorityError('예약의 작업 한도를 확인하세요.')
    if not owner.scope_guard.acquire(blocking=False):
        raise AuthorityError('다른 영상 작업이 진행 중입니다. 기존 작업을 확인하세요.')
    try:
        if phase == 'submit' and owner.video.thread is not None and owner.video.thread.is_alive():
            raise AuthorityError('다른 영상이 생성 중입니다. 기존 작업을 확인하세요.')
        if phase == 'submit' and getattr(owner,'compose_plan',None) not in (None,plan_id):
            from newsflow.db.models import RenderJob
            with owner.app.state.sessions() as session:
                other=session.get(AIVideoPlan,owner.compose_plan)
                render=session.get(RenderJob,other.render_job_id) if other and other.render_job_id else None
                if render and render.status in {'queued','running'}:
                    raise AuthorityError('다른 영상의 음성 합성이 끝난 뒤 진행하세요.')
        token=VIDEO_REQUEST.set((owner,plan_id,'confirm'))
        try: yield
        finally: VIDEO_REQUEST.reset(token)
    finally:
        owner.scope_guard.release()


@contextmanager
def feed_step(owner, run_id, batch_id, rank):
    """Authorize one existing batch step on the scheduler's own worker only."""
    scheduler = getattr(owner.app.state, 'scheduler', None)
    if not scheduler or scheduler.thread is not current_thread() or scheduler.stop.is_set():
        raise AuthorityError('예약 실행기에서만 이미지 작업을 진행할 수 있습니다.')
    if type(batch_id) is not int or batch_id < 1 or type(rank) is not int or rank not in (1, 2, 3):
        raise AuthorityError('예약된 이미지 범위를 확인하세요.')
    with owner.app.state.sessions() as session:
        run = session.get(ScheduledRun, run_id)
        schedule = session.get(ProductionSchedule, run.schedule_id) if run else None
        if not schedule or schedule.status not in {'active', 'finished'} or not run or run.status != 'running':
            raise AuthorityError('활성 예약 실행을 확인하세요.')
        policy = deepcopy((schedule.options or {}).get('content_authorization'))
        saved = deepcopy((run.options or {}).get('content_authorization'))
        flow = deepcopy((run.options or {}).get('content_workflow'))
    if not isinstance(policy, dict) or not isinstance(flow, dict) or policy != saved:
        raise AuthorityError('저장된 예약 동의를 확인하세요.')
    if (policy.get('version') != 1 or policy.get('authorized') is not True
            or policy.get('mode') != 'news_images' or policy.get('image_provider') != 'openai'
            or flow.get('mode') != 'news_images' or flow.get('state') != 'inflight'):
        raise AuthorityError('예약된 공급사와 제작 범위를 확인하세요.')
    platforms = policy.get('platforms')
    if (not isinstance(platforms, list) or not platforms or
            any(p not in {'instagram', 'youtube', 'tiktok'} for p in platforms) or
            sorted(set(platforms)) != flow.get('platforms')):
        raise AuthorityError('예약된 게시 초안 대상을 확인하세요.')
    stages = ('collect', 'analyze', 'prepare_images', 'image_1', 'image_2', 'image_3', 'drafts')
    stage = f'image_{rank}'
    if (flow.get('stage') != stages.index(stage) or
            (flow.get('artifacts') or {}).get('prepare_images', {}).get('batch_id') != batch_id):
        raise AuthorityError('현재 예약 이미지 단계를 확인하세요.')
    if flow.get('request_id') != uuid5(UUID(run_id), stage).hex:
        raise AuthorityError('예약 요청 기록을 확인하세요.')
    ceiling = validated_amount(policy.get('limit'))
    if validated_amount(flow.get('limit')) != ceiling or validated_amount(flow.get('reserved')) > ceiling:
        raise AuthorityError('예약의 작업 한도를 확인하세요.')
    batch = owner.app.state.top_three_feeds.get(batch_id)
    if batch.evidence.get('analysis_id') != (flow['artifacts'].get('analyze') or {}).get('analysis_id'):
        raise AuthorityError('예약 분석과 이미지 출처가 다릅니다.')
    token = _REQUEST.set({'owner':owner, 'batch':batch_id, 'used':False})
    try:
        yield
    finally:
        _REQUEST.reset(token)
