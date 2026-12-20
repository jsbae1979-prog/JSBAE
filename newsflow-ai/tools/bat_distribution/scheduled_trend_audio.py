"""Scope OpenAI speech transcription to one authorized scheduled trend run."""
from contextlib import contextmanager
from copy import deepcopy
import json
import hashlib
from pathlib import Path
import re
from subprocess import TimeoutExpired
from sqlalchemy import select
from threading import current_thread
from uuid import UUID, uuid5

from newsflow.db.models import APIRequestReservation, AppSetting, ProductionSchedule, ScheduledRun
from newsflow.scheduler.content_workflow import WorkflowError, amount, stages_for, validate_authorization
from newsflow.trend.reference_audio import reference_audio, audio_duration
from newsflow.trend.speech_transcription import transcribe_audio, TranscriptionError
from newsflow.trend.transcript import TranscriptUnavailable, TranscriptRateLimited
from newsflow.trend.transcription_ledger import TranscriptionLedger
from .character_authoring import _REQUEST, _KEY_USE


@contextmanager
def audio_scope(app, run_id, video_id, request_id):
    scheduler = getattr(app.state, 'scheduler', None)
    if not scheduler or scheduler.thread is not current_thread() or scheduler.stop.is_set():
        raise WorkflowError('예약 실행기에서 음성 전사를 진행하세요.')
    with app.state.sessions() as session:
        run = session.get(ScheduledRun, run_id)
        schedule = session.get(ProductionSchedule, run.schedule_id) if run else None
        if not run or run.status != 'running':
            raise WorkflowError('예약 실행 기록을 확인하세요.')
        policy = validate_authorization(schedule, run)
        flow = deepcopy(run.options['content_workflow'])
    try:
        references = flow['artifacts']['discover']['references']
        valid = (policy['mode'] == 'trend_shorts' and policy.get('reference_audio_enabled') is True
            and flow['state'] == 'inflight' and stages_for(flow)[flow['stage']] == 'reference_audio'
            and flow['request_id'] == request_id == uuid5(UUID(run_id), 'reference_audio').hex
            and len(references) == 1 and references[0]['video_id'] == video_id
            and amount(flow['reserved']) <= amount(flow['limit']))
    except (IndexError, KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise WorkflowError('예약된 참고 영상과 음성 요청을 확인하세요.')
    owner = app.state.character._character_authoring_connection
    context = {'owner': owner, 'action': 'trend_transcription', 'request_id': request_id,
               'video_id': video_id, 'limit': policy['limit']}
    request_token = _REQUEST.set(context)
    key_token = _KEY_USE.set((owner, context, 'openai'))
    try:
        yield owner.authoring.keys['openai']
    finally:
        _KEY_USE.reset(key_token)
        _REQUEST.reset(request_token)


class ScheduledAudioTranscript:
    def __init__(self, app, run_id):
        self.app, self.run_id = app, run_id

    def fetch(self, video_id, *, request_id, limit):
        with audio_scope(self.app, self.run_id, video_id, request_id) as keys:
            # A new run has a new request ID even when it uses the same source.
            # Resolve a prior uncertain dispatch with public frames before spending again.
            with self.app.state.sessions() as session:
                row = session.scalar(select(APIRequestReservation).where(
                    APIRequestReservation.provider == 'openai', APIRequestReservation.kind == 'transcription',
                    APIRequestReservation.bounds['video_id'].as_string() == video_id,
                ).order_by(APIRequestReservation.created_at.desc()).limit(1))
                previous_unknown = (row is not None and row.status == 'unknown' and row.finished_at is not None
                                    and (row.usage or {}).get('failure_reason') in
                                    {None, 'unknown', 'empty_text', 'response', 'connection', 'service'})
            probe = lambda path: audio_duration(path, ffprobe=self.app.state.video.engine.ffprobe)
            try:
                if previous_unknown:
                    raise TranscriptionError('이전 전사 결과가 확인되지 않았습니다.', reason='prior_unknown')
                with reference_audio(video_id, work_dir=self.app.state.config.data_dir, duration_probe=probe) as (path, seconds, mime):
                    result = transcribe_audio(path, mime=mime, video_id=video_id, request_id=request_id,
                        duration=seconds, authorized=True, limit=limit,
                        ledger=TranscriptionLedger(self.app.state.sessions), key_store=keys)
            except TranscriptRateLimited:
                raise
            except (TranscriptionError, TranscriptUnavailable) as exc:
                if isinstance(exc, TranscriptionError) and exc.reason not in {'empty_text', 'response', 'connection', 'service', 'prior_unknown'}:
                    raise
                try:
                    visual = self.sample_reference(video_id)
                except (ValueError, OSError, TimeoutExpired):
                    raise TranscriptionError('음성과 화면 표본을 확보하지 못했습니다.', reason='visual_unavailable') from None
                result = {'video_id': video_id, 'source': 'visual_only', **visual,
                          'audio_failure': getattr(exc, 'reason', 'audio_unavailable')}
                with self.app.state.sessions.begin() as session:
                    session.add(AppSetting(key='trend.transcript:' + request_id,
                                           value=json.dumps(result, ensure_ascii=False)))
                return result
            try:
                result.update(self.sample_reference(video_id))
            except Exception:
                # Text remains usable when the optional contact sheet cannot be made.
                pass
            return result

    def sample_reference(self, video_id):
        from newsflow.trend.reference_visual import reference_video, sample_visual
        root = Path(self.app.state.config.data_dir)
        with reference_video(video_id, work_dir=root) as (video, duration):
            summary, sheet = sample_visual(video, duration, ffmpeg=self.app.state.video.engine.ffmpeg, work_dir=root)
        folder = root / 'trend-reference-visual'
        if root.is_symlink() or root.is_junction() or folder.is_symlink() or folder.is_junction():
            raise ValueError('visual folder')
        folder.mkdir(exist_ok=True)
        digest = hashlib.sha256(sheet).hexdigest()
        target = folder / (digest + '.jpg')
        if target.is_symlink() or target.is_junction():
            raise ValueError('visual file')
        if not target.exists():
            with target.open('xb') as stream:
                stream.write(sheet)
        self.load_visual(digest)
        return {'visual_summary': summary, 'visual_image_sha256': digest}

    def load(self, video_id, request_id):
        if not re.fullmatch(r'[a-f0-9]{32}', str(request_id)):
            raise WorkflowError('음성 전사 기록을 확인하세요.')
        with self.app.state.sessions() as session:
            row = session.get(AppSetting, 'trend.transcript:' + request_id)
            try:
                result = json.loads(row.value) if row else None
            except (TypeError, ValueError):
                result = None
        if not isinstance(result, dict) or result.get('video_id') != video_id:
            raise WorkflowError('선택 영상의 음성 전사 결과가 없습니다.')
        return result

    def load_visual(self, digest):
        if not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest):
            raise WorkflowError('참고 화면 기록을 확인하세요.')
        root = Path(self.app.state.config.data_dir)
        folder, path = root / 'trend-reference-visual', root / 'trend-reference-visual' / (digest + '.jpg')
        if (any(p.is_symlink() or p.is_junction() for p in (root,folder,path)) or not path.is_file()
                or path.stat().st_size > 2_000_000):
            raise WorkflowError('참고 화면 파일을 확인하세요.')
        raw = path.read_bytes()
        if not 0 < len(raw) <= 2_000_000 or hashlib.sha256(raw).hexdigest() != digest:
            raise WorkflowError('참고 화면 무결성을 확인하세요.')
        return raw
