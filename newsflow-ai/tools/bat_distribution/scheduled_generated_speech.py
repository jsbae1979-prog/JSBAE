"""Optional scoped verification of generated scene dialogue before composition."""
from copy import deepcopy
import json
from threading import current_thread
from uuid import UUID, uuid5

from newsflow.db.models import AppSetting, ProductionSchedule, ScheduledRun
from newsflow.scheduler.content_workflow import WorkflowError, amount, stages_for, validate_authorization
from newsflow.trend.scene_video_journal import SceneVideoJournal
from newsflow.trend.storage import TrendStorage
from newsflow.trend.generated_speech_check import check_scene
from newsflow.trend.generated_speech_ledger import GeneratedSpeechLedger
from newsflow.trend.speech_transcription import default_transport
from .character_authoring import _REQUEST, _KEY_USE
from .character_quote_only import _unlinked


def review_generated_dialogue(app, run_id, plan_id, *, transport=default_transport):
    scheduler = getattr(app.state, 'scheduler', None)
    if (not scheduler or scheduler.thread is not current_thread() or scheduler.stop.is_set()
            or _REQUEST.get() is not None or _KEY_USE.get() is not None):
        raise WorkflowError('제작 중인 장면 작업을 확인하세요.')
    with app.state.sessions() as session:
        run = session.get(ScheduledRun, run_id)
        schedule = session.get(ProductionSchedule, run.schedule_id) if run else None
        policy = validate_authorization(schedule, run)
        flow = deepcopy((run.options or {}).get('content_workflow')) if run else None
    try:
        video = flow['artifacts']['video']
        prepared = flow['artifacts']['prepare_video']
        source = flow['artifacts']['narration_audio']
        reserve = amount(prepared.get('speech_review_reserve_usd', '0'))
        valid = (run.status == 'running' and policy['mode'] == 'trend_shorts'
                 and flow['state'] == 'ready' and stages_for(flow)[flow['stage']] == 'wait_video'
                 and video['plan_id'] == plan_id and video['image_first_run_id'] == run_id
                 and amount(flow['reserved']) <= amount(flow['limit'])
                 and amount(video['image_reserve_usd']) + amount(video['video_reserve_usd']) + reserve
                     + amount(prepared.get('cast_reference_limit','0'))
                     + amount(prepared.get('visual_review_reserve_usd','0'))
                     <= amount(flow['reserved']))
        plan = TrendStorage(app.state.sessions, policy['analysis_provider']).load_scene_plan(
            source['draft_id'], request_id=source['request_id'], expected_hash=source['plan_hash'])
        video_journal = SceneVideoJournal(app.state.sessions)
        journal = video_journal.verify(run_id, plan, model=policy['image_first_video_model'],
                                       limit=video['video_reserve_usd'])
        valid = valid and len(journal['scenes']) == len(plan['scenes'])
    except (KeyError, TypeError, ValueError, IndexError):
        valid = False
    if not valid:
        raise WorkflowError('장면 음성 검수 범위를 확인하세요.')
    selected = [i for i, scene in enumerate(plan['story']['scenes'])
                if scene['caption'].strip() and not scene['narration'].strip()]
    key = 'trend.scene-review:' + run_id
    with app.state.sessions() as session:
        prior = session.get(AppSetting, key)
        if prior:
            try:
                saved = json.loads(prior.value)
                if saved.get('plan_hash') == source['plan_hash'] and saved.get('positions') == selected:
                    return saved
            except (TypeError, ValueError):
                pass
            raise WorkflowError('기존 장면 검수 기록을 확인하세요.')
    rows = []
    owner = app.state.character._character_authoring_connection
    ctx = {'owner': owner, 'action':'trend_generated_scene_transcription', 'run_id':run_id, 'plan_id':plan_id}
    token = _REQUEST.set(ctx)
    key_token = _KEY_USE.set((owner, ctx, 'openai'))
    try:
        keys = owner.authoring.keys['openai']
        ledger = GeneratedSpeechLedger(app.state.sessions, max_remaining_usd=reserve, key_store=keys) if reserve else None
        root = _unlinked(app.state.config.data_dir)
        folder = _unlinked(root / 'trend-scene-videos' / run_id)
        if not folder.is_dir() or not folder.is_relative_to(root):
            raise ValueError('scene directory')
        for position in selected:
            if scheduler.stop.is_set():
                raise WorkflowError('장면 검수가 중단됐습니다.')
            scene, entry = plan['story']['scenes'][position], journal['scenes'][position]
            if reserve <= 0:
                rows.append({'position':position,'status':'unverified','reason':'no_reserved_budget'})
                continue
            try:
                filename = f'trend-{run_id}-scene-{position:03}.mp4'
                path = _unlinked(folder / filename)
                if entry.get('state') != 'downloaded' or entry.get('filename') != filename or not path.is_relative_to(folder):
                    raise ValueError('scene receipt')
                rows.append(check_scene(path, expected_clip_sha256=entry['sha256'],
                    expected_caption=scene['caption'], ffmpeg=app.state.video.engine.ffmpeg,
                    work_dir=folder, run_id=run_id, position=position,
                    seconds=plan['scenes'][position]['seconds'],
                    request_id=uuid5(UUID(run_id), f'generated-speech:{position}').hex,
                    ledger=ledger, key_store=keys, authorized=True, transport=transport))
            except (ValueError, OSError, KeyError):
                rows.append({'position':position,'status':'unverified','reason':'unavailable'})
    finally:
        _KEY_USE.reset(key_token)
        _REQUEST.reset(token)
    record = {'version':1,'plan_hash':source['plan_hash'],'positions':selected,'scenes':rows}
    with app.state.sessions.begin() as session:
        session.connection().exec_driver_sql('BEGIN IMMEDIATE')
        old = session.get(AppSetting, key)
        if old:
            raise WorkflowError('장면 검수 기록이 변경됐습니다.')
        session.add(AppSetting(key=key, value=json.dumps(record, ensure_ascii=False, sort_keys=True)))
    return record
