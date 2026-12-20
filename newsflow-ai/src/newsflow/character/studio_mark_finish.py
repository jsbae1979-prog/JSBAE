"""Local safeguards for comic graphics. No requests and no edits to paid source clips."""
from __future__ import annotations

import math
from pathlib import Path
import subprocess

from PIL import Image,ImageChops,ImageStat

from .studio_mark_tracking import position
from .studio_marks import art_frame,TILE


def _safe(e,dx,dy,scale):
    left,top,right,bottom=e["safe"]
    # A small extra margin covers the shadow and the entrance bounce.
    rx,ry={"glint":(78,82),"speed":(116,58),"wind":(136,82),"alert":(108,109),
           "sleep":(113,123)}.get(e["kind"],(119,119))
    rx,ry=math.ceil(rx*scale)+7,math.ceil(ry*scale)+7
    for x,y in e["track"]:
        X,Y=x+dx,y+dy
        if X-rx<left or Y-ry<top or X+rx>right or Y+ry>bottom:
            return False
        for a,b,c,d in e["guards"]:
            # Actor-relative boxes move with the anchor, never with the layout correction.
            sx,sy=x-e["origin"][0],y-e["origin"][1]
            if (X+rx>=a+sx and X-rx<=c+sx and Y+ry>=b+sy and Y-ry<=d+sy):
                return False
    return True


def place(e,repair=False):
    """Prefer a single offset for the entire path; never jump from side to side."""
    for ratio in ((.84,.69) if repair else (1.,.86,.71)):
        scale=round(max(.50,e["scale"]*ratio),3)
        for distance in (0,42,80,122,168,210):
            if e["kind"]=="glint" and distance>42:
                continue
            for dx,dy in ((0,-distance),(-distance,0),(distance,0),(0,distance),
                          (-distance,-distance),(distance,-distance)):
                if not _safe(e,dx,dy,scale):
                    continue
                if dx or dy or scale!=e["scale"]:
                    e["adjusted"]=True
                e["scale"]=scale
                e["track"]=[[x+dx,y+dy] for x,y in e["track"]]
                e["origin"]=[e["origin"][0]+dx,e["origin"][1]+dy]
                e["points"]=e["track"][0]+e["track"][-1]
                return True
    return False


def _matches(frame,e,j,count):
    # Compare only opaque graphic pixels. The face, scenery and subtitle pixels
    # outside the graphic are never used as evidence for its presence.
    icon=art_frame(e,j,count)
    x,y=position(e["track"],j/max(count-1,1))
    left,top=x-TILE//2,y-TILE//2
    crop=frame.crop((left,top,left+TILE,top+TILE))
    mask=icon.getchannel("A").point(lambda v:255 if v>=220 else 0)
    if mask.histogram()[255]<35:
        return None
    delta=ImageChops.difference(crop,icon.convert("RGB"))
    return sum(ImageStat.Stat(delta,mask=mask).mean)/3 < 53


def inspect(binary,path,events,fps):
    """Decode the actual encoded output, including both ends of each visible hold."""
    bad=[]
    for n,e in enumerate(events):
        first=math.ceil(e["start"]*fps-1e-7)
        count=math.ceil((e["start"]+e["duration"])*fps-1e-7)-first
        sample=sorted(set(round(p*(count-1)) for p in (.21,.38,.52,.68,.78)))
        outside=[-1,count]
        probes=[-1,*sample,count]
        indices="+".join(f"eq(n\\,{j})" for j in [p+1 for p in probes])
        args=[str(binary),"-nostdin","-v","error","-threads","2","-ss",f"{(first-1)/fps:.8f}",
              "-protocol_whitelist","file","-i",str(Path(path).resolve()),"-an",
              "-vf","select="+indices,"-fps_mode","passthrough","-frames:v",str(len(probes)),
              "-pix_fmt","rgb24","-f","rawvideo","pipe:1"]
        try:
            data=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True,
                                timeout=18,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)).stdout
        except (OSError,subprocess.SubprocessError) as error:
            raise ValueError("합성본 효과 검사 중 영상 읽기 실패 · 로컬 편집을 다시 실행해 주세요.") from error
        size=1080*1920*3
        if len(data)!=len(probes)*size:
            raise ValueError("합성본에서 효과 검수 구간을 읽을 수 없습니다.")
        scores=[]
        leak=[]
        for k,j in enumerate(probes):
            frame=Image.frombytes("RGB",(1080,1920),data[k*size:(k+1)*size])
            if j in outside:
                leak.append(_matches(frame,e,sample[0] if j<0 else sample[-1],count))
            else:
                scores.append(_matches(frame,e,j,count))
        if (all(leak) or not _safe(e,0,0,e["scale"]) or scores.count(True)<3 or
                scores.count(False)>1 or scores[2] is not True):
            bad.append(n)
    return bad


def checked_render(binary,events,render,fps=30):
    """Bounded retries of overlays only. A failed second inspection drops the affected graphics."""
    marks=list(events)
    for attempt in range(3):
        path=render(marks,attempt)
        bad=inspect(binary,path,marks,fps)
        if not bad:
            return marks,dict(status="checked",verified=len(marks),omitted=len(events)-len(marks),
                              adjusted=sum(bool(e.get("adjusted")) for e in marks),passes=attempt+1)
        if attempt==2:
            break
        for i in reversed(bad):
            if attempt or not place(marks[i],repair=True):
                del marks[i]
    raise ValueError("효과 합성본 확인 실패 · 원본 영상은 보존했습니다. 로컬 편집을 확인하세요.")
