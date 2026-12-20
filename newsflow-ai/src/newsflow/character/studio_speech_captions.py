"""Map measured utterances into the edited film and export editable subtitles."""
from __future__ import annotations

import json
import math
import textwrap


def measured_cues(items, scene_id, *, offset, trim, duration, scale=1, source):
    if not isinstance(items, list):
        raise ValueError("실제 발화 구간 목록을 확인하세요.")
    result = []
    for cue in items:
        if not isinstance(cue, dict):
            raise ValueError("실제 발화 구간을 확인하세요.")
        start, end = cue.get("start"), cue.get("end")
        if any(type(v) not in (float, int) or not math.isfinite(v) for v in (start, end)):
            raise ValueError("실제 발화 시간을 확인하세요.")
        text = cue.get("text")
        if not isinstance(text, str) or not text.strip() or start < 0 or end <= start or end > duration + .12:
            raise ValueError("인식한 발화 문구와 원본 시간을 확인하세요.")
        left, right = max(trim, start), min(duration, end)
        if right <= left:
            continue
        speaker = cue.get("speaker") or ""
        if not isinstance(speaker, str):
            raise ValueError("화자 이름을 확인하세요.")
        result.append(dict(scene_id=scene_id, speaker=speaker, source=source,
                           start=round(offset + (left-trim)*scale, 4),
                           end=round(offset + (right-trim)*scale, 4), text=" ".join(text.split())))
    return result


def srt_time(seconds):
    mins, ms = divmod(round(seconds * 1000), 60000)
    hours, minutes = divmod(mins, 60)
    sec, ms = divmod(ms, 1000)
    return f"{hours:02d}:{minutes:02d}:{sec:02d},{ms:03d}"


def write_transcript(work, cues):
    srt = []
    for n, cue in enumerate(cues, 1):
        text = textwrap.fill(cue["text"], width=22, break_long_words=True)
        srt.append(f'{n}\n{srt_time(cue["start"])} --> {srt_time(cue["end"])}\n{text}\n')
    (work / "captions.srt").write_text("\n".join(srt), encoding="utf-8-sig")
    (work / "captions.json").write_text(json.dumps({"version":1, "timebase":"seconds", "cues":cues},
                                                  ensure_ascii=False, indent=2), encoding="utf-8")
