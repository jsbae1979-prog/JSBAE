"""Check positioned news subtitles against locally detected faces at visible cue times."""
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from .news_visual_review import sample
from .tts import local_process_env


def seconds(stamp):
    h, m, s = stamp.split(":")
    return int(h)*3600 + int(m)*60 + float(s)


def observations(ass, duration):
    events = []
    for line in ass.splitlines():
        if not line.startswith("Dialogue:"):
            continue
        _, start, end, _, text = line.split(",", 4)
        position = re.search(r"\\pos\((\d+),(\d+)\)", text)
        if not position:
            continue
        plain = re.sub(r"\{[^}]*\}", "", text).split(r"\N")
        a, b = max(0., seconds(start)), min(duration, seconds(end))
        if a < b:
            # Include outline and margin; Hangul glyphs nearly fill an em.
            half_width = min(495, 36*max(map(len, plain))+10)
            for frac in (.16,.5,.84):
                events.append((a+(b-a)*frac, int(position[1]), half_width, 41*len(plain)+12))
    return events


def faces(binary, video, offset, scene, events, work):
    shell = Path(os.environ.get("SystemRoot","C:/Windows"))/"System32/WindowsPowerShell/v1.0/powershell.exe"
    script = Path(__file__).with_name("detect_faces.ps1").read_text(encoding="utf-8-sig")
    with TemporaryDirectory(dir=work) as tmp:
        root = Path(tmp)
        for j,(t,*_) in enumerate(events):
            sample(binary,video,offset+t,(540,960)).save(root/f"face-{j}-final.png")
            if scene.clip and scene.clip_duration:
                # Generated news clips are fitted in full to the scene timeline.
                source_t = min(scene.clip_duration-.04, t*scene.clip_duration/scene.seconds)
                sample(binary,scene.clip,max(0,source_t),(540,960)).save(root/f"face-{j}-source.png")
        result = subprocess.run([str(shell),"-NoProfile","-NonInteractive","-Command",script],
                                cwd=tmp,env=local_process_env(),capture_output=True,check=True,
                                timeout=20+len(events)*2,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        data = json.loads(result.stdout)
        return [data[f"face-{j}-final"] + data.get(f"face-{j}-source",[]) for j in range(len(events))]


def clear(y, events, detections):
    for (_,cx,hw,hh), boxes in zip(events,detections,strict=True):
        for x,top,w,h in boxes:
            if (cx+hw > 2*(x-.10*w) and cx-hw < 2*(x+1.10*w)
                    and y+hh > 2*(top-.25*h) and y-hh < 2*(top+1.12*h)):
                return False
    return True


def safe_y(current, events, detections, first):
    if clear(current,events,detections):
        return current
    options = (1370,1210,1450,1030) if first else (1370,590,1210,1450,820,1030)
    return next((y for y in options if clear(y,events,detections)),None)


def relocate(ass, old, new):
    return re.sub(r"(\\pos\(\d+,)"+str(old)+r"\)",lambda m:m[1]+str(new)+")",ass)
