import pytest

from newsflow.character.studio_audio_policy import apply_verified_audio, can_replace_offscreen, scene_audio
from newsflow.character.studio_projects import StudioError


def test_silent_model_and_fixed_actor_keep_order_without_native_speech():
    plan = {"cast":[{"id":"a"},{"id":"b","voice_id":"fixed"}]}
    rows = [{"speaker":"a","text":"여기요."},{"speaker":"b","text":"들어와요."}]
    scene = {"characters":["a","b"],"dialogue":rows}
    capable = {"audio":True,"native_spoken_prompt":True}
    route = scene_audio(plan,scene,{},capable)
    assert route["audio_mode"] == "hybrid" and route["external_indices"] == [1]
    assert scene_audio(plan,{**scene,"dialogue":rows[::-1]}, {},capable)["external_indices"] == [0,1]
    assert scene_audio(plan,{**scene,"dialogue":[]},{},{"audio":False})["audio_mode"] == "external"


def test_hybrid_places_voice_after_measured_speech_and_checks_fit():
    row = {"audio_mode":"hybrid","sha256":"hash","voices":[{"duration":1.7}]}
    report = {"cues":[{"start":.45,"end":2.8}]}
    apply_verified_audio(row,report,5)
    assert row["voices"][0]["start_seconds"] == pytest.approx(2.92)
    with pytest.raises(StudioError):
        apply_verified_audio(row,report,4)


def test_replace_confirmed_bad_offscreen_voice_only_with_independent_picture_evidence():
    review = {"pass":True,"speaking_mouth_visibility":"offscreen_voiceover_no_visible_mouth",
              "speaking_visibility_reason":"빈 복도 전경"}
    speech = {"status":"mismatch"}
    scene = {"native_dialogue":[{"kind":"offscreen_dialogue","text":"들어오세요."}]}
    assert can_replace_offscreen(scene,review,speech)
    assert not can_replace_offscreen({"native_dialogue":[{"kind":"dialogue"}]},review,speech)
    assert not can_replace_offscreen(scene,{**review,"speaking_visibility_reason":""},speech)
    assert not can_replace_offscreen(scene,review,{"status":"uncertain"})
    assert not can_replace_offscreen({**scene, "music_source":"native"},review,speech)


def test_dubbing_with_native_music_keeps_a_speech_checked_source_mix():
    plan = {"music_source":"native","cast":[{"id":"a","voice_id":"fixed"}]}
    scene = {"characters":["a"],"dialogue":[{"speaker":"a","text":"여기!"}]}
    capability = {"native_music":True,"audio":True,"native_spoken_prompt":True}
    route = scene_audio(plan,scene,{},capability)
    assert route["audio_mode"] == "hybrid" and not route["native_dialogue"]
    assert route["external_indices"] == [0] and route["music_source"] == "native"
    assert scene_audio({**plan,"music_enabled":False},scene,{},capability)["audio_mode"] == "external"
