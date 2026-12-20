"""Small original accents shared by the studio and reviewed local edits."""
from __future__ import annotations

from functools import lru_cache
import math
import re
from PIL import Image, ImageDraw, ImageFilter

KINDS = ("sleep", "alert", "sweat", "wind", "speed", "glint", "laugh",
         "question", "anger", "impact", "heart", "shock", "dizzy",
         "cloud", "shade", "tremble", "focus", "orbit", "spirit", "spark", "petals", "dust")
PROFILES = {"soft": (.74, 11, 3), "comic": (1., 5, 6), "bold": (1.19, 3, 8)}
LENGTHS = {"sleep":.80,"alert":.57,"glint":.46,"sweat":.66,"wind":.60,
           "speed":.49,"impact":.38,"heart":.73,"laugh":.62,"shock":.41}
# Upper windows, including the release. Actual runs stop at the visual boundary.
HOLDS = {"sleep":1.24,"alert":.90,"sweat":.94,"wind":.86,"speed":.78,"glint":.50,
         "laugh":.96,"question":.92,"anger":.83,"impact":.46,"heart":1.05,"shock":.56,"dizzy":1.16,
         "cloud":1.12,"shade":.98,"tremble":.81,"focus":.55,"orbit":1.16,
         "spirit":1.2,"spark":.61,"petals":1.12,"dust":.64}
TILE = 320


def profile(mode, genre, style):
    if mode != "auto":
        return mode if mode in PROFILES else "off"
    if style == "gentle" or genre in ("healing","romance","heartwarming","lesson"):
        return "soft"
    if style == "slapstick" or genre in ("comedy","adventure","action","twist"):
        return "comic"
    return "off" if genre in ("horror","mystery") else "soft"


def filming_policy(project):
    """Freeze the visual policy at project creation. Never upgrade a pending take."""
    if project["config"].get("native_marks_version") != 1:
        return None
    brief, plan = project["brief"], project.get("plan") or {}
    style = plan.get("resolved_directing_style") or brief.get("directing_style")
    level = profile(brief.get("reaction_style", "off"), plan.get("genre") or brief.get("genre"), style)
    if level == "off":
        return None
    # Local sprite selection belongs to the compositor. Don't resolve automatic
    # design to a particular icon family before the model has seen the scene.
    return dict(level=level, design=brief.get("reaction_design","auto"),
                strength=brief.get("reaction_style","auto"))


def edit_settings(project):
    brief = project.get("brief") or {}
    config = project.get("config") or {}
    return dict(reaction_library_version=config.get("reaction_library_version", 1),
                reaction_seed=project.get("id",""), reaction_art=brief.get("style","auto"),
                reaction_design=brief.get("reaction_design","auto"),
                reaction_style=brief.get("reaction_style","off"),
                local_mark_check=config.get("native_marks_version")==1,
                genre=(project.get("plan") or {}).get("genre") or brief.get("genre"),
                directing_style=(project.get("plan") or {}).get("directing_style") or brief.get("directing_style"))


def take_marks(take):
    review = take.get("review") or {}
    return dict(reviewed_marks=review.get("reviewed_marks") or [],
                observed_marks=(review.get("effect_audit") or {}).get("observed") or [])


def completion_message(message, result):
    check = result.get("reaction_check") or {}
    if check.get("status") == "no_safe_slot":
        return message + " 감정·동작 효과를 안전하게 넣을 위치를 찾지 못했습니다. 영상을 확인해 주세요."
    if check.get("status") == "scan_failed":
        return message + " 감정·동작 효과 확인이 필요합니다. 화면 분석을 완료하지 못했습니다."
    if check.get("recovered"):
        return message + f" 영상 움직임에 맞춰 감정·동작 효과 {check['recovered']}곳을 보완했습니다."
    return message


def direct_effects(body, policy, ceiling):
    """Add a visual instruction only when it fits without changing the paid shot plan."""
    if not policy:
        return False
    strength = {"auto":"scene-appropriate", "soft":"subtle", "comic":"playful",
                "bold":"bold"}.get(policy.get("strength",policy["level"]), "scene-appropriate")
    design = {"ink":"ink ", "pop":"pop-art ", "volume":"dimensional "}.get(policy.get("design"), "")
    look = f"{strength} {design}visual accents"
    full = (f"Choose {look} creatively from the characters' expressions, physical motion and story rhythm. "
            "Decide which beats benefit and choose the form, size, placement, onset and duration yourself. "
            "For long sequences include a motivated middle action or reaction, not just opening and ending. "
            "Attach each graphic to its actor, never a bystander. Do not carry graphics across cuts. "
            "Use clearly visible brief graphic accents on key reactions and physical beats, including the payoff "
            "when appropriate. Leave quiet pauses clean. Integrate with the artwork, lighting and perspective. "
            "Follow the subject, peak with the action and fade naturally as it settles. "
            "Keep faces, hands, key props and the final frame clear. No text. Preserve all planned sounds and actions.")
    short = f"Choose {look} for key reactions and actions. Make them visible, timed to motion. Clear faces/props. No text."
    # Prefer a single instruction for the whole clip. A long shot isn't necessarily
    # the right place for a reaction. Keep even a per-shot fallback global in scope.
    for direction in (full, short):
        if len(body["prompt"]) + len(direction) + 1 <= ceiling:
            body["prompt"] += "\n" + direction
            return True
    shots = body.get("multi_prompt") or []
    if shots:
        short = "Across shots: " + short
        room = 2000 - sum(len(s["prompt"]) for s in shots)
        for shot in shots:
            if len(short)+1 <= min(room, 512-len(shot["prompt"])):
                shot["prompt"] += "\n" + short
                return True
    return False


def reviewer(mode, genre, style, *, native=False):
    level = profile(mode,genre,style)
    if level == "off":
        return None
    audit = (
        "Audit existing animated effects in actual footage first. Below the main tiles, each FX row group "
        "shows the same numbered A beat at -0.17, +0.25 and +0.67 seconds (clamped at ends). "
        "Use these thumbnails for effects only. In comic_cues report 'A2 present' if any related effect "
        "already appears anywhere on that beat, even faintly or in another style. Count original stylized "
        "motion, lighting or in-world effects even if absent from the icon library. Skip beats where the "
        "acting alone reads clearly or the pause is intentional. Use 'A3 uncertain' for "
        "cuts, blur, weak evidence or doubt. Only if ALL views show a clear unaccented reaction needing "
        "help, write 'A4 missing alert 62 21 64 20 45 34' using the format below with missing after the ID. "
        "Check the middle action separately from the opening and ending. Place missing cues by the moving "
        "actor, clear of neighbours and handoffs. Check the main reaction and payoff even in wordless videos. Report present, uncertain or a valid "
        "missing cue for each important beat. Never double an effect or fill every tile. Do not fail or retake for missing accents. "
    ) if native else ""
    return (audit + "Optional post-production accents, intensity " + level + ". For clear visible reactions at A tiles only, "
            "suggest up to 8 well-separated accents in comic_cues, strongest first. One line per reaction: "
            + ("tile, missing, kind" if native else "'A3 alert 62 21 64 20 45 34' = tile, kind") +
            ", icon center x y then end x y, then TRACK anchor "
            "x y on the visible reacting head or moving prop (textured detail), integer percentages "
            "of the shot from top left. Pick the onset tile. Optionally append a final tile ID (e.g. A5) "
            "for the first tile AFTER the expression, movement or shot changes. Track the moving subject "
            "for speed, the wind source for wind. Prefer a stable head contour over blinking eyes or lips. "
            "Append optional I1/I2/I3 (mild/clear/extreme emotion), W and subject width percent, "
            "then up to 4 protected rectangles (face including ears, hands, tail, key props) in "
            "left,top,right,bottom percentages e.g. I2 W35 B30,40,60,67 B20,62,31,72. "
            "For glint protect eyes separately from the lens rim. Cue alert at eye widening. "
            "Cloud=gloom, shade=dismay, tremble=shaky gaze, focus=radial emphasis, orbit=stars, "
            "spirit=exhaustion, spark=electric tension, petals=romance, dust=exit. "
            "Use adjacent blank space with at least 12% width clear around icon. "
            "Match the beat: sweat for embarrassment, alert for surprise, impact at contact, glint for relief, "
            "shock for a stunned payoff. Never repeat generic focus bursts or invent an emotion just for variety. "
            "Check the closing reaction, fading before the final frame. Never add explanatory text. "
            "Repeat xy for stationary camera. Only when safe throughout, avoid faces, hands, objects, titles, "
            "screen edges and spoilers. Skip if unsure. Never request changes or fail a film over these. Kinds: "
            + " ".join(KINDS) + ". No written captions.")


def reviewed(raw, times):
    """An invalid suggestion must never require a repeat of the paid review."""
    result = []
    if not isinstance(raw,str):
        return result
    for line in raw[:900].replace("|","\n").splitlines():
        line,*meta=re.split(r" (?=I[123]|W\d|B\d)", " ".join(line.split()))
        hit = re.fullmatch(r"A([1-9]\d?) ([a-z]+)((?: \d{1,2}){4})( (?:\d{1,2}) \d{1,2})?(?: A([1-9]\d?))?", " ".join(line.split()))
        if not hit or hit[2] not in KINDS or int(hit[1])>len(times):
            continue
        x,y,u,v = map(int,hit[3].split())
        if math.hypot(x-u, (y-v)*16/9)>15:
            continue
        cue = dict(kind=hit[2],at=times[int(hit[1])-1],xy=[x,y,u,v])
        if hit[4]:
            cue["anchor"] = list(map(int,hit[4].split()))
        if hit[5] and int(hit[5])<=len(times) and times[int(hit[5])-1]>cue["at"]:
            cue["until"]=times[int(hit[5])-1]
        for item in meta:
            if re.fullmatch(r"I[123]",item):
                cue["intensity"]=int(item[1])
            elif re.fullmatch(r"W[1-9]\d?",item):
                cue["subject_width"]=int(item[1:])
            elif re.fullmatch(r"B(?:\d{1,2},){3}\d{1,2}",item):
                a,b,c,d=map(int,item[1:].split(","))
                if a<c and b<d and len(cue.get("protect",[]))<4:
                    cue.setdefault("protect",[]).append([a,b,c,d])
        result.append(cue)
    return result[:8]


def audit_effects(raw, times):
    """An explicit absence is required. An adjacent positive or ambiguous sample wins."""
    blocked, candidates, seen = [], [], set()
    for line in re.split(r"[|\r\n]+",raw if isinstance(raw,str) else ""):
        line = " ".join(line.split())
        match = re.fullmatch(r"A([1-9]\d?) (present|uncertain|missing)(?: (.+))?", line)
        if not match or int(match[1]) > len(times):
            continue
        index = int(match[1])
        at = times[index-1]
        if match[2] != "missing":
            blocked.append(dict(at=at, status=match[2]))
        else:
            cues = reviewed(f"A{index} {match[3]}", times)
            if cues and cues[0].get("anchor"):
                candidates.extend(cues)
    accepted = []
    for cue in candidates:
        if cue["at"] in seen or any(abs(cue["at"]-b["at"]) <= 1.6 for b in blocked):
            continue
        seen.add(cue["at"])
        accepted.append(cue)
    return dict(observed=blocked, missing=accepted[:8])


def arrange(mode, plan, scenes, timeline, captions=(), title_height=0):
    level = profile(mode,plan.get("genre"),plan.get("resolved_directing_style") or plan.get("directing_style"))
    if level == "off":
        return []
    size, gap, count = PROFILES[level]
    total = sum(r["seconds"] for r in timeline)
    count = min(14, max(1,round(total/45*count)))
    chosen = []
    adaptive = plan.get("reaction_library_version") in (3,4)
    modern = adaptive or plan.get("reaction_library_version")==2
    if modern and level=="bold":
        count=min(count,max(1,round(total/45*7)))
    for idx,(scene, row) in enumerate(zip(scenes,timeline,strict=True)):
        w,h = row["info"]["width"],row["info"]["height"]
        if row.get("source_crop") and (not modern or list(row["source_crop"])!=[0,0,w,h]):
            continue
        reframe=row.get("picture_reframe")
        if reframe and not modern:
            continue
        k = min(1080/w,1920/h)
        box = row.get("content_box") or row.get("picture_box") or ((1080-w*k)/2,(1920-h*k)/2,w*k,h*k)
        left,top,width,height = box
        trim = row.get("trim_start",0)
        factor = row["seconds"]/max(.01,row["info"]["duration"]-trim)
        for mark in scene.get("reviewed_marks") or []:
            kind = mark["kind"]
            if len(chosen)>=count or kind not in KINDS:
                continue
            if level=="soft" and kind in {"shock","impact","speed","anger"}:
                continue
            t = (mark["at"]-trim)*factor
            dur = LENGTHS.get(kind,.55)
            if t<.14 or t>row["seconds"]-.18:
                continue
            if adaptive:
                dur=HOLDS[kind]
                a=max(.04,t-min(.19,dur*.23))
                stop=min(row["seconds"]-.04,total-row["start"]-.45)
                if "until" in mark:
                    stop=min(stop,(mark["until"]-trim)*factor)
                dur=round(min(dur,stop-a),3)
                if dur<.33 or not a<=t<a+dur:
                    continue
            else:
                a = min(max(.08,t-dur*.35),row["seconds"]-dur-.10)
            if a<0 or a+dur>row["seconds"] or row["start"]+a+dur>total-.45:
                continue
            if reframe:
                # Outside the corrected interval the original picture coordinates still apply.
                if not {"start","end"}<=reframe.keys() or (
                        a+dur+.16>(reframe["start"]-trim)*factor and a-.16<(reframe["end"]-trim)*factor):
                    continue
            a = round(a+row["start"],3)
            if any(abs(e["start"]-a)<gap or (e["kind"]==kind and abs(e["start"]-a)<gap*2) for e in chosen):
                continue
            x,y,u,v = mark["xy"]
            points = [round(left+x*width/100),round(top+y*height/100),
                      round(left+u*width/100),round(top+v*height/100)]
            radius = round(128*size)
            cap = any(c[0]<a+dur and c[1]>a for c in captions)
            if (min(points[::2])<radius+24 or max(points[::2])>970-radius
                    or min(points[1::2])<max(120,title_height)+radius
                    or max(points[1::2])>(1040 if cap else 1500)-radius):
                continue
            event=dict(kind=kind,start=a,duration=dur,points=points,scale=size)
            if adaptive:
                event.update(timing="adaptive",window_end=round(row["start"]+a+dur,3))
            if modern:
                event.update(scene_index=idx, anchor=mark.get("anchor"),frame=mark["at"],
                             bounds=[radius+24,max(120,title_height)+radius,970-radius,(1040 if cap else 1500)-radius],
                             extent=[width,height],offset=[left,top])
            if plan.get("reaction_library_version")==4:
                event.update(intensity=mark.get("intensity",2),subject_width=mark.get("subject_width"),
                             safe=[24,max(120,title_height),970,1040 if cap else 1500],
                             protect=mark.get("protect",[]),motion_version=4)
            chosen.append(event)
    return sorted(chosen,key=lambda e:e["start"])


@lru_cache(maxsize=128)
def sprite(kind, phase, scale=1., design="base", variant=0, hold_seconds=0., motion=None):
    """Draw in a supersampled local plane. No font, emoji, or external asset dependency."""
    ss=2
    tile = Image.new("RGBA",(TILE*ss,TILE*ss))
    draw=ImageDraw.Draw(tile)
    t=phase
    burst=min(1,t/(.25 if design=="base" else .16))
    fade=min(1,t/.13,(1-t)/.24)
    if hold_seconds:
        # Rapid attack, full-strength hold, smooth fade independent of the motion window.
        elapsed=phase*hold_seconds
        burst=min(1,elapsed/min(.145,hold_seconds*.24))
        fade=min(1,elapsed/min(.085,hold_seconds*.16),
                 (hold_seconds-elapsed)/min(.205,hold_seconds*.27))
        fade=fade*fade*(3-2*fade)
    snap=1+2.6*(burst-1)**3+1.6*(burst-1)**2
    unit=ss*scale*(.55+.45*snap)*(1-.2*max(0,(t-.78)/.22))
    if motion:
        intensity,flow,breath=motion
        if kind=="sleep":
            unit*=1+.09*breath
        elif kind in ("alert","shock","impact","anger"):
            unit*=1+.08*(intensity-1)*math.sin(math.pi*min(1,t*3.8))
    ink="#40222c"
    cream="#fff9df"
    blue="#153351"
    white="#ffffff"
    def pt(x,y):
        return round(TILE*ss*.5+x*unit),round(TILE*ss*.5+y*unit)
    def path(points,fill,width):
        coords=[pt(x,y) for x,y in points]
        draw.line(coords,fill,width=max(1,round(width*unit)),joint="curve")
        r=width*unit/2
        for x,y in (coords[0],coords[-1]):
            draw.ellipse((x-r,y-r,x+r,y+r),fill)
    def dot(x,y,r,fill):
        draw.ellipse([pt(x-r,y-r),pt(x+r,y+r)],fill)
    def poly(points,color):
        draw.polygon([pt(*p) for p in points],color)
    def shine(x,y,r):
        for fill,k in [("#e69132",1.08),("#ffe178",1),(white,.72)]:
            poly([(x+r*k*math.copysign(abs(math.cos(a))**3,math.cos(a))*.72,
                   y+r*k*math.sin(a)**3) for a in (i*math.pi/32 for i in range(64))],fill)
    if design=="ink":
        ink=blue="#161b31"
        cream="#fffbc6"
    elif design=="pop":
        ink=blue="#421851"
        cream="#fff3bb"
    if variant:
        unit*=.92
    if kind=="sleep":
        for i,(x,y,r) in enumerate([(-62,47,16),(-10,6,23),(54,-42,31)]):
            q=min(1,max(0,(t-.14*i)*5))
            if q<=0:
                continue
            r*=q
            y+=15-38*t
            z=[(x+r*a,y+r*b) for a,b in [(-1,-.72),(.72,-1),(-.53,1),(1.04,.71)]]
            for color,thick in [(blue,.79),(white,.54),("#6cd6ff",.26)]:
                path(z,color,thick*r)
    elif kind=="alert":
        for x in (-1,1):
            path([(x*48,-33),(x*70,-54)],ink,15)
            path([(x*48,-33),(x*70,-54)],"#ffda44",8)
        for color,sz in [(ink,1.25),("#ee7a13",1.06),("#ffe338",.89)]:
            path([(1+7*sz,-64),(0,8)],color,39*sz)
            dot(-3,56,20*sz,color)
        path([(-1,-66),(-3,-41)],cream,7)
        dot(-9,49,5,cream)
    elif kind=="sweat":
        dy=-30+55*t*t
        for r,c in [(1.09,blue),(.98,white),(.87,"#1098e8")]:
            poly([(r*(37*math.sin(a)*(1-.58*math.cos(a))+12*math.cos(a)),
                   dy-r*62*math.cos(a)) for a in (i*math.pi/36 for i in range(72))],c)
        dot(-5,dy+21,27,"#58ddff")
        path([(-17,dy+3),(-22,dy+14),(-21,dy+24)],white,8)
        dot(7,dy+37,6,"#c8fbff")
    elif kind=="glint":
        g=math.sin(t*math.pi)**1.7
        if motion:
            dx=90*(t-.5)
            for col,w in [("#fff0ac",8),(white,4)]:
                path([(dx-17,13),(dx+10,-18)],col,w*g)
            shine(dx,-.35*dx,61*g)
        else:
            shine(0,0,72*g)
        shine(44,-37,23*g)
        shine(-39,34,14*g)
    elif kind in {"wind","speed"}:
        for i,(yy,r) in enumerate([(-34,66),(0,91),(34,56)]):
            dx=32*(t-.5)-6*i
            if motion and kind=="wind":
                dx+=60*(t-.5)
                yy+=7*math.sin(t*math.tau+i)
                r*=.87+.11*math.cos(i+t*6)
            elif motion and kind=="speed":
                flow*=min(1.,t*4,(1-t)*4)
                if (i==2 and flow<.66) or (i==0 and flow<.25):
                    continue
                r*=.56+.46*flow
                dx+=14*(flow-.5)
            if kind=="wind":
                a=math.pi*1.55
                pts=[(dx-r,yy),(dx+r-25,yy)]+[(dx+r-25+13*math.sin(a*j/16),
                     yy+13*(math.cos(a*j/16)-1)) for j in range(1,17)]
                path(pts,"#377899",10)
                path(pts,"#e3fbff",6)
            else:
                poly([(dx-r,yy+3),(dx+r,yy-10),(dx+r-8,yy+7)],"#bd732b")
                poly([(dx-r,yy),(dx+r,yy-11),(dx+r-8,yy+3)],cream)
    elif kind=="heart":
        for ratio,fill in [(4.4,ink),(4,"#ff4d71")]:
            poly([(ratio*16*math.sin(a)**3,-ratio*(13*math.cos(a)-5*math.cos(2*a)-2*math.cos(3*a)-math.cos(4*a)))
                  for a in (i*math.pi/48 for i in range(96))],fill)
        path([(-46,-13),(-41,-24),(-32,-29)],cream,7)
    elif kind=="question":
        for c,d in [(blue,36),("#91edff",23)]:
            path([(-38,-38),(-30,-59),(-5,-68),(25,-65),(40,-46),(34,-23),(2,-4),(-2,13)],c,d)
            dot(-3,57,d*.57,c)
    elif kind=="anger":
        for x in (-1,1):
            for y in (-1,1):
                for color,w in [(ink,23),("#ff5040",13)]:
                    path([(x*12,y*65),(x*18,y*32),(x*32,y*18),(x*65,y*12)],color,w)
    elif kind=="shock":
        for k,c in [(1.2,ink),(1,"#ffda42")]:
            poly([(k*x,k*y) for x,y in [(5,-76),(52,-76),(13,-9),(51,-9),(-35,85),(-9,10),(-48,10)]],c)
    elif kind=="laugh":
        for i in range(3):
            a=(i-1)*.71-.94
            for c,w in [(ink,19),("#ffe569",11)]:
                path([(r*math.cos(a),r*math.sin(a)) for r in (27,80+10*math.sin(t*12+i))],c,w)
    elif kind=="impact":
        for r,c in [(91,ink),(80,"#ff9233"),(61,"#fff6ae")]:
            poly([(d*math.cos(a),d*math.sin(a)) for a,d in
                   ((i*math.pi/8,r*(.47 if i%2 else 1)) for i in range(16))],c)
    elif kind=="cloud":
        for i in range(4):
            x=-46+30*i
            y=32+27*((t*2+.3*i)%1)
            path([(x,y),(x-5,y+11)],blue,10)
            path([(x,y),(x-5,y+11)],"#80dfff",5)
        for pad,c in [(6,ink),(0,"#8795d5")]:
            for x,y,r in [(-49,-9,26),(-18,-29,32),(19,-26,30),(48,-8,25),(0,-5,34)]:
                dot(x,y+4*math.sin(t*6),r+pad,c)
        path([(-42,-21),(-30,-39),(-16,-44)],"#dceaff",6)
        path([(-28,-8),(-13,-3)],blue,6)
        path([(28,-8),(13,-3)],blue,6)
    elif kind=="shade":
        for i in range(7):
            x=i*18-54
            end=60-abs(i-3)*11+10*math.sin(i*3+t*8)
            for c,r in [(white,8),("#4b4196",5)]:
                path([(x,-56),(x,end)],c,r)
    elif kind=="tremble":
        for sign in (-1,1):
            x=sign*32
            dot(x,0,35,ink);dot(x,0,30,white)
            dx=6*math.sin(t*math.tau*6)
            dot(x+dx,0,17,blue);dot(x-4+dx,-6,6,white)
            for y in (-28,28):
                path([(sign*74,y-8),(sign*80,y),(sign*74,y+8)],ink,6)
    elif kind=="focus":
        for i in range(16):
            a=i*math.pi/8
            d=34+12*math.cos(i*4+t*8)
            r=84 if i%2 else 100
            poly([(r*math.cos(a-.07),r*math.sin(a-.07)),
                  (r*math.cos(a+.07),r*math.sin(a+.07)),
                  (d*math.cos(a),d*math.sin(a))],ink if i%2 else "#ffab23")
        shine(0,0,30)
    elif kind=="orbit":
        for c,w in [(ink,10),("#ffd455",5)]:
            path([(74*math.cos(j*math.pi/32),28*math.sin(j*math.pi/32)) for j in range(65)],c,w)
        for j in range(3):
            a=math.tau*(t+j/3)
            x,y=70*math.cos(a),28*math.sin(a)
            for r,c in [(30,ink),(24,"#ffe953")]:
                poly([(x+k*math.cos(b),y+k*math.sin(b)) for i in range(10)
                      for k,b in [(r*(.5 if i%2 else 1),i*math.pi/5+a)]],c)
    elif kind=="spirit":
        y=16-65*t
        x=11*math.sin(t*7)
        for c,pad in [(blue,6),("#daf9ff",0)]:
            dot(x,y,40+pad,c)
            poly([(x-40-pad,y),(x+40+pad,y),(x+42+pad,y+58),(x+23,y+45+pad),
                  (x+6,y+63+pad),(x-12,y+46+pad),(x-40-pad,y+61+pad)],c)
        for i in [-1,1]:
            path([(x+15*i,y-9),(x+15*i,y)],blue,6)
        dot(x,y+14,8,blue)
    elif kind=="spark":
        for i in range(3):
            a=math.tau*i/3+.09*math.sin(33*t)
            pts=[(r*math.cos(a)-v*math.sin(a),r*math.sin(a)+v*math.cos(a))
                 for r,v in [(15,0),(54,15),(46,-9),(95,2)]]
            for c,w in [(blue,17),("#71eaff",10),(white,4)]:
                path(pts,c,w)
    elif kind=="petals":
        for i in range(4):
            a=i*math.pi/2+t
            x,y=54*math.cos(a),49*math.sin(a)-24*t+12
            if i%2:
                for r,c in [(1.65,ink),(1.3,"#fc5085")]:
                    poly([(x+r*16*math.sin(u)**3,y-r*(13*math.cos(u)-5*math.cos(2*u)-2*math.cos(3*u)-math.cos(4*u)))
                          for u in (k*math.pi/24 for k in range(48))],c)
            else:
                for c,r in [(ink,15),("#ffb2d5",11)]:
                    for j in range(5):
                        b=a+math.tau*j/5
                        dot(x+15*math.cos(b),y+15*math.sin(b),r,c)
                dot(x,y,9,"#ffcf43")
    elif kind=="dust":
        for pad,c in [(6,ink),(0,"#f8ddaf")]:
            for j,(x,y,r) in enumerate([(-54,22,22),(-24,-12,35),(17,10,30),(57,21,20),(-64,-47,9),(42,-40,13)]):
                dot(x*(.72+.44*t),y-24*t,(r+pad)*(.67+.32*math.sin(math.pi*t)),c)
        path([(-42,-11-24*t),(-36,-23-24*t),(-23,-29-24*t)],cream,6)
    elif kind=="dizzy":
        for i in range(3):
            a=t*math.tau+i*math.tau/3
            x,y=73*math.cos(a),29*math.sin(a)
            for col,w in [(ink,9),("#ffce39",4)]:
                path([(73*math.cos(a-j*.08),29*math.sin(a-j*.08)) for j in range(1,15)],col,w)
            shine(x,y,21+4*math.sin(a))
    if variant:
        if kind in ("alert","impact","shock","anger","laugh","speed","wind"):
            for x,y in [(-79,-46),(79,49),(-84,40)]:
                path([(x*.94,y*.94),(x*1.18,y*1.18)],ink,12)
                path([(x*.94,y*.94),(x*1.18,y*1.18)],cream,5)
        else:
            shine(65,48,14+4*math.sin(t*math.tau))
            shine(-63,-49,10)
        tile=tile.rotate(9*math.sin(math.pi*t),resample=Image.Resampling.BICUBIC)
    if design=="pop":
        # Offset two-tone print, with an animated burst around the contour.
        paper=Image.new("RGBA",tile.size)
        rim=Image.new("RGBA",tile.size,"#ee3379")
        rim.putalpha(tile.getchannel("A").filter(ImageFilter.MaxFilter(7)))
        paper.alpha_composite(rim,(-5*ss,7*ss))
        paper.alpha_composite(tile)
        tile=paper
    elif design=="ink":
        paper=Image.new("RGBA",tile.size,"#fffdf2")
        paper.putalpha(tile.getchannel("A").filter(ImageFilter.MaxFilter(7)))
        paper.alpha_composite(tile)
        tile=paper
    elif design=="volume":
        from PIL import ImageChops
        matte=tile.getchannel("A")
        raised=Image.new("RGBA",tile.size)
        side=Image.new("RGBA",tile.size,"#532e4a")
        side.putalpha(matte)
        for depth in (8,5,2):
            raised.alpha_composite(side,(depth,depth*2))
        raised.alpha_composite(tile)
        gleam=Image.new("RGBA",tile.size,"white")
        gleam.putalpha(ImageChops.subtract(matte,ImageChops.offset(matte,4,7)).point(lambda v:v*.62))
        raised.alpha_composite(gleam)
        tile=raised
    alpha=tile.getchannel("A")
    shadow=Image.new("RGBA",tile.size,(28,15,34,0))
    shadow.putalpha(alpha.filter(ImageFilter.GaussianBlur(4*ss)).point(lambda a:a*.48))
    composed=Image.new("RGBA",tile.size)
    composed.alpha_composite(shadow,(0,5*ss))
    composed.alpha_composite(tile)
    if fade<1:
        composed.putalpha(composed.getchannel("A").point(lambda a:a*max(0,fade)))
    return composed.resize((TILE,TILE),Image.Resampling.LANCZOS)


def art_frame(event,j,count):
    kind=event["kind"]
    phase=(j+.5)/count
    motion=None
    if event.get("motion_version")==4:
        flow=event.get("flow") or [.5]
        breath=event.get("breath") or [0.]
        motion=(event.get("intensity",2),flow[int(phase*len(flow))],breath[int(phase*len(breath))])
    frame=sprite(kind,phase,event["scale"],event.get("design","base"),event.get("variant",0),
                 event["duration"] if event.get("timing")=="adaptive" else 0.,motion)
    if kind in ("wind","speed","dust") and event.get("leftward",event["points"][2]<event["points"][0]):
        frame=frame.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    return frame


def attach(work, args, filters, stream, events, fps=30):
    """Append a sparse RGBA image sequence per accent to an existing FFmpeg graph."""
    for n,event in enumerate(events):
        kind, start, duration = event["kind"],event["start"],event["duration"]
        x,y,u,v=event["points"]
        scale = event["scale"]
        if (kind not in KINDS or not 0<=start<=240 or not .3<=duration<=1.30 or not .5<=scale<=1.2
                or not all(type(a) is int and 0<=a<=1920 for a in [x,y,u,v])):
            raise ValueError("강조 효과 시간과 위치를 확인해 주세요.")
        track=event.get("track")
        adaptive=event.get("timing")=="adaptive"
        if adaptive:
            # Work in whole frames. A fractional setpts combined with a floating
            # enable window previously dropped the attack and last fade sample.
            first=math.ceil(start*fps-1e-7)
            count=max(1,math.ceil((start+duration)*fps-1e-7)-first)
            start=first/fps
        else:
            count=round(duration*fps)
        if track:
            from .studio_mark_tracking import position
            # Keep one overlay plane per mark, with smoothly interpolated offsets inside it.
            x=min(p[0] for p in track)
            y=min(p[1] for p in track)
            u,v=x,y
            plane=(TILE+max(p[0] for p in track)-x,TILE+max(p[1] for p in track)-y)
        for j in range(count):
            frame=art_frame(event,j,count)
            if track:
                px,py=position(track,j/max(1,count-1))
                canvas=Image.new("RGBA",plane)
                canvas.alpha_composite(frame,(px-x,py-y))
                frame=canvas
            frame.save(work/f"accent{n}-{j:03d}.png",compress_level=1)
        if adaptive:
            # framesync may discard the last secondary frame at EOF.
            Image.new("RGBA",frame.size).save(work/f"accent{n}-{count:03d}.png")
        index=args.count("-i")
        args.extend(["-protocol_whitelist","file","-framerate",str(fps),"-threads","1",
                     "-i",str(work/f"accent{n}-%03d.png")])
        delay=str(first) if adaptive else f"{start:.6f}/TB"
        filters.append(f"[{index}:v]format=rgba,setpts=PTS-STARTPTS+{delay}[mark{n}]")
        gate=f"between(n,{first},{first+count-1})" if adaptive else f"gte(t,{start:.6f})*lt(t,{start+duration:.6f})"
        follow=f"(t-{start:.6f})/{duration:.6f}"
        filters.append(f"{stream}[mark{n}]overlay=x='{x-TILE//2}+({u-x})*{follow}':"
                       f"y='{y-TILE//2}+({v-y})*{follow}':eval=frame:repeatlast=0:eof_action=pass:"
                       f"enable='{gate}'[accent{n}]")
        stream=f"[accent{n}]"
    return stream
