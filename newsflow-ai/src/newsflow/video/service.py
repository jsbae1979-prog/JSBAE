"""One render per data directory, immutable projects, safe publication and recovery."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import time
from contextlib import closing
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory, NamedTemporaryFile
from threading import Event, Lock, Thread
from uuid import uuid4

from filelock import FileLock, Timeout
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from newsflow.db.models import (
    AudioTrack,
    ContentDraft,
    IntelligenceRun,
    RenderJob,
    Scene,
    SubtitleTrack,
    VideoProject,
    utcnow,
)
from newsflow.intelligence.news_usage import API_SCRIPT_METHODS
from newsflow.intelligence.schema import Script
from newsflow.shortform import allowed_duration
from newsflow.shortform import frozen as shortform_profile

from .ai.clips import ClipStore, probe_clip
from .ai.contracts import ClipInvalidError
from .elevenlabs_tts import PaymentRequiredError, SubscriptionError
from .engine import FFmpegAdapter, RenderEngine, RenderError, RenderPlan, ScenePlan, load_image
from .news_images import NewsImageError, NewsImages
from .tts import SpeechSettings, TTSError, TTSProvider
from .voice_engines import provider_for, provider_name


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _export_final_video(source: Path, destination: Path, expected_hash: str | None = None) -> bool:
    """Copy a completed file atomically, without overwriting another file."""
    if source.is_symlink() or not source.is_file():
        return False
    source_hash = file_sha256(source)
    if expected_hash is not None and source_hash != expected_hash:
        return False
    if destination.exists():
        return destination.is_file() and not destination.is_symlink() and file_sha256(destination) == source_hash
    temp_path = None
    try:
        with NamedTemporaryFile(prefix='.newsflow-', suffix='.tmp', dir=destination.parent, delete=False) as out:
            temp_path = Path(out.name)
            with source.open('rb') as inp:
                shutil.copyfileobj(inp, out, 1024 * 1024)
            out.flush()
            os.fsync(out.fileno())
        if file_sha256(temp_path) != source_hash:
            return False
        try:
            os.link(temp_path, destination)
        except FileExistsError:
            return destination.is_file() and file_sha256(destination) == source_hash
        return True
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)

def _export_image_video(source, destination, stem, expected):
    """Keep both works with the same caption, and tolerate a retry after a crash."""
    for index in range(1, 101):
        suffix = '' if index == 1 else f' ({index})'
        path = destination / f'{stem}{suffix}.mp4'
        if _export_final_video(source, path, expected):
            return True
        if not path.exists():
            return False
    return _export_final_video(source, destination / f'{stem}-{expected[:12]}.mp4', expected)


class VideoError(Exception):
    pass


def composition_scenes(draft, image_first):
    render_scenes = draft.content["scenes"]
    if 'location_captions' in image_first:
        labels = image_first['location_captions']
        if ((draft.sources or {}).get('origin') != 'original_trend_story'
                or not isinstance(labels, list) or len(labels) != len(render_scenes)
                or any(not isinstance(line, str) or len(line) > 24 for line in labels)):
            raise VideoError('장소 전환 자막을 확인하세요.')
        render_scenes = [{**scene, 'location_caption': label}
                         for scene, label in zip(render_scenes, labels, strict=True)]
    if 'post_captions' in image_first:
        captions = image_first['post_captions']
        if ((draft.sources or {}).get('origin') != 'original_trend_story'
                or not isinstance(captions, list) or len(captions) != len(render_scenes)
                or any(not isinstance(line, str) or len(line) > 100 for line in captions)):
            raise VideoError("장면별 합성 자막을 확인하세요.")
        render_scenes = [{**scene, 'caption': scene['caption'] or line}
                         for scene, line in zip(render_scenes, captions, strict=True)]
    return render_scenes


class RenderBusy(VideoError):
    pass


class VideoCoordinator:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        data_dir: Path,
        engine: RenderEngine | None = None,
        tts: TTSProvider | None = None,
    ) -> None:
        self.sessions, self.root = sessions, data_dir.resolve()
        self.outputs = self.root / "outputs/videos"
        self.temporary = self.root / "render-tmp"
        self.assets = self.root / "assets"
        for directory in (self.outputs, self.temporary, self.assets):
            directory.mkdir(parents=True, exist_ok=True)
        # Phase 5D: validated provider clips; read only when an approved AI plan is composed.
        self.news_images = NewsImages(self.root)
        self.clip_store = ClipStore(self.root)
        self.engine, self.tts = engine or FFmpegAdapter(), tts
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="newsflow-render")
        self.cancel = Event()
        self.lock = FileLock(str(self.root / "render.lock"), thread_local=False)
        self.guard = Lock()
        self.future: Future | None = None
        self.control = Lock()
        self.active_job_id: int | None = None
        self.job_cancel: Event | None = None
        # This PC's Synology folder is a user-selected export destination.
        # The production root check keeps other installations and tests isolated.
        self._codex_stop = Event()
        self._codex_thread = None
        if os.name == 'nt' and self.root == Path(r'D:\NewsFlowAI_Data').resolve():
            self._codex_thread = Thread(target=self._codex_export_loop, name='newsflow-codex-export', daemon=True)
            self._codex_thread.start()

    def _codex_export_loop(self, target_root=Path(r'D:\SynologyDrive\CODEX')) -> None:
        journal = self.root / 'codex-export-receipts.sqlite3'
        while not self._codex_stop.is_set():
            try:
                with closing(sqlite3.connect(journal)) as receipts:
                    receipts.execute('CREATE TABLE IF NOT EXISTS policy (id INTEGER PRIMARY KEY, since INTEGER NOT NULL)')
                    receipts.execute('CREATE TABLE IF NOT EXISTS exports (name TEXT, digest TEXT, PRIMARY KEY(name,digest))')
                    receipts.execute('INSERT OR IGNORE INTO policy VALUES (1,?)', (time.time_ns(),))
                    receipts.commit()
                    since = receipts.execute('SELECT since FROM policy WHERE id=1').fetchone()[0]
                    if not target_root.is_dir():
                        self._codex_stop.wait(30)
                        continue
                    destination = target_root / 'NewsFlowAI 영상'
                    with self.sessions() as session:
                        names = list(session.scalars(select(RenderJob.output_name).where(RenderJob.status == 'success')))
                        motion_results = list(session.execute(select(IntelligenceRun.result, IntelligenceRun.options).where(
                            IntelligenceRun.kind == 'image_motion', IntelligenceRun.status == 'success')))
                    items = [(self.outputs / name, name, None) for name in names
                             if isinstance(name, str) and re.fullmatch(r'video-[a-f0-9]{32}\.mp4', name)]
                    image_jobs = {}
                    for result, options in motion_results:
                        if not isinstance(result, dict):
                            continue
                        name, digest = result.get('file', ''), result.get('sha256', '')
                        if (isinstance(name, str) and isinstance(digest, str)
                                and re.fullmatch(r'[a-f0-9]{32}\.mp4', name)
                                and re.fullmatch(r'[a-f0-9]{64}', digest)):
                            items.append((self.root / 'image-motion' / name, 'image-motion-' + name, digest))
                            if isinstance(options, dict) and type(options.get('draft_id')) is int:
                                image_jobs['image-motion-' + name] = {'direct_video': True, 'image_draft_id': options['draft_id']}
                    character = self.root / 'character'
                    if character.is_dir():
                        for review in character.glob('*/review.json'):
                            if not re.fullmatch(r'[a-f0-9]{32}', review.parent.name) or review.is_symlink():
                                continue
                            try:
                                output = json.loads(review.read_text(encoding='utf-8')).get('output', {})
                                digest = output.get('sha256', '')
                                if output.get('file') == 'final.mp4' and re.fullmatch(r'[a-f0-9]{64}', digest):
                                    items.append((review.parent / 'final.mp4', 'character-' + review.parent.name + '.mp4', digest))
                            except (OSError, ValueError, TypeError):
                                continue
                    # A single verified image-to-video clip is already playable before optional final composition.
                    for record in character.glob('*/jobs.json'):
                        if not re.fullmatch(r'[a-f0-9]{32}', record.parent.name) or record.is_symlink():
                            continue
                        try:
                            if record.stat().st_mtime_ns <= since:
                                continue
                            job = json.loads(record.read_text(encoding='utf-8'))
                            if type(job.get('image_draft_id')) is int and job.get('direct_video'):
                                image_jobs['character-'+record.parent.name+'.mp4'] = job
                                image_jobs['image-video-'+record.parent.name+'.mp4'] = job
                            clips = job.get('scenes') or []
                            if (type(job.get('image_draft_id')) is not int or not job.get('direct_video')
                                    or job.get('state') not in {'clips_review', 'completed'} or len(clips) != 1):
                                continue
                            clip = clips[0]
                            filename, checksum = clip.get('file',''), clip.get('sha256','')
                            if (clip.get('state') == 'downloaded' and re.fullmatch(r'scene-1(?:-t[0-9]+)?\\.mp4', filename)
                                    and re.fullmatch(r'[a-f0-9]{64}', checksum)):
                                items.append((record.parent / filename, 'image-video-'+record.parent.name+'.mp4', checksum))
                                items = [item for item in items if item[1] != 'character-'+record.parent.name+'.mp4']
                        except (OSError, ValueError, TypeError, AttributeError):
                            continue
                    for source, name, expected in items:
                        if self._codex_stop.is_set():
                            break
                        try:
                            if not source.is_file() or source.is_symlink():
                                continue
                            st = source.stat()
                            if st.st_mtime_ns <= since:
                                continue
                            marker = (name, expected or '')
                            if not receipts.execute('SELECT 1 FROM exports WHERE name=? AND digest=?', marker).fetchone():
                                destination.mkdir(exist_ok=True)
                                # Only the destination filename changes. Receipts still identify
                                # the original job and digest, even after a user deletes a copy.
                                if name in image_jobs:
                                    from newsflow.creation.download_names import video_stem
                                    stem = video_stem(self.sessions, image_jobs[name])
                                    exported = _export_image_video(source, destination, stem, expected)
                                else:
                                    exported = _export_final_video(source, destination / name, expected)
                                if name not in image_jobs and not exported and expected and (destination / name).exists():
                                    versioned = f'{Path(name).stem}-{expected[:12]}.mp4'
                                    exported = _export_final_video(source, destination / versioned, expected)
                                if exported:
                                    receipts.execute('INSERT OR IGNORE INTO exports VALUES (?,?)', marker)
                                    receipts.commit()
                        except OSError:
                            logging.getLogger(__name__).warning('CODEX 영상 복사에 실패했습니다. 다음 확인 때 다시 시도합니다.')
            except Exception:
                logging.getLogger(__name__).exception('CODEX 영상 보관 상태를 확인하지 못했습니다.')
            self._codex_stop.wait(30)

    def assets_list(self) -> list[str]:
        return sorted(
            p.name
            for p in self.assets.iterdir()
            if p.is_file()
            and not p.is_symlink()
            and p.suffix.lower() in {".png", ".jpg", ".jpeg"}
            and len(p.name) <= 255
        )[:100]

    def asset(self, name: str) -> Path:
        if not name or len(name) > 255 or Path(name).name != name or any(c in name for c in "\\/:\x00"):
            raise VideoError("소재는 assets 폴더의 PNG/JPEG 파일명으로 선택하세요.")
        path = self.assets / name
        if path.is_symlink() or not path.resolve().is_relative_to(self.assets.resolve()):
            raise VideoError("소재 경로가 허용된 폴더 밖에 있습니다.")
        try:
            load_image(path).close()
        except RenderError:
            raise VideoError("소재 형식·크기·파일 접근을 확인하세요.") from None
        return path

    @staticmethod
    def timings(content: dict, duration: int, *, trend: bool = False) -> list[tuple[int, int]]:
        if trend:
            from newsflow.trend.story import TrendRenderScript
            script = TrendRenderScript.model_validate(content)
        else:
            script = Script.model_validate(content)
        total = sum(s.seconds for s in script.scenes)
        result, start = [], 0
        for index, scene in enumerate(script.scenes):
            end = (
                duration * 1000
                if index == len(script.scenes) - 1
                else round((sum(s.seconds for s in script.scenes[: index + 1]) / total) * duration * 1000)
            )
            if end - start < 100:
                raise VideoError("장면 시간이 너무 짧습니다.")
            result.append((start, end))
            start = end
        return result

    def start(
        self,
        draft_id: int,
        duration: int,
        voice: str = "offline-silence",
        font_size: int = 48,
        subtitle_y: int = 1420,
        images: list[str] | None = None,
        reviewed: bool = False,
        asset_permission: bool = False,
        external_tts_consent: bool = False,
        effects: list[str] | None = None,
        image_article_ids: list[int | None] | None = None,
    ) -> int:
        if not allowed_duration(duration, True) or not reviewed:
            raise VideoError("영상 길이를 선택하고 렌더링 전 대본·출처 검토를 확인하세요.")
        return self._start(draft_id, duration, voice, font_size, subtitle_y, images, asset_permission, False,
                           fit_audio=voice != "offline-silence", external_tts_consent=external_tts_consent, effects=effects, image_article_ids=image_article_ids)

    def start_preview(
        self,
        draft_id: int,
        duration: int,
        on_job: Callable[[int], None] | None = None,
        *,
        voice: str | None = None,
        speech: SpeechSettings | None = None,
        external_tts_consent: bool = False,
        elevenlabs_config: dict | None = None,
        style: dict | None = None,
    ) -> int:
        """Create a clearly marked local review copy without granting human approval.

        A real Windows voice renders with audio-fit timing so subtitles follow the
        narration; the silent offline voice keeps the script's planned scene seconds.
        """
        if not allowed_duration(duration, True):
            raise VideoError("영상 길이는 30초, 45초, 60초 중 선택하세요.")
        from newsflow.easy_setup import preview_preferences, speech_preferences

        default_voice, size, position = preview_preferences(self.sessions)
        if style:
            size, position = style["font_size"], style["subtitle_y"]
        voice = voice or default_voice
        if speech is None:
            try:
                speech = speech_preferences(self.sessions)
            except TTSError:
                raise VideoError("음성 속도·쉼 설정을 다시 저장하세요.") from None
        return self._start(
            draft_id, duration, voice, size, position, None, False, True, on_job,
            speech=speech, fit_audio=voice != "offline-silence",
            external_tts_consent=external_tts_consent, elevenlabs_config=elevenlabs_config,
        )

    def start_ai(
        self, plan_id: int, draft_id: int, duration: int, specs: list[dict], clip_store: ClipStore | None = None,
    ) -> int:
        """Compose an approved AI video plan through the same renderer as every other video.

        ``specs`` has one entry per scene: a local ``material`` or a validated ``clip`` name (or
        neither, for the card). Voice and subtitle preferences are the user's saved defaults; a
        real Windows voice renders with audio-fit timing exactly like the local review copy.
        """
        if not allowed_duration(duration, True):
            raise VideoError("영상 길이는 30초, 45초, 60초 중 선택하세요.")
        from newsflow.db.models import AIVideoPlan, AIVideoScene, AutopilotJob
        from newsflow.easy_setup import SetupError, preview_preferences, speech_preferences
        from newsflow.video.production_policy import check_draft, plan_policy, voice_allowed

        from .ai.production import read_contract

        with self.sessions() as session:
            contract = read_contract(session, plan_id)
            policy = plan_policy(session, plan_id)
            if policy:
                plan = session.get(AIVideoPlan, plan_id)
                draft = session.get(ContentDraft, draft_id)
                owner = session.get(AutopilotJob, policy["job_id"])
                scenes = list(session.scalars(select(AIVideoScene).where(AIVideoScene.plan_id == plan_id).order_by(AIVideoScene.position)))
                if (not plan or not draft or not owner or plan.draft_id != draft_id or plan.duration != duration
                        or plan.draft_revision != draft.revision or not plan.approved_at or not plan.reviewed_at
                        or owner.cancel_requested or owner.status in {"cancelled", "interrupted"}
                        or len(specs) != len(scenes) or len(scenes) != len(draft.content["scenes"])
                        or any(s.source != "generated" or s.status != "ready" or not s.reviewed
                               or not spec.get("clip") or spec.get("clip") != s.clip_name or spec.get("material")
                               or spec.get("sha256") != (s.clip_meta or {}).get("sha256") for s, spec in zip(scenes, specs))):
                    raise VideoError("모든 AI 장면의 승인·대본·클립 연결을 확인할 수 없어 합성을 차단했습니다.")
                options = policy["options"]
                from newsflow.intelligence.service import IntelligenceError
                try:
                    check_draft(self.sessions, draft, options, self.root)
                except IntelligenceError:
                    raise VideoError("수정한 대본의 자동 검사를 통과하기 전에는 음성·합성을 실행하지 않습니다.") from None
                if not voice_allowed(owner, draft, options):
                    raise VideoError("수정한 대본에 대한 ElevenLabs 외부 전송·음성 사용 동의가 다시 필요합니다.")

        store = clip_store or self.clip_store
        if store.root != self.clip_store.root:
            # _run reads clips from this program's own store; never accept one store and render another.
            raise VideoError("AI 생성 영상은 이 프로그램의 데이터 폴더에 받아 둔 파일만 합성할 수 있습니다.")
        clips = [spec.get("clip") or None for spec in specs]
        hashes = [spec.get("sha256") or None for spec in specs]
        clip_bytes = 0
        for name in clips:
            if not name:
                continue
            try:
                path = store.path(name)
            except ClipInvalidError:
                path = None
            if path is None or not path.is_file():
                raise VideoError("검증된 AI 생성 영상 파일을 찾지 못했습니다. 장면을 다시 생성하거나 카드로 바꾸세요.")
            clip_bytes += path.stat().st_size
        try:
            voice, size, position = preview_preferences(self.sessions)
        except SetupError:
            raise VideoError("기본 음성·자막 설정을 다시 저장하세요.") from None
        # Preserve new-job AI-scene voice choices across changes to global defaults.
        # Legacy/manual drafts keep their existing contract; no GUI dependency here.
        with self.sessions() as session:
            draft = session.get(ContentDraft, draft_id)
            run = session.get(IntelligenceRun, draft.run_id) if draft else None
            choice = run.options.get("production_context", {}) if run and isinstance(run.options, dict) else {}
            choice = choice if isinstance(choice, dict) else {}
            if contract:
                voice = contract["production"]["voice"]
            if not policy and not contract and choice.get("production_options_version") == 1 and choice.get("initial_video") == "higgsfield":
                voice = choice.get("initial_voice")
                if not isinstance(voice, str) or not voice or voice == "elevenlabs":
                    raise VideoError("이 작업의 ElevenLabs + Higgsfield 동시 합성은 지원하지 않습니다. 다른 음성으로 대체하지 않았습니다. 제작 화면에서 지원하는 조합을 직접 선택하세요.")
        try:
            speech = SpeechSettings(**contract["speech"]) if contract else speech_preferences(self.sessions)
        except TTSError:
            raise VideoError("음성 속도·쉼 설정을 다시 저장하세요.") from None
        if policy:
            voice, size, position = options["voice"], options["font_size"], options["subtitle_y"]
            speech = SpeechSettings(**options["speech"])
        elif contract:
            options = contract["production"]
            if options.get("version") == 2:
                size, position = options["font_size"], options["subtitle_y"]
        images = [spec.get("material") or "" for spec in specs]
        return self._start(
            draft_id, duration, voice, size, position, images, any(images), bool(policy or contract),
            speech=speech, fit_audio=voice != "offline-silence", clips=clips, ai_plan_id=plan_id,
            clip_hashes=hashes, clip_bytes=clip_bytes,
            **({"external_tts_consent": options.get("external_tts_consent") is True,
                "elevenlabs_config": options.get("elevenlabs")} if policy or contract else {}),
        )

    def voice_available(self, voice: str) -> bool:
        """True when the configured local provider lists the voice; never substitutes another."""
        if voice == "offline-silence":
            return True
        try:
            provider = self.tts or provider_for(voice, self.sessions, self.root)
            return voice in provider.voices()
        except TTSError:
            return False

    def _start(
        self,
        draft_id: int,
        duration: int,
        voice: str,
        font_size: int,
        subtitle_y: int,
        images: list[str] | None,
        asset_permission: bool,
        preview_only: bool,
        on_job: Callable[[int], None] | None = None,
        *,
        speech: SpeechSettings | None = None,
        fit_audio: bool = False,
        clips: list[str | None] | None = None,
        ai_plan_id: int | None = None,
        clip_hashes: list[str | None] | None = None,
        clip_bytes: int = 0,
        external_tts_consent: bool = False,
        elevenlabs_config: dict | None = None,
        effects: list[str] | None = None,
        image_article_ids: list[int | None] | None = None,
    ) -> int:
        speech = speech or SpeechSettings()
        if self.cancel.is_set():
            raise VideoError("프로그램 종료 중에는 새 영상을 제작할 수 없습니다.")
        images = images or []
        if any(name and name != "__card__" for name in images) and not asset_permission:
            raise VideoError("로컬 소재 이용 권한을 확인하세요.")
        if not self.guard.acquire(blocking=False):
            raise RenderBusy("이미 영상 제작이 실행 중입니다.")
        if self.future and not self.future.done():
            self.guard.release()
            raise RenderBusy("이미 영상 제작이 실행 중입니다.")
        try:
            self.lock.acquire(timeout=0)
        except Timeout:
            self.guard.release()
            raise RenderBusy("이미 영상 제작이 실행 중입니다.") from None
        except OSError:
            self.guard.release()
            raise VideoError("영상 잠금 파일의 접근 권한을 확인하세요.") from None
        job_id = None
        try:
            # Each AI clip is copied once into the job folder and once more encoded as a scene.
            need = (256 + duration * 4) * 1024 * 1024 + 2 * clip_bytes
            if shutil.disk_usage(self.root).free < need:
                if clip_bytes:
                    raise VideoError(
                        f"영상 제작을 위한 디스크 공간이 부족합니다. AI 생성 장면을 포함해 최소 약 {-(-need // (1024 * 1024))}MB를 확보하세요.")
                raise VideoError("영상 제작을 위한 디스크 공간이 부족합니다. 최소 약 500MB를 확보하세요.")
            with self.sessions.begin() as session:
                draft = session.get(ContentDraft, draft_id)
                if not draft:
                    raise VideoError("저장된 대본을 찾지 못했습니다.")
                from newsflow.intelligence.service import IntelligenceError, IntelligenceService
                from newsflow.intelligence.news_source_review import require_verified
                try:
                    require_verified(draft.content, draft.sources)
                except IntelligenceError as exc:
                    raise VideoError(str(exc)) from None

                try:
                    if (draft.sources or {}).get('origin') == 'original_trend_story':
                        from newsflow.trend.storage import verified_plan
                        if verified_plan(session, draft) is None:
                            raise ValueError('trend story changed')
                    else:
                        IntelligenceService.check_news_usage(draft.content, draft.sources)
                except (IntelligenceError, ValueError):
                    raise VideoError("미확인 사실이 포함될 수 있는 대본입니다. 뉴스 활용 수준을 확인하세요.") from None
                article_delivery = (draft.sources.get("presentation") or {}).get("delivery")
                if voice == "elevenlabs" and article_delivery in ("curious", "conversational", "urgent", "reflective"):
                    from .elevenlabs_tts import settings as voice_settings
                    from .news_narrator import for_news_draft
                    if elevenlabs_config is None:
                        elevenlabs_config = for_news_draft(voice_settings(self.sessions), draft.sources)
                    else:
                        elevenlabs_config = {**elevenlabs_config, "news_delivery": article_delivery}
                elif voice == "elevenlabs" and elevenlabs_config is None and draft.sources.get("news_narrator"):
                    from .news_narrator import for_news_draft
                    from .elevenlabs_tts import settings as voice_settings
                    elevenlabs_config = for_news_draft(voice_settings(self.sessions), draft.sources)
                if (draft.sources.get('news_usage_contract') or {}).get('narration_voice_profile'):
                    from .production_policy import check_draft

                    try:
                        check_draft(self.sessions, draft, {'voice': voice, 'speech': vars(speech),
                                                         'elevenlabs': elevenlabs_config}, self.root)
                    except IntelligenceError as exc:
                        raise VideoError(str(exc)) from None
                key = os.environ.get("NEWSFLOW_AI_API_KEY", "")
                if key and key in json.dumps(
                    {"content": draft.content, "sources": draft.sources}, ensure_ascii=False
                ):
                    raise VideoError("비밀정보가 포함된 초안은 영상으로 제작할 수 없습니다.")
                shortform = shortform_profile(draft.sources)
                if not allowed_duration(duration, shortform.enabled):
                    raise VideoError("15~35초 제작은 숏폼 강조로 생성한 대본을 선택하세요.")
                times = self.timings(draft.content, duration, trend=(draft.sources or {}).get('origin') == 'original_trend_story')
                if images and len(images) != len(times):
                    raise VideoError("장면별 소재 개수를 확인하세요.")
                if clips is not None and len(clips) != len(times):
                    raise VideoError("장면별 AI 생성 영상 개수를 확인하세요.")
                images = images or [""] * len(times)
                # AI plans retain their own approved per-scene visual contract.
                image_links = []
                if ai_plan_id is None:
                    try:
                        images, image_links = self.news_images.choose(
                            session, draft.sources, len(times), images, image_article_ids)
                    except (NewsImageError, RenderError) as exc:
                        raise VideoError(str(exc)) from None
                clips = clips or [None] * len(times)
                for name in images:
                    if name:
                        self.asset(name)
                if self.tts:
                    tts = self.tts
                else:
                    tts = provider_for(voice, self.sessions, self.root, external_consent=external_tts_consent,
                                       elevenlabs_config=elevenlabs_config)
                if voice not in tts.voices():
                    raise VideoError("설치된 음성 목록에서 음성을 선택하세요.")
                if effects is None:
                    effects = ["cut"] * len(draft.content["scenes"])
                if (not isinstance(effects, list) or len(effects) != len(draft.content["scenes"])
                        or any(effect not in {"cut", "fade"} for effect in effects)):
                    raise VideoError("각 장면의 효과를 확인하세요.")
                from .ai.production import read_contract
                strict_audio_fit = (draft.sources.get("script_method") in API_SCRIPT_METHODS or voice == "elevenlabs"
                                    or bool(ai_plan_id and read_contract(session, ai_plan_id)))
                audio_first = bool(ai_plan_id and (read_contract(session, ai_plan_id) or {}).get('audio_first'))
                image_first = (read_contract(session, ai_plan_id) or {}).get('image_first', {}) if ai_plan_id else {}
                native_scene_audio = image_first.get('native_audio') is True
                opening = None
                if ai_plan_id and clips[0] and draft.sources.get('origin') != 'original_trend_story':
                    from newsflow.db.models import AIVideoScene
                    from .news_headline import read_brief
                    prompt = session.scalar(select(AIVideoScene.prompt).where(
                        AIVideoScene.plan_id == ai_plan_id, AIVideoScene.position == 0,
                        AIVideoScene.clip_name == clips[0]))
                    opening = read_brief(prompt)
                render_scenes = composition_scenes(draft, image_first)
                plan = RenderPlan(
                    draft.content["title"],
                    [
                        ScenePlan((end - start) / 1000, s["narration"], s["caption"], effect=effect)
                        for (start, end), s, effect in zip(times, render_scenes, effects)
                    ],
                    [],
                    voice,
                    font_size,
                    subtitle_y,
                    speech,
                    fit_audio,
                    strict_audio_fit,
                    shortform,
                )
                plan.validate()
                project = VideoProject(
                    draft_id=draft.id,
                    title=draft.content["title"],
                    duration=duration,
                    snapshot={
                        **draft.content, "scenes": render_scenes, "draft_revision": draft.revision, "effects": list(effects),
                        "news_images": image_links,
                        **({"news_voice_direction": True} if voice == "elevenlabs" and not audio_first
                           and draft.sources.get("original_source_version")
                           and draft.sources.get("origin") != "original_trend_story" else {}),
                        **({"news_opening": opening} if opening else {}),
                        "shortform": asdict(shortform),
                        **({'audio_first': True} if audio_first else {}),
                        **({'native_scene_audio': True} if native_scene_audio else {}),
                        "speech": {"rate": speech.rate, "pause_ms": speech.pause_ms, "fit_audio": fit_audio,
                                   "strict_audio_fit": strict_audio_fit},
                        # Provenance: which reviewed AI clip (by content hash) each scene must use.
                        **({"ai_clips": [
                            {"position": index, "name": name, "sha256": digest}
                            for index, (name, digest) in enumerate(zip(clips, clip_hashes or [None] * len(clips)))
                            if name
                        ]} if any(clips) else {}),
                    },
                    sources=draft.sources,
                    preview_only=preview_only,
                    ai_plan_id=ai_plan_id,
                )
                session.add(project)
                session.flush()
                for index, ((start, end), scene, name, clip) in enumerate(
                    zip(times, render_scenes, images, clips)
                ):
                    session.add(
                        Scene(
                            project_id=project.id,
                            position=index,
                            start_ms=start,
                            end_ms=end,
                            narration=scene["narration"],
                            caption=scene["caption"],
                            material=name,
                            clip_name=clip,
                            ai_generated=bool(clip),
                        )
                    )
                session.add(
                    AudioTrack(
                        project_id=project.id,
                        provider=provider_name(voice),
                        voice=voice,
                    )
                )
                session.add(
                    SubtitleTrack(
                        project_id=project.id,
                        font_size=font_size,
                        position_y=subtitle_y,
                        cues=[
                            {"start_ms": start, "end_ms": end, "text": s["caption"]}
                            for (start, end), s in zip(times, render_scenes)
                        ],
                    )
                )
                job = RenderJob(project_id=project.id, output_name=f"video-{uuid4().hex}.mp4")
                session.add(job)
                session.flush()
                job_id = job.id
            if on_job:
                on_job(job_id)
            job_cancel = Event()
            with self.control:
                self.active_job_id, self.job_cancel = job_id, job_cancel
                if self.cancel.is_set():
                    job_cancel.set()
            self.future = self.executor.submit(self._run, job_id, tts, job_cancel)
            return job_id
        except Exception:
            try:
                if job_id is not None:
                    with self.sessions.begin() as session:
                        job = session.get(RenderJob, job_id)
                        job.status, job.message, job.finished_at = (
                            "failed",
                            "영상 제작 준비 기록에 실패했습니다. 다시 시도하세요.",
                            utcnow(),
                        )
                        session.scalar(
                            select(AudioTrack).where(AudioTrack.project_id == job.project_id)
                        ).status = "failed"
            finally:
                with self.control:
                    if self.active_job_id == job_id:
                        self.active_job_id, self.job_cancel = None, None
                self.lock.release()
                self.guard.release()
            raise

    def _progress(self, identifier: int, value: int) -> None:
        with self.sessions.begin() as session:
            job = session.get(RenderJob, identifier)
            job.progress = min(max(value, 0), 99)
            job.message = (
                "장면·음성 준비 중"
                if value < 10
                else ("영상 인코딩 중" if value < 95 else "완성 MP4 검증 중")
            )

    def _run(self, identifier: int, tts: TTSProvider, cancel: Event) -> None:
        published: Path | None = None
        try:
            with self.sessions() as session:
                job = session.get(RenderJob, identifier)
                project = session.get(VideoProject, job.project_id)
                scenes = list(
                    session.scalars(
                        select(Scene).where(Scene.project_id == project.id).order_by(Scene.position)
                    )
                )
                audio = session.scalar(select(AudioTrack).where(AudioTrack.project_id == project.id))
                subtitles = session.scalar(
                    select(SubtitleTrack).where(SubtitleTrack.project_id == project.id)
                )
                source_links = [
                    source for article in project.sources.get("articles", []) for source in article["sources"]
                ]
                output = self.output_path(job.output_name)
                title, voice, font_size, position_y = (
                    ("검토용 초안 · " if project.preview_only else "") + project.title,
                    audio.voice,
                    subtitles.font_size,
                    subtitles.position_y,
                )
                saved = project.snapshot.get("speech") or {}
                try:
                    speech = SpeechSettings(int(saved.get("rate", 0)), int(saved.get("pause_ms", 250)))
                except (TTSError, TypeError, ValueError):
                    speech = SpeechSettings()
                fit_audio = bool(saved.get("fit_audio")) and voice != "offline-silence"
                strict_audio_fit = saved.get("strict_audio_fit") is True
                effects = project.snapshot.get("effects", ["cut"] * len(scenes))
                if (not isinstance(effects, list) or len(effects) != len(scenes)
                        or any(effect not in {"cut", "fade"} for effect in effects)):
                    raise RenderError("저장된 장면 효과가 올바르지 않습니다.")
                caption_key, caption_design = None, {}
                if (project.sources.get("origin") != "original_trend_story" and
                        (project.sources.get("news_usage_contract") or project.sources.get("news_running_time") or project.snapshot.get("news_opening"))):
                    from .news_caption_retake import design_key, prior_design
                    caption_key = design_key(project, scenes, subtitles)
                    caption_design = prior_design(session, project.draft_id, caption_key)
                ai_clips = list(project.snapshot.get("ai_clips") or [])
                expected = {int(item["position"]): item.get("sha256") for item in ai_clips}
            with TemporaryDirectory(prefix=f"job-{identifier}-", dir=self.temporary) as directory:
                work = Path(directory)
                plans = []
                news_audio_timing = (project.sources.get("news_running_time") or {}).get("version") == 1 and voice != "offline-silence"
                for index, scene in enumerate(scenes):
                    image = None
                    image_link = next((row for row in project.snapshot.get("news_images", [])
                                       if row.get("position") == index), None)
                    if image_link and (scene.material or "") != image_link.get("name", ""):
                        raise RenderError("저장한 이미지 연결이 변경되었습니다. 새 작업에서 확인하세요.", kind="image")
                    if scene.material:
                        try:
                            # Recheck parent junctions/reparse points when the frozen job executes.
                            source_image = self.news_images.asset(scene.material) if image_link else self.asset(scene.material)
                        except (NewsImageError, RenderError):
                            raise RenderError("연결된 이미지 경로·형식을 확인하세요.", kind="image") from None
                        if image_link and image_link.get("sha256") and file_sha256(source_image) != image_link["sha256"]:
                            raise RenderError("저장한 이미지가 변경되었습니다. 이미지를 확인하고 새 작업을 만드세요.", kind="image")
                        image = work / f"asset-{index}.png"
                        with load_image(source_image) as asset:
                            asset.save(image, format="PNG")
                    clip, clip_format, clip_duration = None, "mov", None
                    if scene.clip_name:
                        # Copy, then re-validate the copy the renderer will actually read: it must be
                        # the reviewed file (same hash) and still a valid clip.
                        clip = work / f"clip-{index}.bin"
                        try:
                            shutil.copyfile(self.clip_store.path(scene.clip_name), clip)
                            if expected.get(index) and file_sha256(clip) != expected[index]:
                                raise ClipInvalidError()
                            clip_info = probe_clip(clip, self.engine.ffprobe)
                            clip_format = clip_info["format"]
                            if news_audio_timing or project.sources.get('origin') == 'original_trend_story':
                                clip_duration = clip_info['duration']
                            if project.snapshot.get('native_scene_audio') is True and not clip_info.get('has_audio'):
                                raise ClipInvalidError()
                        except (ClipInvalidError, OSError):
                            raise RenderError("AI 생성 장면 파일 검증에 실패했습니다.", kind="clip") from None
                    plans.append(
                        ScenePlan(
                            (scene.end_ms - scene.start_ms) / 1000, scene.narration, scene.caption, image,
                            clip=clip, ai_generated=bool(scene.ai_generated and clip), clip_format=clip_format,
                            effect=effects[index], clip_duration=clip_duration,
                            full_clip_fit=news_audio_timing or project.snapshot.get('audio_first') is True,
                            native_audio=bool(clip and project.snapshot.get('native_scene_audio') is True),
                            voice_focus=project.snapshot["scenes"][index].get("voice_focus", "")
                                        if index < len(project.snapshot.get("scenes") or []) else "",
                            voice_link=project.snapshot["scenes"][index].get("voice_link", "")
                                       if index < len(project.snapshot.get("scenes") or []) else "",
                            visual_brief=(str(project.snapshot['scenes'][index].get('material') or '')
                                          if index < len(project.snapshot.get('scenes') or []) else ''),
                            location_caption=(project.snapshot['scenes'][index].get('location_caption', '')
                                              if project.sources.get('origin') == 'original_trend_story'
                                              and index < len(project.snapshot.get('scenes') or []) else ''),
                        )
                    )
                from .news_pronunciation import article_names
                plan = RenderPlan(title, plans, source_links, voice, font_size, position_y, speech, fit_audio,
                                  strict_audio_fit, shortform_profile(project.snapshot),
                                  auto_story_timing=project.sources.get('origin') == 'original_trend_story',
                                  news_audio_timing=news_audio_timing, news_opening=project.snapshot.get("news_opening"),
                                  news_voice_direction=project.snapshot.get("news_voice_direction") is True,
                                  news_caption_design=caption_design,
                                  name_readings=article_names(project.sources.get("articles") or []),
                                  news_footage=bool(project.sources.get("news_usage_contract") or project.sources.get("news_running_time")))
                result, metadata = self.engine.render(
                    plan, work, tts, lambda value: self._progress(identifier, value), cancel
                )
                if caption_key and metadata.get("news_caption_design"):
                    metadata["news_caption_key"] = caption_key
                if cancel.is_set():
                    raise RenderError("영상 제작이 종료되었습니다.")
                if (
                    not result.resolve().is_relative_to(work.resolve())
                    or result.is_symlink()
                    or not result.is_file()
                ):
                    raise RenderError("렌더링 결과 경로가 잘못되었습니다.")
                # Exclusive creation never overwrites an existing user video.
                with output.open("xb") as target, result.open("rb") as source:
                    published = output
                    shutil.copyfileobj(source, target)
                    target.flush()
                    os.fsync(target.fileno())
            if cancel.is_set():
                raise RenderError("영상 제작이 종료되었습니다.")
            with self.sessions.begin() as session:
                job = session.get(RenderJob, identifier)
                job.status = "success" if metadata.get("playable") else "simulated"
                if ai_clips:
                    metadata = {**metadata, "ai_clips": ai_clips, "ai_plan_id": project.ai_plan_id}
                job.progress, job.metadata_json, job.finished_at = 100, metadata, utcnow()
                self._apply_timings(session, job.project_id, metadata)
                job.message = (
                    "MP4 제작 완료 · 사람의 내용/품질 검토 필요"
                    if job.status == "success"
                    else "Fake 렌더 시뮬레이션 완료 · 실제 MP4 아님"
                )
                visual = metadata.get("news_visual_review") or {}
                if visual.get("unresolved"):
                    job.message = "MP4 제작 완료 · " + " · ".join(visual["unresolved"])
                elif visual.get("repaired"):
                    fixed = ", ".join(str(number) for number in visual["repaired"])
                    job.message = f"MP4 제작 완료 · {fixed}번 장면 자동 교정 완료"
                name_issues = [issue for issue in metadata.get("automatic_quality", {}).get("issues", [])
                               if "고유명사" in issue]
                if name_issues:
                    job.message += " · " + " · ".join(name_issues)
                session.scalar(select(AudioTrack).where(AudioTrack.project_id == job.project_id)).status = (
                    "success" if job.status == "success" else "simulated"
                )
        except Exception as exc:  # noqa: BLE001 - sanitized adapter failure boundary
            cleanup_pending = False
            if published:
                try:
                    published.unlink(missing_ok=True)
                except OSError:
                    cleanup_pending = True
            hints = {
                "font": "한국어 글꼴 설정",
                "subtitle": "자막 길이·안전 영역",
                "dependency": "FFmpeg/ffprobe 설치·버전",
                "validation": "완성 MP4 코덱·해상도·길이·오디오",
                "clip": "AI 생성 장면 파일(형식·검토한 파일과 같은지)",
                "audio": "음성 길이",
                "image": "뉴스 이미지·경로·저장한 파일 변경 여부",
            }
            kind = (
                "음성 생성"
                if isinstance(exc, TTSError)
                else hints.get(getattr(exc, "kind", None), "FFmpeg·장면·파일 처리")
            )
            if isinstance(exc, FileExistsError):
                kind = "출력 파일명 충돌 (기존 파일 보존)"
            elif isinstance(exc, OSError) and exc.errno == 28:
                kind = "디스크 공간 부족"
            with self.sessions.begin() as session:
                job = session.get(RenderJob, identifier)
                job.status = "interrupted" if cancel.is_set() else "failed"
                job.message = (
                    f"{kind} 실패. 해당 단계의 설정과 승인 조건을 확인하세요. 자동 재시도하지 않습니다."
                    if job.status == "failed"
                    else "사용자 취소 또는 프로그램 종료로 영상 제작이 중단되었습니다."
                )
                job.metadata_json = {**(job.metadata_json or {}), "failure_stage": (
                    "voice" if isinstance(exc, TTSError) else "disk" if isinstance(exc, OSError) and exc.errno == 28
                    else getattr(exc, "kind", "unknown"))}
                if isinstance(exc, SubscriptionError) and job.status == "failed":
                    job.message = exc.user_message + " · 자동 재시도 없음"
                if isinstance(exc, PaymentRequiredError) and job.status == "failed":
                    job.message = str(PaymentRequiredError())
                if getattr(exc, "kind", None) == "audio_review" and job.status == "failed":
                    job.message = (
                        "음성 분량 검토 필요. 목표 길이에 맞게 대본을 수정한 뒤 다시 제작하세요. "
                        "긴 무음 추가·음성 축약·가속·추가 API 요청은 실행하지 않았습니다."
                    )
                if cleanup_pending:
                    job.message += " · 생성 파일 정리 실패; 출력 폴더를 수동 확인하세요."
                code = getattr(exc, "exit_code", None)
                if isinstance(code, int):
                    job.message += f" · 종료 코드 {code}"
                job.finished_at = utcnow()
                session.scalar(
                    select(AudioTrack).where(AudioTrack.project_id == job.project_id)
                ).status = job.status
        else:
            if metadata.get("playable"):
                from newsflow.studio.video_covers import schedule
                schedule(self, identifier, is_render=True)
        finally:
            with self.control:
                if self.active_job_id == identifier:
                    self.active_job_id, self.job_cancel = None, None
            self.lock.release()
            self.guard.release()

    @staticmethod
    def _apply_timings(session: Session, project_id: int, metadata: dict) -> None:
        """Persist audio-fit scene boundaries so subtitles and the stored plan match the MP4."""
        timings = metadata.get("scene_timings")
        if not isinstance(timings, list) or not timings:
            return
        scenes = list(
            session.scalars(select(Scene).where(Scene.project_id == project_id).order_by(Scene.position))
        )
        subtitles = session.scalar(select(SubtitleTrack).where(SubtitleTrack.project_id == project_id))
        if len(scenes) != len(timings) or subtitles is None:
            return
        start = frames = 0
        measured = metadata.get("timing_mode") == "news_narration"
        cues = []
        for index, (scene, timing) in enumerate(zip(scenes, timings)):
            seconds = float(timing.get("seconds", 0))
            end = scenes[-1].end_ms if index == len(scenes) - 1 else start + round(seconds * 1000)
            if measured:
                frames += round(seconds * 30)
                end = round(frames * 1000 / 30)
            scene.start_ms, scene.end_ms = start, end
            if "narration" in timing:
                scene.narration = timing["narration"]
                scene.caption = timing["caption"]
            sentence_cues = timing.get("sentence_cues", [])
            if sentence_cues:
                cues.extend({"start_ms": start + cue["start_ms"], "end_ms": start + cue["end_ms"],
                             "text": cue["text"]} for cue in sentence_cues)
            else:
                cues.append({"start_ms": start, "end_ms": min(end, start + round(
                    timing.get("audio_seconds", seconds) * 1000)), "text": scene.caption})
            start = end
        subtitles.cues = cues
        if measured:
            project = session.get(VideoProject, project_id)
            project.duration = max(1, round(start / 1000))
            project.snapshot = {**project.snapshot, "final_duration_ms": start, "planned_duration": metadata["target_duration"]}

    def request_cancel(self, job_id: int) -> bool:
        """Cancel only the matching running job; a later render gets a fresh Event."""
        with self.control:
            if self.active_job_id != job_id or self.job_cancel is None:
                return False
            self.job_cancel.set()
            return True

    def output_path(self, name: str) -> Path:
        if not re.fullmatch(r"video-[0-9a-f]{32}\.mp4", name):
            raise VideoError("결과 파일명이 안전하지 않습니다.")
        path = self.outputs / name
        if path.is_symlink() or not path.resolve().is_relative_to(self.outputs.resolve()):
            raise VideoError("결과 파일 경로를 확인하세요.")
        return path

    def recover(self) -> None:
        if self.guard.locked():
            return
        try:
            with self.lock.acquire(timeout=0):
                with self.sessions.begin() as session:
                    for job in session.scalars(select(RenderJob).where(RenderJob.status == "running")):
                        job.status, job.message, job.finished_at = (
                            "interrupted",
                            "이전 영상 제작이 중단되었습니다. 자동 재실행하지 않습니다.",
                            utcnow(),
                        )
                        session.scalar(
                            select(AudioTrack).where(AudioTrack.project_id == job.project_id)
                        ).status = "interrupted"
                for directory in self.temporary.iterdir():
                    if (
                        directory.is_dir()
                        and not directory.is_symlink()
                        and re.fullmatch(r"job-[0-9]+-[a-zA-Z0-9_-]+", directory.name)
                    ):
                        shutil.rmtree(directory)
        except Timeout:
            pass  # Another process still owns an active render.

    def close(self) -> None:
        self._codex_stop.set()
        self.cancel.set()
        with self.control:
            if self.job_cancel is not None:
                self.job_cancel.set()
        self.executor.shutdown(wait=True, cancel_futures=False)
