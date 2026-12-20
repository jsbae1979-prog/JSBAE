"""AI video mode service: storyboard plan, paid-generation gate, async provider jobs, recovery.

Flow (each step re-checks its preconditions in one IMMEDIATE transaction):
  plan from a reviewed draft (same scene split and timing as the local renderer)
  -> per-scene source (card / local image / generated) and prompt
  -> estimate -> the user confirms the shown total (gate + per-execution limit)
  -> background worker submits, polls, downloads and validates each clip
  -> the user reviews every generated scene's relation to the news
  -> the user approves the final composition -> the existing FFmpeg renderer composes the MP4.

Duplicate generation is prevented by compare-and-set state changes, a unique usage row per
scene attempt, a worker file lock, and never resubmitting a request whose outcome is unknown.
The local FFmpeg path never depends on anything here.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import uuid
from datetime import UTC, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event, Lock, Thread

from filelock import FileLock, Timeout
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from newsflow.autopilot.contracts import AutopilotError
from newsflow.autopilot.samples import SAMPLE_URL
from newsflow.db.models import (
    AIVideoPlan,
    AIVideoScene,
    ArticleMention,
    AutopilotArtifact,
    AutopilotJob,
    ContentDraft,
    IntelligenceRun,
    NewsArticle,
    NewsSource,
    RenderJob,
    VideoAIModel,
    VideoAIUsage,
    utcnow,
)
from newsflow.video.production_policy import check_draft, full_job, plan_policy, write_policy
from newsflow.video.service import VideoCoordinator, VideoError
from newsflow.video.tts import TTSError

from .clips import ClipStore, probe_clip
from .contracts import (
    CANCELED,
    COMPLETED,
    ERROR_MESSAGES,
    FAILED,
    IN_PROGRESS,
    NSFW,
    QUEUED,
    ClipDownloadError,
    ClipRequest,
    ProviderAmbiguousSubmit,
    ProviderRateLimited,
    ProviderRequestMissing,
    VideoProvider,
    VideoProviderError,
)
from .costs import clip_seconds, money, scene_cost
from .download import MAX_CLIP_BYTES
from .higgsfield import HiggsfieldProvider
from .keys import VideoAIKeyStore
from .policy import DEFAULT_PROMPT, OPENING_HEADLINE, PromptPolicyError, check_prompt, provider_prompt, same_prompt
from .pricing import ModelPricingService
from .production import (
    COMMON_STYLE,
    draft_choices,
    model_ready,
    read_contract,
    scene_prompt,
    speech_snapshot,
    write_contract,
)
from .settings import (
    CURRENCY_CHANGED,
    ModelEntry,
    VideoSettingsError,
    check_budget,
    list_models,
    month_start,
    plan_currency_mismatch,
    plan_spent,
    read_settings,
    readiness,
)

SOURCES = ("card", "local", "generated")
ACTIVE = frozenset({"waiting", "submitting", "queued", "in_progress", "downloading"})
SUBMITTED = frozenset({"submitting", "queued", "in_progress"})
RETRYABLE_END = frozenset({"planned", "failed", "nsfw", "canceled"})
MAX_REFETCHES = 3
DISCARD_LABEL = "받아 둔 유료 AI 영상 버리기"
TIMEOUT_OPEN_MESSAGE = (
    "생성이 제한시간 안에 끝나지 않았지만 공급사에서 아직 만들고 있을 수 있습니다. '결과 다시 받기'로 확인하거나(추가 요청 없음) "
    f"'{DISCARD_LABEL}'에 체크한 뒤 프롬프트나 소재를 바꾸세요."
)
CLIP_LOST_MESSAGE = (
    f"받아 둔 생성 영상 파일이 없거나 바뀌었습니다. '결과 다시 받기'로 다시 받거나, '{DISCARD_LABEL}'에 체크한 뒤 카드로 바꾸세요.")
CLIP_UNREADABLE = (
    "의 생성 영상 파일을 지금 읽을 수 없습니다. 다른 프로그램에서 열려 있는지 확인한 뒤 다시 시도하세요. "
    "계속 읽을 수 없으면 그 장면의 '결과 다시 받기'(추가 생성 요청 없음)로 새로 받으세요.")
COMPOSE_STARTED = "이미 최종 합성을 시작했습니다."
REFETCH_KEPT_MESSAGE = (
    "새 파일을 받지 못해 원래 생성 영상을 그대로 둡니다. 파일을 읽을 수 있게 한 뒤(다른 프로그램 닫기·권한 확인) "
    "관계 검토를 다시 하고 승인하세요.")
# No further '결과 다시 받기' can help (the provider no longer has the result, or all refetches are used).
REFETCH_KEPT_FINAL = REFETCH_KEPT_MESSAGE + f" 더 이상 다시 받을 수 없으니, 계속 읽을 수 없으면 '{DISCARD_LABEL}'에 체크한 뒤 카드로 바꾸세요."
CLIP_UNREADABLE_KEPT = (
    "의 생성 영상 파일을 지금 읽을 수 없습니다. 다른 프로그램을 닫거나 파일 권한을 확인한 뒤 다시 승인하세요. "
    f"계속 읽을 수 없으면 그 장면의 '{DISCARD_LABEL}'에 체크한 뒤 카드로 바꾸세요(새로 생성하면 비용이 다시 듭니다).")
CLIP_GONE_MESSAGE = "받아 둔 생성 영상 파일이 없거나 바뀌었고 공급사에도 결과가 더 없습니다. 카드로 바꾸거나 다시 생성하세요(추가 비용)."
CLIP_LOST_REFUSAL = (
    f"의 받아 둔 생성 영상 파일이 없거나 바뀌었습니다. '결과 다시 받기'로 다시 받거나, '{DISCARD_LABEL}'에 체크한 뒤 카드로 바꾸세요.")
CLIP_GONE_REFUSAL = "의 받아 둔 생성 영상 파일이 없거나 바뀌었고 공급사에도 결과가 더 없습니다. 카드로 바꾸거나 다시 생성하세요(추가 비용)."
REFRESH_FIRST = "이 승인으로 계획이 바뀌었으니 화면을 새로 고친 뒤 다시 승인하세요."
READY_MESSAGE = "생성 영상 준비됨 · 원본 뉴스와의 관계를 검토하세요."
STATUS_UNREADABLE = "공급사 응답을 확인하지 못했습니다."
CANCEL_UNCONFIRMED = "공급사 응답을 확인하지 못해 취소하지 못했습니다. 장면은 그대로 진행 중이니 잠시 후 다시 취소하거나 장면 상태가 바뀔 때까지 기다리세요."
PAUSED_REFUSAL = (
    "은 AI 영상 공급사가 '사용 안 함'이라 상태 확인이 멈춰 있습니다. AI 영상 설정에서 공급사를 다시 켜면 이어서 확인합니다. "
    "그 뒤 끝날 때까지 기다리거나, 공급사 대기열이면 '생성 취소' 뒤 카드로 바꾸세요.")
CLIP_LOST_FINAL_MESSAGE = (
    f"받아 둔 생성 영상 파일이 없거나 바뀌었고 '결과 다시 받기'를 {MAX_REFETCHES}번 모두 써서 더 받을 수 없습니다. "
    "카드로 바꾸거나 다시 생성하세요(추가 비용).")
CLIP_LOST_FINAL_REFUSAL = (
    f"의 받아 둔 생성 영상 파일이 없거나 바뀌었고 '결과 다시 받기'를 {MAX_REFETCHES}번 모두 써서 더 받을 수 없습니다. "
    "카드로 바꾸거나 다시 생성하세요(추가 비용).")
STATUS_RETRY = "상태 확인 실패 · 다음 확인에서 다시 시도합니다. "
PAUSED_MESSAGE = "AI 영상 공급사가 '사용 안 함'이라 상태 확인을 멈췄습니다. 공급사를 다시 켜면 이어서 확인합니다."
# Closed scenes that still hold a request id: re-checking status and downloading costs no new request.
REFETCHABLE = frozenset({"video_ai_download_failed", "video_ai_clip_invalid", "video_ai_disk_full", "video_ai_timeout"})
# Free space kept on top of one clip before a download starts.
DISK_MARGIN = 512 * 1024 * 1024
COMPOSE_OPEN = frozenset({"failed", "interrupted"})
TERMINAL_SCENE = {FAILED: "failed", NSFW: "nsfw", CANCELED: "canceled"}
TERMINAL_CODE = {FAILED: "video_ai_provider_failed", NSFW: "video_ai_nsfw", CANCELED: "video_ai_canceled"}


def _as_utc(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _cost_confirmation_key(plan_id, created_at):
    return f"explicit_video_cost:{plan_id}:{_as_utc(created_at).strftime('%Y%m%d%H%M%S%f')}"


DRAFT_CHANGED = "계획을 만든 뒤 대본이 바뀌었습니다. '바뀐 대본 반영'을 누르거나(장면 구성이 같을 때) 새 계획을 만드세요."
DRAFT_CHANGED_CLOSED = "계획을 만든 뒤 대본이 바뀌었습니다. 최종 합성을 시작한 계획에는 반영할 수 없으니 새 계획을 만드세요."
COMPOSE_CLOSED = "최종 합성을 시작한 계획입니다. 바꾸거나 더 생성하려면 새 계획을 만드세요."


class AIVideoError(Exception):
    """Safe user-facing message; ``status`` is the HTTP status the GUI should answer with."""

    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


def draft_is_real(session: Session, draft: ContentDraft) -> bool:
    """True when every source article came from a registered public feed, never the 체험 sample feed."""
    run = session.get(IntelligenceRun, draft.run_id) if draft else None
    if run and run.kind == 'trend_story':
        from newsflow.trend.storage import verified_plan
        return verified_plan(session, draft) is not None
    articles = (draft.sources or {}).get("articles") or []
    if not articles:
        return False
    for item in articles:
        article = session.get(NewsArticle, item.get("id")) if isinstance(item, dict) else None
        if article is None:
            return False
        urls = set(session.scalars(
            select(NewsSource.url).join(ArticleMention, ArticleMention.source_id == NewsSource.id)
            .where(ArticleMention.article_id == article.id)
        ))
        own = session.get(NewsSource, article.source_id)
        if own is not None:
            urls.add(own.url)
        if not urls or SAMPLE_URL in urls:
            return False
    return True


class AIVideoCoordinator:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        data_dir: Path,
        video: VideoCoordinator,
        key_store: VideoAIKeyStore | None = None,
        provider: VideoProvider | None = None,
        *,
        poll_interval: float | None = None,
    ) -> None:
        self.sessions, self.root, self.video = sessions, data_dir.resolve(), video
        self.keys = key_store or VideoAIKeyStore(data_dir)
        self.model_pricing = ModelPricingService(sessions, self.keys)
        self.injected = provider
        self.clips = ClipStore(self.root)
        self.poll_interval = poll_interval
        self.stop = Event()
        self.lock = FileLock(str(self.root / "ai-video.lock"), thread_local=False)
        self.thread: Thread | None = None
        self.thread_guard = Lock()
        self.unsaved: list[tuple] = []

    # ------------------------------------------------------------------ provider and gate

    def provider(self) -> VideoProvider | None:
        if self.injected is not None:
            return self.injected
        settings = read_settings(self.sessions)
        if settings.provider != "higgsfield":
            return None
        return HiggsfieldProvider(self.keys.key, host=settings.host)

    def provider_name(self) -> str:
        if self.injected is not None:
            return self.injected.name
        return read_settings(self.sessions).provider

    def readiness(self, *, submitting: bool = False, reported: bool = False, cost_confirmed_flow: bool = False) -> dict:
        override = self.injected.name if self.injected is not None else None
        result = readiness(self.sessions, self.keys, provider_override=override,
                           submitting=submitting, reported=reported, cost_confirmed_flow=cost_confirmed_flow)
        result["provider_label"] = self.injected.label if self.injected is not None else (
            "Higgsfield" if result["provider"] == "higgsfield" else "사용 안 함")
        result["test_provider"] = self.injected is not None
        return result

    # ------------------------------------------------------------------ plan editing

    @staticmethod
    def _require_news_review(draft):
        from newsflow.intelligence.news_source_review import require_verified
        from newsflow.intelligence.service import IntelligenceError
        try:
            require_verified(draft.content, draft.sources)
        except IntelligenceError as exc:
            raise AIVideoError(str(exc), 409) from None

    def create_plan(self, draft_id: int, duration: int, *, production_job_id: str | None = None,
                    mode: str = "mixed", model_path: str = "", external_tts_consent: bool = False) -> int:
        from newsflow.shortform import allowed_duration, frozen

        if not allowed_duration(duration, True):
            raise AIVideoError("영상 길이는 30초, 45초, 60초 중 선택하세요.")
        if mode not in {"full", "mixed"}:
            raise AIVideoError("영상 제작 방식을 확인하세요.")
        selected_model = next((model for model in list_models(self.sessions) if model.path == model_path), None)
        if mode == "full" and not model_ready(selected_model):
            raise AIVideoError("전체 AI 영상에 사용할 모델의 공식 입력 규격을 먼저 등록·확인하세요. 계정 동작은 미검증입니다.")
        with self.sessions.begin() as session:
            self._locked(session)
            draft = session.get(ContentDraft, draft_id)
            if draft is None:
                raise AIVideoError("저장된 대본을 찾지 못했습니다.", 404)
            self._require_news_review(draft)
            if not allowed_duration(duration, frozen(draft.sources).enabled):
                raise AIVideoError("15~35초는 숏폼 강조 대본을 선택하세요.")
            try:
                times = self.video.timings(draft.content, duration, trend=(draft.sources or {}).get('origin') == 'original_trend_story')
            except (VideoError, ValueError):
                raise AIVideoError("대본 장면을 영상 시간으로 나누지 못했습니다. 대본을 확인하세요.") from None
            owner = full_job(session, draft_id)
            if owner:
                if (production_job_id is not None and production_job_id != owner.id
                        or owner.duration != duration
                        or owner.current_stage != "render" or owner.status not in {"running", "waiting_review"}
                        or owner.cancel_requested):
                    raise AIVideoError("원래 작업의 대본 확인·자동 검사와 현재 단계를 먼저 확인하세요.", 409)
                old = session.scalar(select(AutopilotArtifact).where(AutopilotArtifact.job_id == owner.id,
                                                                    AutopilotArtifact.kind == "ai_plan_id"))
                if old:
                    return int(old.reference)  # Restart/navigation never creates another plan or paid request.
            elif production_job_id:
                raise AIVideoError("영상 제작 작업과 대본의 연결을 확인할 수 없습니다.", 409)
            else:
                run = session.get(IntelligenceRun, draft.run_id)
                context = (run.options or {}).get("production_context", {}) if run and isinstance(run.options, dict) else {}
                if isinstance(context, dict) and context.get("production_options_version") == 2 and context.get("initial_video") == "higgsfield":
                    raise AIVideoError("모든 장면 AI 영상은 서버에 저장된 제작 작업에서 시작하세요.", 409)
            contract = None
            if mode == "full":
                from newsflow.intelligence.service import IntelligenceError
                try:
                    from newsflow.trend.storage import verified_plan
                    trend_plan = verified_plan(session, draft)
                    production = draft_choices(self.sessions, draft, external_consent=external_tts_consent)
                    if production["script_review"] is False and trend_plan is None:
                        if production.get("version") == 2:
                            check_draft(self.sessions, draft, production, self.root)
                        else:
                            from newsflow.intelligence.service import IntelligenceService
                            checker = IntelligenceService(self.sessions)
                            checker.validate(draft.content, duration)
                            checker.check_news_usage(draft.content, draft.sources)
                            checker.check_copy(draft.content, draft.sources)
                            checker._check_stored_secret(draft.content)
                            notes = checker._review_notes(draft.content, draft.sources, duration)
                            if (any(note.get("level") != "info" for note in notes)
                                    or not draft.sources.get("articles")
                                    or any(not a.get("sources") for a in draft.sources["articles"])):
                                raise ValueError("Automatic checks require review")
                    if any((end-start)/1000 > max(selected_model.durations) for start, end in times):
                        raise ValueError("scene duration")
                    lengths = [clip_seconds((end-start)/1000, selected_model.durations) for start, end in times]
                    if trend_plan is not None:
                        if trend_plan['duration'] != duration or len(trend_plan['scenes']) != len(times):
                            raise ValueError('trend plan')
                        prompts = [check_prompt(scene['prompt']) for scene in trend_plan['scenes']]
                    else:
                        prompts = [scene_prompt(draft.content["title"], scene["caption"], index,
                                                material=scene.get("material", ""), narration=scene.get("narration", ""))
                                   for index, scene in enumerate(draft.content["scenes"])]
                except (ValueError, AutopilotError, IntelligenceError):
                    raise AIVideoError("장면 길이·프롬프트·음성 동의를 확인하세요. 긴 장면은 대본에서 나눈 뒤 계획하세요.") from None
                contract = {"version": 1, "mode": "full", "accounting": "reported_usage",
                            "production": production,
                            "speech": production.get("speech") or speech_snapshot(self.sessions),
                            "style": trend_plan['visual_style'] if trend_plan is not None else COMMON_STYLE,
                            "origin": 'original_trend_story' if trend_plan is not None else 'news',
                            "model": {"path": selected_model.path, "resolution": selected_model.resolution,
                                      "durations": list(selected_model.durations)}}
            plan = AIVideoPlan(
                draft_id=draft.id, draft_revision=draft.revision, duration=duration, provider=self.provider_name(),
                status="draft", currency=read_settings(self.sessions).currency,
                message="장면별로 카드·로컬 이미지·AI 생성 중 하나를 고르세요. 기본은 카드(외부 호출 없음)입니다.",
            )
            session.add(plan)
            session.flush()
            if contract:
                write_contract(session, plan.id, contract)
                plan.message = "전체 AI 장면 계획 · 선택한 음성·모델 고정 · 생성·관계 검토·합성 승인은 별도입니다."
            for index, ((start, end), scene) in enumerate(zip(times, draft.content["scenes"])):
                session.add(AIVideoScene(
                    plan_id=plan.id, position=index, start_ms=start, end_ms=end, narration=scene["narration"],
                    caption=scene["caption"], source="generated" if contract or owner or (index == 0 and frozen(draft.sources).enabled and frozen(draft.sources).hook) else "card",
                    prompt=prompts[index] if contract else (
                        scene_prompt(draft.content["title"], scene["caption"], index,
                                            material=scene.get("material", ""), narration=scene.get("narration", "")) if owner or (index == 0 and (draft.sources or {}).get("origin") != "original_trend_story") else DEFAULT_PROMPT),
                    status="planned",
                    model_path=selected_model.path if contract else "",
                    clip_seconds=lengths[index] if contract else None, estimated_cost="0" if contract else None,
                ))
            if owner:
                from copy import deepcopy

                policy = {"mode": "all_higgsfield", "accounting": "reported_usage", "style": COMMON_STYLE,
                          "job_id": owner.id,
                          "options": deepcopy(owner.stage_results["request"]["production_options"]),
                          "source": {key: owner.stage_results["request"].get(key) for key in
                                     ("ai_model", "analysis_provider", "script_provider", "news_method", "acquisition_policy")},
                          "created_at": utcnow().isoformat(), "generation_approvals": []}
                write_policy(session, owner, plan.id, policy)
                session.add(AutopilotArtifact(job_id=owner.id, kind="ai_plan_id", reference=str(plan.id)))
                plan.message = "모든 시각 장면을 AI 생성 클립으로 제작합니다. 모델·프롬프트 확인과 별도 유료 생성 승인이 필요합니다."
            return plan.id

    def fork_edited_script(self, plan_id: int, revision: int) -> int:
        """Copy intact clips into a new plan for a saved, retimed-identical script."""
        from copy import deepcopy

        with self.sessions.begin() as session:
            self._locked(session)
            original = self._plan(session, plan_id, revision)
            contract = read_contract(session, plan_id)
            if not contract or plan_policy(session, plan_id):
                raise AIVideoError('이 영상은 기존 장면 재합성을 지원하지 않습니다.', 409)
            draft = session.get(ContentDraft, original.draft_id)
            if draft is None or draft.revision == original.draft_revision:
                raise AIVideoError('수정해 저장한 대본을 확인하세요.', 409)
            scenes = self._scenes(session, plan_id)
            try:
                times = self.video.timings(draft.content, original.duration, trend=(draft.sources or {}).get('origin') == 'original_trend_story')
            except (VideoError, ValueError):
                times = []
            if not scenes or len(times) != len(scenes) or len(draft.content.get('scenes', [])) != len(scenes) or any(
                (s.start_ms, s.end_ms) != tuple(t) for s, t in zip(scenes, times, strict=True)
            ):
                raise AIVideoError('장면 수 또는 길이가 바뀌어 기존 영상을 재사용할 수 없습니다.', 409)
            for scene in scenes:
                digest = (scene.clip_meta or {}).get('sha256')
                if (scene.source != 'generated' or scene.status != 'ready' or not scene.clip_name
                        or not digest or self._digest(scene.clip_name) != digest):
                    raise AIVideoError('기존 장면 파일을 확인할 수 없습니다.', 409)
            contract = deepcopy(contract)
            contract.pop('auto_preview', None)
            new = AIVideoPlan(draft_id=draft.id, draft_revision=draft.revision, duration=original.duration,
                              provider=original.provider, currency=original.currency, status='review',
                              message='기존 장면을 보존하고 저장된 대본으로 재합성 준비')
            session.add(new)
            session.flush()
            write_contract(session, new.id, contract)
            for old, content in zip(scenes, draft.content['scenes'], strict=True):
                meta = deepcopy(old.clip_meta)
                meta['reused_from_scene_id'] = old.id
                session.add(AIVideoScene(plan_id=new.id, position=old.position, start_ms=old.start_ms,
                    end_ms=old.end_ms, narration=content['narration'], caption=content['caption'],
                    source=old.source, material=old.material, prompt=old.prompt, model_path=old.model_path,
                    clip_seconds=old.clip_seconds, estimated_cost=old.estimated_cost, status='ready',
                    clip_name=old.clip_name, clip_meta=meta, reviewed=False,
                    message='기존 영상 장면을 재사용합니다.'))
            return new.id

    def fork_scene(self, plan_id: int, revision: int, position: int) -> int:
        """Make a new, unsubmitted plan for one scene; leave every prior result intact."""
        from copy import deepcopy

        with self.sessions.begin() as session:
            self._locked(session)
            original = self._plan(session, plan_id, revision)
            contract = read_contract(session, plan_id)
            if contract:
                contract.pop('auto_preview', None)
            if not contract or plan_policy(session, plan_id):
                raise AIVideoError('이 작업은 개별 장면 재생성을 지원하지 않습니다.', 409)
            if self.provider_name() != original.provider:
                raise AIVideoError('기존 영상의 공급사 설정을 확인하세요.', 409)
            draft = session.get(ContentDraft, original.draft_id)
            if not draft or draft.revision != original.draft_revision:
                raise AIVideoError(DRAFT_CHANGED, 409)
            scenes = self._scenes(session, plan_id)
            if not scenes or position not in {s.position for s in scenes}:
                raise AIVideoError('다시 만들 장면을 확인하세요.')
            for scene in scenes:
                meta = scene.clip_meta or {}
                if (scene.source != 'generated' or scene.status != 'ready' or not scene.clip_name
                        or not meta.get('sha256') or self._digest(scene.clip_name) != meta['sha256']):
                    raise AIVideoError('모든 원본 장면의 생성과 파일 확인을 먼저 완료하세요.', 409)
            target = next(s for s in scenes if s.position == position)
            replacement_prompt = check_prompt(target.prompt[:480].rstrip() +
                ' Create a fresh variation of this same scene with stable objects and natural motion.')
            model = next((m for m in list_models(self.sessions) if m.path == target.model_path), None)
            if not model_ready(model):
                raise AIVideoError('저장된 영상 모델의 설정을 확인하세요.', 409)
            new = AIVideoPlan(draft_id=original.draft_id, draft_revision=original.draft_revision,
                              duration=original.duration, provider=original.provider, currency=original.currency,
                              status='draft', message='선택 장면만 새 견적 준비 · 기존 장면 보존')
            session.add(new)
            session.flush()
            write_contract(session, new.id, deepcopy(contract))
            for old in scenes:
                chosen = old.position == position
                meta = deepcopy(old.clip_meta) if not chosen else None
                if meta is not None:
                    meta['reused_from_scene_id'] = old.id
                session.add(AIVideoScene(
                    plan_id=new.id, position=old.position, start_ms=old.start_ms, end_ms=old.end_ms,
                    narration=old.narration, caption=old.caption, source=old.source, material=old.material,
                    prompt=replacement_prompt if chosen else old.prompt, model_path=old.model_path,
                    clip_seconds=old.clip_seconds, estimated_cost='0' if chosen else old.estimated_cost,
                    status='planned' if chosen else 'ready', clip_name=None if chosen else old.clip_name,
                    clip_meta=meta, reviewed=False if chosen else old.reviewed,
                    message='새 견적을 확인하세요.' if chosen else '기존 장면을 재사용합니다.'))
            return new.id

    def check_full_plan(self, session: Session, plan: AIVideoPlan, *, require_ready: bool = False) -> dict | None:
        try:
            policy = plan_policy(session, plan.id)
        except ValueError as exc:
            raise AIVideoError(str(exc), 409) from None
        if not policy:
            return None  # Never apply a new all-generated requirement to legacy mixed plans.
        job = session.get(AutopilotJob, policy["job_id"])
        draft = session.get(ContentDraft, plan.draft_id)
        scenes = self._scenes(session, plan.id)
        if not job or job.cancel_requested or job.status in {"cancelled", "interrupted"}:
            raise AIVideoError("원래 제작 작업이 취소·중단되어 새 생성이나 합성을 시작하지 않습니다.", 409)
        if plan.duration != job.duration or policy["options"] != job.stage_results.get("request", {}).get("production_options"):
            raise AIVideoError("영상 길이·음성·제작 설정이 원래 작업의 승인 범위와 다릅니다.", 409)
        if not draft or draft.revision != plan.draft_revision:
            raise AIVideoError(DRAFT_CHANGED, 409)
        from newsflow.intelligence.service import IntelligenceError

        try:
            check_draft(self.sessions, draft, policy["options"], self.root)
        except IntelligenceError:
            raise AIVideoError("대본 자동 검사에서 확인할 내용이 있습니다. 검토·수정 전에는 생성·합성하지 않습니다.", 409) from None
        times = self.video.timings(draft.content, plan.duration, trend=(draft.sources or {}).get('origin') == 'original_trend_story')
        if len(scenes) != len(times) or not scenes:
            raise AIVideoError("AI 영상은 도입·본문·마무리의 모든 장면이 필요합니다.", 409)
        for index, (scene, timing, text) in enumerate(zip(scenes, times, draft.content["scenes"], strict=True)):
            if (scene.position != index or scene.source != "generated" or scene.material
                    or (scene.start_ms, scene.end_ms) != tuple(timing)
                    or (scene.narration, scene.caption) != (text["narration"], text["caption"])):
                raise AIVideoError("모든 장면 AI 모드는 카드·정지 이미지·누락·다른 대본 장면으로 대신할 수 없습니다.", 409)
            if require_ready and (scene.status != "ready" or not scene.reviewed or not scene.clip_name
                                  or not (scene.clip_meta or {}).get("sha256")
                                  or self._digest(scene.clip_name) != scene.clip_meta["sha256"]):
                raise AIVideoError("AI 생성 장면의 수신·무결성·관계 검토를 모두 완료하세요.", 409)
        return policy

    def _plan(self, session: Session, plan_id: int, revision: int | None = None) -> AIVideoPlan:
        plan = session.get(AIVideoPlan, plan_id)
        if plan is None:
            raise AIVideoError("AI 영상 계획을 찾지 못했습니다.", 404)
        if revision is not None and plan.revision != revision:
            raise AIVideoError("다른 화면에서 계획이 바뀌었습니다. 새로고침 후 다시 저장하세요.", 409)
        return plan

    def _scenes(self, session: Session, plan_id: int) -> list[AIVideoScene]:
        return list(session.scalars(
            select(AIVideoScene).where(AIVideoScene.plan_id == plan_id).order_by(AIVideoScene.position)))

    @staticmethod
    def _locked(session: Session) -> None:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")

    def update_scenes(self, plan_id: int, revision: int, edits: list[dict], asset_permission: bool = False) -> None:
        """Change source, local image, prompt and model per scene; resets a clip that no longer matches."""
        models = {m.path: m for m in list_models(self.sessions)}
        if any(edit.get("source") == "local" for edit in edits) and not asset_permission:
            raise AIVideoError("로컬 이미지를 쓰려면 소재 이용 권한을 확인하세요.")
        secrets = self._secrets()
        if any(self._has_secret(str(edit.get("prompt") or ""), secrets) for edit in edits):
            raise AIVideoError("프롬프트에 비밀정보가 포함되어 저장할 수 없습니다.")
        with self.sessions.begin() as session:
            self._locked(session)
            plan = self._plan(session, plan_id, revision)
            self._reopen_compose(session, plan)
            full = self.check_full_plan(session, plan)
            contract = read_contract(session, plan_id)
            scenes = {s.position: s for s in self._scenes(session, plan_id)}
            for edit in edits:
                scene = scenes.get(edit.get("position"))
                if scene is None:
                    raise AIVideoError("장면 번호를 확인하세요.")
                source = edit.get("source", scene.source)
                if contract and (source != "generated" or edit.get("model_path", scene.model_path)
                                 != contract["model"]["path"]):
                    raise AIVideoError("전체 AI 영상의 장면·모델은 고정됩니다. 카드·다른 모델로 자동 대체하지 않습니다.")
                if full and source != "generated":
                    raise AIVideoError("모든 장면 AI 모드에서는 카드나 로컬 이미지로 대체할 수 없습니다.")
                if source not in SOURCES:
                    raise AIVideoError("장면 소재는 카드·로컬 이미지·AI 생성 중에서 고르세요.")
                material = (edit.get("material") or "").strip() if source == "local" else ""
                prompt = edit.get("prompt", scene.prompt)
                model_path = (edit.get("model_path") or "").strip() if source == "generated" else ""
                unchanged = (source, model_path) == (scene.source, scene.model_path) and same_prompt(prompt, scene.prompt)
                if scene.status in ACTIVE or scene.status == "unknown":
                    # A confirmed or possibly billed request keeps exactly what was reserved: no
                    # re-pricing, and no new prompt/model under the same Idempotency-Key.
                    if not unchanged:
                        if scene.status == "unknown":
                            raise AIVideoError(
                                f"장면 {scene.position + 1}은 결과 불명 상태입니다. 먼저 실패로 확정한 뒤 바꾸세요.", 409)
                        raise AIVideoError(f"장면 {scene.position + 1}은 생성 중이라 바꿀 수 없습니다. 끝난 뒤 다시 시도하세요.", 409)
                    continue
                paid = self.holds_paid_result(scene)
                if paid and unchanged:
                    continue  # keeps a paid clip as it is, even if its model is no longer usable
                if paid and not edit.get("discard"):
                    raise AIVideoError(
                        f"장면 {scene.position + 1}의 받아 둔 유료 AI 영상(또는 다시 받을 수 있는 결과)이 버려집니다. "
                        f"그 장면의 '{DISCARD_LABEL}'에 체크한 뒤 저장하세요.", 409)
                if source == "local":
                    try:
                        self.video.asset(material)
                    except VideoError:
                        raise AIVideoError(f"장면 {scene.position + 1}의 로컬 이미지를 assets 폴더에서 선택하세요.") from None
                if source == "generated":
                    try:
                        prompt = check_prompt(prompt)
                    except PromptPolicyError as exc:
                        raise AIVideoError(f"장면 {scene.position + 1}: {exc}") from None
                    model = models.get(model_path)
                    if model is None or not (model_ready(model) if contract else model.usable):
                        raise AIVideoError(f"장면 {scene.position + 1}의 모델을 공식 문서 확인·단가 입력이 끝난 목록에서 고르세요.")
                    seconds = clip_seconds((scene.end_ms - scene.start_ms) / 1000, model.durations)
                    estimate = "0" if contract else money(scene_cost(seconds, model.price_per_second))
                else:
                    prompt = scene.prompt if source != "generated" else prompt
                    seconds, estimate = 0, ""
                changed_generation = (source, prompt, model_path) != (scene.source, scene.prompt, scene.model_path)
                scene.source, scene.material, scene.prompt, scene.model_path = source, material, prompt, model_path
                scene.clip_seconds, scene.estimated_cost = seconds, estimate
                if changed_generation and scene.status not in ACTIVE and scene.status != "unknown":
                    # A clip generated for a different prompt/model no longer belongs to this scene.
                    scene.status, scene.clip_name, scene.clip_meta = "planned", None, None
                    scene.reviewed, scene.error_code, scene.message, scene.submit_key = False, None, "", None
                scene.updated_at = utcnow()
            plan.revision += 1
            plan.reviewed_at = None
            self._refresh(session, plan)

    def rebase(self, plan_id: int, revision: int) -> None:
        """Take a later edit of the script into the plan, keeping paid clips, when the scene timing is unchanged."""
        with self.sessions.begin() as session:
            self._locked(session)
            plan = self._plan(session, plan_id, revision)
            self._reopen_compose(session, plan)
            draft = session.get(ContentDraft, plan.draft_id)
            if draft is None:
                raise AIVideoError("저장된 대본을 찾지 못했습니다.", 404)
            if draft.revision == plan.draft_revision:
                raise AIVideoError("이미 최신 대본을 쓰고 있습니다.", 409)
            try:
                times = self.video.timings(draft.content, plan.duration, trend=(draft.sources or {}).get('origin') == 'original_trend_story')
            except (VideoError, ValueError):
                times = []
            scenes = self._scenes(session, plan_id)
            if len(times) != len(scenes) or any((s.start_ms, s.end_ms) != tuple(t) for s, t in zip(scenes, times)):
                raise AIVideoError("대본의 장면 수나 장면 시간이 바뀌어 이 계획에 반영할 수 없습니다. 새 계획을 만드세요.", 409)
            for scene, content in zip(scenes, draft.content["scenes"]):
                scene.narration, scene.caption = content["narration"], content["caption"]
                scene.reviewed, scene.updated_at = False, utcnow()  # captions changed: review again
            plan.draft_revision = draft.revision
            plan.reviewed_at = None
            plan.revision += 1
            self._refresh(session, plan)

    def resolve_unknown(self, plan_id: int, revision: int, position: int) -> None:
        """The user checked the provider dashboard; the unknown request is closed as failed (cost stays counted)."""
        with self.sessions.begin() as session:
            self._locked(session)
            plan = self._plan(session, plan_id, revision)
            scene = next((s for s in self._scenes(session, plan_id) if s.position == position), None)
            if scene is None or scene.status != "unknown":
                raise AIVideoError("결과 불명 상태인 장면만 실패로 확정할 수 있습니다.", 409)
            scene.status, scene.error_code = "failed", "video_ai_unknown_submit"
            scene.message = "사용자가 결과 불명 요청을 실패로 확정했습니다. 예상 비용은 이번 달 사용량에 남습니다."
            scene.finished_at = scene.updated_at = utcnow()
            plan.revision += 1
            self._refresh(session, plan)

    # ------------------------------------------------------------------ estimate and confirmation

    @staticmethod
    def _quote(scene: AIVideoScene, models: dict[str, ModelEntry], reported: bool = False) -> tuple[int, str] | None:
        """Clip seconds and cost at the model's CURRENT confirmed price and lengths (None: not usable)."""
        model = models.get(scene.model_path)
        if model is None or not model.usable or (reported and not model_ready(model)):
            return None
        seconds = clip_seconds((scene.end_ms - scene.start_ms) / 1000, model.durations)
        return seconds, money(scene_cost(seconds, model.price_per_second))

    def _reported(self, plan_id, session=None):
        if session is not None:
            return bool(read_contract(session, plan_id) or
                        (plan_policy(session, plan_id) or {}).get("accounting") == "reported_usage")
        with self.sessions() as current:
            return self._reported(plan_id, current)

    @staticmethod
    def _model_matches(contract, models):
        if not contract:
            return True
        snapshot = contract["model"]
        model = models.get(snapshot["path"])
        return (model_ready(model) and model.resolution == snapshot["resolution"]
                and list(model.durations) == snapshot["durations"])

    @staticmethod
    def _refetchable(scene: AIVideoScene) -> bool:
        meta = scene.clip_meta or {}
        return (scene.status == "failed" and scene.error_code in REFETCHABLE and bool(scene.request_id)
                and int(meta.get("refetches", 0)) < MAX_REFETCHES and not meta.get("result_gone"))

    @staticmethod
    def _unreadable_clip(scene: AIVideoScene) -> bool:
        meta = scene.clip_meta or {}
        return (scene.source == "generated" and scene.status == "ready" and bool(scene.request_id)
                and bool(meta.get("unreadable")) and not meta.get("result_gone")
                and int(meta.get("refetches", 0)) < MAX_REFETCHES)

    @classmethod
    def can_refetch(cls, scene: AIVideoScene) -> bool:
        """'결과 다시 받기' is offered: a closed, fetchable result, or a ready clip that stayed unreadable."""
        return cls._refetchable(scene) or cls._unreadable_clip(scene)

    @classmethod
    def holds_paid_result(cls, scene: AIVideoScene) -> bool:
        """A generated scene whose paid result is in hand (ready) or can still be fetched again."""
        return scene.source == "generated" and (scene.status == "ready" or cls._refetchable(scene))

    def _pending(self, scenes: list[AIVideoScene]) -> list[AIVideoScene]:
        # A completed (paid) result that can still be fetched again is never re-bought by a new
        # batch: the user uses '결과 다시 받기' or changes the prompt to generate something else.
        return [s for s in scenes if s.source == "generated" and s.status in RETRYABLE_END and not self._refetchable(s)]

    def estimate(self, plan_id: int, *, cost_confirmation_only: bool = False) -> dict:
        reported = self._reported(plan_id)
        ready = self.readiness(reported=reported, cost_confirmed_flow=cost_confirmation_only)
        settings = ready["settings"]
        models = {m.path: m for m in list_models(self.sessions)}
        with self.sessions() as session:
            plan = self._plan(session, plan_id)
            scenes = self._scenes(session, plan_id)
            pending = self._pending(scenes)
            if reported:
                pending = [s for s in pending if s.attempt == 0]
            quotes = {s.id: self._quote(s, models, reported) for s in pending}
            lines = [{"position": s.position, "seconds": (quotes[s.id] or (s.clip_seconds, ""))[0], "model": s.model_path,
                      "cost": (quotes[s.id] or (0, ""))[1], "usable": quotes[s.id] is not None} for s in pending]
            total = sum((Decimal(q[1]) for q in quotes.values() if q), Decimal(0))
            spent = plan_spent(session, plan_id, settings.currency)  # never a sum of two currencies
            other_currency = plan_currency_mismatch(session, plan_id, settings.currency)
            draft = session.get(ContentDraft, plan.draft_id)
            problems = list(ready["reasons"])
            if reported and len({s.model_path for s in scenes}) != 1:
                problems.append("전체 AI 영상에는 한 가지 모델을 선택하세요. 다른 모델로 자동 전환하지 않습니다.")
            if reported and any(
                s.model_path in models and (s.end_ms-s.start_ms)/1000 > max(models[s.model_path].durations)
                for s in scenes
            ):
                problems.append("모델의 최대 클립 길이보다 긴 장면이 있습니다. 대본에서 장면을 나눈 뒤 계획하세요.")
            if not self._model_matches(read_contract(session, plan_id), models):
                problems.append("고정한 모델 규격이 변경되었습니다. 자동 전환하지 않습니다.")
            closed = self._compose_closed(session, plan)
            if draft is None or draft.revision != plan.draft_revision:
                problems.append(DRAFT_CHANGED_CLOSED if closed else DRAFT_CHANGED)
            elif not draft_is_real(session, draft):
                problems.append("체험(합성) 뉴스 대본은 외부 AI 영상 공급사로 보내지 않습니다.")
            refetchable = [s for s in scenes if s.source == "generated" and self._refetchable(s)]
            notices = [
                "장면 " + ", ".join(str(s.position + 1) for s in refetchable)
                + "은 '결과 다시 받기'로 추가 비용 없이 받을 수 있어 새 유료 생성에 넣지 않습니다. "
                f"다시 생성하려면 그 장면의 '{DISCARD_LABEL}'에 체크하고 프롬프트나 모델을 바꾸세요."
            ] if refetchable else []
            # _pending already leaves out failed scenes that can still be fetched again.
            exhausted = [s for s in pending if s.status == "failed" and s.request_id and s.error_code in REFETCHABLE
                         and int((s.clip_meta or {}).get("refetches", 0)) >= MAX_REFETCHES
                         and not (s.clip_meta or {}).get("result_gone")]
            gone = [s for s in pending if s.status == "failed" and (s.clip_meta or {}).get("result_gone")]
            if gone:
                notices.append("장면 " + ", ".join(str(s.position + 1) for s in gone)
                               + "은 받아 둔 영상을 잃었고 공급사에도 결과가 더 없어 새 유료 생성에 포함됩니다(추가 비용).")
            if exhausted:
                notices.append(
                    "장면 " + ", ".join(str(s.position + 1) for s in exhausted)
                    + f"은 결과를 {MAX_REFETCHES}번 받지 못해 새 유료 생성에 포함됩니다(추가 비용).")
            if not pending:
                if closed:
                    problems.append(COMPOSE_CLOSED)
                elif any(s.source == "generated" for s in scenes):
                    problems.append("새로 생성할 AI 장면이 없습니다.")  # generating, done, unknown or refetchable
                else:
                    problems.append("생성할 AI 장면이 없습니다. 장면 소재를 'AI 생성'으로 바꾸세요.")
            if any(s.status == "unknown" for s in scenes):
                problems.append("결과 불명 장면을 먼저 실패로 확정하세요.")
            for scene in pending:
                if quotes[scene.id] is None:
                    problems.append(f"장면 {scene.position + 1}의 모델이 바뀌었거나 사용할 수 없습니다. 모델을 다시 고르세요.")
            if other_currency and CURRENCY_CHANGED not in problems:
                problems.append(CURRENCY_CHANGED)
            if pending and not problems and not cost_confirmation_only:
                try:
                    check_budget(session, settings, plan_id, total)
                except VideoSettingsError as exc:
                    problems.append(str(exc))
        return {
            "scenes": lines,
            "accounting": "quoted_execution" if reported else "legacy_estimate",
            "total": money(total), "currency": settings.currency, "plan_spent": money(spent),
            "job_limit": money(settings.job_limit), "limit_scope": "per_execution",
            "month_spent": money(ready["usage"]["spent"]), "remaining": None,
            "problems": problems, "notices": notices, "can_submit": not problems,
            "other_currency_spend": other_currency, "compose_closed": closed,
        }

    def confirm_generation(self, plan_id: int, revision: int, shown_total: str, confirmed: bool, *, cost_confirmation_only: bool = False) -> int:
        """Reserve the shown estimate and queue the generated scenes; the worker submits them."""
        if not confirmed:
            raise AIVideoError("예상 비용과 유료 생성을 확인한다는 항목에 체크하세요.")
        current = self.estimate(plan_id, cost_confirmation_only=cost_confirmation_only)
        reported = self._reported(plan_id)
        if not current["can_submit"]:
            raise AIVideoError(" ".join(current["problems"]))
        if shown_total != current["total"]:
            raise AIVideoError("표시된 예상 비용이 바뀌었습니다. 새로고침해 다시 확인하세요.", 409)
        provider = self.provider_name()
        secrets = self._secrets()
        with self.sessions.begin() as session:
            self._locked(session)
            settings = read_settings(self.sessions)  # read under the write lock
            plan = self._plan(session, plan_id, revision)
            draft = session.get(ContentDraft, plan.draft_id)
            if draft and draft.sources.get("curation_contract"):
                self._require_news_review(draft)
                if plan.draft_revision != draft.revision:
                    raise AIVideoError("대본이 변경됐습니다. 현재 대본으로 영상 계획을 다시 만드세요.", 409)
            self._reopen_compose(session, plan)
            policy = self.check_full_plan(session, plan)
            pending = self._pending(self._scenes(session, plan_id))
            if reported:
                pending = [s for s in pending if s.attempt == 0]
            models = {m.path: m for m in list_models(self.sessions)}  # read under the write lock
            # The newest attempt that left this app: a resend cancelled before sending (not_sent) is skipped,
            # so an identical request after an unknown outcome keeps its key however often it was re-confirmed.
            previous = {s.id: session.scalar(
                select(VideoAIUsage).where(VideoAIUsage.scene_id == s.id, VideoAIUsage.status != "not_sent")
                .order_by(VideoAIUsage.attempt.desc()).limit(1)) for s in pending}
            # The attempt the current submit_key was made for (sent or not: a 429 answer counts as sent).
            holders = {s.id: session.scalar(select(VideoAIUsage).where(
                VideoAIUsage.scene_id == s.id, VideoAIUsage.attempt == s.attempt)) for s in pending}
            for scene in pending:
                quote = self._quote(scene, models, reported)
                if quote is None:
                    raise AIVideoError(f"장면 {scene.position + 1}의 모델이 바뀌었거나 사용할 수 없습니다. 모델을 다시 고르세요.", 409)
                # The reservation, the limit check and the request all use today's confirmed price.
                scene.clip_seconds, scene.estimated_cost = quote
            batch = sum((Decimal(s.estimated_cost or "0") for s in pending), Decimal(0))
            if not pending or money(batch) != shown_total:
                raise AIVideoError("표시된 예상 비용이 바뀌었습니다. 새로고침해 다시 확인하세요.", 409)
            for scene in pending:
                if self._has_secret(scene.prompt, secrets):
                    raise AIVideoError("프롬프트에 비밀정보가 포함되어 보낼 수 없습니다.")
            try:
                if cost_confirmation_only:
                    if plan_currency_mismatch(session, plan_id, settings.currency): raise VideoSettingsError(CURRENCY_CHANGED)
                    if not batch.is_finite() or batch <= 0: raise VideoSettingsError("이번 영상 요청의 견적을 먼저 확인하세요.")
                else:
                    check_budget(session, settings, plan_id, batch)
            except VideoSettingsError as exc:
                raise AIVideoError(str(exc)) from None
            now = utcnow()
            if cost_confirmation_only:
                from newsflow.db.models import AppSetting
                key = _cost_confirmation_key(plan_id, now)
                session.add(AppSetting(key=key, value=json.dumps({"total":shown_total,"currency":settings.currency,"revision":revision})))
            if policy:
                policy["generation_approvals"].append({"approved_at": now.isoformat(), "revision": revision,
                    "shown_total": shown_total, "currency": settings.currency,
                    "scenes": [{"position": scene.position, "prompt": scene.prompt, "model": scene.model_path,
                                "seconds": scene.clip_seconds, "resolution": models[scene.model_path].resolution}
                               for scene in pending]})
                write_policy(session, session.get(AutopilotJob, policy["job_id"]), plan.id, policy)
            for scene in pending:
                # A resend after an unknown outcome keeps its key only for the identical request, so a
                # provider that honours Idempotency-Key answers with the first request instead of
                # billing a second one; any difference (model, seconds, resolution) gets a new key.
                last, holder = previous[scene.id], holders[scene.id]
                resolution = models[scene.model_path].resolution
                same = bool(scene.submit_key) and all(
                    row is not None and (row.model_path, row.seconds) == (scene.model_path, scene.clip_seconds)
                    and self._same_resolution(session, row, resolution) for row in (last, holder)
                ) and last.status == "unknown"
                if not same:
                    # A key only ever names one request body: it is carried on only when both the unknown
                    # attempt and the attempt the key was made for match this request exactly (a changed
                    # prompt clears submit_key in update_scenes). Otherwise the resend gets a new key.
                    scene.submit_key = uuid.uuid4().hex
                scene.attempt += 1
                scene.status, scene.request_id, scene.error_code = "waiting", None, None
                scene.message, scene.clip_name, scene.clip_meta, scene.reviewed = "제출 대기 중", None, None, False
                scene.submitted_at = scene.finished_at = None
                scene.updated_at = now
                session.add(VideoAIUsage(
                    plan_id=plan_id, scene_id=scene.id, attempt=scene.attempt, provider=provider,
                    model_path=scene.model_path, seconds=scene.clip_seconds, estimated_cost=scene.estimated_cost,
                    resolution=resolution, approval=settings.approved_at or "", currency=settings.currency,
                    status="reserved", created_at=now, updated_at=now,
                ))
            if reported and read_contract(session, plan_id):
                from newsflow.db.models import AppSetting
                contract = read_contract(session, plan_id)
                contract["script_review_confirmed_at"] = now.isoformat() if contract["production"]["script_review"] else None
                contract["confirmed_draft_revision"] = plan.draft_revision
                session.get(AppSetting, f"ai_plan_contract:{plan_id}").value = json.dumps(contract, ensure_ascii=False)
            plan.confirmed_at, plan.currency = now, settings.currency
            plan.revision += 1
            plan.reviewed_at = None
            plan.message = f"유료 생성 {len(pending)}개 장면 확인됨 · 예상 {money(batch)} {settings.currency}"
            if reported:
                plan.message = f"전체 AI 장면 {len(pending)}개 생성 승인됨 · 실제 사용량·청구액 미확인"
            self._refresh(session, plan)
            count = len(pending)
        self.wake()
        return count

    @staticmethod
    def _execution_spent(session, plan_id, approved_at):
        """Only the batch reserved in one explicit confirmation, never older attempts."""
        from .settings import COUNTED
        return sum((Decimal(row.estimated_cost) for row in session.scalars(select(VideoAIUsage).where(
            VideoAIUsage.plan_id == plan_id, VideoAIUsage.created_at == approved_at,
            VideoAIUsage.status.in_(COUNTED)))), Decimal(0))

    def confirm_automatic_preview(self, plan_id: int, revision: int, shown_total: str, confirmed: bool, *, cost_confirmation_only: bool = False) -> int:
        """Record one plan-specific authorization, then use the existing cost gate once."""
        if confirmed is not True:
            raise AIVideoError("예상 비용과 자동 미리보기 제작 동의가 필요합니다.")
        from newsflow.db.models import AppSetting
        with self.sessions.begin() as session:
            self._locked(session)
            plan = self._plan(session, plan_id, revision)
            contract = read_contract(session, plan_id)
            if not contract or plan_policy(session, plan_id) or plan.confirmed_at or contract.get('auto_preview'):
                raise AIVideoError("이 계획은 자동 제작을 새로 승인할 수 없습니다.", 409)
            contract['auto_preview'] = {'state': 'armed', 'quoted_total': shown_total, 'version': 1}
            session.get(AppSetting, f'ai_plan_contract:{plan_id}').value = json.dumps(contract, ensure_ascii=False)
        try:
            count = self.confirm_generation(plan_id, revision, shown_total, True, cost_confirmation_only=cost_confirmation_only)
        except Exception:
            with self.sessions.begin() as session:
                row = session.get(AppSetting, f'ai_plan_contract:{plan_id}')
                contract = json.loads(row.value)
                contract['auto_preview']['state'] = 'blocked'
                row.value = json.dumps(contract, ensure_ascii=False)
            raise
        self._advance_automatic_preview(plan_id)
        return count

    def _advance_automatic_preview(self, plan_id: int) -> None:
        """Claim a ready preview once. A crash or failure never silently retries TTS."""
        from newsflow.db.models import AppSetting
        with self.sessions.begin() as session:
            self._locked(session)
            plan = session.get(AIVideoPlan, plan_id)
            contract = read_contract(session, plan_id)
            if not plan or not contract or (contract.get('auto_preview') or {}).get('state') != 'armed':
                return
            scenes = self._scenes(session, plan_id)
            if (not plan.confirmed_at or plan.render_job_id is not None or plan.status == 'composing'
                    or not scenes or any(s.source != 'generated' or s.status != 'ready' for s in scenes)):
                return
            contract['auto_preview']['state'] = 'claimed'
            session.get(AppSetting, f'ai_plan_contract:{plan_id}').value = json.dumps(contract, ensure_ascii=False)
            revision = plan.revision
        try:
            self.compose_automatic_preview(plan_id, revision, True)
        except Exception:
            with self.sessions.begin() as session:
                row = session.get(AppSetting, f'ai_plan_contract:{plan_id}')
                contract = json.loads(row.value)
                contract['auto_preview']['state'] = 'blocked'
                row.value = json.dumps(contract, ensure_ascii=False)
                plan = session.get(AIVideoPlan, plan_id)
                if plan:
                    plan.message = '자동 합성을 시작하지 못했습니다. 기존 장면을 보관했으며 자동 재시도하지 않습니다.'
            return
        with self.sessions.begin() as session:
            row = session.get(AppSetting, f'ai_plan_contract:{plan_id}')
            contract = json.loads(row.value)
            contract['auto_preview']['state'] = 'started'
            row.value = json.dumps(contract, ensure_ascii=False)

    @staticmethod
    def _same_resolution(session: Session, last: VideoAIUsage, resolution: str) -> bool:
        if last.resolution:
            return last.resolution == resolution
        # Rows from before 0011 have resolution '': that build sent the model's resolution at the time,
        # which is known only while the model has not been saved again since that reservation.
        confirmed = session.scalar(select(VideoAIModel.confirmed_at).where(
            VideoAIModel.path == last.model_path, VideoAIModel.provider == "higgsfield"))
        return confirmed is not None and last.created_at is not None and _as_utc(confirmed) <= _as_utc(last.created_at)

    def _secrets(self) -> list[str]:
        """The configured key, and each half of a KEY_ID:KEY_SECRET pair, for prompt scanning."""
        try:
            key = (self.keys.key() or "").strip()
        except Exception:  # noqa: BLE001 - an unreadable key is simply not a secret to scan for
            return []
        values = {key, *(part for part in key.split(":") if len(part) >= 8)} if key else set()
        return sorted(v for v in values if v)

    def _has_secret(self, text: str, secrets: list[str]) -> bool:
        folded = (text or "").casefold()
        return any(secret.casefold() in folded for secret in secrets)

    # ------------------------------------------------------------------ review and composition

    @staticmethod
    def _reopen_compose(session: Session, plan: AIVideoPlan) -> None:
        """A failed or interrupted composition frees the plan again; a running or finished one does not."""
        if plan.render_job_id is None:
            return
        job = session.get(RenderJob, plan.render_job_id)
        if job is not None and job.status not in COMPOSE_OPEN:
            raise AIVideoError("최종 합성을 시작한 계획은 바꿀 수 없습니다. 새 계획을 만드세요.", 409)
        plan.render_job_id, plan.approved_at = None, None

    def sync(self) -> None:
        """Bring 'composing' plans up to date once their render job has ended (read paths call this)."""
        with self.sessions.begin() as session:
            plans = list(session.scalars(select(AIVideoPlan).where(
                AIVideoPlan.status == "composing", AIVideoPlan.render_job_id.is_not(None))))
            for plan in plans:
                job = session.get(RenderJob, plan.render_job_id)
                if job is None or job.status != "running":
                    self._refresh(session, plan)
        callback = getattr(self, "on_complete", None)
        if callback:
            with self.sessions() as session:
                completed = list(session.scalars(select(AIVideoPlan.id).where(AIVideoPlan.status == "composed")))
            for plan_id in completed:
                callback(plan_id)

    def refetch(self, plan_id: int, revision: int, position: int) -> None:
        """Download a completed clip again (no new paid request): the status is re-checked for a fresh URL.

        Also for a ready clip that was unreadable at approval: it is looked at again first, and while it is
        still unreadable the reviewed file stays referenced and is restored if no new file arrives.
        """
        provider = self.provider()
        if provider is None:
            raise AIVideoError(
                "AI 영상 공급사가 '사용 안 함'이라 결과를 다시 받을 수 없습니다. AI 영상 설정에서 공급사를 다시 켠 뒤 "
                "다시 시도하세요.", 409)
        with self.sessions() as session:
            scene = next((s for s in self._scenes(session, plan_id) if s.position == position), None)
            state = self._clip_state(scene.clip_name, (scene.clip_meta or {}).get("sha256")) \
                if scene is not None and self._unreadable_clip(scene) else None
        readable_again = needs_review = False
        with self.sessions.begin() as session:
            self._locked(session)
            plan = self._plan(session, plan_id, revision)
            if plan.render_job_id is not None:
                self._reopen_compose(session, plan)
            scene = next((s for s in self._scenes(session, plan_id) if s.position == position), None)
            unreadable = scene is not None and self._unreadable_clip(scene)
            if scene is None or not unreadable and (
                    scene.status != "failed" or scene.error_code not in REFETCHABLE or not scene.request_id
                    or (scene.clip_meta or {}).get("result_gone")):
                raise AIVideoError("완료 후 내려받기·검증에 실패한 장면만 결과를 다시 받을 수 있습니다.", 409)
            meta = {k: v for k, v in (scene.clip_meta or {}).items() if k not in ("unreadable", "restore")}
            if unreadable and state == "ok":
                scene.clip_meta = meta  # readable again: nothing to fetch, the reviewed clip stays as it is
                scene.message = READY_MESSAGE  # the refetch/disk guidance no longer applies
                readable_again = True
                needs_review = not scene.reviewed or plan.reviewed_at is None
            else:
                if int(meta.get("refetches", 0)) >= MAX_REFETCHES:
                    raise AIVideoError(f"결과 다시 받기는 {MAX_REFETCHES}번까지입니다. 카드로 바꾸거나 다시 생성하세요.", 409)
                if unreadable:
                    if state == "lost":
                        scene.clip_name = None  # gone or changed after all: the usual refetch
                    else:
                        meta["restore"] = {"clip_name": scene.clip_name,
                                           "clip_meta": {k: v for k, v in meta.items() if k != "refetch_pending"}}
                    scene.reviewed, plan.reviewed_at = False, None
                # Counted only when the provider answers 'completed' and a download is attempted.
                meta["refetch_pending"] = True
                scene.clip_meta = meta
                scene.status, scene.error_code = "in_progress", None
                scene.message = "완료된 결과를 다시 확인해 내려받습니다(추가 생성 요청 없음)."
                scene.submitted_at = scene.updated_at = utcnow()
                scene.finished_at = None
                plan.revision += 1
                self._refresh(session, plan)
        if readable_again:
            step = ("관계 검토에서 이 장면을 확인(체크)해 저장한 뒤 최종 합성 승인을 누르세요." if needs_review
                    else "최종 합성 승인을 다시 누르세요.")
            raise AIVideoError(f"장면 {position + 1}의 생성 영상 파일을 다시 읽을 수 있어 새로 받지 않았습니다. {step}", 409)
        self.wake()

    def review(self, plan_id: int, revision: int, positions: set[int], statement: bool) -> None:
        with self.sessions.begin() as session:
            self._locked(session)
            plan = self._plan(session, plan_id, revision)
            self._reopen_compose(session, plan)
            scenes = self._scenes(session, plan_id)
            if read_contract(session, plan_id) and not all(s.source == "generated" for s in scenes):
                raise AIVideoError("전체 AI 영상은 모든 장면의 AI 클립이 필요합니다. 카드로 대체하지 않습니다.")
            generated = [s for s in scenes if s.source == "generated"]
            for scene in generated:
                scene.reviewed = scene.status == "ready" and scene.position in positions
            all_reviewed = bool(generated) and all(s.reviewed for s in generated)
            plan.reviewed_at = utcnow() if statement and all_reviewed else None
            plan.revision += 1
            self._refresh(session, plan)

    def approve_compose(self, plan_id: int, revision: int, approved: bool) -> int:
        """Start the existing FFmpeg renderer with the plan's cards, local images and validated clips."""
        if not approved:
            raise AIVideoError("최종 합성을 승인한다는 항목에 체크하세요.")
        self._release_broken_clips(plan_id, revision)
        paused = self.provider() is None  # status checks stop while the provider is off (no network here)
        with self.sessions.begin() as session:
            self._locked(session)
            plan = self._plan(session, plan_id, revision)
            self._compose_open(session, plan)
            policy = self.check_full_plan(session, plan, require_ready=True)
            if policy and (paused or not read_settings(self.sessions).approved):
                raise AIVideoError("AI 영상 공급사 사용이 중지되어 합성을 시작하지 않습니다.", 409)
            plan.render_job_id = None  # retry after a failed or interrupted composition
            draft = session.get(ContentDraft, plan.draft_id)
            if draft is None or draft.revision != plan.draft_revision:
                raise AIVideoError(DRAFT_CHANGED, 409)
            scenes = self._scenes(session, plan_id)
            if self._reported(plan_id, session) and not all(s.source == "generated" for s in scenes):
                raise AIVideoError("전체 AI 영상의 모든 장면에 생성 클립이 필요합니다. 카드로 대체하지 않습니다.")
            for scene in scenes:
                if scene.source == "generated" and (scene.status != "ready" or not scene.reviewed or not scene.clip_name):
                    n = scene.position + 1
                    if scene.status == "ready" and scene.clip_name:
                        raise AIVideoError(f"장면 {n}의 AI 생성 영상을 관계 검토에서 확인(체크)한 뒤 다시 승인하세요.")
                    if self.can_refetch(scene):
                        raise AIVideoError(
                            f"장면 {n}의 AI 생성 영상을 아직 받지 못했습니다. 그 장면의 '결과 다시 받기'(추가 생성 요청 없음)로 "
                            f"받거나, '{DISCARD_LABEL}'에 체크한 뒤 카드로 바꾸세요.")
                    if scene.status in ACTIVE and paused and scene.status != "waiting":
                        raise AIVideoError(f"장면 {n}" + PAUSED_REFUSAL)
                    if scene.status in ("waiting", "queued"):
                        raise AIVideoError(
                            f"장면 {n}의 AI 생성 영상을 아직 만들고 있습니다. 끝날 때까지 기다리거나 '생성 취소' 뒤 카드로 "
                            "바꾸세요.")
                    if scene.status in ACTIVE:
                        raise AIVideoError(f"장면 {n}의 AI 생성 영상을 공급사에서 만들고 있습니다. 끝날 때까지 기다리세요(취소할 수 없음).")
                    if scene.status == "unknown":
                        raise AIVideoError(
                            f"장면 {n}은 결과 불명 상태입니다. 공급사 대시보드를 확인해 '결과 불명을 실패로 확정'한 뒤 "
                            "카드로 바꾸거나 다시 생성하세요.")
                    raise AIVideoError(
                        f"장면 {n}의 AI 생성 영상이 없습니다. 카드로 바꾸거나, 예상 비용을 확인한 뒤 '유료 생성 요청'으로 "
                        "다시 생성하세요(추가 비용).")
            if any(s.source == "generated" for s in scenes) and plan.reviewed_at is None:
                raise AIVideoError("원본 뉴스와 AI 생성 장면의 관계 검토를 먼저 저장하세요.")
            specs = [
                {"material": s.material if s.source == "local" else "",
                 "clip": s.clip_name if s.source == "generated" else None,
                 "clip_format": (s.clip_meta or {}).get("format", "mov"),
                 "sha256": (s.clip_meta or {}).get("sha256") if s.source == "generated" else None}
                for s in scenes
            ]
            for scene, spec in zip(scenes, specs, strict=True):
                # The clip composed must be the clip the user reviewed.
                if spec["clip"] and (not spec["sha256"] or self._digest(spec["clip"]) != spec["sha256"]):
                    raise AIVideoError(
                        f"장면 {scene.position + 1}의 생성 영상 파일이 검토 후 바뀌었거나 없습니다. 다시 승인하면 다음 할 일을 "
                        "알려 드립니다.", 409)
                if spec["clip"] and (scene.clip_meta or {}).get("unreadable"):
                    # Readable again; result_gone stays: it records the provider's answer, not the file.
                    scene.clip_meta = {k: v for k, v in scene.clip_meta.items() if k != "unreadable"}
                    scene.message = READY_MESSAGE
            plan.approved_at = utcnow()
            plan.revision += 1
            plan.status = "composing"
            plan.message = "최종 합성 승인됨 · 기존 FFmpeg 제작 경로로 MP4를 만듭니다."
            draft_id, duration = plan.draft_id, plan.duration
        try:
            job_id = self.video.start_ai(plan_id, draft_id, duration, specs, self.clips)
        except Exception as exc:
            with self.sessions.begin() as session:
                plan = session.get(AIVideoPlan, plan_id)
                plan.approved_at = None
                self._refresh(session, plan)
                plan.message = "최종 합성을 시작하지 못했습니다. 제작 중인 영상이 끝난 뒤 다시 시도하세요."
            if isinstance(exc, (VideoError, TTSError)):
                raise AIVideoError(str(exc), 409 if "실행 중" in str(exc) else 422) from None
            raise
        with self.sessions.begin() as session:
            plan = session.get(AIVideoPlan, plan_id)
            plan.render_job_id = job_id
            self._refresh(session, plan)
        return job_id

    def compose_automatic_preview(self, plan_id: int, revision: int, authorized: bool) -> int:
        """Compose a checked local preview without recording a human scene review.

        This is deliberately limited to an explicitly authorized standalone full-AI
        plan. It does not create clips, change provider, publish, or mark content reviewed.
        """
        if authorized is not True:
            raise AIVideoError("자동 미리보기 제작 동의가 필요합니다.")
        self._release_broken_clips(plan_id, revision)
        with self.sessions.begin() as session:
            self._locked(session)
            plan = self._plan(session, plan_id, revision)
            self._compose_open(session, plan)
            if plan.status == 'composing' and plan.render_job_id is None:
                raise AIVideoError("이전 합성 요청 상태를 먼저 확인하세요. 음성을 다시 요청하지 않습니다.", 409)
            if plan.render_job_id is not None:
                raise AIVideoError("이 계획의 기존 합성 결과를 먼저 확인하세요.", 409)
            if not read_contract(session, plan_id) or plan_policy(session, plan_id):
                raise AIVideoError("독립 전체 AI 영상 계획만 자동 미리보기를 만들 수 있습니다.", 409)
            draft = session.get(ContentDraft, plan.draft_id)
            if draft is None or draft.revision != plan.draft_revision:
                raise AIVideoError(DRAFT_CHANGED, 409)
            scenes = self._scenes(session, plan_id)
            if not scenes or len(scenes) != len(draft.content.get('scenes', [])):
                raise AIVideoError("대본과 장면 개수가 일치하지 않습니다.", 409)
            specs = []
            for scene in scenes:
                digest = (scene.clip_meta or {}).get('sha256')
                if (scene.source != 'generated' or scene.status != 'ready' or not scene.clip_name
                        or not digest or self._digest(scene.clip_name) != digest
                        or (scene.clip_meta or {}).get('unreadable')):
                    raise AIVideoError(f"장면 {scene.position + 1}의 기존 영상 확인이 필요합니다.", 409)
                specs.append({'material': '', 'clip': scene.clip_name,
                              'clip_format': (scene.clip_meta or {}).get('format', 'mov'), 'sha256': digest})
            plan.approved_at = utcnow()
            plan.revision += 1
            plan.status = 'composing'
            plan.message = '자동 미리보기 합성 중 · 장면의 사람 검토는 별도입니다.'
            draft_id, duration = plan.draft_id, plan.duration
        try:
            job_id = self.video.start_ai(plan_id, draft_id, duration, specs, self.clips)
        except Exception as exc:
            with self.sessions.begin() as session:
                plan = session.get(AIVideoPlan, plan_id)
                plan.approved_at = None
                self._refresh(session, plan)
                plan.message = '자동 미리보기 합성을 시작하지 못했습니다.'
            if isinstance(exc, (VideoError, TTSError)):
                raise AIVideoError(str(exc), 409 if '실행 중' in str(exc) else 422) from None
            raise
        with self.sessions.begin() as session:
            plan = session.get(AIVideoPlan, plan_id)
            plan.render_job_id = job_id
            self._refresh(session, plan)
        return job_id

    @staticmethod
    def _compose_closed(session: Session, plan: AIVideoPlan) -> bool:
        """True while a composition runs or after it finished: the plan can no longer change."""
        if plan.render_job_id is None:
            return False
        job = session.get(RenderJob, plan.render_job_id)
        return job is not None and job.status not in COMPOSE_OPEN

    @staticmethod
    def _compose_open(session: Session, plan: AIVideoPlan) -> None:
        if plan.render_job_id is not None:
            job = session.get(RenderJob, plan.render_job_id)
            if job is not None and job.status not in COMPOSE_OPEN:
                raise AIVideoError(COMPOSE_STARTED, 409)

    def _release_broken_clips(self, plan_id: int, revision: int) -> None:
        """A reviewed clip that is missing or changed on disk becomes refetchable (no new paid request).

        Only for the plan as the user saw it (same revision) and only while composition is open: a stale
        page or a finished plan never has its clips released.
        """
        with self.sessions() as session:
            plan = self._plan(session, plan_id, revision)
            self._compose_open(session, plan)
            states = {
                s.position: self._clip_state(s.clip_name, (s.clip_meta or {}).get("sha256"))
                for s in self._scenes(session, plan_id)
                if s.source == "generated" and s.status == "ready" and s.request_id
            }
        unreadable = [p for p, state in states.items() if state == "unreadable"]
        broken = [p for p, state in states.items() if state == "lost"]
        if not unreadable and not broken:
            return
        with self.sessions.begin() as session:
            self._locked(session)
            plan = self._plan(session, plan_id, revision)
            self._compose_open(session, plan)
            stuck, gone, final = [], [], []
            for scene in self._scenes(session, plan_id):
                if scene.status != "ready":
                    continue
                if scene.position in unreadable:
                    # Busy or locked (e.g. another program has it open): never mistake that for a lost
                    # clip, but let the user fetch it again if it stays unreadable.
                    scene.clip_meta = {**(scene.clip_meta or {}), "unreadable": True}
                    if not self.can_refetch(scene):
                        stuck.append(scene.position)  # no '결과 다시 받기' left to offer
                elif scene.position in broken:
                    scene.status, scene.error_code, scene.message = "failed", ClipDownloadError.code, CLIP_LOST_MESSAGE
                    scene.clip_name, scene.reviewed, scene.updated_at = None, False, utcnow()
                    plan.reviewed_at = None
                    if (scene.clip_meta or {}).get("result_gone"):
                        scene.message = CLIP_GONE_MESSAGE  # nothing left at the provider either
                        gone.append(scene.position)
                    elif not self._refetchable(scene):
                        scene.message = CLIP_LOST_FINAL_MESSAGE  # every refetch already used
                        final.append(scene.position)
            if broken:
                plan.revision += 1
                self._refresh(session, plan)
        def scenes_of(positions: list[int]) -> str:
            return "장면 " + ", ".join(str(p + 1) for p in positions)

        parts = [scenes_of(group) + text for group, text in (
            ([p for p in unreadable if p not in stuck], CLIP_UNREADABLE), (stuck, CLIP_UNREADABLE_KEPT),
            ([p for p in broken if p not in gone and p not in final], CLIP_LOST_REFUSAL),
            (gone, CLIP_GONE_REFUSAL), (final, CLIP_LOST_FINAL_REFUSAL)) if group]
        if unreadable and broken:
            parts.append(REFRESH_FIRST)  # this approval changed the plan: a retry starts from a fresh page
        raise AIVideoError(" ".join(parts), 409)

    def _clip_state(self, name: str | None, sha256: str | None) -> str:
        """'ok', 'lost' (missing file or different bytes) or 'unreadable' (exists but cannot be read now)."""
        if not name or not sha256:
            return "lost"
        try:
            path = self.clips.path(name)
        except VideoProviderError:
            return "lost"
        digest = hashlib.sha256()
        try:
            with path.open("rb") as handle:
                for block in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(block)
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
            return "lost"  # nothing that could be our clip is at that name
        except OSError:
            # Windows raises PermissionError, not IsADirectoryError, when opening a directory;
            # is_dir() returns False on errors, so a locked regular file stays 'unreadable'.
            return "lost" if path.is_dir() else "unreadable"
        return "ok" if digest.hexdigest() == sha256 else "lost"

    def _digest(self, name: str) -> str | None:
        try:
            path = self.clips.path(name)
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                for block in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(block)
        except (OSError, VideoProviderError):
            return None
        return digest.hexdigest()

    def _refresh(self, session: Session, plan: AIVideoPlan) -> None:
        scenes = self._scenes(session, plan.id)
        if plan.render_job_id is not None:
            job = session.get(RenderJob, plan.render_job_id)
            plan.status = {"success": "composed", "simulated": "composed", "running": "composing"}.get(
                job.status if job else "", "compose_failed")
        elif any(s.status in ACTIVE for s in scenes):
            plan.status = "generating"
        elif any(s.source == "generated" and s.status == "ready" for s in scenes) or any(
                s.status in {"failed", "nsfw", "canceled", "unknown"} for s in scenes if s.source == "generated"):
            plan.status = "review"
        else:
            plan.status = "draft"
        plan.updated_at = utcnow()

    def cancel_scene(self, plan_id: int, revision: int, position: int) -> str:
        """Cancel a waiting scene locally or a queued provider request (started requests cannot be cancelled)."""
        provider = self.provider()
        with self.sessions.begin() as session:
            self._locked(session)
            plan = self._plan(session, plan_id, revision)
            scene = next((s for s in self._scenes(session, plan_id) if s.position == position), None)
            if scene is None or scene.status not in {"waiting", "queued"}:
                raise AIVideoError("제출 대기·대기열 상태인 장면만 취소할 수 있습니다.", 409)
            if scene.status == "waiting":
                scene.status, scene.error_code, scene.message = "canceled", "video_ai_canceled", "제출 전에 취소했습니다."
                self._usage(session, scene, "not_sent")
                scene.updated_at = utcnow()
                plan.revision += 1
                self._refresh(session, plan)
                return "canceled"
            request_id = scene.request_id
        if provider is None or request_id is None:
            raise AIVideoError("AI 영상 공급사가 '사용 안 함'이라 취소 요청을 보낼 수 없습니다. AI 영상 설정에서 공급사를 다시 켠 뒤 취소하세요.", 409)
        try:
            accepted = provider.cancel(request_id)
        except VideoProviderError as exc:
            if exc.code in ("video_ai_bad_response", "video_ai_request_missing", "video_ai_failed"):
                raise AIVideoError(CANCEL_UNCONFIRMED, 502) from None
            raise AIVideoError(ERROR_MESSAGES.get(exc.code, exc.message), 502) from None
        if not accepted:
            raise AIVideoError("공급사에서 이미 처리를 시작해 취소할 수 없습니다. 완료를 기다리세요.", 409)
        with self.sessions.begin() as session:
            scene = session.scalar(select(AIVideoScene).where(
                AIVideoScene.plan_id == plan_id, AIVideoScene.position == position))
            if scene is not None and scene.request_id == request_id:
                scene.status, scene.error_code = "canceled", "video_ai_canceled"
                scene.message, scene.finished_at = "공급사 대기열에서 취소했습니다.", utcnow()
                self._usage(session, scene, "canceled")
                plan = session.get(AIVideoPlan, plan_id)
                plan.revision += 1
                self._refresh(session, plan)
        return "canceled"

    # ------------------------------------------------------------------ worker

    @staticmethod
    def _usage(session: Session, scene: AIVideoScene, status: str, request_id: str | None = None) -> None:
        row = session.scalar(select(VideoAIUsage).where(
            VideoAIUsage.scene_id == scene.id, VideoAIUsage.attempt == scene.attempt))
        if row is not None:
            row.status, row.updated_at = status, utcnow()
            if request_id:
                row.request_id = request_id

    @staticmethod
    def _restore(scene: AIVideoScene, code: str) -> bool:
        """A refetch of an unreadable ready clip ended without a new file: the reviewed clip comes back."""
        meta = scene.clip_meta or {}
        restore = meta.get("restore")
        if not isinstance(restore, dict) or not restore.get("clip_name") or scene.clip_name != restore["clip_name"]:
            return False
        refetches = int(meta.get("refetches", 0))
        if meta.get("refetch_pending") and code != "video_ai_disk_full":
            refetches += 1  # this close path did not count the attempt yet
        kept = {**(restore.get("clip_meta") or {}), "unreadable": True, "refetches": refetches}
        if code not in REFETCHABLE:
            kept["result_gone"] = True  # nothing more to fetch: no further '결과 다시 받기' offer
        scene.status, scene.error_code, scene.clip_meta = "ready", None, kept
        if kept.get("result_gone") or refetches >= MAX_REFETCHES:
            scene.message = REFETCH_KEPT_FINAL
        elif code == "video_ai_disk_full":
            scene.message = REFETCH_KEPT_MESSAGE + " " + ERROR_MESSAGES["video_ai_disk_full"]
        else:
            scene.message = REFETCH_KEPT_MESSAGE
        scene.reviewed = False
        scene.finished_at = scene.updated_at = utcnow()
        return True

    def _close(self, session: Session, scene: AIVideoScene, code: str, usage: str | None) -> None:
        """End a request without a new clip (the usage row of a restored, delivered clip stays completed)."""
        if not self._restore(scene, code):
            self._fail(session, scene, code, usage)

    def _fail(self, session: Session, scene: AIVideoScene, code: str, usage: str | None) -> None:
        scene.status = "unknown" if code == "video_ai_unknown_submit" else "failed"
        scene.error_code, scene.message = code, ERROR_MESSAGES.get(code, ERROR_MESSAGES["video_ai_failed"])[:300]
        scene.finished_at = scene.updated_at = utcnow()
        if usage:
            self._usage(session, scene, usage)

    def tick(self) -> None:
        """One worker pass: submit waiting scenes, poll submitted ones, download completed clips."""
        try:
            self.lock.acquire(timeout=0)
        except Timeout:
            return  # another NewsFlow process owns the AI video worker
        try:
            self._submit_waiting()
            self._poll_active()
        finally:
            self.lock.release()

    def _submit_waiting(self) -> None:
        if not self._flush_submitted():
            return  # the database still refuses writes: send nothing new until the ids are stored
        with self.sessions() as session:
            query = select(AIVideoScene).where(AIVideoScene.status == "waiting")
            if hasattr(self, "manual_scope_plan_id"):
                query = query.where(AIVideoScene.plan_id == self.manual_scope_plan_id)
            waiting = [s.id for s in session.scalars(query.order_by(AIVideoScene.updated_at, AIVideoScene.id))]
        for scene_id in waiting:
            if self.stop.is_set():
                return
            with self.sessions.begin() as session:
                self._locked(session)
                # Every send is gated on the settings committed when this scene is claimed: the
                # settings and model writers also take BEGIN IMMEDIATE, so nothing changes until the
                # compare-and-set below commits.
                settings = read_settings(self.sessions)
                busy = session.scalar(select(func.count(AIVideoScene.id)).where(AIVideoScene.status.in_(SUBMITTED)))
                provider = self.provider()
                models = {m.path: m for m in list_models(self.sessions)}
                scene = session.get(AIVideoScene, scene_id)
                if scene is None or scene.status != "waiting":
                    continue
                # Upgrade safety: Phase 5D persisted these after a POST had already been sent.
                # Never classify a replay reservation as not_sent when a gate later changes.
                if (scene.clip_meta or {}).get("requeues"):
                    self._fail(session, scene, ProviderAmbiguousSubmit.code, "unknown")
                    self._refresh(session, session.get(AIVideoPlan, scene.plan_id))
                    continue
                plan = session.get(AIVideoPlan, scene.plan_id)
                reported = self._reported(plan.id, session)
                draft = session.get(ContentDraft, plan.draft_id) if plan else None
                model = models.get(scene.model_path)
                reserved = session.scalar(select(VideoAIUsage).where(
                    VideoAIUsage.scene_id == scene.id, VideoAIUsage.attempt == scene.attempt))
                from newsflow.db.models import AppSetting
                explicit_cost = bool(reserved and reserved.created_at and session.get(AppSetting, _cost_confirmation_key(plan.id, reserved.created_at)))
                ready = self.readiness(submitting=True, reported=reported, cost_confirmed_flow=explicit_cost)
                problem = None
                try:
                    self.check_full_plan(session, plan)
                except (AIVideoError, ValueError):
                    problem = "원래 작업의 취소·대본·모든 장면 정책이 바뀌어 새 생성 요청을 보내지 않았습니다."
                if problem:
                    pass
                elif provider is None or not ready["ready"]:
                    problem = "설정이 바뀌어 AI 영상 생성 조건을 만족하지 않아 제출하지 않았습니다. " + " ".join(ready["reasons"])
                elif reserved is None or not settings.approved_at or reserved.approval != settings.approved_at:
                    # This reservation was confirmed under another approval (withdrawn and granted
                    # again since): a confirmation never carries over to a new approval.
                    problem = "확인 뒤에 유료 생성 승인이 다시 저장되어 이전 확인으로는 제출하지 않았습니다. 예상 비용을 다시 확인하세요."
                elif plan_currency_mismatch(session, plan.id, settings.currency):
                    problem = CURRENCY_CHANGED
                elif not explicit_cost and self._execution_spent(session, plan.id, reserved.created_at) > settings.job_limit:
                    problem = "1회 실행 한도가 확인 뒤에 낮아져 제출하지 않았습니다. 예상 비용을 다시 확인하세요."
                elif draft is None or draft.revision != plan.draft_revision or not draft_is_real(session, draft):
                    problem = "대본이 바뀌었거나 체험 뉴스여서 제출하지 않았습니다."
                elif (
                    model is None or not (model_ready(model) if reported else model.usable) or reserved is None
                    or (reserved.model_path, reserved.seconds, reserved.estimated_cost, reserved.resolution)
                    != (scene.model_path, *(self._quote(scene, models, reported) or (None, None)), model.resolution)
                ):
                    # The request must be exactly what was confirmed and limit-checked.
                    problem = "모델 설정이 바뀌어 제출하지 않았습니다. 장면을 다시 확인하세요."
                prompt = None
                if not problem:
                    try:
                        # Re-checked at send time: a prompt saved under an older rule is never sent.
                        contract = read_contract(session, plan.id) or plan_policy(session, plan.id)
                        if contract and contract.get('origin') == 'original_trend_story':
                            prompt = check_prompt(scene.prompt) + '\n\nOriginal fictional scene; maintain consistent objects and avoid on-screen text and logos.'
                        else:
                            prompt = provider_prompt(scene.prompt, opening=scene.position == 0,
                                clip_timing=((scene.end_ms - scene.start_ms) / 1000, reserved.seconds))
                        if contract and contract.get("style") and contract["style"] not in scene.prompt:
                            style = contract["style"]
                            if (scene.position == 0 and scene.prompt.startswith(OPENING_HEADLINE)
                                    and style == COMMON_STYLE and contract.get("origin") != "original_trend_story"):
                                style = style.replace("no text, logos", "no incidental text, logos").replace(
                                    "no text or logos", "no incidental text or logos")
                            prompt += "\n\n" + style
                    except PromptPolicyError:
                        problem = "프롬프트가 현재 정책을 통과하지 못해 제출하지 않았습니다. 프롬프트를 고친 뒤 다시 확인하세요."
                if problem:
                    scene.status, scene.error_code, scene.message = "canceled", "video_ai_canceled", problem[:300]
                    scene.finished_at = scene.updated_at = utcnow()
                    self._usage(session, scene, "not_sent")
                    self._refresh(session, plan)
                    continue
                if busy >= settings.max_active:
                    continue  # gated above every pass; sent when a slot frees up
                # Compare-and-set: from here on a crash leaves 'submitting', which recovery turns into
                # 'unknown' instead of resending (a resent submission could be billed twice).
                scene.status, scene.message, scene.updated_at = "submitting", "공급사에 제출 중", utcnow()
                request = ClipRequest(
                    reserved.model_path, prompt, reserved.seconds, reserved.resolution,
                    idempotency_key=scene.submit_key,
                )
                attempt = scene.attempt
            self._submit_one(provider, scene_id, attempt, request)

    def _flush_submitted(self) -> bool:
        """Store request ids whose first write failed (never resubmit; the provider already has them)."""
        while self.unsaved:
            scene_id, attempt, submission = self.unsaved[0]
            try:
                self._record_submission(scene_id, attempt, submission)
            except SQLAlchemyError:
                return False
            self.unsaved.pop(0)
        return True

    def _record_submission(self, scene_id: int, attempt: int, submission) -> None:
        with self.sessions.begin() as session:
            scene = session.get(AIVideoScene, scene_id)
            if scene is None or scene.attempt != attempt or scene.status not in ("submitting", "unknown"):
                return
            state = submission.state if submission.state in (QUEUED, IN_PROGRESS) else QUEUED
            scene.status, scene.request_id, scene.error_code = state, submission.request_id, None
            scene.submitted_at = scene.updated_at = utcnow()
            scene.message = "공급사 대기열에 등록됨"
            self._usage(session, scene, "submitted", submission.request_id)
            self._refresh(session, session.get(AIVideoPlan, scene.plan_id))

    def _submit_one(self, provider: VideoProvider, scene_id: int, attempt: int, request: ClipRequest) -> None:
        try:
            submission = provider.submit(request)
        except VideoProviderError as exc:
            # Neither HTTP 408/429 nor a provider retry hint proves non-acceptance.
            if isinstance(exc, ProviderRateLimited) and exc.sent:
                exc = ProviderAmbiguousSubmit(status_code=exc.status_code)
            code = exc.code
            usage = "not_sent" if not exc.sent else ("unknown" if isinstance(exc, ProviderAmbiguousSubmit) else "failed")
            with self.sessions.begin() as session:
                scene = session.get(AIVideoScene, scene_id)
                self._fail(session, scene, code, usage)
                self._refresh(session, session.get(AIVideoPlan, scene.plan_id))
            return
        except Exception:  # noqa: BLE001 - an unexpected adapter defect after sending is treated as unknown
            with self.sessions.begin() as session:
                scene = session.get(AIVideoScene, scene_id)
                self._fail(session, scene, ProviderAmbiguousSubmit.code, "unknown")
                self._refresh(session, session.get(AIVideoPlan, scene.plan_id))
            return
        # The request id is the only handle on a billed request: retry the write briefly, then keep it
        # in memory for the next pass instead of losing it (the scene stays 'submitting', never resent).
        for delay in (0.0, 0.5, 1.0, 2.0):
            if delay:
                self.stop.wait(delay)
            try:
                self._record_submission(scene_id, attempt, submission)
                return
            except SQLAlchemyError:
                continue
        self.unsaved.append((scene_id, attempt, submission))

    def poll_existing_plan(self, plan_id: int, revision: int) -> None:
        """Explicitly check submitted work after restart, without submitting queued work."""
        try:
            self.lock.acquire(timeout=0)
        except Timeout:
            raise AIVideoError("다른 영상 상태 확인이 진행 중입니다.", 409) from None
        try:
            with self.sessions() as session:
                plan = self._plan(session, plan_id, revision)
                scenes = self._scenes(session, plan.id)
                if not any(s.status in ("queued", "in_progress", "downloading") and s.request_id for s in scenes):
                    raise AIVideoError("확인할 기존 요청이 없습니다.", 409)
            self._poll_active(plan_id=plan_id)
        finally:
            self.lock.release()

    def _poll_active(self, *, plan_id: int | None = None) -> None:
        settings = read_settings(self.sessions)
        provider = self.provider()
        with self.sessions() as session:
            query = select(AIVideoScene).where(AIVideoScene.status.in_(("queued", "in_progress", "downloading")))
            if plan_id is not None:
                query = query.where(AIVideoScene.plan_id == plan_id)
            if hasattr(self, "manual_scope_plan_id"):
                query = query.where(AIVideoScene.plan_id == self.manual_scope_plan_id)
            active = [(s.id, s.request_id, s.attempt) for s in session.scalars(query)]
        for scene_id, request_id, attempt in active:
            if self.stop.is_set():
                return
            if provider is None or request_id is None:
                # Status checks resume when the provider is switched on again; say so on the scene.
                with self.sessions.begin() as session:
                    scene = session.get(AIVideoScene, scene_id)
                    if scene is not None and scene.message != PAUSED_MESSAGE:
                        scene.message, scene.updated_at = PAUSED_MESSAGE, utcnow()
                continue
            with self.sessions() as session:
                scene = session.get(AIVideoScene, scene_id)
                submitted = scene.submitted_at
            timed_out = submitted is not None and utcnow() - submitted > timedelta(minutes=settings.timeout_minutes)
            try:
                status = provider.status(request_id)
            except Exception as exc:  # noqa: BLE001 - one scene's status failure never stops the others
                code = exc.code if isinstance(exc, VideoProviderError) else "video_ai_bad_response"
                if isinstance(exc, ProviderRequestMissing):
                    with self.sessions.begin() as session:
                        scene = session.get(AIVideoScene, scene_id)
                        if scene is not None and scene.attempt == attempt and scene.status in ("queued", "in_progress", "downloading"):
                            self._close(session, scene, code, "failed")
                            self._refresh(session, session.get(AIVideoPlan, scene.plan_id))
                    continue
                if submitted is not None and utcnow() - submitted > 2 * timedelta(minutes=settings.timeout_minutes):
                    # Still no answer long after the deadline: close it, but keep it refetchable.
                    self._timeout(provider, scene_id, request_id, attempt)
                    continue
                with self.sessions.begin() as session:
                    scene = session.get(AIVideoScene, scene_id)
                    if scene is not None and scene.attempt == attempt:
                        reason = STATUS_UNREADABLE if code in ("video_ai_bad_response", "video_ai_failed") \
                            else ERROR_MESSAGES.get(code, "")
                        scene.message = (STATUS_RETRY + reason)[:300]
                        scene.updated_at = utcnow()
                continue
            if status.state in (QUEUED, IN_PROGRESS) and timed_out:
                # A completed result is still downloaded after a long pause; only waiting work times out.
                self._timeout(provider, scene_id, request_id, attempt)
                continue
            if status.state in (QUEUED, IN_PROGRESS):
                with self.sessions.begin() as session:
                    scene = session.get(AIVideoScene, scene_id)
                    stale = scene is not None and (scene.message == PAUSED_MESSAGE or scene.message.startswith(STATUS_RETRY))
                    if scene is not None and scene.attempt == attempt and (scene.status != status.state or stale):
                        scene.status, scene.updated_at = status.state, utcnow()
                        scene.message = "공급사 대기열" if status.state == QUEUED else "공급사에서 생성 중"
                        self._refresh(session, session.get(AIVideoPlan, scene.plan_id))
                continue
            if status.state in TERMINAL_SCENE:
                with self.sessions.begin() as session:
                    scene = session.get(AIVideoScene, scene_id)
                    if scene is not None and scene.attempt == attempt and self._restore(scene, TERMINAL_CODE[status.state]):
                        self._refresh(session, session.get(AIVideoPlan, scene.plan_id))
                    elif scene is not None and scene.attempt == attempt:
                        scene.status, scene.error_code = TERMINAL_SCENE[status.state], TERMINAL_CODE[status.state]
                        scene.message = ERROR_MESSAGES[TERMINAL_CODE[status.state]][:300]
                        scene.finished_at = scene.updated_at = utcnow()
                        self._usage(session, scene, "canceled" if status.state == CANCELED else "failed")
                        self._refresh(session, session.get(AIVideoPlan, scene.plan_id))
                continue
            if status.state == COMPLETED:
                self._download(provider, scene_id, attempt, status)

    def _timeout(self, provider: VideoProvider, scene_id: int, request_id: str, attempt: int) -> None:
        try:
            canceled = provider.cancel(request_id) is True
        except Exception:  # noqa: BLE001 - best effort; an unanswered cancel may still finish
            canceled = False
        with self.sessions.begin() as session:
            scene = session.get(AIVideoScene, scene_id)
            if scene is not None and scene.attempt == attempt and scene.status in ("queued", "in_progress", "downloading"):
                if self._restore(scene, "video_ai_timeout"):
                    pass
                elif canceled:
                    # Cancelled at the provider: nothing will arrive, so it is not offered for refetch.
                    scene.status, scene.error_code = "canceled", "video_ai_timeout"
                    scene.message = ERROR_MESSAGES["video_ai_timeout"][:300]
                    scene.finished_at = scene.updated_at = utcnow()
                    self._usage(session, scene, "canceled")
                else:
                    self._fail(session, scene, "video_ai_timeout", "failed")  # may still finish: refetchable
                    scene.message = TIMEOUT_OPEN_MESSAGE
                self._refresh(session, session.get(AIVideoPlan, scene.plan_id))

    def _download(self, provider: VideoProvider, scene_id: int, attempt: int, status) -> None:
        with self.sessions.begin() as session:
            scene = session.get(AIVideoScene, scene_id)
            if scene is None or scene.attempt != attempt:
                return
            scene.status, scene.message, scene.updated_at = "downloading", "생성 완료 · 안전 검사 후 내려받는 중", utcnow()
            seconds = scene.clip_seconds
        target = self.clips.new_path()
        try:
            if shutil.disk_usage(self.clips.root).free < MAX_CLIP_BYTES + DISK_MARGIN:
                raise ClipDownloadError()
            fetched = provider.fetch(status, target, self.stop)
            meta = probe_clip(target, self.video.engine.ffprobe, min_seconds=min(1.0, max(0.5, seconds - 0.5)))
        except Exception as exc:  # noqa: BLE001 - any failure closes this scene; the request id is kept
            target.unlink(missing_ok=True)
            low_disk = False
            try:
                low_disk = shutil.disk_usage(self.clips.root).free < MAX_CLIP_BYTES + DISK_MARGIN
            except OSError:
                low_disk = False
            code = "video_ai_disk_full" if low_disk else (
                exc.code if isinstance(exc, VideoProviderError) else ClipDownloadError.code)
            if code not in REFETCHABLE:
                code = ClipDownloadError.code
            with self.sessions.begin() as session:
                scene = session.get(AIVideoScene, scene_id)
                if scene is not None and scene.attempt == attempt:
                    if self.stop.is_set():
                        scene.status, scene.message = "downloading", ERROR_MESSAGES["video_ai_interrupted"]
                    else:
                        # Paid and completed: 'refetch' can download it again without a new request.
                        meta = dict(scene.clip_meta or {})
                        if meta.pop("refetch_pending", False) and code != "video_ai_disk_full":
                            meta["refetches"] = int(meta.get("refetches", 0)) + 1  # a real download attempt
                        scene.clip_meta = meta
                        self._close(session, scene, code, "completed")
                        self._refresh(session, session.get(AIVideoPlan, scene.plan_id))
            return
        with self.sessions.begin() as session:
            scene = session.get(AIVideoScene, scene_id)
            if scene is None or scene.attempt != attempt:
                target.unlink(missing_ok=True)
                return
            scene.status, scene.clip_name = "ready", target.name
            # The paid result is in hand: the refetch allowance starts again for any later loss.
            scene.clip_meta = {**meta, "sha256": fetched.sha256, "download_host": fetched.host}
            scene.message = READY_MESSAGE
            scene.reviewed, scene.finished_at, scene.updated_at = False, utcnow(), utcnow()
            self._usage(session, scene, "completed")
            self._refresh(session, session.get(AIVideoPlan, scene.plan_id))

    def recover(self) -> None:
        """After a restart: never resend; mark interrupted submissions unknown and resume status checks."""
        try:
            self.lock.acquire(timeout=0)
        except Timeout:
            return
        try:
            with self.sessions.begin() as session:
                for scene in session.scalars(select(AIVideoScene).where(AIVideoScene.status.in_(("submitting", "waiting")))):
                    if scene.status == "waiting" and not (scene.clip_meta or {}).get("requeues"):
                        continue
                    self._fail(session, scene, ProviderAmbiguousSubmit.code, "unknown")
                    self._refresh(session, session.get(AIVideoPlan, scene.plan_id))
                for scene in session.scalars(select(AIVideoScene).where(AIVideoScene.status == "downloading")):
                    # The provider still holds the result; re-check status for a fresh URL next tick.
                    scene.status, scene.message = "in_progress", "재시작 후 생성 결과를 다시 확인합니다."
                    scene.updated_at = utcnow()
            for partial in self.clips.root.glob("clip-*.mp4"):
                with self.sessions() as session:
                    used = session.scalar(select(AIVideoScene.id).where(AIVideoScene.clip_name == partial.name))
                if used is None and not partial.is_symlink():
                    try:
                        partial.unlink(missing_ok=True)
                    except OSError:
                        pass  # still open elsewhere (e.g. a replaced clip in a player): removed on a later start
        finally:
            self.lock.release()

    def has_work(self) -> bool:
        with self.sessions() as session:
            query = select(AIVideoScene.id).where(AIVideoScene.status.in_(ACTIVE))
            if hasattr(self, "manual_scope_plan_id"):
                query = query.where(AIVideoScene.plan_id == self.manual_scope_plan_id)
            return session.scalar(query.limit(1)) is not None

    def wake(self) -> None:
        """Start the worker thread when there is work; it exits by itself once nothing is active."""
        with self.thread_guard:
            if self.stop.is_set() or (self.thread is not None and self.thread.is_alive()):
                return
            self.thread = Thread(target=self._loop, name="newsflow-ai-video", daemon=True)
            self.thread.start()

    def _loop(self) -> None:
        while not self.stop.is_set():
            try:
                self.tick()
                with self.sessions() as session:
                    query = select(AIVideoPlan.id).where(AIVideoPlan.status == 'review')
                    if hasattr(self, 'manual_scope_plan_id'):
                        query = query.where(AIVideoPlan.id == self.manual_scope_plan_id)
                    ready_plans = list(session.scalars(query))
                for plan_id in ready_plans:
                    self._advance_automatic_preview(plan_id)
            except Exception:  # noqa: BLE001, S110 - the worker must survive one bad pass; state stays in SQLite
                pass
            with self.thread_guard:
                if not self.has_work():
                    self.thread = None
                    return
            interval = self.poll_interval or read_settings(self.sessions).poll_seconds
            self.stop.wait(interval)

    def start(self) -> None:
        """App start: recover interrupted state, then resume only if scenes are still active."""
        self.recover()
        if self.has_work():
            self.wake()

    def close(self) -> None:
        self.stop.set()
        thread = self.thread
        if thread is not None:
            thread.join(timeout=30)
        try:
            self._flush_submitted()  # last chance to store request ids held in memory
        except Exception:  # noqa: BLE001, S110 - recovery then marks such scenes unknown (never resent)
            pass

    # ------------------------------------------------------------------ views

    def clip_path(self, scene_id: int) -> Path:
        with self.sessions() as session:
            scene = session.get(AIVideoScene, scene_id)
            if scene is None or scene.status != "ready" or not scene.clip_name:
                raise AIVideoError("검증된 생성 영상이 없습니다.", 404)
            name = scene.clip_name
        try:
            path = self.clips.path(name)
        except (VideoProviderError, ValueError, OSError):
            raise AIVideoError("생성 영상 파일이 없습니다.", 404) from None
        if not path.is_file():
            raise AIVideoError("생성 영상 파일이 없습니다.", 404)
        return path

    def models(self) -> list[ModelEntry]:
        return list_models(self.sessions)
