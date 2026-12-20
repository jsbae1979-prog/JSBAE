"""Estimate coverage from the selected sources, before narration exists."""
import re
from math import ceil


def spoken_scene_seconds(narration, *, closing=False, rate=0, pause_ms=250):
    """Pre-quote planning; the measured audio still controls the final edit."""
    from .korean import speech_seconds
    from newsflow.video.speech_text import normalize_for_speech

    text = normalize_for_speech(narration)
    # Count the audible syllables in common news figures, e.g. 721명 -> 칠백이십일 명.
    # Only timing consumes this text; narration and captions keep their spelling.
    def count_word(match):
        digits = match[0].lstrip("0")
        parts = []
        for i, char in enumerate(digits):
            place = len(digits) - i - 1
            if char != "0":
                if char != "1" or place == 0:
                    parts.append("영일이삼사오육칠팔구"[int(char)])
                if place:
                    parts.append(" 십백천"[place])
        return "".join(parts) or "영"

    text = re.sub(r"(?<![\d.,])\d{1,4}(?=명|년간)", count_word, text)
    return ceil(speech_seconds(text, rate, pause_ms) + (.8 if closing else .35))


def balance_spoken_scenes(scenes, speech):
    """Move spare whole seconds to speech that needs them, keeping the requested total."""
    if len(scenes) < 2:
        return
    need = [spoken_scene_seconds(scene["narration"], closing=i == len(scenes) - 1, **speech)
            for i, scene in enumerate(scenes)]
    need[0] = min(5, need[0])
    for i in reversed(range(len(scenes))):
        shortage = need[i] - scenes[i]["seconds"]
        if shortage <= 0:
            continue
        for j, donor in enumerate(scenes):
            moved = min(shortage, max(0, donor["seconds"] - need[j]))
            donor["seconds"] -= moved
            scenes[i]["seconds"] += moved
            shortage -= moved
            if shortage == 0:
                break


_EXPLANATIONS = {
    "원인과 배경": r"때문|배경|원인|여파|영향으로|이유|따라서|그 결과",
    "변화와 비교": r"반면|대비|이전보다|비교|지난해보다|기존|달라|변경|인상|인하",
    "적용 대상과 조건": r"대상|자격|조건|예외|제외|한해서|경우에|한도",
    "일정과 다음 단계": r"시행|예정|단계적|향후|계획|일부터|까지 신청",
    "서로 다른 입장": r"반박|이견|논란|엇갈|찬반|반대|반론",
}
_FIGURE = re.compile(r"\d+(?:[.,]\d+)*\s*(?:%|퍼센트|억원|만원|원|명|건|배|점|초|톤|개월)")
_SENTENCES = re.compile(r"(?<=[.!?。])\s+|\n+|(?<=다)\.\s*|\s*[;；]\s*")


def coverage(ranking, articles):
    """Repeated reporting contributes once. An empty source cannot justify extra detail."""
    selected = set(ranking.get("article_ids") or ())
    outlines = []
    headlines = []
    for article in articles:
        if article.get("id") not in selected:
            continue
        headlines.append(str(article.get("title") or ""))
        for sentence in _SENTENCES.split(str(article.get("summary") or "")):
            words = set(re.findall(r"[가-힣a-zA-Z0-9]+", sentence.lower()))
            if len(words) < 3 or any(len(words & seen) >= .75 * max(len(words), len(seen))
                                     for _, seen in outlines):
                continue
            outlines.append((sentence, words))
    body = " ".join([*headlines, *(s for s, _ in outlines)]) if outlines else ""
    roles = [name for name, pattern in _EXPLANATIONS.items() if re.search(pattern, body)]
    if len(set(_FIGURE.findall(body))) >= 2:
        roles.append("핵심 수치 비교")
    # One headline, then distinct supporting statements and explanation beats.
    seconds = 15 + 3 * min(5, max(0, len(outlines) - 1)) + 4 * len(roles)
    slots = (15, 20, 25, 30, 35, 45)
    target = min(slots, key=lambda value: abs(value - seconds))
    return {"seconds": target, "explanations": roles, "points": len(outlines)}
