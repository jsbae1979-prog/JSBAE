"""Fit observed dialogue to a measured safe band on the edited portrait canvas."""
import json
import os
from pathlib import Path
import random
import re
import subprocess
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageStat
from newsflow.video import news_face_captions
from newsflow.video.news_visual_review import sample
from newsflow.video.tts import local_process_env


CANVAS = (540, 960)
BANDS = (1340, 1170, 910, 640, 485)
X = 478
WIDTH = 802
COLORS = ("FFFFFF", "68EBFF", "ADB0FF", "C1FF9F", "FFED9C", "F7BCFF")
SIZES = (68, 76, 84)
COMPACT_SIZES = (48, 52, 56)


def caption_fonts(default):
    folder = Path(os.environ.get("SystemRoot", "C:/Windows")) / "Fonts"
    choices = {"Noto Sans KR": default}
    for family, filename in (("Malgun Gothic", "malgunbd.ttf"), ("Batang", "batang.ttc"),
                             ("Gulim", "gulim.ttc")):
        if (folder / filename).is_file():
            choices[family] = folder / filename
    return choices


def draw_top_title(title, font_path):
    """Render once on the portrait master; subsequent subtitle edits reuse it."""
    title = " ".join(title.split())
    image = Image.new("RGBA", (1080, 320))
    draw = ImageDraw.Draw(image)
    for size in (88, 76, 64, 54):
        font = ImageFont.truetype(str(font_path), size)
        try:
            if b"Bold" in font.get_variation_names():
                font.set_variation_by_name("Bold")
        except OSError:
            pass  # Static fonts already have a fixed weight.
        lines, line = [], ""
        for char in title:
            if line and font.getlength(line + char) > 902:
                head, space, tail = line.rpartition(" ")
                if space and font.getlength(head) >= 450:
                    lines.append(head)
                    line = tail
                else:
                    lines.append(line.rstrip())
                    line = ""
                if len(lines) == 2:
                    break
            line = (line + char).lstrip()
        else:
            if line:
                lines.append(line.rstrip())
            break
    else:
        last = lines[1]
        while last and font.getlength(last + "…") > 902:
            last = last[:-1]
        lines[1] = last.rstrip() + "…"
    for index, line in enumerate(lines):
        fill = "#ffe584" if index == 1 else "white"
        y = 108 + index * (size + 8)
        draw.text((540, y), line, anchor="mt", font=font,
                  fill=fill, stroke_width=5, stroke_fill="#231d1a")
        if len(lines) == 1 and " " in line:
            last_word = line.rsplit(" ", 1)[1]
            right = 540 + font.getlength(line) / 2
            draw.text((right, y), last_word, anchor="rt", font=font,
                      fill="#ffe584", stroke_width=5, stroke_fill="#231d1a")
    return image


def _boxes(folder, count):
    shell = Path(os.environ.get("SystemRoot", "C:/Windows"))/"System32/WindowsPowerShell/v1.0/powershell.exe"
    if not count or not shell.is_file():
        return {}
    script = Path(news_face_captions.__file__).with_name("detect_faces.ps1").read_text(encoding="utf-8-sig")
    result = subprocess.run([str(shell),"-NoProfile","-NonInteractive","-Command",script],
                            cwd=folder,env=local_process_env(),capture_output=True,check=True,timeout=20+count,
                            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    return json.loads(result.stdout)


def _observations(binary, clip, row, times, folder):
    images = []
    info = row["info"]
    ratio = min(CANVAS[0]/info["width"], CANVAS[1]/info["height"])
    size = tuple(max(1,round(info[k]*ratio)) for k in ("width","height"))
    origin = ((CANVAS[0]-size[0])//2,(CANVAS[1]-size[1])//2)
    if "picture_box" in row:
        x,y,w,h = row.get("content_box", row["picture_box"])
        origin, size = (x//2,y//2), (w//2,h//2)
    for i,t in enumerate(times):
        source = row["trim_start"]+(t-row["start"])*(info["duration"]-row["trim_start"])/row["seconds"]
        time = min(max(0,source),max(0,info["duration"]-.04))
        if "source_crop" in row:
            preview = sample(binary, clip, time, (max(1,round(info["width"]*ratio)), max(1,round(info["height"]*ratio))))
            cx,cy,cw,ch = row["source_crop"]
            sx,sy = preview.width/info["width"], preview.height/info["height"]
            frame = preview.resize(size, Image.Resampling.LANCZOS,
                                   box=(cx*sx,cy*sy,min(preview.width,(cx+cw)*sx),min(preview.height,(cy+ch)*sy)))
        else:
            frame = sample(binary, clip, time, size)
        portrait = Image.new("RGB",CANVAS)
        portrait.paste(frame, origin)
        portrait.save(folder/f"face-{i}.png")
        images.append(portrait)
    try:
        faces = _boxes(folder,len(images))
    except (OSError,ValueError,subprocess.SubprocessError):
        faces = {}
    return [(frame,faces.get(f"face-{i}",[])) for i,frame in enumerate(images)]


def select_band(frames, height, *, x=X, width=WIDTH, rng=None):
    """Prefer a stable lower band; measured facial overlap outranks image texture."""
    if not frames:
        return (rng.choice(BANDS[:2]) if rng else BANDS[0]), "safe_band"
    def score(y):
        x1,x2 = (x-width/2)/2,(x+width/2)/2
        top,bottom = (y-height/2)/2,(y+height/2)/2
        overlap,detail = 0.,0.
        for frame, boxes in frames:
            for fx,fy,w,h in boxes:
                area = max(0,min(x2,fx+1.15*w)-max(x1,fx-.15*w))*max(0,min(bottom,fy+1.15*h)-max(top,fy-.25*h))
                overlap = max(overlap,area/max(1,w*h))
            crop = frame.convert("L").crop((round(x1),round(top),round(x2),round(bottom)))
            edges = crop.filter(ImageFilter.FIND_EDGES).crop((1,1,crop.width-1,crop.height-1))
            detail = max(detail,ImageStat.Stat(edges).mean[0])
        variation = rng.uniform(0, 22) if rng else 0
        return overlap, detail+BANDS.index(y)*2.5+variation
    has_faces = any(boxes for _,boxes in frames)
    candidates = BANDS[:2] if rng and not has_faces else BANDS
    chosen = min(candidates,key=score)
    return chosen, ("detected_face_boxes" if has_faces else "frame_detail")


def wrap_caption(text, font_path, preferred_size=66):
    words = " ".join(text.split())
    # Measure Korean glyph widths with the exact embedded subtitle font.
    for size in (preferred_size, *(s for s in (76,68,66,60,54,48,42,36,32,28,24) if s < preferred_size)):
        font = ImageFont.truetype(str(font_path),size)
        lines, line = [], ""
        for char in words:
            if font.getlength(line+char) > WIDTH and line:
                head,space,tail = line.rpartition(" ")
                if space and font.getlength(head) >= WIDTH*.55:
                    lines.append(head)
                    line = tail
                else:
                    lines.append(line.strip())
                    line = ""
            line = (line+char).lstrip()
        if line:
            lines.append(line)
        if len(lines) <= 2 or size <= 48 and len(lines)*(size+14) <= 320:
            break
    return size,lines


def _accent(cue, scene):
    words = re.findall(r'[가-힣A-Za-z0-9]+',cue['text'])
    if not words:
        return '', ''
    speaker_lines = [line for line in scene.get('dialogue',[]) if line.get('speaker') == cue['speaker']]
    closest = max(speaker_lines,key=lambda line:sum(len(w) for w in words if w in line['text']),default={})
    emotion = closest.get('emotion','')
    if not any(w in closest.get('text','') for w in words):
        emotion = ''
    candidates = [w for w in words if len(w)>=2 and w in scene.get('caption','')]
    if candidates:
        return max(candidates,key=len), emotion
    if emotion and '?' not in cue['text'] and cue['text'].rstrip().endswith('!'):
        return words[-1], emotion
    return '', emotion


def arrange(work, binary, clips, timeline, scenes, transcript, font, *, design_seed=None):
    fonts = caption_fonts(font)
    if design_seed:
        rng = random.Random(design_seed)
        families = rng.sample(list(fonts), len(fonts))
        colors = rng.sample(COLORS, len(COLORS))
        palette = COMPACT_SIZES if any("source_crop" in row for row in timeline) else SIZES
        sizes = rng.sample(palette, len(palette))
        anchors = rng.sample((270, 478, 680), 3)
        indices = {id(cue): n for n, cue in enumerate(transcript)}
    for clip,row,scene in zip(clips,timeline,scenes,strict=True):
        group = [c for c in transcript if c['scene_id']==scene['id'] and not c.get('layout')]
        if not group:
            continue
        # Inspect the first, middle and last spoken intervals. Keep a single
        # position per scene so words do not jump whenever the actor shifts.
        selected = [group[i] for i in sorted({0,len(group)//2,len(group)-1})]
        times = sorted({c['start']+(c['end']-c['start'])*fraction for c in selected for fraction in (.2,.8)})
        frames = []
        try:
            with TemporaryDirectory(dir=work) as temp:
                frames = _observations(binary,clip,row,times,Path(temp))
        except (OSError,ValueError,subprocess.SubprocessError):
            pass
        if not design_seed:
            wrapped = [wrap_caption(c['text'],font) for c in group]
            height = max(len(lines)*(size+14)+12 for size,lines in wrapped)
            y,basis = select_band(frames,height)
        for cue in group:
            design = {}
            if design_seed:
                n = indices[id(cue)]
                family = families[n % len(families)]
                preferred = sizes[n % len(sizes)]
                size, lines = wrap_caption(cue["text"], fonts[family], preferred)
                face = ImageFont.truetype(str(fonts[family]), size)
                width = min(850, max(face.getlength(line) for line in lines) + 32)
                x = round(max(56 + width/2, min(905 - width/2, anchors[n % len(anchors)])))
                y, basis = select_band(frames, len(lines)*(size+14)+12, x=x, width=width,
                                       rng=random.Random(f"{design_seed}/{n}"))
                design = dict(x=x, family=family, preferred_size=preferred, color=colors[n % len(colors)])
            word,emotion = _accent(cue,scene)
            cue['layout'] = {**design,'y':y,'basis':basis,'sample_frames':len(frames),
                             'face_boxes':sum(len(boxes) for _,boxes in frames),
                             'emphasis':word, 'planned_emotion':emotion}


def ass_text(cue, font, escape):
    layout = cue.get('layout') or {}
    y = layout.get('y') if layout.get('y') in BANDS else BANDS[0]
    x, tags = X, ""
    if layout.get("color") in COLORS:
        fonts = caption_fonts(font)
        family = layout.get("family")
        if family not in fonts:
            family = "Noto Sans KR"
        preferred = layout.get("preferred_size")
        size, lines = wrap_caption(cue["text"], fonts[family], preferred if preferred in SIZES + COMPACT_SIZES else 68)
        width = min(850, max(ImageFont.truetype(str(fonts[family]), size).getlength(line) for line in lines) + 32)
        saved_x = layout.get("x", X)
        x = round(max(56 + width/2, min(905 - width/2, saved_x)))
        tags = r'\fn'+family+r'\b1\bord4\shad1\1c&H'+layout["color"]+'&'
    else:
        size,lines = wrap_caption(cue['text'],font)
    # Escape every user string before adding our own bounded ASS style tags.
    parts = [escape(line).replace(r'\N',' ') for line in lines]
    word = layout.get('emphasis')
    if word and word in cue['text'] and re.fullmatch(r'[가-힣A-Za-z0-9]+',word):
        for i,line in enumerate(parts):
            if word in line:
                reset = r'{\1c&H'+layout['color']+'&}' if tags else r'{\1c}'
                parts[i] = line.replace(word,r'{\1c&H92ECFF&}'+word+reset,1)
                break
    return r'{\an5\pos('+str(x)+','+str(y)+r')\fs'+str(size)+tags+'}'+r'\N'.join(parts)
