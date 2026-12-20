"""Durable local scheduler. No provider, OAuth, publishing or OS task registration code.

A file lock serializes dispatch and explicit schedule mutations across processes. SQLite
occurrence uniqueness + deterministic Autopilot IDs protect a crash between both commits.
Unknown dispatch is never retried by the clock. Missed periods produce one skipped record.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from threading import Event, Lock, Thread
from uuid import UUID, NAMESPACE_URL, uuid4, uuid5

from filelock import FileLock, Timeout
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from newsflow.autopilot.contracts import AutopilotBusy, AutopilotError
from newsflow.autopilot.service import AutopilotCoordinator
from newsflow.db.models import APIRequestReservation, AutopilotJob, ProductionSchedule, ScheduledRun, utcnow

from .timing import ScheduleError, next_time, validate

GRACE = timedelta(seconds=90)
LABELS = {"paused": "일시 중지", "active": "예약 중", "finished": "예약 종료", "removed": "해제됨",
          "dispatching": "시작 확인 중", "running": "제작 중", "waiting_review": "직접 검토 필요",
          "completed": "완료", "failed": "실패", "interrupted": "중단 · 확인 필요", "cancelled": "취소됨",
          "skipped": "미실행 · 놓친 예약", "blocked": "다른 작업 확인 필요"}
RETRYABLE = {"blocked", "skipped", "interrupted", "failed", "cancelled"}


def user_reservation():
    """Filter out the Studio's immediate queue entries, including older unlabeled ones."""
    row = ProductionSchedule
    origin = row.options['execution_origin'].as_string()
    mode = row.options['content_authorization']['mode'].as_string()
    # The original trend studio queued a selected video for the next KST minute.
    due = func.julianday(row.once_date + ' ' + row.local_time, '-9 hours')
    delay = (due - func.julianday(row.created_at)) * 86400
    legacy_direct = ((row.kind == 'once') & (mode == 'trend_shorts')
                     & (row.options['content_authorization']['reference_video_id'].as_string().is_not(None))
                     & delay.between(-1, 61))
    return func.coalesce(origin == 'reservation', False) | (origin.is_(None) & ~func.coalesce(legacy_direct, False))


class Scheduler:
    def __init__(self, sessions: sessionmaker[Session], data_dir: Path, autopilot: AutopilotCoordinator,
                 *, clock: Callable[[], datetime] = utcnow, interval: float = 5,
                 content_factory=None) -> None:
        self.sessions, self.autopilot, self.clock, self.interval = sessions, autopilot, clock, interval
        self.lock = FileLock(str(data_dir / "scheduler.lock"))
        self.guard = Lock()
        self.stop = Event()
        self.thread: Thread | None = None
        self.last_error = ""
        self.content_factory = content_factory
        self._check_restart = True
        self._scene_directory = data_dir / 'trend-scene-videos'

    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        if not self.guard.acquire(blocking=False):
            raise ScheduleError("예약을 처리 중입니다. 잠시 후 다시 확인하세요.")
        try:
            try:
                with self.lock.acquire(timeout=0):
                    yield
            except Timeout:
                raise ScheduleError("다른 창에서 예약을 처리 중입니다. 잠시 후 다시 확인하세요.") from None
        finally:
            self.guard.release()

    @contextmanager
    def _transaction(self) -> Iterator[Session]:
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            yield session

    @staticmethod
    def _next(row: ProductionSchedule, now: datetime) -> datetime | None:
        return next_time(row.kind, row.local_time, row.weekdays, row.once_date, now)

    @staticmethod
    def _checked(row: object | None, revision: int) -> None:
        if row is None or type(revision) is not int or row.revision != revision:
            raise ScheduleError("예약 상태가 바뀌었습니다. 새로고침 후 다시 확인하세요.")

    def save(self, *, name: str, kind: str, local_time: str, weekdays: list[int], once_date: str | None = None,
             source: str = "sample", duration: int = 30, platform: str = "youtube", voice: str = "offline-silence",
             schedule_id: str | None = None, revision: int = 0) -> str:
        values = validate(name, kind, local_time, weekdays, once_date, source, duration, platform, voice)
        now = self.clock()
        due = next_time(kind, local_time, values["weekdays"], values["once_date"], now)
        if due is None:
            raise ScheduleError("다음에 실행할 미래 날짜와 시각을 선택하세요.")
        try:
            with self._exclusive(), self._transaction() as session:
                if schedule_id:
                    row = session.get(ProductionSchedule, schedule_id)
                    self._checked(row, revision)
                    if row.status == "removed":
                        raise ScheduleError("해제한 예약은 수정할 수 없습니다.")
                    for key, value in values.items():
                        setattr(row, key, value)
                    row.revision += 1
                    if row.status == "finished":
                        row.status = "paused"
                else:
                    count = session.scalar(select(func.count()).select_from(ProductionSchedule).where(
                        ProductionSchedule.status != "removed", user_reservation()))
                    if count >= 50:
                        raise ScheduleError("예약은 최대 50개입니다. 사용하지 않는 예약을 해제하세요.")
                    row = ProductionSchedule(id=uuid4().hex, status="paused", **values)
                    session.add(row)
                row.next_run_at, row.updated_at = due, now
                session.flush()
                return row.id
        except IntegrityError:
            raise ScheduleError("같은 시간과 제작 조건의 예약이 이미 있습니다. 기존 예약을 수정하세요.") from None

    def save_news_images(self, *, name: str, kind: str, local_time: str, weekdays: list[int],
                         once_date: str | None, platforms: list[str], limit: str,
                         analysis_provider: str, analysis_model: str, authorized: bool,
                         image_selection: dict,
                         schedule_id: str | None = None, revision: int = 0) -> str:
        """Save an explicit scheduled scope; caller supplies validated saved settings."""
        from types import SimpleNamespace
        from .content_workflow import WorkflowError, make_options, validate_authorization
        try:
            from newsflow.creation.catalog import validate as validate_selection
            selection = validate_selection('image', image_selection)
            flow = make_options('news_images', platforms, limit, authorized=authorized)
            policy = {'version':1, 'authorized':authorized, 'mode':'news_images',
                      'image_provider':'openai', 'analysis_provider':analysis_provider,
                      'analysis_model':analysis_model, 'platforms':flow['platforms'], 'limit':flow['limit'],
                      'image_selection':selection}
            options = {'content_authorization':policy, 'content_workflow':flow}
            validate_authorization(SimpleNamespace(status='active', options={'content_authorization':policy}),
                                   SimpleNamespace(options=options))
        except (WorkflowError, ValueError) as exc:
            raise ScheduleError(str(exc)) from None
        values = validate(name, kind, local_time, weekdays, once_date, 'feeds', 30, 'youtube', 'default')
        now = self.clock()
        due = next_time(kind, local_time, values['weekdays'], values['once_date'], now)
        if due is None:
            raise ScheduleError('다음에 실행할 미래 날짜와 시각을 선택하세요.')
        identity = ['once' if kind == 'once' else 'repeat', local_time, values['weekdays'], values['once_date'], options]
        values['options'] = options
        values['fingerprint'] = sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        try:
            with self._exclusive(), self._transaction() as session:
                if schedule_id:
                    row = session.get(ProductionSchedule, schedule_id)
                    self._checked(row, revision)
                    if row.status == 'removed':
                        raise ScheduleError('해제한 예약은 수정할 수 없습니다.')
                    for key, val in values.items():
                        setattr(row, key, val)
                    row.revision += 1
                    if row.status == 'finished': row.status = 'paused'
                else:
                    count = session.scalar(select(func.count()).select_from(ProductionSchedule).where(
                        ProductionSchedule.status != 'removed', user_reservation()))
                    if count >= 50:
                        raise ScheduleError('예약은 최대 50개입니다. 사용하지 않는 예약을 해제하세요.')
                    row = ProductionSchedule(id=uuid4().hex, status='paused', **values)
                    session.add(row)
                row.next_run_at, row.updated_at = due, now
                session.flush()
                return row.id
        except IntegrityError:
            raise ScheduleError('같은 시간과 제작 조건의 예약이 이미 있습니다.') from None

    def save_news_shorts(self, *, name: str, kind: str, local_time: str, weekdays: list[int],
                         once_date: str | None, platforms: list[str], limit: str,
                         analysis_provider: str, analysis_model: str, video_model: str,
                         voice: str, authorized: bool) -> str:
        """Prepare a new scheduled news-video scope; no provider work is started."""
        from types import SimpleNamespace
        from .content_workflow import WorkflowError, make_options, validate_authorization
        try:
            flow = make_options('news_shorts', platforms, limit, authorized=authorized)
            policy = {'version':1,'authorized':authorized,'mode':'news_shorts',
                      'video_provider':'higgsfield','video_model':video_model,'voice':voice,
                      'analysis_provider':analysis_provider,'analysis_model':analysis_model,
                      'platforms':flow['platforms'],'limit':flow['limit']}
            options = {'content_authorization':policy,'content_workflow':flow}
            validate_authorization(SimpleNamespace(status='active', options={'content_authorization':policy}),
                                   SimpleNamespace(options=options))
        except (WorkflowError, ValueError) as exc:
            raise ScheduleError(str(exc)) from None
        values = validate(name,kind,local_time,weekdays,once_date,'feeds',30,'youtube','default')
        now = self.clock()
        due = next_time(kind,local_time,values['weekdays'],values['once_date'],now)
        if due is None: raise ScheduleError('다음에 실행할 미래 날짜와 시각을 선택하세요.')
        identity = ['once' if kind == 'once' else 'repeat',local_time,values['weekdays'],values['once_date'],options]
        values['options'] = options
        values['fingerprint'] = sha256(json.dumps(identity,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
        try:
            with self._exclusive(), self._transaction() as session:
                count=session.scalar(select(func.count()).select_from(ProductionSchedule).where(ProductionSchedule.status!='removed',user_reservation()))
                if count >= 50: raise ScheduleError('예약은 최대 50개입니다. 사용하지 않는 예약을 해제하세요.')
                row=ProductionSchedule(id=uuid4().hex,status='paused',**values)
                row.next_run_at,row.updated_at=due,now
                session.add(row);session.flush();return row.id
        except IntegrityError:
            raise ScheduleError('같은 시간과 제작 조건의 예약이 이미 있습니다.') from None

    def save_trend_shorts(self, *, name, kind, local_time, weekdays, once_date, topic, platforms, limit,
                          analysis_provider, analysis_model, video_model, voice, youtube_account_id, authorized,
                          reference_video_id='', reference_analysis_enabled=False, reference_audio_enabled=False,
                          image_first_enabled=False, image_selection=None, image_first_video_settings=None,
                          audio_first_enabled=False, creative_candidates_enabled=False, independent_review_enabled=False,
                          narration_enabled=True, narration_voice_id=None, direct=False, art_style='', restyle_source='', narrator_choices=None,
                          allow_video_extension=False):
        """Save a future original trend-video scope without starting provider work."""
        from types import SimpleNamespace
        from .content_workflow import WorkflowError, make_options, validate_authorization
        try:
            flow = make_options('trend_shorts', platforms, limit, authorized=authorized,
                                reference_analysis_enabled=reference_analysis_enabled,
                                reference_audio_enabled=reference_audio_enabled, image_first_enabled=image_first_enabled,
                                audio_first_enabled=audio_first_enabled,
                                creative_candidates_enabled=creative_candidates_enabled,
                                independent_review_enabled=independent_review_enabled)
            policy = {'version': 1, 'authorized': authorized, 'mode': 'trend_shorts', 'topic': topic,
                      'video_provider': 'higgsfield', 'video_model': video_model, 'voice': voice,
                      'youtube_account_id': youtube_account_id,
                      'analysis_provider': analysis_provider, 'analysis_model': analysis_model,
                      'platforms': flow['platforms'], 'limit': flow['limit']}
            if art_style:
                from newsflow.trend.storage import ART_STYLES
                if art_style not in ART_STYLES:
                    raise ValueError('그림체를 확인하세요.')
                policy['art_style'] = art_style
            if restyle_source:
                from newsflow.trend.storage import completed_style_source
                if not (direct and independent_review_enabled and image_first_enabled):
                    raise ValueError('재생성할 쇼츠의 제작 설정을 확인하세요.')
                with self.sessions() as session:
                    original, result = completed_style_source(session, restyle_source)
                if (original['youtube_account_id'] != youtube_account_id
                    or original.get('reference_video_id', '') != reference_video_id
                    or result.get('narration_enabled', True) != narration_enabled):
                    raise ValueError('원본 쇼츠의 계정과 음성 설정을 확인하세요.')
                policy['restyle_source'] = flow['restyle_source'] = restyle_source
                flow['artifacts']['discover'] = {'references': result['references']}
            if type(narration_enabled) is not bool:
                raise ValueError('내레이션 설정을 확인하세요.')
            if narration_voice_id is not None:
                import re
                if not isinstance(narration_voice_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', narration_voice_id):
                    raise ValueError('내레이션 목소리를 확인하세요.')
                policy['narration_voice_id'] = narration_voice_id
            if narrator_choices:
                from newsflow.trend.narrator import DESCRIPTORS
                if (not narration_enabled or not narration_voice_id or not isinstance(narrator_choices, dict)
                        or any(t not in DESCRIPTORS or not isinstance(v, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', v)
                               for t, v in narrator_choices.items())):
                    raise ValueError('자동 선택할 내레이션 목소리를 확인하세요.')
                policy['narrator_choices'] = dict(narrator_choices)
            if not narration_enabled:
                policy['narration_enabled'] = False
            if reference_analysis_enabled:
                policy['reference_analysis_enabled'] = True
            if reference_audio_enabled:
                policy['reference_audio_enabled'] = True
            if reference_video_id:
                policy['reference_video_id'] = reference_video_id
            if image_first_enabled:
                from newsflow.character.kling import check as checked_video_settings
                policy['image_first_enabled'] = True
                policy['image_selection'] = deepcopy(image_selection)
                policy['image_first_video_settings'] = deepcopy(image_first_video_settings)
                policy['image_first_video_model'] = checked_video_settings(image_first_video_settings)['video_model']
            if audio_first_enabled:
                policy['audio_first_enabled'] = True
                if image_first_enabled and allow_video_extension is True:
                    from newsflow.trend.seedance_extend import MODEL
                    policy['continuation_video_model'] = MODEL
            if creative_candidates_enabled:
                policy['creative_candidates_enabled'] = True
            if independent_review_enabled:
                policy['independent_review_enabled'] = True
                flow['auto_authoring_repair'] = policy['auto_authoring_repair'] = True
                if audio_first_enabled:
                    flow['timed_review_enabled'] = policy['timed_review_enabled'] = True
            options = {'content_authorization': policy, 'content_workflow': flow,
                       'execution_origin': 'studio' if direct else 'reservation'}
            validate_authorization(SimpleNamespace(status='active', options={'content_authorization': policy}),
                                   SimpleNamespace(options=options))
        except (WorkflowError, ValueError) as exc:
            raise ScheduleError(str(exc)) from None
        values = validate(name, kind, local_time, weekdays, once_date, 'feeds', 30, 'youtube', 'default')
        now = self.clock()
        due = next_time(kind, local_time, values['weekdays'], values['once_date'], now)
        if due is None:
            raise ScheduleError('다음에 실행할 미래 날짜와 시각을 선택하세요.')
        identity = ['once' if kind == 'once' else 'repeat', local_time, values['weekdays'], values['once_date'], options]
        values['options'] = options
        values['fingerprint'] = sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        try:
            with self._exclusive(), self._transaction() as session:
                # Completed immediate jobs do not consume a production reservation slot.
                scope = ((~user_reservation()) & ProductionSchedule.status.in_(['active', 'paused'])
                         if direct else user_reservation())
                count = session.scalar(select(func.count()).select_from(ProductionSchedule).where(ProductionSchedule.status != 'removed', scope))
                if count >= 50:
                    raise ScheduleError('예약은 최대 50개입니다. 사용하지 않는 예약을 해제하세요.')
                row = ProductionSchedule(id=uuid4().hex, status='paused', **values)
                row.next_run_at, row.updated_at = due, now
                session.add(row)
                session.flush()
                return row.id
        except IntegrityError:
            raise ScheduleError('같은 시간과 제작 조건의 예약이 이미 있습니다.') from None

    def save_character_shorts(self, *, local_time, platforms, limit, character, settings, authorized,
                              kind='daily', once_date=None, automatic_duration=False,
                              automatic_character=False, image_selection=None):
        from types import SimpleNamespace
        from .character_run import initial
        from .character_reservation import validate_authorization
        from .content_workflow import WorkflowError
        from .character_reservation import PLATFORMS
        if not isinstance(platforms, list) or not platforms or any(p not in PLATFORMS for p in platforms):
            raise ScheduleError('게시 초안 플랫폼을 선택하세요.')
        try:
            policy = {'version':3 if automatic_character else 2 if automatic_duration else 1,'authorized':authorized,'mode':'character_shorts',
                      'character':character,'settings':settings,'platforms':sorted(set(platforms)), 'limit':limit}
            if automatic_duration or automatic_character: policy['duration_mode']='story_auto'
            if automatic_character: policy['image_selection']=image_selection
            options = {'character_authorization':policy,'character_workflow':initial(limit,automatic_duration=automatic_duration,automatic_character=automatic_character)}
            validate_authorization(SimpleNamespace(status='active',options={'character_authorization':policy}),
                                   SimpleNamespace(options=options))
        except (WorkflowError, ValueError, TypeError) as exc:
            raise ScheduleError(str(exc)) from None
        values=validate('캐릭터 쇼츠',kind,local_time,[],once_date,'feeds',30,'youtube','default')
        now=self.clock();due=next_time(kind,local_time,values['weekdays'],values['once_date'],now)
        if due is None: raise ScheduleError('다음에 실행할 미래 날짜와 시각을 선택하세요.')
        identity=['character_shorts',kind,local_time,values['once_date'],options]
        values['options']=options
        values['fingerprint']=sha256(json.dumps(identity,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
        try:
            with self._exclusive(), self._transaction() as session:
                count=session.scalar(select(func.count()).select_from(ProductionSchedule).where(ProductionSchedule.status!='removed',user_reservation()))
                if count >= 50: raise ScheduleError('예약은 최대 50개입니다.')
                row=ProductionSchedule(id=uuid4().hex,status='paused',**values)
                row.next_run_at,row.updated_at=due,now
                session.add(row);session.flush();return row.id
        except IntegrityError:
            raise ScheduleError('같은 시간과 제작 조건의 예약이 이미 있습니다.') from None

    def recover_character_script(self, run_id, characters, topics):
        """Resume only a saved, locally repairable script; never resend its API call."""
        from copy import deepcopy
        from .character_reservation import validate_authorization
        from .character_timing import recover_story
        from .content_workflow import WorkflowError
        from newsflow.character.service import fingerprint
        from .character_run import stages_for
        with self._exclusive():
            with self.sessions() as session:
                row=session.get(ScheduledRun,run_id)
                schedule=session.get(ProductionSchedule,row.schedule_id) if row else None
                policy=validate_authorization(schedule,row)
                flow=deepcopy((row.options or {}).get('character_workflow'))
                stages=stages_for(flow.get('version'))
                stage=flow.get('stage')
                if (row.status!='interrupted' or flow.get('state')!='unknown' or type(stage) is not int
                        or not 0<=stage<len(stages) or stages[stage] not in {'script','prepare'}):
                    raise WorkflowError('복구할 캐릭터 예약 상태를 확인하세요.')
            created=flow.get('artifacts',{}).get('create') or {}
            job_id=created.get('job_id');job=characters.read(job_id)
            frozen=flow['artifacts']['register']['character'] if flow.get('version')==3 else policy['character']
            identity=job.get('character') or {}
            settings=policy['settings']
            if flow.get('version') in {2,3}:
                from newsflow.character.kling import check, snapshot
                from newsflow.character.duration_plan import apply_duration
                plan=(flow.get('artifacts') or {}).get('concept' if flow.get('version')==3 else 'plan',{})
                selected,_=apply_duration(check(settings),plan.get('story'))
                settings=snapshot(selected)
            if (job.get('character_id')!=frozen['character_id'] or identity.get('revision')!=frozen['revision']
                    or (identity.get('reference_image') or {}).get('sha256')!=frozen['reference_sha256']
                    or job.get('studio_selection')!=settings):
                raise WorkflowError('예약된 캐릭터와 대본을 확인하세요.')
            recovering_quote = stages[flow['stage']] == 'prepare'
            if recovering_quote:
                from newsflow.character.service import quote_settings_editable
                with characters.lock():
                    job=characters.read(job_id)
                    failure=job.get('prepare_failure') or {}
                    if (job.get('state') != 'prepare_failed' or failure.get('phase') != 'quote'
                            or failure.get('reason') != 'unsupported_response' or not quote_settings_editable(job)
                            or job.get('scenes') or job.get('script_hash') != fingerprint(job.get('script'))
                            or job.get('plan_hash') != characters.plan_hash(job)):
                        raise WorkflowError('이전 견적 요청 상태를 확인하세요.')
                    job.setdefault('prepare_failure_history',[]).append(deepcopy(failure))
                    job.pop('prepare_failure',None);job['state']='script_review';characters.save(job)
            else:
                if job.get('state')=='script_failed':
                    job=recover_story(characters,job_id)
                if (job.get('state')!='script_review' or not (job.get('script_recovery') or {}).get('edited')
                        or job.get('script_hash')!=fingerprint(job.get('script'))):
                    raise WorkflowError('저장된 대본 복구 결과를 확인하세요.')
                topics.update_status(frozen['character_id'],created['topic_id'],'scripted')
            with self._transaction() as session:
                row=session.get(ScheduledRun,run_id)
                if row.status!='interrupted' or row.options.get('character_workflow')!=flow:
                    raise WorkflowError('예약 상태가 변경됐습니다.')
                if not recovering_quote:
                    flow['artifacts']['script']={'job_id':job_id,'script_hash':job['script_hash']}
                flow.update(stage=stages.index('prepare'),state='ready',sequence=flow['sequence']+1)
                row.options={**row.options,'character_workflow':flow}
                row.status,row.message='running','저장된 대본으로 영상 제작을 계속합니다.'
                row.revision+=1;row.updated_at=self.clock()

    def hide_run_history(self, run_id: str, revision: int) -> None:
        """Remove a finished run from the visible list, preserving work and receipts."""
        with self._transaction() as session:
            row=session.get(ScheduledRun,run_id)
            self._checked(row,revision)
            if row.status in {'running','dispatching','queued'}:
                raise ScheduleError('진행 중인 기록은 작업이 끝난 후 삭제할 수 있습니다.')
            row.options={**(row.options or {}),'history_hidden':True}
            row.revision+=1
            row.updated_at=self.clock()

    def change(self, schedule_id: str, revision: int, action: str) -> None:
        if action not in {"enable", "pause", "remove"}:
            raise ScheduleError("예약 동작을 확인하세요.")
        with self._exclusive(), self._transaction() as session:
            row = session.get(ProductionSchedule, schedule_id)
            self._checked(row, revision)
            if row.status == "removed":
                raise ScheduleError("이미 해제한 예약입니다.")
            if action == "enable":
                row.next_run_at = self._next(row, self.clock())
                if row.next_run_at is None:
                    raise ScheduleError("실행 날짜가 지났습니다. 미래 시각으로 수정하세요.")
                row.status = "active"
            else:
                row.status = "paused" if action == "pause" else "removed"
                if action == "remove":
                    row.fingerprint, row.next_run_at = None, None
            row.revision += 1
            row.updated_at = self.clock()

    def _reconcile(self) -> None:
        resume, character_resume = [], []
        with self._transaction() as session:
            rows = session.scalars(select(ScheduledRun).where(
                ScheduledRun.status.in_(("dispatching", "running", "waiting_review")))).all()
            # Recover a recent polling interruption only if the provider already
            # accepted exactly the current scene. Composition and unknown sends are excluded.
            from .content_runner import accepted_scene
            from .content_workflow import validate_authorization, WorkflowError
            now = self.clock()
            interrupted = session.scalars(select(ScheduledRun).where(
                ScheduledRun.status == 'interrupted',
                ScheduledRun.message == '영상·음성 합성 단계: 요청 결과를 확인해 주세요. 자동 재요청하지 않습니다.',
                ScheduledRun.updated_at >= now - timedelta(minutes=30),
                ScheduledRun.updated_at <= now - timedelta(seconds=25))).all()
            for row in interrupted:
                flow = (row.options or {}).get('content_workflow') or {}
                handle = accepted_scene(session, row, flow)
                if not handle:
                    continue
                try:
                    validate_authorization(session.get(ProductionSchedule, row.schedule_id), row)
                except WorkflowError:
                    continue
                previous = row.options.get('observation_recovery', {})
                count = previous.get('count', 0) if previous.get('handle') == handle else 0
                if count >= 3:
                    continue
                row.options = {**row.options, 'observation_recovery': {'handle':handle, 'count':count+1}}
                row.status, row.message = 'dispatching', '접수된 장면의 결과를 다시 확인합니다.'
                row.updated_at, row.revision = now, row.revision+1
                rows.append(row)
            for row in rows:
                content = (row.options or {}).get("character_workflow")
                if isinstance(content, dict):
                    if content.get('state') == 'ready' and self.content_factory is not None:
                        character_resume.append(row.id)
                    elif content.get('state') == 'ready':
                        row.status,row.message='failed','캐릭터 예약 제작 연결을 확인하세요.'
                        row.revision+=1;row.updated_at=self.clock()
                    elif content.get('state') in {'inflight','unknown'}:
                        row.status,row.message='interrupted','이전 요청 결과를 확인하세요. 자동 재요청하지 않습니다.'
                        row.revision+=1;row.updated_at=self.clock()
                    elif content.get('state') == 'completed':
                        row.status,row.message='completed','캐릭터 영상과 게시 초안이 완성되었습니다.'
                        row.revision+=1;row.updated_at=self.clock()
                    continue
                content = (row.options or {}).get("content_workflow")
                if isinstance(content, dict):
                    if content.get("state") == "ready" and self.content_factory is not None:
                        resume.append(row.id)
                    elif content.get("state") == "ready":
                        row.status, row.message = "failed", "예약한 콘텐츠 제작 연결을 확인하세요."
                        row.revision += 1
                        row.updated_at = self.clock()
                    elif content.get('state') == 'inflight' and self.content_factory is not None and row.status == 'running':
                        from .content_workflow import stages_for
                        try:
                            local_init = (content.get('mode') == 'trend_shorts'
                                and content.get('image_first_enabled') is True
                                and stages_for(content)[content['stage']] == 'video'
                                and content.get('request_id') == uuid5(UUID(row.id), 'video').hex)
                        except (KeyError, IndexError, TypeError, ValueError):
                            local_init = False
                        if local_init:
                            resume.append(row.id)
                        else:
                            row.status, row.message = 'interrupted', '이전 요청 결과를 확인하세요. 자동 재요청하지 않습니다.'
                            row.revision += 1
                            row.updated_at = self.clock()
                    elif content.get("state") in {"inflight", "unknown"}:
                        row.status, row.message = "interrupted", "이전 요청 결과를 확인하세요. 자동 재요청하지 않습니다."
                        row.revision += 1
                        row.updated_at = self.clock()
                    elif content.get("state") == "completed":
                        row.status, row.message = "completed", "제작 결과와 게시 초안을 확인하세요."
                        row.revision += 1
                        row.updated_at = self.clock()
                    continue
                job = session.get(AutopilotJob, row.job_id)
                if job:
                    status = "running" if job.status in {"queued", "running"} else job.status
                    message = "제작 결과를 확인하세요." if status == "completed" else job.message
                else:
                    status, message = "interrupted", "시작 결과를 확인하지 못했습니다. 작업 이력을 확인한 뒤 직접 다시 시도하세요."
                if (row.status, row.message) != (status, message):
                    row.status, row.message = status, message
                    row.revision += 1
                    row.updated_at = self.clock()
        for run_id in resume:
            self._dispatch_content(run_id)
        for run_id in character_resume:
            self._dispatch_character(run_id)

    def _dispatch_character(self, run_id):
        from .character_reservation import validate_authorization
        from .character_runner import run_character
        try:
            with self.sessions() as session:
                row=session.get(ScheduledRun,run_id)
                validate_authorization(session.get(ProductionSchedule,row.schedule_id),row)
            if self.content_factory is None: raise ValueError('factory')
            run_character(self.sessions,run_id,self.content_factory(run_id))
        except Exception:
            with self._transaction() as session:
                row=session.get(ScheduledRun,run_id)
                row.status,row.message='interrupted','캐릭터 예약 상태를 확인하세요. 자동 재요청하지 않습니다.'
                row.revision+=1;row.updated_at=self.clock()

    def _dispatch_content(self, run_id: str) -> None:
        if self.content_factory is None:
            with self._transaction() as session:
                row = session.get(ScheduledRun, run_id)
                row.status, row.message = "failed", "예약한 콘텐츠 제작 연결을 확인하세요."
                row.revision += 1
            return
        from .content_runner import run_content
        from .content_workflow import WorkflowError, validate_authorization
        try:
            with self.sessions() as session:
                row = session.get(ScheduledRun, run_id)
                validate_authorization(session.get(ProductionSchedule, row.schedule_id), row)
        except (WorkflowError, AttributeError):
            with self._transaction() as session:
                row = session.get(ScheduledRun, run_id)
                row.status, row.message = "failed", "예약된 제작 범위와 동의를 확인하세요."
                row.revision += 1
            return
        try:
            adapter = self.content_factory(run_id)
            run_content(self.sessions, run_id, adapter)
        except Exception:  # preserve uncertain results; never re-submit automatically
            with self._transaction() as session:
                row = session.get(ScheduledRun, run_id)
                row.status, row.message = "interrupted", "예약 작업 결과를 확인하세요. 자동 재요청하지 않습니다."
                row.revision += 1
        finally:
            if self.stop.is_set():
                # The scoped provider refuses operations during shutdown. Preserve this
                # distinction from a user cancellation or an actual generation failure.
                from .content_workflow import stages_for
                with self._transaction() as session:
                    row = session.get(ScheduledRun, run_id)
                    flow = (row.options or {}).get('content_workflow') or {}
                    stage = flow.get('stage')
                    if (row.status in {'running','failed','interrupted'} and flow.get('mode') == 'trend_shorts'
                            and flow.get('state') == 'ready' and type(stage) is int
                            and 0 <= stage < len(stages_for(flow)) and stages_for(flow)[stage] == 'wait_video'):
                        row.status = 'interrupted'
                        row.message = '앱 종료로 장면 제작을 일시 중지했습니다.'
                        row.updated_at, row.revision = self.clock(), row.revision + 1

    @staticmethod
    def _options(raw: dict) -> dict:
        # Fail closed even for stale/corrupt stored options; never inherit global paid AI settings.
        if not isinstance(raw, dict) or set(raw) != {"source", "duration", "platform", "voice"}:
            raise ScheduleError("저장된 제작 설정을 확인하지 못했습니다. 예약을 다시 저장하세요.")
        return validate("검사", "daily", "00:00", [], None, **raw)["options"]

    def _dispatch(self, run_id: str) -> None:
        with self.sessions() as session:
            row = session.get(ScheduledRun, run_id)
            options, job_id = row.options, row.job_id
        if isinstance(options, dict) and isinstance(options.get('content_workflow'), dict):
            self._dispatch_content(run_id)
            return
        if isinstance(options, dict) and isinstance(options.get('character_workflow'), dict):
            self._dispatch_character(run_id)
            return
        try:
            options = self._options(options)
            self.autopilot.start(
                mode="easy", source=options["source"], duration=options["duration"], platform=options["platform"],
                ai_mode="offline", voice=None if options["voice"] == "default" else "offline-silence", request_id=job_id,
            )
        except AutopilotBusy:
            status, message = "blocked", "진행 중이거나 검토를 기다리는 작업이 있습니다. 먼저 확인한 뒤 직접 다시 시도하세요."
        except ScheduleError:
            status, message = "failed", "저장된 제작 설정이 올바르지 않습니다. 예약을 수정하세요."
        except Exception:  # noqa: BLE001 - no secret/provider traceback enters durable history
            # Start may have committed its job before raising. Preserve its identity and reconcile it.
            status, message = "interrupted", "시작 결과를 확인하지 못했습니다. 기존 작업을 먼저 확인하세요."
        else:
            status, message = "running", "예약한 제작을 시작했습니다."
        with self._transaction() as session:
            row = session.get(ScheduledRun, run_id)
            row.status, row.message, row.updated_at = status, message, self.clock()
            row.revision += 1
            if session.get(AutopilotJob, job_id):
                row.status = "running"  # reconciled from durable work, never called successful here
        self._reconcile()

    def _restore_scene_runs(self):
        from .content_runner import accepted_scene, restart_scene_checkpoint
        from .content_workflow import validate_authorization, WorkflowError
        with self.sessions() as session:
            candidates = list(session.scalars(select(ScheduledRun.id).where(
                ScheduledRun.status.in_(('running', 'dispatching', 'interrupted')),
                ScheduledRun.options['content_workflow']['mode'].as_string() == 'trend_shorts')))
        for run_id in candidates:
            with self.sessions() as session:
                row = session.get(ScheduledRun, run_id)
                if not row or row.options.get('history_hidden'):
                    continue
                revision = row.revision
                flow = row.options['content_workflow']
                if row.status == 'interrupted' and row.message not in {
                        '앱 종료로 장면 제작을 일시 중지했습니다.',
                        '장면 복구 중 저장 파일 또는 공급사 접수 기록을 확인하지 못했습니다.'} and not (
                        row.message == '영상·음성 합성 단계: 요청 결과를 확인해 주세요. 자동 재요청하지 않습니다.'
                        and accepted_scene(session, row, flow)):
                    continue
                try:
                    validate_authorization(session.get(ProductionSchedule, row.schedule_id), row)
                except WorkflowError:
                    continue
                try:
                    checkpoint = restart_scene_checkpoint(session, row, self._scene_directory)
                except (ValueError, KeyError, IndexError, TypeError, AttributeError, OSError):
                    checkpoint = None
                    message = '장면 복구 중 저장 파일 또는 공급사 접수 기록을 확인하지 못했습니다.'
                else:
                    if checkpoint is None:
                        continue
                    message = '저장된 장면을 확인했습니다. 이어서 제작합니다.'
            with self._transaction() as session:
                row = session.get(ScheduledRun, run_id)
                if row.revision != revision or row.status not in {'running','dispatching','interrupted'}:
                    continue
                row.options = {**row.options, 'scene_restart': checkpoint}
                row.status = 'running' if checkpoint else 'interrupted'
                row.message, row.updated_at, row.revision = message, self.clock(), revision + 1

    def tick(self) -> None:
        if self.stop.is_set():
            return
        with self._exclusive():
            if self._check_restart and self.content_factory is not None:
                self._restore_scene_runs()
                self._check_restart = False
            self._reconcile()
            now = self.clock()
            with self.sessions() as session:
                ids = list(session.scalars(select(ProductionSchedule.id).where(
                    ProductionSchedule.status == "active", ProductionSchedule.next_run_at <= now,
                ).order_by(ProductionSchedule.next_run_at, ProductionSchedule.id).limit(50)))
            for schedule_id in ids:
                if self.stop.is_set():
                    break
                run_id = None
                with self._transaction() as session:
                    row = session.get(ProductionSchedule, schedule_id)
                    due = row.next_run_at
                    run_id = uuid5(NAMESPACE_URL, f"newsflow:{row.id}:{due.isoformat()}").hex
                    missed = now - due > GRACE
                    existing = session.get(ScheduledRun, run_id)
                    if existing is None:
                        session.add(ScheduledRun(
                            id=run_id, schedule_id=row.id, scheduled_for=due, job_id=run_id, options=dict(row.options),
                            status="skipped" if missed else "dispatching",
                            message="앱이 꺼져 있거나 지연되어 놓친 예약입니다. 지난 기간을 몰아서 제작하지 않습니다." if missed else "시작 확인 중",
                        ))
                    row.next_run_at = self._next(row, max(now, due))
                    if row.next_run_at is None:
                        row.status = "finished"
                    row.updated_at, row.revision = now, row.revision + 1
                    if missed or existing is not None:
                        run_id = None
                if run_id:
                    self._dispatch(run_id)
            self.last_error = ""

    def _scene_recovery(self, session, row):
        from newsflow.db.models import AppSetting, ContentDraft, IntelligenceRun
        from newsflow.trend.storage import verified_plan
        from newsflow.trend.story import unfinished_dialogue
        from newsflow.trend.scene_video_journal import scene_recovery
        from .content_workflow import amount, stages_for, validate_authorization
        if row is None or row.status != 'failed':
            raise ValueError('실패한 작업을 확인하세요.')
        flow = row.options['content_workflow']
        policy = validate_authorization(session.get(ProductionSchedule, row.schedule_id), row)
        if (flow['mode'] != 'trend_shorts' or flow['state'] != 'ready' or not policy.get('image_first_enabled')
                or stages_for(flow)[flow['stage']] != 'wait_video'):
            raise ValueError('장면 영상 실패 기록을 확인하세요.')
        artifacts = flow['artifacts']
        source = artifacts.get('narration_audio') or artifacts['scene_directions']
        draft = session.get(ContentDraft, artifacts['script']['draft_id'])
        if not verified_plan(session, draft) or draft.id != source['draft_id']:
            raise ValueError('저장된 대본이 변경됐습니다.')
        record = session.get(AppSetting, 'trend.keyplan:' + source['request_id'])
        journal = session.get(AppSetting, 'trend.videos:' + row.id)
        if not journal or not record:
            raise ValueError('영상 제작 기록이 없습니다.')
        record = json.loads(record.value)
        plan, data = record['plan'], json.loads(journal.value)
        video = artifacts['video']
        if (video['image_first_run_id'] != row.id or data['model'] != policy['image_first_video_model']
                or record['draft_id'] != draft.id or plan['sha256'] != source['plan_hash']
                or amount(data['limit']) != amount(video['video_reserve_usd'])):
            raise ValueError('저장된 영상 설정이 변경됐습니다.')
        result = session.get(IntelligenceRun, draft.run_id).result
        if plan['story'] != result['story']:
            raise ValueError('장면 계획과 대본이 다릅니다.')
        review = scene_recovery(data, plan)
        movements = unfinished_dialogue(result, plan['story'], review['position'])
        # A completed candidate request can return unused allowance once. Use
        # only this run's measured tokens and the prices stored at submission.
        from newsflow.intelligence.api_settings import APIBudgetService
        from decimal import Decimal
        key = uuid5(UUID(row.id), 'candidate_drafts').hex
        corrected = (flow.get('authoring_repairs') or {}).get('candidate_drafts') or {}
        if corrected.get('original') == key:
            correction_key = uuid5(UUID(key), 'schema-correction-1').hex
            if corrected.get('corrected') == correction_key:
                key = correction_key
        credit = Decimal(0)
        if (artifacts.get('candidate_drafts', {}).get('request_id') == key
                and not data.get('authoring_credit_used')):
            receipt = session.scalar(select(APIRequestReservation).where(APIRequestReservation.request_id == key))
            if (receipt and receipt.status == 'success' and receipt.finished_at and not receipt.test_only
                    and receipt.provider == policy['analysis_provider'] and receipt.model == policy['analysis_model']
                    and receipt.estimated_usd is not None and all(type(receipt.usage.get(k)) is int
                    for k in ('prompt_tokens', 'completion_tokens', 'search_calls'))
                    and APIBudgetService._cost(receipt.usage, receipt.prices) == amount(receipt.estimated_usd)):
                credit = max(Decimal(0), amount(receipt.reserved_usd) - amount(receipt.estimated_usd))
        shortfall = max(Decimal(0), sum(map(amount, review['caps'])) - amount(review['available']))
        spare = amount(flow['reserved']) - amount(artifacts['prepare_video']['total'])
        transfer = min(credit, shortfall, max(Decimal(0), spare))
        images = session.get(AppSetting, 'trend.keyframes:' + row.id)
        image_data = json.loads(images.value)
        if image_data['plan_hash'] != plan['sha256'] or len(image_data['scenes']) != len(plan['scenes']):
            raise ValueError('장면 이미지 기록이 다릅니다.')
        pending_images = []
        for image in image_data['scenes'][review['position']:]:
            if image['image_role'] == 'previous_frame' or image['state'] == 'success':
                continue
            if image['state'] != 'pending':
                raise ValueError('장면 이미지 요청 결과를 먼저 확인하세요.')
            pending_images.append(amount(image['reserve']))
        review.update(transfer=str(transfer), available=str(amount(review['available']) + transfer),
                      image_max=str(sum(pending_images, Decimal(0))), image_count=len(pending_images),
                      lines={i: m['line'] for i, m in movements.items()}, revision=row.revision)
        return review, journal, data, movements

    def review_failed_scene(self, run_id, *, revision=None, consent=False, binding=None):
        from newsflow.trend.scene_video_journal import reopen_scene, payload_hash
        from .content_workflow import amount
        from contextlib import nullcontext
        scope = self._exclusive() if consent is True else nullcontext()
        transaction = self._transaction() if consent is True else self.sessions()
        with scope, transaction as session:
            row = session.get(ScheduledRun, run_id)
            try:
                review, journal, data, movements = self._scene_recovery(session, row)
                review['run_id'] = run_id
                review['binding'] = payload_hash(review)
                if consent is True:
                    self._checked(row, revision)
                    if binding != review['binding']:
                        raise ScheduleError('장면 또는 비용이 변경됐습니다. 견적을 다시 확인하세요.')
                    reopen_scene(data, review, movements)
                    options = deepcopy(row.options)
                    if amount(review['transfer']):
                        data['limit'] = str(amount(data['limit']) + amount(review['transfer']))
                        data['authoring_credit_used'] = review['transfer']
                        options['content_workflow']['artifacts']['video']['video_reserve_usd'] = data['limit']
                    journal.value = json.dumps(data, ensure_ascii=False)
                    row.options = options
                    row.status = 'dispatching'
                    row.message = f"{review['position']+1}번 장면부터 다시 제작합니다."
                    row.updated_at, row.revision = self.clock(), row.revision + 1
                return review
            except (AttributeError, TypeError, IndexError, KeyError, ValueError) as exc:
                raise ScheduleError('장면 복구 정보를 확인할 수 없습니다.' if not isinstance(exc, ValueError) else str(exc)) from None

    def retry(self, run_id: str, revision: int, *, editorial_brief=None, opening_layout_only=False, landmark=None, retake_only=False) -> None:
        if editorial_brief is not None:
            from newsflow.trend.editorial_recovery import EditorialBrief
            editorial_brief = EditorialBrief.model_validate(editorial_brief).model_dump()
        with self._exclusive():
            self._reconcile()
            with self._transaction() as session:
                row = session.get(ScheduledRun, run_id)
                self._checked(row, revision)
                if row.status not in RETRYABLE:
                    raise ScheduleError("실행 중이거나 완료한 작업은 다시 시작하지 않습니다.")
                schedule = session.get(ProductionSchedule, row.schedule_id)
                if schedule.status == "removed":
                    raise ScheduleError("해제한 예약은 다시 실행할 수 없습니다.")
                flow = (row.options or {}).get('content_workflow')
                if opening_layout_only and (row.status != 'interrupted' or not isinstance(flow,dict)
                                            or flow.get('mode') != 'trend_shorts'):
                    raise ScheduleError('첫 장면 복구 조건이 변경됐습니다.')
                if editorial_brief is not None and not (
                        isinstance(flow, dict) and flow.get('mode') == 'trend_shorts'
                        and row.status == 'failed' and flow.get('state') == 'authoring_failed'):
                    raise ScheduleError('촬영 전 대본 검사가 중단된 트렌드 쇼츠만 주제를 수정할 수 있습니다.')
                if isinstance(flow, dict) and flow.get('mode') == 'trend_shorts':
                    from .content_workflow import amount, stages_for, validate_authorization
                    try:
                        policy = validate_authorization(schedule, row)
                        if retake_only:
                            from newsflow.trend.opening_layout import funded_result_repair
                            if not funded_result_repair(session,row,policy):
                                raise ScheduleError('촬영 결과 또는 남은 견적이 변경됐습니다.')
                            row.status='dispatching'
                            row.message='완료한 장면을 보존하고 검수에서 확인된 장면을 교정합니다.'
                            row.updated_at,row.revision=self.clock(),row.revision+1
                            return
                        if landmark:
                            from newsflow.trend.opening_layout import landmark_revision
                            if not landmark_revision(session,row,policy,**landmark):
                                raise ScheduleError('촬영 전 연출 수정 조건이 변경됐습니다.')
                            row.status = 'dispatching'
                            row.message = '수정된 동선과 소품 위치로 촬영 전 검사를 진행합니다.'
                            row.updated_at, row.revision = self.clock(), row.revision + 1
                            return
                        if row.status == 'interrupted':
                            from newsflow.trend.opening_layout import recover_opening
                            if recover_opening(session,row,policy):
                                row.status = 'dispatching'
                                row.message = '첫 이미지 배치에 맞춰 남은 장면의 동선을 다시 확인합니다.'
                                row.updated_at, row.revision = self.clock(), row.revision + 1
                                return
                            if opening_layout_only:
                                raise ScheduleError('장면 기록 또는 남은 견적이 변경됐습니다.')
                            from .content_runner import accepted_scene
                            if accepted_scene(session, row, flow):
                                row.status = 'dispatching'
                                row.message = '접수된 장면의 결과를 다시 확인합니다.'
                                row.revision += 1
                                row.updated_at = self.clock()
                                return
                        # A completed set of scene clips can be composed again
                        # after a definite local audio-review failure. This does
                        # not submit a video, image or speech provider request.
                        if (row.status == 'failed' and flow.get('state') == 'ready'
                                and stages_for(flow)[flow['stage']] == 'wait_video'
                                and policy.get('narration_enabled') is False
                                and policy.get('voice') == 'offline-silence'):
                            from newsflow.db.models import AIVideoPlan, RenderJob
                            prepared = flow.get('artifacts', {}).get('prepare_video', {})
                            video = flow.get('artifacts', {}).get('video', {})
                            plan = session.get(AIVideoPlan, prepared.get('plan_id'))
                            old = session.get(RenderJob, plan.render_job_id) if plan and plan.render_job_id else None
                            if (plan and video.get('plan_id') == plan.id and video.get('image_first_run_id') == row.id
                                    and plan.status == 'composing' and plan.confirmed_at is None
                                    and old and old.status == 'failed'
                                    and (old.metadata_json or {}).get('failure_stage') == 'audio_review'):
                                plan.render_job_id = None
                                plan.approved_at = None
                                plan.status = 'ready'
                                plan.message = '저장된 장면으로 합성을 다시 준비합니다.'
                                plan.revision += 1
                                row.status = 'dispatching'
                                row.message = '저장된 장면으로 합성을 다시 준비합니다.'
                                row.revision += 1
                                row.updated_at = self.clock()
                                return
                        request = session.scalar(select(APIRequestReservation).where(
                            APIRequestReservation.request_id == flow.get('request_id')))
                        usage = request.usage if request else None
                        eligible = (row.status in {'interrupted', 'failed'}
                            and flow.get('state') in {'unknown', 'authoring_failed'}
                            and stages_for(flow)[flow['stage']] == 'scene_directions'
                            and request is not None and request.status == 'failed'
                            and request.finished_at is not None and isinstance(usage, dict)
                            and all(type(usage.get(k)) is int and usage[k] >= 0 for k in ('prompt_tokens', 'completion_tokens'))
                            and flow.get('reference_analysis_enabled') is True
                            and all(key in flow.get('artifacts', {}) for key in ('discover', 'reference_audio', 'reference_analysis', 'script'))
                            and (flow.get('creative_candidates_enabled') is not True or 'creative_ideas' in flow['artifacts'])
                            and (flow.get('independent_review_enabled') is not True or
                                 all(key in flow['artifacts'] for key in ('candidate_drafts', 'candidate_review')))
                            and amount(flow['reserved']) < amount(flow['limit']))
                        # Local selection failed after a completed review. Reuse the
                        # existing analysis and both candidates, with no AI replay.
                        review_resume = (row.status == 'failed' and flow.get('state') == 'script_review_failed'
                            and stages_for(flow)[flow['stage']] == 'script'
                            and flow.get('independent_review_enabled') is True
                            and all(key in flow.get('artifacts', {}) for key in
                                    ('discover', 'reference_audio', 'reference_analysis', 'creative_ideas',
                                     'candidate_drafts', 'candidate_review'))
                            and amount(flow['reserved']) < amount(flow['limit']))
                        ideas_resume = (row.status == 'failed' and flow.get('state') == 'authoring_failed'
                            and stages_for(flow)[flow['stage']] == 'creative_ideas'
                            and request is not None and request.status == 'failed'
                            and request.finished_at is not None and isinstance(usage, dict)
                            and all(type(usage.get(k)) is int and usage[k] >= 0 for k in ('prompt_tokens','completion_tokens'))
                            and all(key in flow.get('artifacts', {}) for key in
                                    ('discover','reference_audio','reference_analysis'))
                            and amount(flow['reserved']) < amount(flow['limit']))
                        candidate_resume = (row.status == 'failed' and flow.get('state') == 'authoring_failed'
                            and stages_for(flow)[flow['stage']] == 'candidate_drafts'
                            and request is not None and request.status == 'failed'
                            and request.finished_at is not None and isinstance(usage, dict)
                            and all(type(usage.get(k)) is int and usage[k] >= 0 for k in ('prompt_tokens','completion_tokens'))
                            and all(key in flow.get('artifacts', {}) for key in
                                    ('discover','reference_audio','reference_analysis','creative_ideas'))
                            and amount(flow['reserved']) < amount(flow['limit']))
                        review_response_resume = (row.status == 'failed' and flow.get('state') == 'authoring_failed'
                            and stages_for(flow)[flow['stage']] == 'candidate_review'
                            and (flow.get('failure') or {}).get('failure_reason') in {'schema', 'json', 'content'}
                            and request is not None and request.status == 'failed'
                            and request.finished_at is not None and isinstance(usage, dict)
                            and all(type(usage.get(k)) is int and usage[k] >= 0 for k in ('prompt_tokens','completion_tokens'))
                            and all(key in flow.get('artifacts', {}) for key in
                                    ('discover','reference_audio','reference_analysis','creative_ideas','candidate_drafts'))
                            and amount(flow['reserved']) < amount(flow['limit']))
                        if review_response_resume:
                            from newsflow.trend.creative_pipeline import CandidateBundle
                            drafts = flow['artifacts']['candidate_drafts']
                            ideas = flow['artifacts']['creative_ideas']
                            CandidateBundle.model_validate(drafts['candidates'])
                            review_response_resume = bool(ideas.get('video_id') and ideas['video_id'] == drafts.get('video_id'))
                        eligible = eligible or ideas_resume or review_resume or candidate_resume or review_response_resume
                    except (ValueError, TypeError, KeyError, IndexError):
                        eligible = False
                    if not eligible:
                        raise ScheduleError('이전 요청의 최종 결과와 재개 가능한 분석 기록을 먼저 확인하세요.')
                    if editorial_brief is not None and not review_response_resume:
                        raise ScheduleError('완료된 원본 분석과 실패가 확인된 대본 검사 기록이 필요합니다.')
                    restart_id = uuid5(UUID(run_id), 'new-ideas-v1' if ideas_resume else 'new-candidates-v1' if candidate_resume else 'new-original-story-v1').hex
                    if session.get(ScheduledRun, restart_id):
                        raise ScheduleError('이 작업에서 새 대본 제작을 이미 요청했습니다. 새 실행 기록을 확인하세요.')
                    replacement = deepcopy(flow)
                    retained = ('discover', 'reference_audio', 'reference_analysis')
                    if flow.get('creative_candidates_enabled') is True and not ideas_resume:
                        retained += ('creative_ideas',)
                    if flow.get('independent_review_enabled') is True and not candidate_resume and not ideas_resume:
                        retained += ('candidate_drafts',) if review_response_resume else ('candidate_drafts', 'candidate_review')
                    replacement['artifacts'] = {key: deepcopy(flow['artifacts'][key]) for key in retained}
                    if review_response_resume:
                        replacement['artifacts']['candidate_review'] = {
                            'video_id': ideas['video_id'], 'review': None,
                            'selection_method': 'candidate_self_scores',
                            'review_failure_reason': flow['failure']['failure_reason'],
                            'request_id': flow['request_id']}
                    replacement.update(stage=stages_for(replacement).index('creative_ideas' if ideas_resume else 'candidate_drafts' if candidate_resume else 'script'), state='ready')
                    replacement.pop('request_id', None)
                    replacement.pop('failure', None)
                    replacement.pop('pending_repair', None)
                    if editorial_brief is not None:
                        # Keep the original run intact and carry its entire cost exposure.
                        replacement['editorial_brief'] = editorial_brief
                        replacement['artifacts'].pop('candidate_drafts', None)
                        replacement['artifacts'].pop('candidate_review', None)
                        replacement['stage'] = stages_for(replacement).index('candidate_drafts')
                        replacement.pop('authoring_repairs', None)
                    session.add(ScheduledRun(id=restart_id, schedule_id=row.schedule_id,
                        scheduled_for=self.clock(), job_id=restart_id,
                        options={'content_authorization': deepcopy(policy), 'content_workflow': replacement,
                                 'recovered_from': row.id}, status='dispatching',
                        message=('원본 분석을 유지하고 수정한 주제로 대본을 만듭니다.' if editorial_brief else
                                 '기존 분석과 대본 후보를 활용해 제작을 계속합니다.'), revision=1))
                    return
                job = session.get(AutopilotJob, row.job_id)
                job_revision = job.revision if job else None
                job_id = row.job_id
                row.status, row.message = "dispatching", "직접 요청한 다시 시도를 확인합니다."
                row.revision += 1
            if job_revision is None:
                self._dispatch(run_id)
            else:
                try:
                    self.autopilot.retry(job_id, job_revision)
                except AutopilotError:
                    with self._transaction() as session:
                        row = session.get(ScheduledRun, run_id)
                        row.status, row.message = "running", "기존 작업의 안전한 재시도 조건을 확인하세요."
                    self._reconcile()
                    raise ScheduleError("안전하게 다시 시도할 수 없습니다. 기존 작업에서 이전 결과와 실패 원인을 확인하세요.") from None
                with self._transaction() as session:
                    session.get(ScheduledRun, run_id).status = "running"
                self._reconcile()

    def cancel(self, run_id: str, revision: int) -> None:
        with self._exclusive():
            with self.sessions() as session:
                row = session.get(ScheduledRun, run_id)
                self._checked(row, revision)
                job = session.get(AutopilotJob, row.job_id)
                job_id, job_revision = row.job_id, job.revision if job else None
            if job_revision is not None:
                try:
                    self.autopilot.cancel(job_id, job_revision)
                except AutopilotError:
                    raise ScheduleError("작업 상태가 바뀌었습니다. 제작 화면에서 현재 상태를 확인하세요.") from None
            else:
                with self._transaction() as session:
                    row = session.get(ScheduledRun, run_id)
                    row.status, row.message = "cancelled", "이번 실행을 취소했습니다. 예약 자체는 별도로 일시 중지할 수 있습니다."
                    row.revision += 1
            self._reconcile()

    def view(self) -> dict:
        # Reads do not dispatch, resume, approve or call providers.
        with self.sessions() as session:
            schedules = session.scalars(select(ProductionSchedule).where(
                ProductionSchedule.status != "removed").order_by(ProductionSchedule.created_at.desc())).all()
            runs = session.scalars(select(ScheduledRun).order_by(ScheduledRun.created_at.desc()).limit(100)).all()
            items = []
            for row in runs:
                job = session.get(AutopilotJob, row.job_id)
                items.append({"run": row, "job": job, "schedule": session.get(ProductionSchedule, row.schedule_id)})
            return {"schedules": schedules, "runs": items, "labels": LABELS, "scheduler_error": self.last_error}

    def _loop(self) -> None:
        while not self.stop.is_set():
            try:
                self.tick()
            except ScheduleError:
                pass  # another process owns dispatch; uniqueness and its lock remain authoritative
            except Exception:  # noqa: BLE001 - visible fixed message, no automatic uncertain replay
                self.last_error = "예약 확인을 마치지 못했습니다. 앱을 다시 열고 실행 이력을 확인하세요."
            self.stop.wait(self.interval)

    def start(self) -> None:
        if self.thread is None and not self.stop.is_set():
            self.thread = Thread(target=self._loop, name="newsflow-scheduler", daemon=True)
            self.thread.start()

    def close(self) -> None:
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=30)
