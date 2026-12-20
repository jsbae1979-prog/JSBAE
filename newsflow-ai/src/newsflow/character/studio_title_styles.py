"""Project-seeded headline designs. System faces are used locally, never copied."""
from functools import lru_cache
import math
import os
from pathlib import Path
from random import Random

from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFont


FALLBACK = "Noto Sans KR"
WINDOWS_FACES = (
    ("Batang","batang.ttc",0), ("Gungsuh","batang.ttc",2), ("Gulim","gulim.ttc",0),
    ("Malgun Gothic","malgunbd.ttf",0), ("Noto Serif KR","NotoSerifKR-VF.ttf",0),
    ("NanumBarunGothic","NanumBarunGothic.ttf",0),
)
TREATMENTS = ("hanging_tag","cut_ticket","neon_outline","taped_note")
EDITORIAL_STYLES = ("editorial_v3", "editorial_v4", "editorial_v5")
MARKERS = ("swipe", "brush", "wave", "highlight", "color_only")
# Inks use a dark backing or outline on these light marker colours.
PALETTES = (
    ("marigold","#ffd13d","#151610","#fff9e8"), ("mint","#65efd0","#0d201c","#eefff6"),
    ("coral","#ff967a","#261719","#fff5ed"), ("lilac","#c6a5ff","#1b162b","#faf3ff"),
    ("ice","#77d6ff","#101c2b","#f1faff"),
)

# On paper, use deep inks with pastel outlines. Reverse that relationship on dark cards.
_DARK = ("#102558", "#42215c", "#063e44", "#56203a", "#21335b", "#213b29")
_LIGHT = ("#fff8e5", "#defff6", "#fff0fd", "#e4f4ff", "#fff4eb")
_LIGHT_EDGES = ("#ffebbf", "#c8e9ff", "#ffd8ea", "#c2f4ea", "#e3dcff")
_DARK_EDGES = ("#472655", "#193d62", "#4d2637", "#124741", "#39326a")
_FOCUS = (
    ("#ae1735", "#0057ba", "#007052", "#8324bb", "#ab3b04", "#be115a"),
    ("#ffce30", "#35d6ad", "#ff98ba", "#72c3ff", "#ffc380", "#c4a7ff"),
)


@lru_cache(maxsize=128)
def _luminance(color):
    channels = (c / 255 for c in ImageColor.getrgb(color))
    linear = (c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in channels)
    return sum(v * weight for v, weight in zip(linear, (.2126, .7152, .0722)))


def _contrast(a, b):
    low, high = sorted((_luminance(a), _luminance(b)))
    return (high + .05) / (low + .05)


def title_colors(seed, surface, second_surface):
    rng = Random("title-colors-v4/" + seed)

    def choose(back, highlight):
        dark = _contrast(back, "#ffffff") > _contrast(back, "#000000")
        fills, edges = (_LIGHT, _DARK_EDGES) if dark else (_DARK, _LIGHT_EDGES)
        options = []
        for edge in edges:
            def readable(ink):
                return min(_contrast(ink, bg) for bg in (back, edge)) >= 4.5
            for ink in filter(readable, fills):
                if not highlight:
                    options.append((ink, None, edge))
                    continue
                for focus in filter(readable, _FOCUS[dark]):
                    # The two inks must also differ in brightness, even without hue.
                    if _contrast(ink, focus) >= 1.35:
                        options.append((ink, focus, edge))
        if not options:
            # A new mid-tone background may only leave one readable ink.
            # Keep that ink and use the underline to mark emphasis.
            ink, edge = ("#ffffff", "#000000") if dark else ("#000000", "#ffffff")
            return ink, ink, edge
        return rng.choice(options)

    main, focus, outline = choose(surface, True)
    secondary, _, second_outline = choose(second_surface, False)
    return dict(main=main, focus=focus, outline=outline, secondary=secondary,
                secondary_outline=second_outline, surface=surface, secondary_surface=second_surface)


def _headline_focus(first, proposed, title, scenes):
    from .studio_title_layout import focus_phrase
    focus = focus_phrase(first, proposed, scenes)
    if focus != first or " ".join((proposed or "").split()) == first:
        return focus
    words = first.split()
    if len(words) < 2:
        return first
    # An episode title may occur only in part on the title card.
    for source in (proposed, title):
        tokens = " " + " ".join((source or "").split()) + " "
        for size in range(min(4, len(words)-1), 0, -1):
            for i in range(len(words)-size+1):
                phrase = " ".join(words[i:i+size])
                if len(phrase) > 1 and " " + phrase + " " in tokens:
                    return phrase
    return " ".join(words[:2]) if len(words) >= 4 else words[0]


def _covers(font,text):
    missing = bytes(font.getmask("\U0010ffff"))
    return all(bytes(font.getmask(char)) != missing for char in set(text) if not char.isspace())


@lru_cache(maxsize=4)
def local_fonts(default,windows_root):
    fonts = {FALLBACK:(Path(default),0)}
    if windows_root:
        for family,name,index in WINDOWS_FACES:
            path = Path(windows_root)/"Fonts"/name
            if not path.is_file():
                continue
            try:
                face = ImageFont.truetype(str(path),32,index=index)
                if _covers(face,"가힣봄한글"):
                    fonts[family] = (path,index)
            except (OSError,ValueError):
                continue
    return fonts


def assign_title_design(seed):
    from newsflow.video_models.catalog import CONFIG
    from .episode_policy import load_edit_presets
    default = CONFIG.parent/load_edit_presets()["caption"]["font"]
    faces = local_fonts(str(default),os.environ.get("SystemRoot"))
    return {"screen_title_style":EDITORIAL_STYLES[-1],
            "title_font_family":Random("title-family-v3/"+seed).choice(list(faces))}


def _marker_opacity(colors, accent, height, style):
    # Check the blended background, including small and thin type, not the opaque swatch.
    surface = ImageColor.getrgb(colors["surface"])
    pigment = ImageColor.getrgb(accent)
    strength = {"swipe": .82, "brush": .86, "highlight": .66}[style]
    maximum = round(255 * strength * min(1, .66 + height / 200))
    for alpha in range(maximum, 0, -4):
        rgb = [round((bg*(255-alpha)+fg*alpha)/255) for bg,fg in zip(surface,pigment)]
        blend = "#%02x%02x%02x" % tuple(rgb)
        if min(_contrast(colors[ink],blend) for ink in ("focus","main")) >= 4.5:
            return alpha
    return 0


def draw_marker(card, seed, accent, colors, font, line, origin, focus, x, stroke, bottom_limit):
    """Paint only behind the focus phrase. Keep even the edges of the text clear."""
    rng = Random("title-marker-v5/" + seed)
    style = rng.choice(MARKERS)
    plain = dict(style="color_only", thickness=0, opacity=0)
    if style == "color_only":
        return plain
    y = origin[1]
    left,top,right,base = font.getbbox(focus, anchor="ls",stroke_width=stroke)
    height = base-top
    if height <= 0 or right <= left:
        return plain
    margin = min(12, max(4,round(height*.15)))
    lo, hi = round(x+left)-margin, round(x+right)+margin
    bottom = min(y+base+margin//2,bottom_limit)
    top = max(0, y+top-margin//2)
    if style=="wave":
        top = y+base+2
        bottom = min(top+max(7,round(height*.17)),bottom_limit)
        if bottom-top<5:
            style = "swipe"
            top = y+base-round(height*.31)
            bottom = min(y+base+4,bottom_limit)
    elif style != "highlight":
        top = bottom-round(height*rng.uniform(.34,.48))
    if bottom <= top:
        return plain
    thickness = bottom-top
    if style=="wave":
        # The wave sits strictly below the glyphs, so it can use stronger ink.
        if _contrast(accent,colors["surface"]) < 3:
            accent = colors["focus"]
        alpha = min(249, 190 + height)
    else:
        alpha = _marker_opacity(colors,accent,height,style)
    if not alpha:
        return plain
    mask = Image.new("L",card.size)
    draw = ImageDraw.Draw(mask)
    if style=="highlight":
        draw.rounded_rectangle((lo,top,hi,bottom),radius=margin,fill=alpha)
    elif style=="wave":
        weight = max(3,round(thickness*.48))
        cycles = max(1,round((hi-lo)/max(32,height*.78)))
        points = [(u,round((top+bottom)/2 + (thickness-weight)*.5 *
                           math.sin(math.tau*cycles*(u-lo)/(hi-lo)))) for u in range(lo,hi+1)]
        draw.line(points, fill=alpha, width=weight, joint="curve")
        thickness = weight
    elif style=="swipe":
        slant = rng.choice((-1,1))*margin
        rise = max(1,thickness//7)
        draw.polygon([(lo+slant,top+rise),(hi+slant,top),(hi,bottom-rise),(lo,bottom)],fill=alpha)
    else:
        # Uneven bristle ends, with a denser centre and fine dry streaks.
        for v in range(top,bottom+1):
            edge = min(v-top,bottom-v)
            strength = rng.uniform(.32,.76) if edge<3 else rng.uniform(.85,1)
            start = lo+rng.randrange(2*margin)
            end = hi-rng.randrange(2*margin)
            draw.line((start,v,end,v-thickness//9),fill=round(alpha*strength),width=2)
        # One long bristle leaves a tapered trace below the word.
        draw.polygon([(lo+margin,bottom-1),(hi-margin,bottom-4),(hi-2*margin,bottom-1),
                      (lo+3*margin,bottom+1)],fill=alpha)
    protected = Image.new("L",card.size)
    glyphs = ImageDraw.Draw(protected)
    for point, text in ((origin,line), ((x,y),focus)):
        glyphs.text(point,text,font=font,anchor="ls",fill=255,stroke_width=stroke+1)
    layer = Image.new("RGBA",card.size,accent)
    layer.putalpha(ImageChops.subtract(mask,protected))
    card.alpha_composite(layer)
    return dict(style=style, thickness=thickness, opacity=alpha, color=accent)


def _tag(pen,treatment,left,right,paper,accent,ink):
    if treatment == "hanging_tag":
        points=[(left,87),(left+52,38),(right,38),(right,169),(left+50,169),(left,126)]
        pen.polygon(points, fill=paper)
        hole = left+23,102
        pen.ellipse((hole[0]-7,95,hole[0]+7,109),fill=ink)
        pen.line([(17,35),(27,63),(45,79),(76,88),hole],fill="#e46d58",width=5,joint="curve")
    elif treatment == "cut_ticket":
        pen.rounded_rectangle((left,38,right,170),radius=17,fill=paper)
        for x in (left,right):
            pen.ellipse((x-13,90,x+13,116),fill=ink)
        for y in range(54,165,19):
            pen.line((left+50,y,left+50,y+7),fill=ink,width=3)
        pen.rectangle((left+67,50,right-26,55),fill=accent)
    elif treatment == "taped_note":
        pen.polygon([(left,45),(right,39),(right-3,167),(left+16,173)],fill=paper)
        for x,y in ((left+8,44),(right-70,42)):
            pen.polygon([(x-14,y+4),(x+28,y-18),(x+48,y-1),(x+4,y+25)],fill=accent)
    else:
        pen.rounded_rectangle((left,36,right,164),radius=15,outline=accent,width=4)
        pen.line((left+45,164,left+168,164),fill=paper,width=8)


def render_title(title,plan,scenes,default):
    from .studio_title_layout import _headline_font, focus_phrase, layout_title
    lines = plan.get("screen_headline")
    if not isinstance(lines,list) or len(lines)!=2 or not all(isinstance(x,str) and x.strip() for x in lines):
        lines = [title]
    lines = [" ".join(line.split()) for line in lines]
    first,second = lines[0], lines[1] if len(lines)>1 else ""
    seed = str(plan.get("caption_design_seed") or title)
    rng = Random("title-composition-v3/"+seed)
    treatment = rng.choice(TREATMENTS)
    palette,accent,bg,paper = rng.choice(PALETTES)
    markers = plan.get("screen_title_style") == "editorial_v5"
    colored = markers or plan.get("screen_title_style") == "editorial_v4"
    fonts = local_fonts(str(default),os.environ.get("SystemRoot"))
    wanted = plan.get("title_font_family") or assign_title_design(seed)["title_font_family"]
    family = wanted if wanted in fonts else FALLBACK
    path,index = fonts[family]
    # Some older Korean TTCs have only 2,350 Korean glyphs. Reject a missing
    # character in this particular title, even if the language probe succeeded.
    if family != FALLBACK and not _covers(ImageFont.truetype(str(path),32,index=index),first):
        family,path,index = FALLBACK,default,0
    main = _headline_font(path,first,rng.randrange(84,96),790,index=index)
    sub = _headline_font(default,second,rng.randrange(61,69),886,(b"Bold",b"ExtraBold")) if second else None
    if main is None or (second and sub is None):
        if colored:
            colors = title_colors(seed, "#171c25", "#171c25")
            text = " ".join(title.split())
            image, info = layout_title(text, _headline_focus(text,plan.get("title_emphasis"),title,scenes),
                                       scenes, default, colors=colors, marker=(seed,accent) if markers else None)
            return image, dict(info, design_version=5 if markers else 4, style="wrapped", colors=colors)
        return layout_title(title,plan.get("title_emphasis"),scenes,default)
    focus = (_headline_focus(first,plan.get("title_emphasis"),title,scenes) if colored
             else focus_phrase(first,plan.get("title_emphasis"),scenes))
    band = 284 if second else 206
    canvas = Image.new("RGBA",(1080,band),bg)
    card = Image.new("RGBA",canvas.size)
    pen = ImageDraw.Draw(card)
    ink = "#191916"
    offset = rng.randint(-10,10)
    tilt = rng.choice((-13,-9,8,12,15))/10 if treatment!="neon_outline" else 0
    left,right = 87+offset,996+offset
    _tag(pen,treatment,left,right,paper,accent,bg)
    centre = (left+65+right)/2 if treatment in ("hanging_tag","cut_ticket") else 540+offset
    x = centre - main.getlength(first)/2
    start = first.index(focus)
    a = x+main.getlength(first[:start])
    b = x+main.getlength(first[:start+len(focus)])
    if colored:
        colors = title_colors(seed, bg if treatment=="neon_outline" else paper,
                              accent if treatment=="cut_ticket" else bg)
        baseline = 134
        weight = int(family in ("Batang","Gungsuh","Gulim"))
        stroke = max(2,round(main.size*.04)) + weight
        if markers:
            marker = draw_marker(card,seed,accent,colors,main,first,(x,baseline),focus,a,stroke,158)
        pen.text((x,baseline), first, font=main, fill=colors["main"], anchor="ls",
                 stroke_width=stroke, stroke_fill=colors["outline"])
        if weight:
            pen.text((x,baseline), first, font=main, fill=colors["main"], anchor="ls",stroke_width=weight)
        pen.text((a,baseline), focus, font=main, fill=colors["focus"], anchor="ls",stroke_width=weight)
        # Underline the phrase without painting over the bottom of Korean syllables.
        bottom = baseline + main.getbbox(first,anchor="ls")[3] + stroke
        if not markers and bottom <= 150:
            pen.rounded_rectangle((a,bottom+2,b,bottom+8),radius=3,fill=accent)
    elif treatment=="neon_outline":
        pen.text((x,134),first,font=main,fill=paper,anchor="ls",stroke_width=2,stroke_fill=bg)
        pen.text((a,134),focus,font=main,fill=accent,anchor="ls")
        pen.line((a,146,b,146),fill=accent,width=5)
    else:
        pen.polygon([(a-6,122),(b+6,119),(b+3,147),(a-8,150)],fill=accent)
        stroke = 1 if family in ("Batang","Gungsuh","Gulim") else 0
        pen.text((x,136),first,font=main,fill=ink,anchor="ls",stroke_width=stroke,stroke_fill=ink)
    canvas.alpha_composite(card.rotate(tilt,Image.Resampling.BICUBIC,center=(540,106)))
    if second:
        draw=ImageDraw.Draw(canvas)
        half=sub.getlength(second)/2
        if colored:
            if treatment=="cut_ticket":
                draw.rounded_rectangle((520-half,183,560+half,263),radius=14,fill=accent)
            draw.text((540,244),second,font=sub,fill=colors["secondary"],anchor="ms",
                      stroke_width=max(2,round(sub.size*.045)),stroke_fill=colors["secondary_outline"])
        elif treatment=="cut_ticket":
            draw.rounded_rectangle((520-half,187,560+half,257),radius=14,fill=accent)
            draw.text((540,244),second,font=sub,fill=ink,anchor="ms")
        elif treatment=="neon_outline":
            draw.text((540,246),second,font=sub,fill=paper,anchor="ms")
        else:
            draw.polygon([(531-half,226),(546+half,220),(551+half,251),(529-half,257)],fill=accent)
            draw.text((540,244),second,font=sub,fill=paper,anchor="ms",stroke_width=4,stroke_fill=ink)
    return canvas,dict(design_version=5 if markers else 4 if colored else 3,style=treatment,palette=palette,accent=accent,main_family=family,
                       **({"marker":marker} if markers else {}),
                       **({"colors":colors} if colored else {}),
                       requested_family=wanted,secondary_family=FALLBACK,font_size=main.size,
                       second_font_size=sub.size if sub else None,lines=lines,display="\n".join(lines),
                       emphasis=focus,rotation=tilt,offset=offset,band_height=band)
