"""Preserve the originally rendered ASS styling and move only its event timestamps."""
from bisect import bisect_left
from hashlib import sha256
import json
import re

from sqlalchemy import select

from newsflow.db.models import RenderJob, VideoProject


def design_key(project, scenes, subtitles):
    snapshot = project.snapshot
    # The duration of the recorded voice and the selected speaker are intentionally absent.
    visual = {
        "title": project.title, "preview": project.preview_only,
        "clips": snapshot.get("ai_clips"), "images": snapshot.get("news_images"),
        "opening": snapshot.get("news_opening"), "effects": snapshot.get("effects"),
        "shortform": {k:v for k,v in (snapshot.get("shortform") or {}).items() if k not in ("speed", "target_seconds")},
        "subtitles": [subtitles.font_size, subtitles.position_y],
        "scenes": [[s.position,s.narration,s.caption,s.material,s.clip_name] for s in scenes],
        "focus": [s.get("voice_focus","") for s in snapshot.get("scenes",[])],
    }
    return sha256(json.dumps(visual,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def prior_design(session, draft_id, key):
    meta = RenderJob.metadata_json
    return session.scalar(select(meta["news_caption_design"]).join(VideoProject)
        .where(VideoProject.draft_id == draft_id, RenderJob.status == "success",
               meta["news_caption_key"].as_string() == key)
        .order_by(RenderJob.id.desc()).limit(1)) or {}


def _anchors(cues):
    anchors = {}
    offset = 0
    for cue in cues:
        words = cue["text"].split()
        count = sum(map(len,words))
        if not count:
            continue
        start, end = cue["start_ms"], cue["end_ms"]
        anchors[offset, "start"] = start
        times = cue.get("word_starts_ms", [])
        used = 0
        for i, word in enumerate(words):
            if i:
                time = times[i] if len(times)==len(words) else round(start+(end-start)*used/count)
                anchors[offset+used,"start"] = anchors[offset+used,"end"] = time
            used += len(word)
        offset += count
        anchors[offset, "end"] = end
    return anchors


def _ms(value):
    h,m,s = value.split(":")
    return round((int(h)*3600+int(m)*60+float(s))*1000)


def _timestamp(cs):
    return f"{cs//360000}:{cs//6000%60:02}:{cs//100%60:02}.{cs%100:02}"


def restore(path, saved, cues):
    old, new = _anchors(saved["cues"]), _anchors(cues)
    original = saved["ass"]
    if old == new:
        path.write_text(original,encoding="utf-8-sig")
        return
    # Distinct maps retain pauses between one caption ending and the next starting.
    same_text = "".join("".join(c["text"].split()) for c in saved["cues"]) == "".join("".join(c["text"].split()) for c in cues)
    def mapper(edge):
        pairs = {min(old.values()):min(new.values()),max(old.values()):max(new.values())}
        if same_text:
            for boundary in sorted(old.keys() & new.keys(), key=lambda k:k[1]==edge):
                pairs[old[boundary]] = new[boundary]
        keys = sorted(pairs)
        def map_time(value):
            i=bisect_left(keys,value)
            # ASS stores centiseconds; recover the corresponding original anchor.
            near=min(keys[max(0,i-1):i+1],key=lambda k:abs(k-value))
            if abs(near-value)<=5 or not 0<i<len(keys):
                return round(pairs[near]/10)
            a,b=keys[i-1:i+1]
            return round((pairs[a]+(pairs[b]-pairs[a])*(value-a)/(b-a))/10)
        return map_time
    start,end=mapper("start"),mapper("end")
    def retime(m):
        a=start(_ms(m[1])); b=max(a+1,end(_ms(m[2])))
        return f"Dialogue: 0,{_timestamp(a)},{_timestamp(b)},"
    changed=re.sub(r"^Dialogue: 0,([\d:.]+),([\d:.]+),",retime,original,flags=re.M)
    path.write_text(changed,encoding="utf-8-sig")
