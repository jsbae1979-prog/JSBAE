"""Attach verified scheduled trend clips to the existing automatic composer.

The actual TTS/composition start is a separate operation because it can incur
cost. No publication or paid provider call occurs in attach_clips.
"""
from copy import deepcopy
import json
from threading import current_thread

from sqlalchemy import select
from newsflow.db.models import AIVideoPlan, AIVideoScene, AppSetting, ContentDraft, ProductionSchedule, ScheduledRun, utcnow
from newsflow.scheduler.content_workflow import validate_authorization, stages_for, WorkflowError
from newsflow.trend.storage import TrendStorage, verified_plan
from newsflow.trend.scene_video_journal import SceneVideoJournal
from newsflow.trend.composition_bridge import composition_specs
from newsflow.video.ai.production import read_contract
from newsflow.video.production_policy import plan_policy


def _scope(app, session, run_id, plan_id):
    scheduler = getattr(app.state, 'scheduler', None)
    if not scheduler or scheduler.thread is not current_thread() or scheduler.stop.is_set():
        raise WorkflowError('예약 실행기에서 합성 작업을 진행하세요.')
    run = session.get(ScheduledRun, run_id)
    schedule = session.get(ProductionSchedule, run.schedule_id) if run else None
    policy = validate_authorization(schedule, run)
    flow = deepcopy((run.options or {}).get('content_workflow')) if run else None
    try:
        stage = flow['artifacts']['video']
        valid = (run.status == 'running' and policy['image_first_enabled'] is True
                 and flow['state'] == 'ready' and stages_for(flow)[flow['stage']] == 'wait_video'
                 and stage['image_first_run_id'] == run_id and stage['plan_id'] == plan_id)
    except (KeyError, TypeError, IndexError):
        valid = False
    if not valid:
        raise WorkflowError('예약된 합성 작업을 확인하세요.')
    if flow['artifacts'].get('prepare_video', {}).get('scene_inspection_version') == 1:
        from .scheduled_scene_inspection import require_reviewed_clips
        require_reviewed_clips(session,run_id,flow)
    return policy, flow


def attach_clips(app, run_id, plan_id):
    """Attach only clips proved by this run; never mark them human-reviewed."""
    with app.state.sessions() as session:
        policy, flow = _scope(app, session, run_id, plan_id)
    if flow.get('audio_first_enabled') is True and not flow['artifacts'].get('narration_audio'):
        raise WorkflowError('음성 기반 장면 계획을 확인하세요.')
    artifact = flow['artifacts'].get('narration_audio') or flow['artifacts']['scene_directions']
    draft_id = flow['artifacts']['script']['draft_id']
    if artifact['draft_id'] != draft_id:
        raise WorkflowError('장면과 스토리의 연결을 확인하세요.')
    plan = TrendStorage(app.state.sessions, policy['analysis_provider']).load_scene_plan(
        draft_id, request_id=artifact['request_id'], expected_hash=artifact['plan_hash'])
    video_artifact = flow['artifacts']['video']
    journal = SceneVideoJournal(app.state.sessions)
    journal.verify(run_id, plan, model=policy['image_first_video_model'], limit=video_artifact['video_reserve_usd'])
    video_rows = [journal.read_scene(run_id, plan, position, model=policy['image_first_video_model'])
                  for position in range(len(plan['scenes']))]
    folder = app.state.config.data_dir / 'trend-scene-videos' / run_id
    specs = composition_specs(journal, run_id, plan, model=policy['image_first_video_model'],
                              source_dir=folder, clip_store=app.state.video_ai.clips,
                              ffprobe=getattr(app.state.character, 'ffprobe', None))
    with app.state.sessions.begin() as session:
        session.connection().exec_driver_sql('BEGIN IMMEDIATE')
        current_policy, current_flow = _scope(app, session, run_id, plan_id)
        if current_policy != policy or current_flow != flow:
            raise WorkflowError('예약된 합성 범위가 변경됐습니다.')
        target = session.get(AIVideoPlan, plan_id)
        draft = session.get(ContentDraft, draft_id)
        contract = read_contract(session, plan_id) if target else None
        scenes = list(session.scalars(select(AIVideoScene).where(AIVideoScene.plan_id == plan_id).order_by(AIVideoScene.position)))
        if (not target or target.draft_id != draft_id or not draft or verified_plan(session, draft) is None
                or draft.revision != target.draft_revision or target.duration != plan['story']['duration_seconds']
                or target.render_job_id is not None or target.confirmed_at is not None
                or not contract or contract.get('origin') != 'original_trend_story' or plan_policy(session, plan_id)
                or (contract.get('production') or {}).get('voice') != policy['voice']
                or len(scenes) != len(specs) or len(scenes) != len(plan['story']['scenes'])):
            raise WorkflowError('원본 대본과 합성 계획을 확인하세요.')
        from newsflow.character.kling import check as checked_video_settings
        settings = checked_video_settings(policy['image_first_video_settings'])
        native_audio = settings['sound'] == 'on'
        if native_audio and any(spec['media'].get('has_audio') is not True for spec in specs):
            raise WorkflowError('장면 소리 생성이 요청됐지만 영상에 소리 트랙이 없습니다. 저장된 장면을 확인하세요.')
        provenance = {'version': 1, 'run_id': run_id, 'plan_hash': artifact['plan_hash'],
                      'video_model': policy['image_first_video_model']}
        if any(row.get('effective_model') for row in video_rows):
            provenance['scene_models'] = [row.get('effective_model',policy['image_first_video_model']) for row in video_rows]
        if native_audio:
            provenance['native_audio'] = True
        from newsflow.trend.story import location_captions
        transitions = location_captions(plan['story']['scenes'])
        if any(transitions):
            provenance['location_captions'] = transitions
        if any(row.get('post_caption') for row in video_rows):
            provenance['post_captions'] = [row.get('post_caption', '') for row in video_rows]
        if contract.get('image_first') not in (None, provenance):
            raise WorkflowError('다른 장면 제작 이력이 연결돼 있습니다.')
        already_attached = contract.get('image_first') == provenance
        for position, (row, spec, story_scene, video_row) in enumerate(zip(scenes, specs, plan['story']['scenes'], video_rows, strict=True)):
            if (row.position != position or row.source != 'generated' or row.material
                    or row.narration != story_scene['narration'] or row.caption != story_scene['caption']
                    or row.status not in {'planned', 'ready'}
                    or (row.clip_name is not None and (row.clip_name != spec['clip']
                         or (row.clip_meta or {}).get('sha256') != spec['sha256']))):
                raise WorkflowError('기존 영상 장면과 합성 계획이 다릅니다.')
            if already_attached:
                if (row.status != 'ready' or row.clip_name != spec['clip'] or row.model_path != video_row.get('effective_model',policy['image_first_video_model'])
                        or row.request_id != video_row['provider_request_id']):
                    raise WorkflowError('기존 장면 연결 상태를 확인하세요.')
                continue
            row.status, row.clip_name = 'ready', spec['clip']
            row.clip_meta = {**spec['media'], 'sha256': spec['sha256'],
                             'origin': 'scheduled_image_first', 'run_id': run_id,
                             'quoted_usd': video_row['quote_usd'], 'billing_verified': False}
            row.model_path = video_row.get('effective_model',policy['image_first_video_model'])
            row.request_id = video_row['provider_request_id']
            row.reviewed = False
            row.finished_at = row.updated_at = utcnow()
        if already_attached:
            return {'plan_id': plan_id, 'revision': target.revision, 'scene_count': len(specs)}
        from newsflow.video_models.catalog import CATALOG, duration_values
        actual_model = CATALOG.model(policy['image_first_video_model'])
        if not actual_model or settings['video_model'] != actual_model['id']:
            raise WorkflowError('실제 장면 영상 모델을 확인하세요.')
        contract['template_model'] = contract.get('model')
        contract['model'] = {'path': actual_model['id'], 'resolution': settings['native_resolution'],
                             'durations': duration_values(actual_model)}
        contract['image_first'] = provenance
        session.get(AppSetting, f'ai_plan_contract:{plan_id}').value = json.dumps(contract, ensure_ascii=False)
        target.status, target.message, target.updated_at = 'ready', '영상 장면 준비 완료 · 음성 합성 전', utcnow()
        target.revision += 1
        revision = target.revision
    return {'plan_id': plan_id, 'revision': revision, 'scene_count': len(specs)}


def start_composition(app, run_id, plan_id, revision):
    """Explicit next operation; may invoke paid speech synthesis."""
    with app.state.sessions() as session:
        _scope(app, session, run_id, plan_id)
        plan = session.get(AIVideoPlan, plan_id)
        contract = read_contract(session, plan_id) if plan else None
        if (not plan or plan.revision != revision or plan.render_job_id is not None
                or (contract or {}).get('image_first', {}).get('run_id') != run_id):
            raise WorkflowError('완료한 장면의 합성 상태를 확인하세요.')
    # Reuse the existing ElevenLabs access boundary; the render worker must
    # retain its plan binding after the request context exits.
    from .news_video_access import _REQUEST
    owner = getattr(app.state, 'news_video_access', None)
    if owner is None or not owner.scope_guard.acquire(blocking=False):
        raise WorkflowError('다른 음성·영상 작업이 진행 중입니다.')
    previous = owner.compose_plan
    try:
        if previous not in (None, plan_id):
            from newsflow.db.models import RenderJob
            with app.state.sessions() as session:
                other = session.get(AIVideoPlan, previous)
                render = session.get(RenderJob, other.render_job_id) if other and other.render_job_id else None
                if render and render.status in {'queued', 'running'}:
                    raise WorkflowError('다른 음성 합성이 끝난 뒤 진행하세요.')
        owner.compose_plan = plan_id
        token = _REQUEST.set((owner, plan_id, 'approve'))
        try:
            return app.state.video_ai.compose_automatic_preview(plan_id, revision, True)
        except BaseException:
            owner.compose_plan = previous
            raise
        finally:
            _REQUEST.reset(token)
    finally:
        owner.scope_guard.release()
