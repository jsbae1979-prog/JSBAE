"""Choose emphasis from approved Korean copy. Only renderer-owned tags enter ASS."""
import re
from pathlib import Path

from PIL import ImageFont


PALETTES = {"teal": "83EADA", "amber": "FFD38A", "blue": "90D8FF", "violet": "DFBDFF"}
# Preserve the scope of negatives and tentative decisions before considering numeric emphasis.
QUALIFIER = re.compile(r"(?:[가-힣]+지\s+(?:않|못)[가-힣]*|(?:없었|없습|없다|없어|아닙|아니었|미확정|미정|보류|검토\s*중|추진\s*중|예정|계획)[가-힣]*)")
NUMBER = re.compile(r"(?:(?:최소|최대|약)\s*)?\d[\d,]*(?:\.\d+)?(?:\s?(?:만\s?명|억\s?원|개월|퍼센트|시간|명|년|월|일|회|팀|점|원|배|%))?(?:간|까지|부터|이상|이하)?")
ACTION = re.compile(r"(?:공식\s*(?:공고|안내|홈페이지)|(?:신청|접수|예약|방문)\s*(?:기간|기한|일정|방법)|준비물|마감일|공고|안내문|제출\s*서류)")
RESULT = re.compile(r"(?:출전|응시|영업|합격|운행|공급)\s*(?:취소|정지|중단|재개)|취소|중단|우승|결승|개막")


def palette(text):
    if re.search(r"금리|투자|물가|소득|예산|증시|대출|요금", text):
        return "amber"
    if re.search(r"축구|농구|야구|월드컵|우승|선수|결승", text):
        return "blue"
    if re.search(r"공연|콘서트|전시|영화|음악|축제|공연장", text):
        return "violet"
    return "teal"


def typeface(base, question):
    base = Path(base)
    # Measure and render the same installed family. Batang is the first face of batang.ttc.
    path = base.with_name("batang.ttc" if question else "malgunbd.ttf")
    if not path.is_file():
        path = base
    face = ImageFont.truetype(str(path), 32)
    return path, face.getname()[0]


def emphasis(text, focus):
    for pattern in (QUALIFIER, ACTION, RESULT):
        if match := pattern.search(text):
            return [match.span()]
    if numbers := list(NUMBER.finditer(text)):
        return [m.span() for m in numbers[:2]]
    if focus and (start := text.find(focus)) >= 0:
        return [(start, start + len(focus))]
    return []


def ink_lines(lines, focus, style, escape):
    phrase = " ".join(lines)
    spans = emphasis(phrase, focus)
    rgb = PALETTES[style]
    if QUALIFIER.search(phrase) or RESULT.search(phrase) and style == "teal":
        rgb = "FFCB99"
    color = rgb[4:] + rgb[2:4] + rgb[:2]
    result, offset = [], 0
    for line in lines:
        parts, cursor = [], 0
        for start, end in spans:
            left, right = max(0, start-offset), min(len(line), end-offset)
            if left < right:
                parts.extend((escape(line[cursor:left]), r"{\c&H" + color + "&}",
                              escape(line[left:right]), r"{\c&HFFFFFF&}"))
                cursor = right
        result.append("".join(parts) + escape(line[cursor:]))
        offset += len(line) + 1
    return r"\N".join(result)
