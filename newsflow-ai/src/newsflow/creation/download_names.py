"""Readable image studio export names. Internal paths and receipt keys stay immutable."""
from __future__ import annotations

import re
import unicodedata

from sqlalchemy.exc import SQLAlchemyError

from newsflow.character.image_caption import input_caption
from newsflow.db.models import IntelligenceRun


def _stem(value):
    if not isinstance(value, str):
        return ""
    value = unicodedata.normalize("NFC", value)
    value = "".join(" " if unicodedata.category(c) in {"Cc", "Cf", "Cs"} else c for c in value)
    value = re.sub(r'[<>:"/\\|?*]+|\.{2,}', " ", value)
    value = " ".join(value.split()).strip(" .")
    value = re.sub(r"(?i)(?:\.(?:mp4|mov|jpe?g|png))+$", "", value).strip(" .")
    if len(value) > 32:
        value = value[:32]
        if value.rfind(" ") >= 22:
            value = value.rsplit(" ", 1)[0]
        value = value.rstrip(" .")
    if re.fullmatch(r"(?i)CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]", value.partition(".")[0].strip()):
        value = "_" + value
    return value


def image_stem(sessions, draft_id, *, caption=None, topic=None):
    if type(draft_id) is not int:
        return None
    if caption is None or (not caption and not topic):
        try:
            if sessions is not None:
                with sessions() as session:
                    draft = session.get(IntelligenceRun, draft_id)
                    if draft and draft.kind == "image_draft" and isinstance(draft.result, dict):
                        prompt = draft.result.get("prompt")
                        if isinstance(prompt, str):
                            if caption is None:
                                caption = input_caption(prompt)
                            topic = topic or prompt
        except SQLAlchemyError:
            # A missing or unavailable draft must not prevent saving a verified file.
            pass
    first_line = topic.strip().partition("\n")[0] if isinstance(topic, str) else ""
    return _stem(caption) or _stem(first_line) or f"이미지 {draft_id}"


def video_stem(sessions, job):
    if not job.get("direct_video"):
        return None
    profile = job.get("character") or {}
    return image_stem(sessions, job.get("image_draft_id"), caption=profile.get("image_caption"),
                      topic=job.get("topic"))


def motion_stem(sessions, run_id):
    try:
        with sessions() as session:
            row = session.get(IntelligenceRun, run_id)
            if not row or row.kind != "image_motion":
                return None
            draft_id = (row.options or {}).get("draft_id")
    except SQLAlchemyError:
        return None
    return image_stem(sessions, draft_id)
