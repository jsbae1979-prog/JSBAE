"""Locate repeated title lettering outside the intended opening title on decoded footage."""
import json
import os
import re
import subprocess
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from tempfile import TemporaryDirectory

from .news_visual_review import sample
from .tts import local_process_env


def normalized(text):
    return "".join(c.lower() for c in text if c.isalnum())


def resembles(text, lines):
    text = normalized(text)
    if len(text) < 3:
        return False
    for line in map(normalized, lines):
        match = SequenceMatcher(None, unicodedata.normalize("NFD", text), unicodedata.normalize("NFD", line))
        if match.ratio() >= .60 and match.find_longest_match().size >= 2:
            return True
    return False


def find_regions(frames, lines, narration):
    groups = []
    for index, observations in enumerate(frames):
        for r in observations:
            x, y, right, bottom = [int(r[k]*1.5) for k in ("x","y","right","bottom")]
            broken = bool(re.search(r"[�□]{2,}|[ㄱ-ㅎㅏ-ㅣ]{3,}",r["text"]))
            if y < 545 or bottom-y > 160 or right-x < 55 or not (broken or resembles(r["text"],lines)):
                continue
            if y > 1140 and normalized(r["text"]) in normalized(narration):
                continue
            for box, seen in groups:
                if abs(y-box[1])<45 and x<box[2]+30 and right>box[0]-30:
                    box[:] = [min(box[0],x),min(box[1],y),max(box[2],right),max(box[3],bottom)]
                    seen.add(index)
                    break
            else:
                groups.append(([x,y,right,bottom],{index}))
    stable = []
    for (x,y,r,b), seen in groups:
        if len(seen)>=2:
            left, top = max(2,x-20),max(2,y-14)
            stable.append((left,top,min(1078,r+20)-left,min(1918,b+14)-top))
    return stable, any(len(seen) < 2 for _,seen in groups)


def inspect(binary, path, seconds, opening, narration, work):
    shell = Path(os.environ.get("SystemRoot","C:/Windows"))/"System32/WindowsPowerShell/v1.0/powershell.exe"
    times = sorted({min(seconds-.07,t) for t in (.48,.83,1.25,1.70,2.05,2.48,seconds*.84,seconds-.09) if seconds>.1})
    script=Path(__file__).with_name("read_headline.ps1").read_text(encoding="utf-8-sig")
    with TemporaryDirectory(dir=work) as tmp:
        for i,t in enumerate(times):
            sample(binary,path,t,(720,1280)).save(Path(tmp)/f"opening-sample-{i:02d}.png")
        run=subprocess.run([str(shell),"-NoProfile","-NonInteractive","-Command",script],cwd=tmp,
                           capture_output=True,check=True,timeout=40,env={**local_process_env(),"NEWSFLOW_OCR_BOXES":"1"},
                           creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        frames=json.loads(run.stdout.decode("utf-8-sig"))
    if not isinstance(frames,list) or len(frames)!=len(times):
        raise ValueError("missing opening OCR frames")
    return find_regions(frames,opening["lines"],narration)


