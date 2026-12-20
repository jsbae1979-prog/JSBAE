"""Local reaction placement. A tracked patch is a motion cue, never an identity inference."""
from __future__ import annotations

import math
import subprocess
from array import array
from hashlib import sha256
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

from newsflow.video.ai.clips import FORMAT_WHITELIST

W,H = 180,320
FPS = 15
PERCUSSIVE = {"alert","impact","glint","laugh","shock","anger","speed","wind"}


def theme(plan):
    preference=plan.get("reaction_design")
    if preference in ("volume","ink","pop"):
        return preference
    look=str(plan.get("reaction_art","")).lower()
    direction=plan.get("resolved_directing_style") or plan.get("directing_style")
    if plan.get("reaction_style")=="bold" or direction=="slapstick":
        return "pop"
    if any(s in look for s in ("2d","웹툰","만화","수채화","comic","ink")):
        return "ink"
    return "volume"


def _read(binary,clip,*args,seek=0):
    return subprocess.run([str(binary),"-nostdin","-v","error","-threads","1",
        "-protocol_whitelist","file","-format_whitelist",FORMAT_WHITELIST,
        "-ss",f"{seek:.6f}","-i",str(Path(clip).resolve()),*args,"pipe:1"],
        stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
        check=True,timeout=10,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)).stdout


def _onsets(raw):
    """20 ms transients. Neither music beats nor speech can be classified by energy alone."""
    samples=array("h",raw)
    energy=[sum(v*v for v in samples[i:i+160])/160 for i in range(0,len(samples)-159,160)]
    return [i/50 for i in range(2,len(energy))
            if energy[i]>max(330**2,4*max(energy[i-2:i]))]


def _cost(a,b):
    return ImageStat.Stat(ImageChops.difference(a,b)).mean[0]


def _patch(frame,x,y):
    return frame.crop((x-10,y-10,x+11,y+11))


def _step(a,b,x,y):
    # Two-pass block search around the reviewed detail, rejecting ambiguous flat areas.
    tile=_patch(a,x,y)
    if ImageStat.Stat(tile).stddev[0] < 9:
        return None
    def score(i,j):
        if not 10<=i<W-10 or not 10<=j<H-10:
            return (999,i,j)
        return _cost(tile,_patch(b,i,j))+.20*math.hypot(i-x,j-y),i,j
    _,cx,cy=min(score(x+i,y+j) for i in range(-12,13,3) for j in range(-12,13,3))
    error,u,v=min(score(cx+i,cy+j) for i in range(-2,3) for j in range(-2,3))
    if error>24 or math.hypot(u-x,v-y)>14:
        return None
    return u,v


def _recover(a,b,x,y):
    # A blink can temporarily remove the central patch. Require two neighbouring
    # features to agree on the displacement instead of extrapolating across it.
    votes=[]
    for dx,dy in ((0,-12),(-12,0),(12,0),(0,12)):
        if not 10<=x+dx<W-10 or not 10<=y+dy<H-10:
            continue
        hit=_step(a,b,x+dx,y+dy)
        if not hit:
            continue
        q=(hit[0]-dx,hit[1]-dy)
        for p in votes:
            if math.dist(p,q)<=3:
                return tuple(round((i+j)/2) for i,j in zip(p,q))
        votes.append(q)
    return None


def follow(frames, anchor, center, extent, points, bounds, offset=(0,0)):
    """Bidirectional tracking from a reviewed frame. Reject cuts, occlusions and unsafe margins."""
    if len(frames)<2 or not 0<=center<len(frames):
        return []
    if any(_cost(a,b)>44 for a,b in zip(frames,frames[1:])):
        return []
    if not anchor:
        return [points[:2],points[2:]]
    ox,oy=round(anchor[0]*W/100),round(anchor[1]*H/100)
    if not 10<=ox<W-10 or not 10<=oy<H-10:
        return []
    x,y=points[:2]
    if math.hypot(offset[0]+(ox/W)*extent[0]-x,offset[1]+(oy/H)*extent[1]-y)<120:
        return []
    path=[None]*len(frames)
    path[center]=[x,y]
    for sign in (-1,1):
        u,v=ox,oy
        for j in range(center+sign,len(frames) if sign==1 else -1,sign):
            found=_step(frames[j-sign],frames[j],u,v)
            if not found:
                found=_recover(frames[j-sign],frames[j],u,v)
            if not found or not 10<=found[0]<W-10 or not 10<=found[1]<H-10:
                return []
            u,v=found
            if _cost(_patch(frames[center],ox,oy),_patch(frames[j],u,v))>43:
                return []
            px,py=round(x+(u-ox)*extent[0]/W),round(y+(v-oy)*extent[1]/H)
            if not bounds[0]<=px<=bounds[2] or not bounds[1]<=py<=bounds[3]:
                return []
            path[j]=[px,py]
    return path


def _frames(binary,clip,start,length):
    raw=_read(binary,clip,"-an","-t",f"{length:.6f}","-vf",f"fps={FPS},scale={W}:{H}:flags=area",
              "-pix_fmt","gray","-f","rawvideo",seek=start)
    return [Image.frombytes("L",(W,H),raw[k:k+W*H]) for k in range(0,len(raw)-W*H+1,W*H)]


def _camera(first,last,anchor):
    """Estimate background pan from spatially separated votes, excluding the subject."""
    votes=[]
    for x,y in ((23,55),(90,42),(156,55),(32,267),(142,267),(21,151),(155,151)):
        if anchor and math.dist((x,y),(anchor[0]*W/100,anchor[1]*H/100))<42:
            continue
        hit=_step(first,last,x,y)
        if hit:
            votes.append((hit[0]-x,hit[1]-y))
    if len(votes)<3:
        return None
    groups=[[p for p in votes if math.dist(p,q)<=1.7] for q in votes]
    best=max(groups,key=len)
    if len(best)<max(3,len(votes)*.6):
        return None
    return tuple(round(sum(axis)/len(best),2) for axis in zip(*best))


def _character_motion(frames,lo,hi,path,anchor,extent,event,center):
    """Keep placement in screen coordinates but drive action with camera-relative velocity."""
    residual=[]
    reliable=0
    for j in range(lo+1,hi):
        pan=_camera(frames[j-1],frames[j],anchor)
        if pan is not None:
            reliable+=1
        dx,dy=pan or (0,0)
        residual.append((path[j][0]-path[j-1][0]-dx*extent[0]/W,
                         path[j][1]-path[j-1][1]-dy*extent[1]/H))
    speeds=[math.hypot(*p) for p in residual]
    if not speeds:
        return False
    event["camera_estimated"]=reliable>=len(speeds)*.5
    if event["kind"] in ("speed","dust") and anchor and max(speeds)<9:
        return False
    if event["kind"] in ("speed","dust") and anchor:
        event["leftward"]=sum(x for x,y in residual)<0
    # Soft acceleration and braking keep the stroke count from flickering.
    event["flow"]=[round(min(1.,sum(speeds[max(0,i-1):i+2])/
                     (65*len(speeds[max(0,i-1):i+2]))),2) for i in range(len(speeds))]
    if event["kind"]=="sleep":
        vertical=[0.]
        for dx,dy in residual:
            vertical.append(vertical[-1]+dy)
        amplitude=max(vertical)-min(vertical)
        if 3<=amplitude<=44:
            event["breath"]=[round((max(vertical)-v)*2/amplitude-1,2) for v in vertical]
        else:
            event["breath"]=[round(-math.cos(math.tau*j/len(vertical)),2) for j in range(len(vertical))]
    if event["kind"]=="wind":
        event["leftward"]=bool(anchor and event["points"][0] < event["offset_x"]+anchor[0]*extent[0]/100)
    return True


def _visible_path(frames,center,event,anchor,extent,bounds,offset,rate):
    """Follow the reaction both ways, stopping at a cut, excursion or confirmed loss."""
    if not 0<=center<len(frames):
        return []
    x,y,u,v=event["points"]
    if anchor:
        ox,oy=round(anchor[0]*W/100),round(anchor[1]*H/100)
        if not (10<=ox<W-10 and 10<=oy<H-10):
            return []
        if math.hypot(offset[0]+ox*extent[0]/W-x,offset[1]+oy*extent[1]/H-y)<120:
            return []
        ref=_patch(frames[center],ox,oy)
    path={center:[x,y]}
    for sign in (-1,1):
        if anchor:
            px,py=ox,oy
        for j in range(center+sign,len(frames) if sign==1 else -1,sign):
            prev,cur=frames[j-sign],frames[j]
            if _cost(prev,cur)>40:
                break
            if not anchor:
                # Only the reviewed linear placement is known. Never extrapolate.
                fraction=j/max(1,len(frames)-1)
                path[j]=[round(x+(u-x)*fraction),round(y+(v-y)*fraction)]
                continue
            target=_step(prev,cur,px,py) or _recover(prev,cur,px,py)
            if not target or not (10<=target[0]<W-10 and 10<=target[1]<H-10):
                break
            px,py=target
            if _cost(ref,_patch(cur,px,py))>43:
                break
            fx,fy=round(x+(px-ox)*extent[0]/W),round(y+(py-oy)*extent[1]/H)
            if not (bounds[0]<=fx<=bounds[2] and bounds[1]<=fy<=bounds[3]):
                break
            path[j]=[fx,fy]
    lo,hi=min(path),max(path)+1
    if not anchor:
        path[center]=position([event["points"][:2],event["points"][2:]],center/max(1,len(frames)-1))
    if event["kind"]=="speed" and anchor:
        # Allow a brief anticipation. End when movement settles, before a second action.
        active=None
        for j in range(max(1,lo+1),hi):
            if math.dist(path[j-1],path[j])>=7:
                active=j
            elif active is not None and j-active>=3:
                hi=active+2
                break
        if active is None or hi<=center:
            return []
    start=event["start"]
    end=min(start+event["duration"],start+hi*rate/FPS,event["window_end"])
    start=round(start+lo*rate/FPS,3)
    duration=round(end-start,3)
    if duration<.32 or hi<=center+1:
        return []
    if event.get("motion_version")==4:
        event["offset_x"]=offset[0]
        if not _character_motion(frames,lo,hi,path,anchor,extent,event,center):
            return []
        event.pop("offset_x")
        width=event.pop("subject_width") or max((c-a for a,b,c,d in event["protect"]),default=48)
        strength=event["intensity"]
        if not event["protect"] and anchor:
            # No explicit rectangles: reserve the tracked facial/prop detail.
            x,y=anchor
            r=min(16,max(6,width//4))
            event["protect"]=[[max(0,x-r),max(0,y-r*.56),min(100,x+r),min(100,y+r*.56)]]
        # Compensate for close-ups without overwhelming small figures.
        lens=min(1.13,max(.74,math.sqrt(width/48)))
        event["scale"]=round(max(.55,min(1.16,event["scale"]*lens*(.70+.12*strength))),3)
        event["guards"]=[[round(offset[k%2]+v*extent[k%2]/100) for k,v in enumerate(rect)]
                         for rect in event.pop("protect")]
        event["origin"]=path[center]
    event.update(start=start,duration=duration)
    if "accent_at" in event and abs(start+min(.13,duration*.22)-event["accent_at"])>.08:
        event.pop("accent_at")
        event["sync"]="picture"
    return [path[j] for j in range(lo,hi)]


def refine(binary,clips,timeline,events,plan,routes,extras,captions=()):
    """Synchronise existing sounds, without adding a second sound to the native mix."""
    audio={}
    selected=[]
    seen={}
    for raw in events:
        event=raw.copy()
        i=event.pop("scene_index")
        row=timeline[i]
        anchor=event.pop("anchor")
        frame=event.pop("frame")
        extent=event.pop("extent")
        bounds=event.pop("bounds")
        rate=row["seconds"]/(row["info"]["duration"]-row["trim_start"])
        origin=row["start"]
        at=origin+(frame-row["trim_start"])*rate
        kind=event["kind"]
        dur=event["duration"]
        adaptive=event.get("timing")=="adaptive"
        event.update(design=theme(plan),sync="picture")
        # Align the animation's first peak to an existing sound within three frames.
        if kind in PERCUSSIVE and not any(a-.25<at<b+.25 for a,b,*_ in captions):
            sounds=[t for _,t,_,name in extras if name=="effect" and origin<=t<origin+row["seconds"]]
            route=routes[i] if i<len(routes) else {}
            if route.get("source")=="local_cc0":
                sounds.append(origin+(route["start_seconds"]-row["trim_start"])*rate)
            source="effect"
            if not sounds and row.get("use_native_audio") and not any(
                    a-.20<at-origin<b+.20 for a,b in row.get("replacement_windows",[])):
                if i not in audio:
                    try:
                        audio[i]=_onsets(_read(binary,clips[i],"-vn","-t",str(row["info"]["duration"]),
                                  "-af","aresample=8000:async=1:first_pts=0","-ac","1","-ar","8000","-f","s16le"))
                    except (OSError,subprocess.SubprocessError):
                        audio[i]=[]
                sounds=[origin+(t-row["trim_start"])*rate for t in audio[i]]
                source="onset"
            tick=min(sounds,key=lambda t:abs(t-at),default=None)
            if tick is not None and abs(tick-at)<=.105:
                lead=min(.13,.22*dur) if adaptive else .25*dur
                start=round(tick-lead,3)
                window=event.get("window_end",start+dur)
                if adaptive:
                    # Do not extend beyond the reviewed safety interval.
                    start=max(event["start"],start)
                length=round(min(dur,window-start),3)
                if (origin+.04<=start and start+length<=origin+row["seconds"]-.04 and length>=.32
                        and start+length<=timeline[-1]["start"]+timeline[-1]["seconds"]-.45
                        and not any(a<start+length and b>start for a,b,*_ in captions)):
                    if adaptive:
                        event.update(duration=length)
                        dur=length
                    event.update(start=start,sync=source,accent_at=round(tick,3))
        start=event["start"]
        src=row["trim_start"]+(start-origin)/rate
        try:
            frames=_frames(binary,clips[i],src,dur/rate)
        except (OSError,subprocess.SubprocessError):
            continue
        if len(frames)<math.floor(dur/rate*FPS)-1:
            continue
        center=round((frame-src)*FPS)
        offset=event.pop("offset")
        if not 0<=center<len(frames):
            continue
        if adaptive:
            path=_visible_path(frames,center,event,anchor,extent,bounds,offset,rate)
            start=event["start"]
            event.pop("window_end")
        else:
            # Keep the verified centre. Shorten at the first cut/lost edge, never bridge it.
            lo,hi=center,center+1
            while lo>0 and _cost(frames[lo-1],frames[lo])<=44:
                lo-=1
            while hi<len(frames) and _cost(frames[hi-1],frames[hi])<=44:
                hi+=1
            path=[]
            if anchor and hi-lo>=5:
                # Probe the two directions separately to bound the visible range.
                for side in (-1,1):
                    a,b=(lo,center+1) if side==-1 else (center,hi)
                    while b-a>=2 and not follow(frames[a:b],anchor,center-a,extent,event["points"],bounds,offset):
                        if side==-1:
                            a+=1
                        else:
                            b-=1
                    if side==-1:
                        lo=a
                    else:
                        hi=b
            if (lo or hi<len(frames)):
                if not anchor or (hi-lo)/FPS*rate<.31 or lo==center or hi==center+1:
                    continue
                event["start"]=start=round(start+lo/FPS*rate,3)
                event["duration"]=round(min(dur-lo/FPS*rate,(hi-lo)/FPS*rate),3)
                if event["duration"]<.31:
                    continue
                if "accent_at" in event and abs(start+event["duration"]*.25-event["accent_at"])>.06:
                    event.pop("accent_at")
                    event["sync"]="picture"
            path=follow(frames[lo:hi],anchor,center-lo,extent,event["points"],bounds,offset)
        if not path or (selected and start-selected[-1]["start"]<2.8):
            continue
        if anchor or adaptive:
            event.update(track=path,points=path[0]+path[-1])
        if event.get("motion_version")==4:
            from .studio_mark_finish import place
            if not place(event):
                continue
        if kind not in seen:
            seed=plan.get("reaction_seed") or plan.get("caption_design_seed") or str(clips[i])
            seen[kind]=sha256(f"{seed}:{kind}".encode()).digest()[0]%2
        event["variant"]=seen[kind]
        seen[kind]^=1
        selected.append(event)
    return selected


def position(path, phase):
    f=max(0.,min(1.,phase))*(len(path)-1)
    k=min(len(path)-2,int(f))
    return [round(a+(b-a)*(f-k)) for a,b in zip(path[k],path[k+1])]
