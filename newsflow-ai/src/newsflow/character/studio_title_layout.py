"""Keep the headline in verified empty canvas, outside every shot's picture."""
import math
from hashlib import sha256

from PIL import Image, ImageDraw, ImageFont

from .studio_title_styles import EDITORIAL_STYLES, draw_marker


def set_project_title_option(project, enabled):
    """Carry an explicit local edit choice forward to subsequent exports."""
    project.setdefault("brief", {})["top_title_enabled"] = enabled
    project["config"]["fixed_top_title"] = enabled
    plan = project["plan"]
    plan.update(top_title_enabled=enabled, fixed_top_title=enabled)
    if enabled:
        plan.setdefault("safe_title_layout", True)
        # Retakes keep an existing visible title design. A previously untitled
        # film gets the current default the first time its title is enabled.
        if not (project.get("edit") or {}).get("top_title") and plan.get("screen_title_style") not in ("paper_tag_v2",*EDITORIAL_STYLES):
            from .studio_title_styles import assign_title_design
            settings = assign_title_design(plan.get("caption_design_seed") or project.get("id") or plan.get("title",""))
            plan.update(settings)
            project["config"].update(settings)
        plan.setdefault("screen_title_style", "full_width_hook")
        project["config"]["screen_title_style"] = plan["screen_title_style"]


def focus_phrase(title, proposed, scenes):
    candidate = " ".join((proposed or "").split())
    if candidate and candidate in title:
        return candidate
    # Older plans have no editorial focus. Match complete words against observed
    # speech, allowing Korean compounds to differ only in spacing.
    words = title.split()
    phrases = [" ".join(words[i:i+n]) for n in (3, 2, 1)
               for i in range(len(words)-n+1)]
    lines = [str(line.get("text", "")).replace(" ", "") for scene in scenes
             for line in (*scene.get("speech_cues", ()), *scene.get("dialogue", ()))]
    return max((p for p in phrases if any(p.replace(" ", "") in line for line in lines)),
               key=len, default=title)


def _lines(text, font, focus):
    if font.getlength(text) <= 904:
        return [text]
    start = text.index(focus)
    candidates = []
    for cut in range(1, len(text)):
        left, right = text[:cut].rstrip(), text[cut:].lstrip()
        if not left or not right:
            continue
        a, b = font.getlength(left), font.getlength(right)
        if a <= 904 and b <= 904:
            candidates.append(((not (text[cut-1].isspace() or text[cut].isspace()),
                                start < cut < start+len(focus), abs(a-b)), [left, right]))
    return min(candidates)[1] if candidates else []


def layout_title(title, proposed, scenes, font_path, *, colors=None, marker=None):
    title = " ".join(title.split())
    focus = focus_phrase(title, proposed, scenes)
    def fitted(text, phrase, sizes=(88, 80, 72, 64, 56)):
        wrapped = None
        for size in sizes:
            font = ImageFont.truetype(str(font_path), size)
            try:
                if b"Bold" in font.get_variation_names():
                    font.set_variation_by_name("Bold")
            except OSError:
                pass
            if font.getlength(text) > 1820:
                continue
            lines = _lines(text, font, phrase)
            if len(lines) == 1 and (size >= 72 or not wrapped):
                return font, lines
            if len(lines) == 2 and size <= 80 and not wrapped:
                wrapped = font, lines
        return wrapped
    display = title
    fit = fitted(display, focus)
    if not fit:
        # Keep the project's full title in metadata. A very long generated
        # title can use its exact focus phrase as the on-screen headline.
        display = focus
        fit = fitted(display, focus, (76, 64, 56, 48, 40, 32, 24, 18))
    if not fit:
        # Bound an unstructured legacy title with no usable focus.
        display = focus = display[:15].rstrip()
        fit = fitted(display, focus)
    font, lines = fit
    top = 82
    ascent = -font.getbbox("한글Ag", anchor="ls")[1]
    baseline = top + ascent
    step = font.size + 12
    bottom = max(baseline + i*step + font.getbbox(line, anchor="ls")[3] for i,line in enumerate(lines))
    band = math.ceil((bottom + 26)/2)*2
    image = Image.new("RGBA", (1080, band), "#171c25")
    draw = ImageDraw.Draw(image)
    begin = display.index(focus)
    offset = 0
    marks = []
    for i, line in enumerate(lines):
        offset = display.index(line, offset)
        left = (1080 - font.getlength(line))/2
        y = baseline + i*step
        stroke = dict(stroke_width=max(1,font.size//25), stroke_fill=colors["outline"]) if colors else {}
        a, b = max(0, begin-offset), min(len(line), begin+len(focus)-offset)
        if marker and a < b:
            limit = y + step + font.getbbox(lines[i+1],anchor="ls")[1] - 4 if i+1<len(lines) else band-3
            marks.append(draw_marker(image,*marker,colors,font,line,(left,y),line[a:b],
                                     left+font.getlength(line[:a]),stroke["stroke_width"],limit))
        draw.text((left, y), line, font=font, anchor="ls", fill=colors["main"] if colors else "white", **stroke)
        if a < b:
            draw.text((left+font.getlength(line[:a]), y), line[a:b], font=font, anchor="ls",
                      fill=colors["focus"] if colors else "#ffe584")
        offset += len(line)
    return image, dict(display=display, emphasis=focus, lines=lines, font_size=font.size, band_height=band,
                       **({"markers":marks} if marker else {}))


def _headline_font(path, text, maximum, width, weights=(b"Black", b"ExtraBold", b"Bold"), index=0):
    for size in range(maximum, 29, -2):
        font = ImageFont.truetype(str(path), size, index=index)
        try:
            available = font.get_variation_names()
            for weight in weights:
                if weight in available:
                    font.set_variation_by_name(weight)
                    break
        except OSError:
            pass
        if font.getlength(text) <= width:
            return font
    return None


def paper_tag_title(title, plan, scenes, font_path):
    """A stable paper/ink treatment for this film, always outside its picture."""
    lines = plan.get("screen_headline")
    if not isinstance(lines,list) or len(lines)!=2 or not all(isinstance(x,str) and x.strip() for x in lines):
        lines = [title]
    lines = [" ".join(x.split()) for x in lines]
    first, second = lines[0], lines[1] if len(lines)>1 else ""
    focus = focus_phrase(first,plan.get("title_emphasis"),scenes)
    seed = str(plan.get("caption_design_seed") or title)
    bits = sha256(("paper-tag-v2/"+seed).encode("utf-8")).digest()
    weight = (b"Black",b"ExtraBold",b"Bold")[bits[0]%3]
    main = _headline_font(font_path, first, 88+bits[1]%7, 788,(weight,b"Black",b"Bold"))
    sub = _headline_font(font_path, second, 59+bits[2]%8, 880,(b"Bold",b"ExtraBold")) if second else None
    if main is None or (second and sub is None):
        return layout_title(title,plan.get("title_emphasis"),scenes,font_path)
    ink = "#171714"
    accent = ("#ffcf28","#ffdb41","#f8c63b","#ffd528")[bits[3]%4]
    background = ("#121311","#171714","#131512")[bits[4]%3]
    paper = ("#fffdf4","#fffaf0","#f8f7ed")[bits[5]%3]
    x_offset = bits[6]%21-10
    tilt = (6+bits[7]%11)/10
    band = 282 if second else 206
    canvas = Image.new("RGBA",(1080,band),background)
    card = Image.new("RGBA",canvas.size)
    pen = ImageDraw.Draw(card)
    left,right = 92+x_offset,997+x_offset
    points = [(left,87),(left+52,38),(right,38),(right,169),(left+50,169),(left,126)]
    pen.polygon([(x+5,y+7) for x,y in points],fill="#060705")
    pen.polygon(points,fill=paper)
    x = (left+62+right)/2 - main.getlength(first)/2
    start = first.index(focus)
    a = x+main.getlength(first[:start])
    b = x+main.getlength(first[:start+len(focus)])
    pen.polygon([(a-6,122),(b+6,119),(b+3,147),(a-8,149)],fill=accent)
    pen.text((x,136),first,font=main,fill=ink,anchor="ls")
    hole = (left+23,102)
    pen.ellipse((hole[0]-7,hole[1]-7,hole[0]+7,hole[1]+7),fill=ink)
    pen.line([(19,38),(27,63),(45,79),(76,88),hole],fill="#d85943",width=5,joint="curve")
    canvas.alpha_composite(card.rotate(tilt,Image.Resampling.BICUBIC,center=(540,107)))
    if second:
        draw = ImageDraw.Draw(canvas)
        half = sub.getlength(second)/2
        draw.polygon([(533-half,221),(544+half,215),(550+half,252),(529-half,256)],fill=accent)
        draw.text((540,243),second,font=sub,fill="#fffef4",anchor="ms",stroke_width=4,stroke_fill=ink)
    return canvas,dict(style="paper_tag",design_version=2,display="\n".join(lines),emphasis=focus,
                       lines=lines,font_size=main.size,second_font_size=sub.size if sub else None,
                       main_weight=weight.decode(),accent=accent,offset=x_offset,rotation=tilt,band_height=band)


def layout_hook_title(title, plan, scenes, font_path):
    if plan.get("screen_title_style") in EDITORIAL_STYLES:
        from .studio_title_styles import render_title
        return render_title(title,plan,scenes,font_path)
    if plan.get("screen_title_style") == "paper_tag_v2":
        return paper_tag_title(title, plan, scenes, font_path)
    proposed = plan.get("title_emphasis")
    lines = plan.get("screen_headline")
    if not isinstance(lines, list) or len(lines) != 2 or not all(
            isinstance(line, str) and 0 < len(line.strip()) <= 60 for line in lines):
        return layout_title(title, proposed, scenes, font_path)
    first, second = (" ".join(line.split()) for line in lines)
    style = plan.get("headline_treatment")
    if style not in ("paper_tag", "outlined"):
        clues = ("사라진", "단서", "흔적", "발견", "비밀", "잃어버린", "찾아낸")
        style = "paper_tag" if any(word in first+title for word in clues) else "outlined"
    tag = style == "paper_tag"
    main = _headline_font(font_path, first, 94, 780 if tag else 938)
    sub = _headline_font(font_path, second, 68 if tag else 94, 902)
    if main is None or sub is None:
        return layout_title(title, proposed, scenes, font_path)
    band = 314
    canvas = Image.new("RGBA", (1080, band), "#151715" if tag else "white")
    draw = ImageDraw.Draw(canvas)
    focus = focus_phrase(first, proposed, scenes) if tag else second
    if tag:
        card = Image.new("RGBA", canvas.size)
        pen = ImageDraw.Draw(card)
        points = [(90, 105), (133, 59), (985, 59), (985, 192), (133, 192), (90, 151)]
        pen.polygon([(x+4, y+9) for x,y in points], fill="#090b09")
        pen.polygon(points, fill="#fffdf7")
        x = 556 - main.getlength(first)/2
        start = first.index(focus)
        a = x + main.getlength(first[:start])
        b = x + main.getlength(first[:start+len(focus)])
        pen.polygon([(a-5, 145), (b+8, 141), (b+4, 166), (a-9, 170)], fill="#ffd331")
        pen.text((x, 157), first, font=main, fill="#111410", anchor="ls")
        pen.ellipse((105, 120, 118, 133), fill="#171713")
        pen.line([(20, 55), (28, 81), (45, 96), (77, 105), (112, 127)], fill="#d55339",
                 width=5, joint="curve")
        canvas.alpha_composite(card.rotate(1.6, Image.Resampling.BICUBIC, center=(540,128)))
        w = sub.getlength(second)
        draw.rounded_rectangle((530-w/2,254,550+w/2,273), radius=5, fill="#e5ae31")
        draw.text((540,273), second, font=sub, fill="#fffdf7", anchor="ms",
                  stroke_width=5, stroke_fill="#141512")
    else:
        for line, font, y, ink in ((first,main,143,"white"),(second,sub,251,"#ff902b")):
            draw.text((540,y), line, font=font, anchor="ms", fill=ink, stroke_width=8,
                      stroke_fill="#171717")
    return canvas, dict(style=style, display=first+"\n"+second, emphasis=focus, lines=[first,second],
                        font_size=main.size, second_font_size=sub.size, band_height=band)


def picture_box(width, height, band):
    """Use existing margins first; fit rather than crop full-height footage."""
    scale = min(1080/width, (1920-band)/height)
    w = max(2, int(width*scale/2)*2)
    h = max(2, int(height*scale/2)*2)
    return [(1080-w)//4*2, max(band, (1920-h)//4*2), w, h]


def full_width_layout(width, height, band):
    available = 1920 - band
    visible = max(2, min(height, int(width * available / 1080 / 2) * 2))
    top = (height - visible) // 4 * 2
    shown = available if visible < height else min(available, max(2, round(visible * 1080 / width / 2) * 2))
    y = max(band, (1920 - shown) // 4 * 2)
    return [0, y, 1080, shown], [0, top, width, visible]


def protect_title_picture(row, band):
    """Keep all source pixels below the actual headline for the entire shot.

    picture_box covers the composited picture. content_box is where the
    uncut original sits, also used when mapping faces for dialogue captions.
    A stable geometry avoids jumps when a face turns or hands briefly overlap.
    """
    width, height = row["info"]["width"], row["info"]["height"]
    if width < 2 or height < 2 or not 0 < band < 1918:
        raise ValueError("제목과 원본 영상의 크기를 확인하세요.")
    top = (band + 1) // 2 * 2
    box, crop = full_width_layout(width, height, top)
    row.update(picture_box=box, source_crop=[0, 0, width, height])
    if crop[3] < height:
        available = 1920 - top
        fit = max(2, min(1080, round(width * available / height / 2) * 2))
        if fit < 1080:
            row["content_box"] = [(1080-fit)//4*2, top, fit, available]
            row["title_framing"] = "full_source_soft_edges_v1"
