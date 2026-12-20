"""Create scoped narration once before generating trend video scenes.

ElevenLabs owns the durable per-text receipt and cache.  An uncertain request is
never replayed by this stage.  The scheduler's outer journal also preserves an
interrupted stage instead of retrying it automatically.
"""
from copy import deepcopy
from dataclasses import asdict
import hashlib
import json
import wave
from pathlib import Path
from threading import current_thread
from uuid import UUID, uuid5

from newsflow.db.models import AIVideoPlan, AppSetting, ContentDraft, ProductionSchedule, ScheduledRun
from newsflow.scheduler.content_workflow import WorkflowError, amount, stages_for, validate_authorization
from newsflow.shortform import frozen
from newsflow.trend.audio_first import inspect_completed_audio, plan_audio_timing
from newsflow.trend.keyframe_plan import compile_keyframes, verified_model_capabilities
from newsflow.trend.storage import TrendStorage
from newsflow.video.ai.production import read_contract
from newsflow.video.tts import SpeechSettings
from newsflow.video_models.catalog import CATALOG
from .news_video_access import _REQUEST


def _prepare_scene_audio(provider, text, target, speech, cancel, delivery=None):
    if text.strip():
        options = {'delivery': delivery} if delivery else {}
        return provider.synthesize_timed(text, target, 'elevenlabs', 120, speech, cancel=cancel, **options)
    # An empty mix input is not output audio: the video clip's own audio is retained.
    with wave.open(str(target), 'wb') as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(24000)
        stream.writeframes(b'\x00\x00' * 2400)
    return []


def prepare_narration(app, run_id, context, request_id):
    scheduler = getattr(app.state, 'scheduler', None)
    owner = getattr(app.state, 'news_video_access', None)
    if (not scheduler or scheduler.thread is not current_thread() or scheduler.stop.is_set()
            or owner is None or _REQUEST.get() is not None):
        raise WorkflowError('예약된 음성 제작 범위를 확인하세요.')
    with app.state.sessions() as session:
        run = session.get(ScheduledRun, run_id)
        schedule = session.get(ProductionSchedule, run.schedule_id) if run else None
        policy = validate_authorization(schedule, run)
        flow = deepcopy((run.options or {}).get('content_workflow')) if run else None
        try:
            prepared = flow['artifacts']['prepare_video']
            story_key = flow['artifacts']['script']
            keyframe = flow['artifacts']['scene_directions']
            plan_id, draft_id = prepared['plan_id'], story_key['draft_id']
            plan, draft = session.get(AIVideoPlan, plan_id), session.get(ContentDraft, draft_id)
            contract = read_contract(session, plan_id)
            valid = (run.status == 'running' and policy.get('audio_first_enabled') is True
                and flow['state'] == 'inflight' and stages_for(flow)[flow['stage']] == 'narration_audio'
                and flow['request_id'] == request_id == uuid5(UUID(run_id), 'narration_audio').hex
                and context['artifacts'] == flow['artifacts'] and amount(flow['reserved']) <= amount(flow['limit'])
                and keyframe['draft_id'] == draft_id == prepared['draft_id']
                and plan and plan.draft_id == draft_id and plan.render_job_id is None and draft
                and contract and contract.get('origin') == 'original_trend_story'
                and contract['production']['voice'] == policy['voice']
                and ((policy['voice'] == 'offline-silence' and policy.get('narration_enabled') is False)
                     or (policy['voice'] == 'elevenlabs' and contract['production']['external_tts_consent'] is True)))
            speech = SpeechSettings(**contract['speech'])
            config = deepcopy(contract['production'].get('elevenlabs', {}))
            profile = frozen(draft.sources)
            valid = valid and profile.enabled and profile.tight_ending
        except (TypeError, ValueError, KeyError, IndexError, AttributeError):
            valid = False
    if not valid:
        raise WorkflowError('예약된 대본과 음성 설정을 확인하세요.')
    store = TrendStorage(app.state.sessions, policy['analysis_provider'])
    original = store.load_scene_plan(draft_id, request_id=keyframe['request_id'], expected_hash=keyframe['plan_hash'])
    story = original['story']
    if any(not scene['narration'].strip() for scene in story['scenes']):
        from newsflow.character.kling import check as checked_video_settings
        if checked_video_settings(policy['image_first_video_settings'])['sound'] != 'on':
            raise WorkflowError('내레이션 없는 장면에 필요한 영상 소리 설정을 확인하세요. 음성 요청 전 중단했습니다.')
    # The configured limit is in ElevenLabs characters; it is not a USD quote.
    if policy.get('narration_enabled') is False and any(scene['narration'].strip() for scene in story['scenes']):
        raise WorkflowError('내레이션을 사용하지 않는 대본을 확인하세요.')
    if policy['voice'] == 'elevenlabs' and (type(config.get('job_limit')) is not int or config['job_limit'] < 1
            or sum(len(scene['narration']) for scene in story['scenes']) > config['job_limit']):
        raise WorkflowError('이번 작업의 음성 글자 수 한도를 확인하세요.')
    if not owner.scope_guard.acquire(blocking=False):
        raise WorkflowError('다른 음성 작업이 진행 중입니다.')
    token = _REQUEST.set((owner, plan_id, 'approve'))
    try:
        from newsflow.video import service as video_service
        if any(scene['narration'].strip() for scene in story['scenes']):
            provider = video_service.provider_for('elevenlabs', app.state.sessions, app.state.config.data_dir,
                external_consent=True, elevenlabs_config=config)
        else:
            from types import SimpleNamespace
            provider = SimpleNamespace(attribution_required=False)
        root = Path(app.state.config.data_dir)
        parent = root / 'trend-narration'
        if root.is_symlink() or root.is_junction() or parent.is_symlink() or parent.is_junction():
            raise WorkflowError('음성 저장 위치를 확인하세요.')
        parent.mkdir(exist_ok=True)
        directory = parent / run_id
        if directory.is_symlink() or directory.is_junction():
            raise WorkflowError('음성 저장 위치를 확인하세요.')
        reuse = directory.exists()
        if context.get('narration_cache_only') and not reuse:
            raise WorkflowError('완료 음성이 없어 로컬 복구를 진행할 수 없습니다.')
        if reuse:
            if (not directory.is_dir() or {p.name for p in directory.iterdir()} !=
                    {f'{i:03}.wav' for i in range(len(story['scenes']))}):
                raise WorkflowError('완료된 장면 음성 세트를 확인하세요.')
        else:
            directory.mkdir()
        receipts, cues = [], []
        attribution = False
        for index, scene in enumerate(story['scenes']):
            if scheduler.stop.is_set():
                raise WorkflowError('음성 제작이 중단됐습니다. 요청 기록을 확인하세요.')
            target = directory / f'{index:03}.wav'
            if not reuse:
                cues.append(_prepare_scene_audio(provider, scene['narration'], target, speech, scheduler.stop,
                                                scene.get('narration_delivery')))
                attribution |= bool(provider.attribution_required)
            receipts.append(inspect_completed_audio(index, scene['narration'], target,
                                                    allow_unspoken=not scene['narration'].strip()))
            if reuse:
                saved, credit = (provider.completed_scene_cues(scene['narration'], speech,
                    scene.get('narration_delivery'),receipts[-1]) if scene['narration'].strip() else ([],False))
                cues.append(saved)
                attribution |= credit
    finally:
        _REQUEST.reset(token)
        owner.scope_guard.release()
    model = CATALOG.model(policy['image_first_video_model'])
    capabilities = verified_model_capabilities(model)
    timing = plan_audio_timing(story, receipts, capabilities['model_durations'], speed=profile.speed)
    if original.get('native_caption', False) != (policy.get('narration_enabled') is False):
        raise WorkflowError('영상 자막 설정과 장면 계획이 다릅니다.')
    retimed = compile_keyframes(story, original['directions'], audio_timing=timing,
                               native_caption=original.get('native_caption', False), **capabilities)
    artifact = store.save_scene_plan(draft_id, retimed, request_id=request_id)
    manifest = {'version': 1, 'run_id': run_id, 'plan_id': plan_id, 'draft_id': draft_id,
                'timing_sha256': timing['sha256'], 'receipts': receipts, 'cues': cues,
                'voice': policy['voice'], 'speech': asdict(speech), 'shortform': asdict(profile),
                'voice_config_sha256': hashlib.sha256(json.dumps(config, sort_keys=True,
                    ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest(),
                'attribution_required': attribution}
    encoded = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    digest = hashlib.sha256(encoded.encode('utf-8')).hexdigest()
    with app.state.sessions.begin() as session:
        session.connection().exec_driver_sql('BEGIN IMMEDIATE')
        current = session.get(ScheduledRun, run_id)
        current_plan = session.get(AIVideoPlan, plan_id)
        contract_row = session.get(AppSetting, f'ai_plan_contract:{plan_id}')
        if (not current or current.status != 'running' or not current_plan or current_plan.render_job_id is not None
                or not contract_row or (current.options or {}).get('content_workflow') != flow
                or session.get(AppSetting, 'trend.audio:' + run_id)):
            raise WorkflowError('음성 완료 기록과 영상 계획을 확인하세요.')
        saved_contract = json.loads(contract_row.value)
        if saved_contract.get('audio_first') is not None:
            raise WorkflowError('기존 음성 연결을 덮어쓰지 않습니다.')
        saved_contract['audio_first'] = {'run_id': run_id, 'timing_sha256': timing['sha256'], 'manifest_sha256': digest}
        contract_row.value = json.dumps(saved_contract, ensure_ascii=False)
        session.add(AppSetting(key='trend.audio:' + run_id, value=encoded))
    if policy.get('timed_review_enabled'):
        artifact['cues'] = cues
    return artifact


def cached_narration(app, plan_id):
    """Bind the renderer to this plan's saved narration; never use a provider."""
    from newsflow.trend.audio_first import CachedNarrationTTS
    with app.state.sessions() as session:
        plan = session.get(AIVideoPlan, plan_id)
        contract = read_contract(session, plan_id) if plan else None
        marker = (contract or {}).get('audio_first')
        if marker is None:
            return None
        try:
            run_id = marker['run_id']
            if UUID(run_id).hex != run_id:
                raise ValueError
            run = session.get(ScheduledRun, run_id)
            schedule = session.get(ProductionSchedule, run.schedule_id) if run else None
            policy = validate_authorization(schedule, run)
            flow = deepcopy(run.options['content_workflow'])
            artifact = flow['artifacts']['narration_audio']
            row = session.get(AppSetting, 'trend.audio:' + run_id)
            raw = row.value if row else ''
            manifest = json.loads(raw)
            draft = session.get(ContentDraft, plan.draft_id)
            current_voice = contract['production'].get('elevenlabs', {})
            voice_hash = hashlib.sha256(json.dumps(current_voice, sort_keys=True,
                ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()
            valid = (policy.get('audio_first_enabled') is True and plan.draft_id == artifact['draft_id']
                and flow['artifacts']['prepare_video']['plan_id'] == plan_id
                and manifest['version'] == 1 and manifest['run_id'] == run_id
                and manifest['plan_id'] == plan_id and manifest['draft_id'] == plan.draft_id
                and draft and manifest['speech'] == contract['speech']
                and manifest['shortform'] == asdict(frozen(draft.sources))
                and manifest['voice_config_sha256'] == voice_hash
                and manifest['timing_sha256'] == marker['timing_sha256']
                and hashlib.sha256(raw.encode('utf-8')).hexdigest() == marker['manifest_sha256'])
        except (AttributeError, KeyError, TypeError, ValueError):
            valid = False
    if not valid:
        raise WorkflowError('저장된 내레이션과 영상 계획이 다릅니다. 새 음성 요청은 보내지 않습니다.')
    saved = TrendStorage(app.state.sessions, policy['analysis_provider']).load_scene_plan(
        artifact['draft_id'], request_id=artifact['request_id'], expected_hash=artifact['plan_hash'])
    if (saved.get('audio_timing', {}).get('sha256') != marker['timing_sha256']
            or [ {k: row[k] for k in ('position', 'text_sha256', 'wav_sha256', 'seconds')}
                 for row in saved['audio_timing'].get('scenes', []) ] != manifest['receipts']):
        raise WorkflowError('저장된 음성 시간 기록을 확인하세요.')
    root = Path(app.state.config.data_dir)
    parent, directory = root / 'trend-narration', root / 'trend-narration' / run_id
    if any(path.is_symlink() or path.is_junction() for path in (root, parent, directory)) or not directory.is_dir():
        raise WorkflowError('저장된 음성 위치를 확인하세요.')
    paths = [directory / f'{i:03}.wav' for i in range(len(saved['story']['scenes']))]
    timing = saved['audio_timing']
    render_seconds = ([row['render_seconds'] for row in timing['scenes']]
                      if timing.get('version') in (2, 6, 7, 8) else None)
    return CachedNarrationTTS(saved['story'], manifest['receipts'], paths, manifest['cues'],
                              voice=manifest['voice'], attribution_required=manifest['attribution_required'],
                              render_seconds=render_seconds)
