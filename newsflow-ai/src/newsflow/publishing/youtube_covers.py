"""Set one approved local JPEG after YouTube finishes processing. Never re-post video."""
from __future__ import annotations

import hashlib
import io
import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path

from PIL import Image
from sqlalchemy import select

from newsflow.character import studio_covers
from newsflow.character.registry import safe_path
from newsflow.db.models import AppSetting, IntelligenceRun, PublishEvidence, PublishJob
from newsflow.oauth.contracts import YOUTUBE_UPLOAD_SCOPE
from newsflow.studio.video_covers import character, rendered

PREFIX = "yt-cover:v1:"
VIDEO = re.compile(r"[A-Za-z0-9_-]{11}")
CHANNEL = re.compile(r"UC[A-Za-z0-9_-]{22}")
READ = "https://www.googleapis.com/youtube/v3/videos?part=processingDetails,snippet&id="
WRITE = "https://youtube.googleapis.com/upload/youtube/v3/thumbnails/set?uploadType=media&videoId="
MESSAGES = {
    "wait": "영상 처리 후 대표 썸네일 적용 예정",
    "sending": "썸네일 전송 중",
    "saved": "대표 썸네일 적용 완료",
    "unknown": "썸네일 반영 미확인 · YouTube 스튜디오에서 확인하세요",
    "rejected": "썸네일 거절 · 채널 인증과 업로드 한도를 확인하세요",
    "access": "썸네일 미적용 · 채널 연결과 권한을 확인하세요",
    "timeout": "영상 처리 지연 · YouTube 스튜디오에서 썸네일을 확인하세요",
    "missing": "선택한 썸네일 파일을 확인하세요",
    "failed": "YouTube 영상 처리 실패 · 썸네일 미적용",
}


def selected(project, path, sha):
    """Freeze a named immutable JPEG at approval, never re-read a later choice."""
    try:
        path = Path(path)
        family, key = project.split(":")
        if family == "news":
            info = rendered(int(key), path).info()
        elif family == "character-studio" and path.parent.name == key:
            info = studio_covers.read(path.parent, {"output": path.name, "output_sha256": sha})
        elif family == "character" and path.parent.name == key:
            raw = safe_path(path.parent / "jobs.json", path.parent)
            movie = character(path.parent, json.loads(raw.read_bytes()))
            info = movie.info() if movie.version == sha and movie.path == path else None
        else:
            return None
        return info["files"][info["selected"]] if info else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def enqueue(db, video, source, receipt):
    if not VIDEO.fullmatch(str(video)) or db.get(AppSetting, PREFIX + video):
        return
    data = dict(source=source, receipt=receipt, state="wait", attempts=0, due=0)
    db.add(AppSetting(key=PREFIX + video, value=json.dumps(data)))


def _context(db, state, task, video):
    if task["source"] == "motion":
        row = db.get(IntelligenceRun, task["receipt"])
        if not (row and row.kind == "image_video_publish" and row.provider == "youtube"
                and row.status == "published" and row.evidence.get("userApproved") is True
                and row.result.get("remoteId") == video):
            raise ValueError
        opt = row.options
        kind, key = opt["project"].split(":")
        if not re.fullmatch("[a-f0-9]{32}", key):
            raise ValueError
        if kind == "character-studio":
            folder = state.character_studio.folder(key)
        elif kind == "character":
            folder = state.character.folder(key) / "covers"
        else:
            raise ValueError
        return row, int(opt["account"]), opt["identity"], folder, opt["thumbnail"]
    if task["source"] != "render":
        raise ValueError
    row = db.get(PublishJob, task["receipt"])
    if not row or row.platform != "youtube" or row.status != "uploaded":
        raise ValueError
    def evidence(kind):
        return db.scalar(select(PublishEvidence).where(
            PublishEvidence.kind == kind, PublishEvidence.draft_id == row.draft_id,
            PublishEvidence.payload["job_id"].as_integer() == row.id)).payload
    sent, done = evidence("youtube_upload_request"), evidence("youtube_upload_result")
    if (sent.get("user_approved") is not True or done.get("video_id") != video or done.get("status") != "uploaded"
            or any(sent[k] != done[k] for k in ("account_id", "channel_id", "media_sha256"))):
        raise ValueError
    from newsflow.db.models import RenderJob
    name = db.get(RenderJob, sent["render_job_id"]).output_name
    if not re.fullmatch(r"video-[a-f0-9]{32}\.mp4", name):
        raise ValueError
    return row, sent["account_id"], sent["channel_id"], state.video.outputs / "covers" / Path(name).stem, sent["thumbnail"]


def _jpeg(folder, name):
    match = studio_covers.COVER.fullmatch(name)
    if not match:
        raise ValueError
    file = safe_path(folder / name, folder)
    if not 4 <= file.stat().st_size <= 16 * 1024**2:
        raise ValueError
    raw = file.read_bytes()
    if hashlib.sha256(raw).hexdigest() != match[1]:
        raise ValueError
    with Image.open(io.BytesIO(raw)) as image:
        if image.format != "JPEG" or image.size != studio_covers.SIZE:
            raise ValueError
        if len(raw) > 2 * 1024**2:
            buf = io.BytesIO()
            image.convert("RGB").save(buf, "JPEG", quality=86, optimize=True)
            raw = buf.getvalue()
        else:
            image.verify()
    if len(raw) > 2 * 1024**2:
        raise ValueError
    return raw


def send(transport, video, channel, bundle, data, claim):
    """Only processing checks can repeat. Commit the sending state before POST."""
    if (not VIDEO.fullmatch(video) or not CHANNEL.fullmatch(channel)
            or bundle.expires_at <= datetime.now(UTC)
            or not {YOUTUBE_UPLOAD_SCOPE, "https://www.googleapis.com/auth/youtube.readonly"}.issubset(bundle.scopes)):
        return "access"
    auth = {"Authorization": "Bearer " + bundle.access_token.get_secret_value()}
    try:
        reply = transport.request("GET", READ+video, auth, b"")
        if reply.status in (401,403):
            return "access"
        if reply.status != 200:
            return "wait"
        items = json.loads(reply.body)["items"]
        if not items:
            return "wait"
        item, = items
        if item["id"] != video or item["snippet"]["channelId"] != channel:
            return "access"
        status = item.get("processingDetails", {}).get("processingStatus")
        if status in ("failed","terminated"):
            return "failed"
        if status != "succeeded":
            return "wait"
    except Exception:
        return "wait"
    if not claim():
        return "unknown"
    try:
        response = transport.request("POST", WRITE+video, {**auth, "Content-Type": "image/jpeg",
                                     "Content-Length": str(len(data))}, data)
        if response.status in (400,401,403,404,413):
            return "rejected"
        if response.status == 200:
            payload = json.loads(response.body)
            if payload.get("kind") == "youtube#thumbnailSetResponse" and payload.get("items"):
                return "saved"
    except Exception:
        pass
    return "unknown"


def _persist(db, setting, task, row, status, now):
    task["state"] = status
    task["due"] = now + (min(120, 5 * 2**min(task["attempts"],5)) if status == "wait" else 180)
    if row is not None:
        row.message = row.message.split(" · 표지 ")[0] + " · 표지 " + MESSAGES[status]
    if status in ("wait","sending"):
        setting.value = json.dumps(task)
    else:
        # Keep the outcome with the original receipt. Never requeue an ambiguous POST.
        if isinstance(row, IntelligenceRun):
            row.result = {**row.result, "thumbnailStatus":status}
        elif isinstance(row, PublishJob):
            db.add(PublishEvidence(kind="youtube_thumbnail_result", draft_id=row.draft_id,
                                   payload={"job_id":row.id,"status":status,"video_id":setting.key[len(PREFIX):]}))
        db.delete(setting)


def tick(state, access, transport):
    """One due approved upload per worker tick. No discovery of old uploads."""
    now = int(time.time())
    with state.sessions.begin() as db:
        candidates = db.scalars(select(AppSetting).where(AppSetting.key.startswith(PREFIX)))
        for setting in candidates:
            job = json.loads(setting.value)
            if job["due"] <= now:
                break
        else:
            return
        key, original = setting.key, setting.value
        video = key[len(PREFIX):]
        try:
            row, account, channel, folder, name = _context(db, state, job, video)
        except (OSError, AttributeError, ValueError, TypeError, KeyError):
            db.delete(setting)
            return
        if job["state"] != "wait" or job["attempts"] >= 18:
            _persist(db, setting, job, row, "unknown" if job["state"]!="wait" else "timeout", now)
            return

    def commit(status):
        nonlocal original
        with state.sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            setting = db.get(AppSetting, key)
            if not setting or setting.value != original:
                return False
            current, *rest = _context(db, state, job, video)
            if rest != [account, channel, folder, name]:
                return False
            _persist(db, setting, job, current, status, int(time.time()))
            original = setting.value
        return True

    try:
        data = _jpeg(folder, name)
    except (ValueError, TypeError, OSError):
        commit("missing")
        return
    try:
        bundle, owner = access(account)
        if owner != channel:
            raise ValueError
    except Exception:
        commit("access")
        return
    job["attempts"] += 1
    outcome = send(transport, video, channel, bundle, data, lambda: commit("sending"))
    commit(outcome)
