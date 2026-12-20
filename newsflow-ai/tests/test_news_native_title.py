"""News openings ask the video model to write and design a single short headline."""
from newsflow.video.ai.contracts import ClipRequest
from newsflow.video.ai.higgsfield import HiggsfieldProvider
from newsflow.video.ai.policy import OPENING_HEADLINE, provider_prompt
from newsflow.video.ai.production import scene_prompt
from newsflow.video.news_headline import read_brief, timing


def test_native_news_title_only_on_opening():
    title = "스마트안경은 제한, 외부 AI 이용은?"
    facts = "세 시험은 외부 AI 금지를 별도로 명시하지 않았습니다."
    for i in range(4):
        saved = scene_prompt(title, facts, i)
        prompt = provider_prompt(saved, opening=i == 0)
        payload = HiggsfieldProvider._generation_payload(ClipRequest(
            "kling-video/v3.0-turbo/text-to-video", prompt, 5, "720p"))
        text = payload["prompt"]
        assert (OPENING_HEADLINE in text) == (i == 0)
        if i == 0:
            brief = read_brief(saved)
            assert " ".join(brief["lines"]) == title and facts in text
            assert len(brief["lines"]) == 2 and "Hangul" in text
            start, end = timing(brief, 3)
            assert 0 < start < end < 3
            assert "or on-screen text" not in text and "no on-screen text" not in text
            assert len(saved) <= 600


def test_existing_approved_requests_retain_original_text_guard():
    saved = "A pair of glasses resting on a desk."
    assert provider_prompt(saved, opening=True) == provider_prompt(saved)
