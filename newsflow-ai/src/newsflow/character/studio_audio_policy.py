"""Route planned lines before dispatch; only observed speech is eligible for captions."""
from .studio_projects import StudioError
from .studio_underscore import uses_native_music


def scene_audio(plan, scene, brief, capability):
    score = {"audible_reactions": plan["audible_reactions"]} if "audible_reactions" in plan else {}
    if uses_native_music(plan):
        if not capability.get("native_music"):
            raise StudioError("선택한 모델에서 원본 배경음악을 생성할 수 없습니다.")
        score.update(music_source="native", genre=plan.get("genre", scene.get("genre")))
    if brief.get("dialogue_enabled") is False or plan.get("dialogue_enabled") is False:
        if scene.get("dialogue"):
            raise StudioError("대사 OFF 장면의 촬영 대본에 언어적 발화가 있습니다.")
        if not capability.get("audio"):
            raise StudioError("선택한 영상 모델에서 표현음과 환경음을 생성할 수 없습니다.")
        return {**score, "dialogue_enabled": False, "audio_mode": "native", "native_dialogue": [], "external_indices": []}
    cast = {member["id"]: member for member in plan["cast"]}
    lines = scene["dialogue"]
    native = []
    for i, line in enumerate(lines):
        member = cast.get(line["speaker"], {})
        if (capability.get("native_spoken_prompt") and brief.get("audio_preference") != "external"
                and not member.get("voice_id") and line["speaker"] != "narrator"
                and line.get("kind") not in {"inner_monologue", "narration"}):
            native.append(i)
    # A prefix of spoken lines can be followed by a voice-over. More complicated
    # interleavings need one ordered dialogue track until per-turn timing is available.
    if not scene.get("shot_timeline") and native != list(range(len(native))):
        native = []
    external = [i for i in range(len(lines)) if i not in native]
    # For a dubbed film with a native score, verify the source has only the
    # requested audio before mixing it with the separate voices.
    keep_mix = score.get("music_source") == "native" or (score.get("audible_reactions") and capability.get("audio"))
    mode = "hybrid" if (native or keep_mix) and external else "external" if external or not capability.get("audio") else "native"
    return {**score, "audio_mode": mode, "native_dialogue": [lines[i] for i in native],
            "external_indices": external,
            "cast_voice_profiles": {k: cast[k].get("voice_profile") or {"style":cast[k].get("voice","")}
                                    for k in scene["characters"]}}


def apply_verified_audio(row, report, duration):
    cues = report["cues"]
    if row.get("audio_mode") == "hybrid":
        start = max((c["end"] for c in cues), default=0) + .12
        for voice in row["voices"]:
            if voice.get("timed_shot"):
                at = voice["start_seconds"]
                if any(c["start"] < at+voice["duration"] and c["end"] > at for c in cues):
                    raise StudioError("실제 대사와 별도 음성이 겹칩니다. 해당 숏을 확인하세요.")
                continue
            voice["start_seconds"] = start
            start += voice["duration"]
        if any(not v.get("timed_shot") for v in row["voices"]) and start > duration + .01:
            raise StudioError("장면의 실제 발화 뒤에 별도 음성을 모두 넣을 시간이 부족합니다.")
    row.update(speech_cues=cues, speech_source_sha256=row["sha256"])


def can_replace_offscreen(scene, review, speech):
    lines = scene.get("native_dialogue") or []
    return bool(not uses_native_music(scene) and lines and all(line.get("kind")=="offscreen_dialogue" for line in lines)
                and speech and speech["status"]=="mismatch" and review.get("pass") is True
                and review.get("speaking_mouth_visibility")=="offscreen_voiceover_no_visible_mouth"
                and str(review.get("speaking_visibility_reason") or "").strip())
