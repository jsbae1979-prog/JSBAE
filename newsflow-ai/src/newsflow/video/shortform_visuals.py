"""Local, bounded Pillow/ASS styling; no image generation or external assets."""
import re
from urllib.parse import urlsplit

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageFilter, ImageStat

# Reserve space on the right and bottom for Shorts controls and descriptions.
CAPTION_BOX = (90, 1248, 900, 1490)


def wrap(text, draw, font, width=780):
    lines, line = [], ""
    for word in text.replace("\n", " ").replace("\r", " ").split():
        candidate = (line + " " + word).strip()
        if line and draw.textlength(candidate, font=font) > width:
            lines.append(line)
            line = ""
        for char in word:
            candidate = (line + char) if line else char
            if line and draw.textlength(candidate, font=font) > width:
                lines.append(line)
                line = ""
            line += char
        line += " "
    if line.strip():
        lines.append(line.strip())
    return [line.strip() for line in lines]


def caption_chunks(cues, font_path, size):
    draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    font = ImageFont.truetype(str(font_path), size)
    result = []
    for cue in cues:
        lines = wrap(cue["text"], draw, font, width=740)
        # Balance adjacent cards: three lines become 1+2, not 2+1 with a
        # potentially orphaned final word. Never exceed two lines per card.
        count = (len(lines) + 1) // 2
        base, extra = divmod(len(lines), count) if count else (0, 0)
        chunks, offset = [], 0
        for i in range(count):
            length = base + (1 if i >= count - extra else 0)
            card = lines[offset:offset + length]
            if len(card) == 2 and re.fullmatch(r'[가-힣]{1,3}[.!?…]?', card[1]):
                # Keep short Korean endings with their phrase, within the same timed card.
                left, space, word = card[0].rpartition(" ")
                right = word + " " + card[1]
                if space and left and draw.textlength(right, font=font) <= 740:
                    card = [left, right]
            chunks.append(card)
            offset += length
        weights = [sum(map(len, chunk)) for chunk in chunks]
        total, used = sum(weights), 0
        starts = cue.get("word_starts_ms", [])
        tokens = [word for card in chunks for line in card for word in line.split()]
        measured = (bool(starts) and tokens == cue["text"].split() and len(tokens) == len(starts)
                    and all(type(t) is int and cue["start_ms"] <= t < cue["end_ms"] for t in starts)
                    and all(a < b for a,b in zip(starts,starts[1:])))
        token = 0
        for chunk, weight in zip(chunks, weights):
            start = cue["start_ms"] + round((cue["end_ms"] - cue["start_ms"]) * used / total)
            used += weight
            end = cue["start_ms"] + round((cue["end_ms"] - cue["start_ms"]) * used / total)
            if measured:
                start = starts[token] if token else cue["start_ms"]
                token += sum(len(line.split()) for line in chunk)
                end = starts[token] if token < len(starts) else cue["end_ms"]
            if end <= start:
                raise ValueError("자막 표시 시간이 너무 짧습니다.")
            result.append({"start_ms": start, "end_ms": end, "lines": chunk})
    return result


def choose_caption_y(frame, *, allow_upper=False):
    """Choose a safe band using detail across sample frames, not face detection."""
    frames = [frame] if isinstance(frame, Image.Image) else frame
    if not isinstance(frames, (list, tuple)) or not frames or any(
            not isinstance(item, Image.Image) or item.width < 64 or item.height < 64 for item in frames):
        return 1370
    grays = [item.convert('L').resize((270, 480)).filter(ImageFilter.FIND_EDGES) for item in frames]
    scores = {}
    for y in ((1370, 1280, 1450, 590) if allow_upper else (1280, 1370, 1450)):
        center = round(y * 480 / 1920)
        # Match the central text span while leaving room for two caption lines.
        values = []
        for gray in grays:
            crop = gray.crop((23, center - 18, 225, center + 18))
            values.append(ImageStat.Stat(crop).mean[0])
        # Avoid covering a detailed area that appears only during part of a scene.
        scores[y] = max(values)
    best = min(scores, key=scores.get)
    # Avoid jitter between essentially equal candidate areas.
    return best if scores[best] + 2 < scores[1370] * .85 else 1370


def write_captions(path, cues, font_path, size=64, *, position_y=1370, location_caption='', news_style=None, focus=''):
    if type(position_y) is not int or position_y not in ((590, 1280, 1370, 1450) if news_style else (1280, 1370, 1450)):
        raise ValueError('자막 위치를 확인하세요.')
    # Longer dialogue benefits from a modestly smaller size to avoid covering
    # the subject; retain the configured style and short caption emphasis.
    longest = max((len(cue.get('text', '')) for cue in cues), default=0)
    if longest > 38:
        size = min(size, 56)
    elif longest > 24:
        size = min(size, 60)
    if news_style:
        from .news_typography import ink_lines, typeface
        chunks = []
        for cue in cues:
            face, family = typeface(font_path, cue["text"].rstrip().endswith("?"))
            cards = caption_chunks([cue], face, size)
            chunks.extend({**card, "family": family} for card in cards)
    else:
        chunks = caption_chunks(cues, font_path, size)
    def timestamp(ms):
        cs = round(ms / 10)
        return f"{cs//360000}:{cs//6000%60:02}:{cs//100%60:02}.{cs%100:02}"
    def safe(text):
        return text.replace("\\", "＼").replace("{", "｛").replace("}", "｝")
    lines = ["[Script Info]", "PlayResX: 1080", "PlayResY: 1920", "WrapStyle: 2", "[V4+ Styles]",
             "Format: Name,Fontname,Fontsize,Bold,PrimaryColour,OutlineColour,BackColour,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV",
             f"Style: Default,Malgun Gothic,{size},-1,&H00FFFFFF,&H00261710,&H90261710,1,4,2,5,90,180,0",
             "[Events]", "Format: Layer,Start,End,Style,Text"]
    for cue in chunks:
        if news_style:
            text = r"{\fn" + safe(cue["family"]) + "}" + ink_lines(cue["lines"], focus, news_style, safe)
        else:
            text = r"\N".join(safe(line) for line in cue["lines"])
            # Only locally constructed ASS tags; every input character was escaped above.
            text = re.sub(r"(\d+(?:[.,]\d+)*)", lambda m: r"{\c&H00D7FF&}" + m[0] + r"{\c&HFFFFFF&}", text)
            if not re.search(r"\d", text):
                # An automatically selected longest word is not necessarily the point.
                # Emphasize a short selected phrase as a unit; leave longer dialogue
                # readable instead of guessing which word has semantic importance.
                plain = ' '.join(cue['lines'])
                if longest <= 14 and len(plain) <= 14 and re.search(r'[가-힣A-Za-z]', plain):
                    text = r"{\c&H00D7FF&}" + text + r"{\c&HFFFFFF&}"
        lines.append(f"Dialogue: 0,{timestamp(cue['start_ms'])},{timestamp(cue['end_ms'])},Default,{{\\an5\\pos(495,{position_y})\\fad(100,60)}}{text}")
    if location_caption:
        label = safe(' '.join(location_caption.split())[:24])
        lines.append(r"Dialogue: 0,0:00:00.00,0:00:02.40,Default,{\an5\pos(495,385)\fs52\fad(100,120)}" + label)
    path.write_text("\n".join(lines), encoding="utf-8-sig")
    return chunks


def visual(plan, scene, target, font_path, *, transparent=False):
    image = Image.new("RGBA" if transparent else "RGB", (1080, 1920),
                      (0, 0, 0, 0) if transparent else "#0b1526")
    if scene.image and not transparent:
        # Use the existing local image loader's validation before this function.
        with Image.open(scene.image) as asset:
            image.paste(ImageOps.fit(asset.convert("RGB"), (1080, 1920)), (0, 0))
        shade = Image.new("RGBA", image.size, (5, 14, 30, 110))
        image = Image.alpha_composite(image.convert("RGBA"), shade).convert("RGB")
    draw = ImageDraw.Draw(image)
    small = ImageFont.truetype(str(font_path), 30)
    title = ImageFont.truetype(str(font_path), 52)
    if transparent and scene.clip is not None:
        from .engine import draw_voice_attribution
        draw_voice_attribution(draw, plan, font_path)
        image.save(target, format="PNG")
        return
    if not transparent and not scene.image:
        draw.ellipse((300, 440, 1160, 1300), fill="#142d49")
        draw.rounded_rectangle((85, 530, 230, 544), radius=7, fill="#3b82f6")
    if plan.shortform.source:
        names = list(dict.fromkeys(s.get("publisher") or urlsplit(s.get("url", "")).hostname or "출처 미상" for s in plan.sources))
        label = "출처: " + " · ".join(names)
        for i, line in enumerate(wrap(label, draw, small)[:2]):
            draw.rectangle((75, 65 + i*40, 930, 108 + i*40), fill="#0b1526")
            draw.text((90, 70+i*40), line, font=small, fill="#dae8fc", stroke_width=1)
    news_card = (plan.news_footage or plan.news_audio_timing) and not plan.auto_story_timing
    for i, line in enumerate([] if news_card else wrap(plan.title, draw, title)[:4]):
        draw.rectangle((75, 205+i*70, 930, 275+i*70), fill="#0b1526")
        draw.text((90, 210+i*70), line, font=title, fill="#ffffff", stroke_width=1)
    if not plan.shortform.captions and scene.caption:
        body = ImageFont.truetype(str(font_path), plan.font_size)
        lines = wrap(scene.caption, draw, body)
        if len(lines) > 4:
            raise ValueError("기존 자막이 너무 깁니다.")
        for i, line in enumerate(lines):
            draw.rectangle((75, plan.subtitle_y+i*65, 960, plan.subtitle_y+(i+1)*65), fill="#0b1526")
            draw.text((90, plan.subtitle_y+i*65), line, font=body, fill="#ffffff")
    from .engine import draw_voice_attribution
    draw_voice_attribution(draw, plan, font_path)
    image.save(target, format="PNG")
