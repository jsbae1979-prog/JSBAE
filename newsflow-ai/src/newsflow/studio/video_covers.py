"""Local studio posters for image motion, legacy character and rendered news/trend movies."""
from __future__ import annotations

import hashlib
import io
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from threading import BoundedSemaphore

from filelock import FileLock
from PIL import Image, ImageFilter, ImageOps, ImageStat

from newsflow.character import studio_covers as covers
from newsflow.character.registry import atomic_json, safe_path
from newsflow.video.ai.clips import probe_clip
from newsflow.video.engine import FFmpegAdapter

_queue = ThreadPoolExecutor(max_workers=1, thread_name_prefix="local-poster")
_analysis = BoundedSemaphore(1)
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Movie:
    key: str
    path: Path
    folder: Path
    version: str
    source: Path | None = None
    source_hash: str = ""
    prior: str = ""

    @property
    def project(self):
        # Reuse the character cover manifest and immutable JPEG format.
        return {"output": "final-1.mp4", "output_sha256": self.version}

    def info(self):
        safe_path(self.folder, self.path.parent)
        return covers.read(self.folder, self.project)

    def url(self, name):
        return f"/api/studio/video-covers/{self.key}/{name}"

    def selected(self, fallback):
        try:
            if not self.folder.is_dir():
                return fallback
            info = self.info()
            if info:
                return self.url(info["files"][info["selected"]])
        except (OSError, ValueError, TypeError):
            pass
        return fallback


def rendered(identifier, path):
    # RenderJob paths are immutable; invalidate even an in-place local re-edit.
    s = path.stat()
    version = hashlib.sha256(f"{path.name}:{s.st_size}:{s.st_mtime_ns}:{s.st_ino}".encode()).hexdigest()
    return Movie(f"news-{identifier}", path, path.parent / "covers" / path.stem, version)


def character(folder, job):
    key = job["id"]
    if not re.fullmatch("[a-f0-9]{32}", key) or folder.name != key:
        raise ValueError
    image = bool(job.get("direct_video") and job.get("image_draft_id"))
    clips = job.get("scenes") or []
    clip = clips[0] if len(clips) == 1 and clips[0].get("state") == "downloaded" else {}
    if job["state"] == "completed":
        path, version = folder / "final.mp4", job["output"]["sha256"]
    elif image and job["state"] == "clips_review" and re.fullmatch(r"scene-1(?:-t\d+)?\.mp4", clip.get("file", "")):
        path, version = folder / clip["file"], clip["sha256"]
    else:
        raise ValueError
    if not re.fullmatch("[a-f0-9]{64}", version):
        raise ValueError
    return Movie("character-" + key, path, folder / "covers", version,
                 folder / "reference.png" if image else None, job.get("reference_sha256"), clip.get("sha256"))


def card(job, path, fallback=None):
    try:
        movie = character(path.parent, job) if isinstance(job, dict) else rendered(job.id, path)
        return movie.selected(fallback)
    except (ValueError, OSError, TypeError, KeyError):
        return fallback


def _portrait(image):
    # Never cut off the source's text, hands or props to fit a vertical card.
    image = image.convert("RGB")
    if image.size == covers.SIZE:
        return image
    fit = ImageOps.contain(image, covers.SIZE, Image.Resampling.LANCZOS)
    if fit.size == covers.SIZE:
        return fit
    base = ImageOps.fit(image, (144, 256)).filter(ImageFilter.GaussianBlur(9))
    base = Image.blend(base, Image.new("RGB", base.size, "#081629"), .42).resize(covers.SIZE)
    base.paste(fit, ((base.width - fit.width)//2, (base.height - fit.height)//2))
    return base


def _source(movie):
    if not movie.source or not movie.source.is_file():
        return None
    try:
        path = safe_path(movie.source, movie.path.parent)
        if path.stat().st_size > 24 * 1024**2 or covers.digest(path) != movie.source_hash:
            return None
        with Image.open(path) as im:
            if im.width * im.height > 24_000_000:
                return None
            return _portrait(ImageOps.exif_transpose(im))
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def _jpeg(image):
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=92, subsampling=0)
    return buf.getvalue()


def _generate(movie, ffmpeg, ffprobe):
    path = safe_path(movie.path, movie.path.parent)
    if movie.key.startswith("character-") and covers.digest(path) != movie.version:
        raise ValueError
    binary = FFmpegAdapter.executable("ffmpeg", ffmpeg)
    seconds = probe_clip(path, ffprobe, max_seconds=365)["duration"]
    groups = covers._candidates(binary, path, seconds, {})
    times = list(dict.fromkeys(t for group in groups for t, _ in group))
    previews = {}
    def frame(t, width, height):
        vf = f"scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos,setsar=1,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2"
        raw = covers._decode(binary, path, vf, 1, min(t, seconds - .08))
        return Image.frombytes("RGB", (width, height), raw)
    for t in times:
        try:
            previews[t] = frame(t, 216, 384)
        except ValueError:
            continue
    if len(previews) < 2:
        raise ValueError
    faces = covers._faces(previews)
    first = _source(movie)
    at = None
    if first is None:
        at = next(t for t in times if t in previews)
        first = frame(at, *covers.SIZE)
    features = first.resize((24, 40))
    def score(t):
        sample = previews[t]
        luminance = sample.convert("L")
        detail = ImageStat.Stat(luminance.filter(ImageFilter.FIND_EDGES).crop((3, 3, 213, 381))).mean[0]
        change = covers._distance(sample.resize(features.size), features)
        stats = ImageStat.Stat(luminance)
        # Prefer distinct, sharp action/reaction beats. No overlay on baked-in text.
        return (23 < stats.mean[0] < 237 and stats.stddev[0] > 10,
                change > 7 and (at is None or abs(at-t) > seconds*.13),
                bool(faces.get(t)), min(40, change)*.46 + min(28, detail) - times.index(t)*.55)
    second = max((t for t in previews if t != at), key=score)
    b = frame(second, *covers.SIZE)
    static = covers._distance(b.resize(features.size), features) < 2
    if static:
        # A genuine still gets a framed alternative, never a fabricated action.
        b = ImageOps.expand(ImageOps.contain(b, (1026, 1824)), border=(27, 48), fill="#163053")
    return [_jpeg(first), _jpeg(b)], {
        "a": {"source": "reference" if at is None else "frame", "seconds": at},
        "b": {"source": "framed" if static else "frame", "seconds": second},
        "added_text": False, "examined": len(previews), "face_candidates": sum(bool(v) for v in faces.values()),
    }


def update(movie, choice, ffmpeg=None, ffprobe=None):
    folder = safe_path(movie.folder, movie.path.parent)
    if not movie.path.is_file() or choice not in ("prepare", "a", "b"):
        raise ValueError
    folder.mkdir(parents=True, exist_ok=True)
    with FileLock(safe_path(folder / "covers.lock", folder), timeout=60):
        info = movie.info()
        if choice == "prepare" and not info:
            with _analysis:
                pictures, review = _generate(movie, ffmpeg, ffprobe)
            if not movie.path.is_file() or (movie.key.startswith("news-") and rendered(0,movie.path).version != movie.version):
                raise ValueError
            covers.store_pair(folder, movie.project, pictures, review=review)
            info = movie.info()
            if movie.prior and movie.prior != movie.version:
                previous = covers.read(folder, dict(movie.project, output_sha256=movie.prior))
                if previous:
                    choice = previous["selected"]
        if not info:
            raise ValueError
        if choice in covers.SLOTS and info["selected"] != choice:
            info["selected"] = choice
            atomic_json(covers.record(folder, movie.project), info, folder)
        return info


def _build(service, key, is_render):
    try:
        if is_render:
            movie = news_movie(service, key)
            service = service.engine
        else:
            movie = character(service.folder(key), service.read(key))
        update(movie, "prepare", getattr(service, "ffmpeg", None), getattr(service, "ffprobe", None))
    except Exception:
        log.warning("Local thumbnail unavailable; original retained, retry from preview (%s)", key)


def schedule(service, key, *, is_render=False):
    try:
        _queue.submit(_build, service, key, is_render)
    except RuntimeError:
        log.warning("Thumbnail postponed during shutdown")


def news_movie(service, key):
    from newsflow.db.models import RenderJob
    from newsflow.publishing.service import PublishingService
    with service.sessions() as db:
        job = db.get(RenderJob, int(key))
        if not job:
            raise ValueError
        return rendered(job.id, PublishingService(service.sessions, service.outputs).media_path(job))
