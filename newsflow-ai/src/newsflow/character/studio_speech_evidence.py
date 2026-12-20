"""Read-only evidence for reviewing the recognized speech in a scene."""
import math

from .studio_speech_review import _norm


def speech_segments(report, cast):
    if not isinstance(report, dict):
        return []
    evidence = report.get("evidence")
    if not isinstance(evidence, dict) or not isinstance(evidence.get("segments"), list):
        return []
    planned = evidence.get("planned") or []
    if not isinstance(planned, list):
        planned = []
    names = {member["id"]: member.get("name") for member in cast
             if isinstance(member, dict) and isinstance(member.get("id"), str)}
    approved = {(cue.get("start"), cue.get("end"), cue["text"]): cue.get("speaker")
                for cue in (report.get("cues") or []) if isinstance(cue, dict) and isinstance(cue.get("text"), str)
                and type(cue.get("start")) in (int, float) and type(cue.get("end")) in (int, float)
                and report.get("status") == "pass"}
    rows = []
    next_line = 0
    for segment in evidence["segments"]:
        if not isinstance(segment, dict):
            continue
        text, start, end = (segment.get(key) for key in ("text", "start", "end"))
        if not isinstance(text, str) or not text.strip():
            continue
        if not all(type(t) in (float, int) and math.isfinite(t) for t in (start, end)) or not 0 <= start < end:
            continue
        confidence = segment.get("confidence")
        row = {"start":start, "end":end, "text":text, "matched":False}
        # Match observed words to the next planned line only. This is evidence
        # of wording and order, never identification of the actual speaker.
        line = planned[next_line] if next_line < len(planned) else None
        speaker = None
        if (start, end, text) in approved:
            row["matched"] = True
            speaker = approved[(start, end, text)]
        elif (isinstance(line, dict) and isinstance(line.get("text"), str) and _norm(text)
                and _norm(text) == _norm(line["text"]) and evidence.get("language") == "ko"
                and segment.get("speech_activity") is True and type(confidence) in (int, float)
                and .55 <= confidence <= 1):
            row["matched"] = True
            speaker = line.get("speaker")
            next_line += 1
        if isinstance(speaker, str) and isinstance(names.get(speaker), str):
            row["planned_speaker"] = names[speaker]
        rows.append(row)
    return rows
