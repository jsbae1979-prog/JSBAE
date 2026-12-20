"""Choose one Korean narrator from this account for the whole approved news script."""
import re

from newsflow.trend.narrator import voice_choices


def choose_news_voice(script, voices, fallback):
    analysis = script.get("analysis") or {}
    text = " ".join([script.get("title", ""), *(s.get("narration", "") for s in script.get("scenes", []))])
    if analysis.get("ad_risk") == "high" or re.search("사망|희생|피해자|참사",text):
        tone = "reflective"
    elif re.search("체험|방문|팝업|축제|공연|전시회|산책|여행",text):
        tone = "conversational"
    elif re.search("대피|긴급|경보",text):
        tone = "urgent"
    else:
        tone = "curious"
    selected = (script.get("presentation") or {}).get("delivery")
    if selected in ("curious", "conversational", "urgent", "reflective"):
        tone = selected
    choice = voice_choices(voices, fallback).get(tone, fallback)
    return {"voice_id":choice, "tone":tone, "base_voice_id":fallback,
            "name":next((v["name"] for v in voices if v["voice_id"] == choice),"")}


def account_news_voice(root, script, fallback):
    from .elevenlabs_voices import ElevenLabsVoices
    from .elevenlabs_tts import ElevenLabsKeys
    voices = ElevenLabsVoices(root, ElevenLabsKeys(root)).cached()["voices"]
    return choose_news_voice(script, voices, fallback)


def for_news_draft(config, sources):
    delivery = (sources.get("presentation") or {}).get("delivery")
    if config and delivery in ("reflective", "urgent", "curious", "conversational"):
        config = {**config, "news_delivery": delivery}
    decision = sources.get("news_narrator") or {}
    if config and decision.get("base_voice_id") == config.get("voice_id") and decision.get("voice_id"):
        return {**config, "voice_id":decision["voice_id"]}
    return config
