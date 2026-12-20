"""Server-owned presentation choices; they never change factual/review policy."""
from __future__ import annotations

STYLES = {"news": "전문 뉴스", "explainer": "쉽게 풀어 설명", "briefing": "핵심 브리핑"}
TONES = {"neutral": "차분하고 객관적으로", "friendly": "친근하고 명확하게"}
AUDIENCES = {"general": "일반 시청자", "beginner": "배경지식이 없는 시청자", "informed": "주제를 알고 있는 시청자"}

NEWS_ENDING_GUIDE = (
    "마지막 두 장면을 이어 읽었을 때, 이 기사에서 눈여겨볼 한 가지와 그것이 왜 중요한지가 들리게 하세요. "
    "원문에서 의미 있는 차이·조건·아직 결정되지 않은 점을 하나 고르고, 그 차이가 독자의 이해나 준비를 어떻게 바꾸는지 짚으세요. "
    "가령 시장이 이미 인상을 예상했다면 예상 폭과 실제 결정의 차이에, 제도가 바뀐다면 적용 조건에 따라 누가 달라지는지에 주목할 수 있습니다. "
    "예시의 소재나 결론을 다른 기사에 가져오지 마세요. 앞 장면에서 이유를 충분히 설명했다면 마지막에는 그 의미만 짧게 회수하세요. "
    "‘확인해 보세요’만 남기거나 ‘관전 포인트는’, ‘중요한 이유는’ 같은 표제를 읽지 말고 한 사람에게 말하듯 연결하세요. "
    "원문이 효과나 원인을 뒷받침하지 않으면 무엇이 아직 미정이고 왜 단정하기 이른지 설명하세요. 새로운 예측·조언을 만들어내지 마세요."
)


def presentation(style: str = "news", tone: str = "neutral", audience: str = "general") -> dict:
    if style not in STYLES or tone not in TONES or audience not in AUDIENCES:
        raise ValueError("대본 스타일·톤·시청자 선택을 확인하세요.")
    return {"style": style, "tone": tone, "audience": audience, "language": "ko",
            "instructions": f"{STYLES[style]}. {TONES[tone]}. 대상: {AUDIENCES[audience]}. 한국어로 작성."}


def news_explainer(articles, audience="general"):
    """Choose delivery from the selected issue, giving its headline priority over incidental mentions."""
    profiles = (
        ("reflective", ("사망", "희생", "인명 피해", "참사", "추모"), "피해와 현재 확인된 사실을 낮고 따뜻한 존댓말로 전하세요."),
        ("urgent", ("대피", "긴급 경보", "특보", "회수 명령"), "대상과 행동을 또렷하게 짚고 끝은 차분하게 맺으세요."),
        ("curious", ("금리", "물가", "지수", "증시", "정책", "규정", "연구"), "낯선 용어를 일상어로 풀고, 예상과 확정을 구분하세요. 숫자는 한 호흡으로 읽으세요."),
        ("conversational", ("축제", "방문", "여행", "공연", "체험", "개막"), "옆 사람에게 알려주듯 생생하게 설명하고, 방문 정보는 여유 있게 전하세요."),
    )
    headlines = " ".join(a.get("title") or "" for a in articles)
    leads = " ".join((a.get("summary") or "")[:300] for a in articles)
    delivery, direction = "conversational", "시청자가 무엇을 궁금해할지 생각하고 평소 대화하듯 친근하게 풀어주세요."
    for section in (headlines, leads):
        match = next(((tone, hint) for tone, terms, hint in profiles if any(term in section for term in terms)), None)
        if match:
            delivery, direction = match
            break
    chosen = presentation("explainer", "neutral" if delivery in ("reflective", "urgent") else "friendly", audience)
    chosen["delivery"] = delivery
    chosen["ending_guidance"] = NEWS_ENDING_GUIDE
    chosen["instructions"] += (" " + direction + " 한 사람이 한 사람에게 건네는 존댓말로, 앞 문장의 궁금증을 다음 문장이 받게 하세요. "
        "낭독조의 종결을 연달아 쓰지 마세요. 질문은 답이 이어질 때만 쓰세요. "
        "voice_focus에는 대비되는 핵심어 하나만, voice_link에는 가볍게 이어 읽을 연결어만 원문 그대로 지정하세요. 둘 다 생략할 수 있습니다.")
    return chosen
