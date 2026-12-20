"""Plan Korean news headlines once and read the same brief at local composition."""
import json
import re
from unicodedata import normalize

from .ai.policy import OPENING_HEADLINE, check_prompt

PREFIX = OPENING_HEADLINE + " Exact Korean lines: "
STYLES = {
    "teal": ("#03889C", "slide up"),
    "amber": ("#A1550A", "fade in"),
    "blue": ("#145FAC", "slide up"),
    "violet": ("#7245A0", "fade in"),
}


def _clean(value):
    return " ".join(normalize("NFC", str(value or "")).split())


def _lines(title, caption):
    # Stay extractive: never drop a negation, qualification, or number just to fit.
    text = next((s for s in (title, caption) if s and len(s) <= 44), "")
    if not text:
        text = title or caption
    # Pair an approved factual title with its actual opening question when both fit.
    if (text == title and "?" not in title and caption.endswith("?")
            and 1 < len(title) <= 16 and 2 < len(caption) <= 16 and title not in caption):
        return [title, caption]
    words = text.split()
    if len(words) > 1:
        def score(i):
            left, right = " ".join(words[:i]), " ".join(words[i:])
            # Prefer a natural clause break; keep numbers with their unit.
            return (abs(len(left) - len(right))
                    - (12 if left.endswith((",", "…", "?", "·")) else 0)
                    + (15 if words[i] in ("않았다", "않습니다", "않았습니다", "없습니다", "아니다") else 0)
                    + (18 if re.fullmatch(r"[0-9.,]+", words[i-1]) else 0))
        split = min(range(1, len(words)), key=score)
        return [" ".join(words[:split]), " ".join(words[split:])]
    return [text or "이번 뉴스", caption if caption and caption != text else "어떤 내용일까?"]


def opening_design(title, caption):
    title, caption = _clean(title), _clean(caption)
    lines = _lines(title, caption)
    subject = title + " " + caption
    from .news_typography import palette
    style = palette(subject)
    end = round(min(2.9, max(2.25, 1.6 + sum(map(len, lines)) * .043)), 2)
    fade = round(end - .45, 2)
    return {"lines": lines, "style": style, "fade_start": fade, "fade_end": end}


def make_brief(title, caption, visual):
    spec = opening_design(title, caption)
    lines, style = spec["lines"], spec["style"]
    fade, end = spec["fade_start"], spec["fade_end"]
    question = lines[1].endswith("?")
    face = "serif question, bold sans fact" if question else "bold sans"
    align = "center" if style == "violet" and not question else "left"
    header = (PREFIX + json.dumps(lines, ensure_ascii=False) +
              f". Ink then {style}; {STYLES[style][1]}. Fade {fade:.2f}-{end:.2f}s.")
    scene = f" Scene: {_clean(visual) or caption or title}."
    rule = (f" Hangul: {face}, {align}, x8-86%, y8-25%, light background. "
            "Show line 1 then accent line 2 by 0.4s. Keep subject below. No other lettering.")
    return check_prompt(header + rule + scene[:max(0, 600 - len(header + rule))])


def read_brief(prompt):
    if not isinstance(prompt, str) or not prompt.startswith(PREFIX):
        return None
    try:
        lines, offset = json.JSONDecoder().raw_decode(prompt[len(PREFIX):])
    except ValueError:
        return None
    match = re.match(r"\. Ink then (teal|amber|blue|violet); (slide up|fade in)\. Fade (\d\.\d\d)-(\d\.\d\d)s\.",
                     prompt[len(PREFIX) + offset:])
    if (not match or not isinstance(lines, list) or len(lines) != 2
            or not all(isinstance(line, str) and 0 < len(line) <= 150 and _clean(line) == line for line in lines)):
        return None
    style, motion, start, end = match.groups()
    if not .4 < float(start) < float(end) <= 3 or STYLES[style][1] != motion:
        return None
    return {"lines": lines, "style": style, "fade_start": float(start), "fade_end": float(end)}


def timing(spec, seconds):
    end = min(spec["fade_end"], max(.1, seconds - .10))
    fade = min(spec["fade_end"] - spec["fade_start"], end * .2)
    return round(end - fade, 2), round(end, 2)
