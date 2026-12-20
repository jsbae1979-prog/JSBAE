from copy import deepcopy

import pytest

from newsflow.character.studio_projects import retake_settings, StudioError
from newsflow.character.studio_runtime import StudioRuntime
from newsflow.character.studio_moderation import analyze, can_retake, guard, repair_scene, notice


def project():
    ref = dict(request_id="take-123", status_url="https://api.higgsfield.ai/requests/take-123/status")
    row = dict(id="s",status="failed",attempt=3,target="s1-t3.mp4",receipt=ref,
               provider_status="nsfw",request={"prompt":"찻잔을 쏟는 동작과 낮은 대화"})
    return dict(brief=dict(dialogue_enabled=False),scenes=[row],history=[],ledger={
        "s1-t1:start":dict(status="received"),
        "s1-t2:video":dict(status="received"),
        "s1-t3:video":dict(status="received",bound_usd="8.865",actual_usd=None,result=deepcopy(ref))})


def test_automatic_reframe_preserves_sound_approval_and_history(tmp_path):
    p = project()
    orig = deepcopy(p)
    i,settings = retake_settings(p,tmp_path,dict(scene_id="s"))
    assert p == orig
    assert "추정" in notice(settings["moderation_repair"])
    scene = dict(dialogue_enabled=False,sound="낮은 대화, 웃음",music="리듬",camera="컵")
    revised = repair_scene(scene,settings["moderation_repair"])
    assert "대화" not in revised["sound"] and "웃음" in revised["sound"] and revised["music"]=="리듬"
    assert "액체" in revised["correction"]
    p["plan"]={"scenes":[{"id":"s","transition":"cut"}]}
    StudioRuntime.invalidate(None,p,"s")
    assert p["scenes"][i]["attempt"]==4 and p["history"]==orig["scenes"] and p["ledger"]==orig["ledger"]
    with pytest.raises(StudioError,match="동일한"):
        guard(p,p["scenes"][0],{"prompt":"찻잔을 쏟는 동작과 낮은 대화!"})
    guard(p,p["scenes"][0],{"prompt":"컵 클로즈업과 웃음"})


@pytest.mark.parametrize("key",["unknown","billed","receipt","contact","three","repeat"])
def test_never_retry_on_ambiguous_or_repeated_refusal(key,tmp_path):
    p=project()
    if key=="unknown":
        p["ledger"]["other"]={"status":"sending"}
    if key=="billed":
        p["ledger"]["s1-t3:video"]["actual_usd"]="8.865"
    if key=="receipt":
        p["scenes"][0]["receipt"]={}
    if key=="contact":
        p["scenes"][0]["request"]["prompt"]="주먹을 쥐고 책상을 내리친다"
    if key=="three":
        p["ledger"]["s1-t1:draft:video"]={"status":"received"}
        assert not can_retake(p,0)
    if key=="repeat":
        p["scenes"][0]["moderation_repair"]={"version":1}
    assert analyze(p,0)["blocked"]
    with pytest.raises(StudioError):
        retake_settings(p,tmp_path,dict(scene_id="s"))


def test_reported_image_is_not_reused_or_silently_resent(tmp_path):
    from newsflow.character.studio_moderation import provider_hint
    p = project()
    row = p["scenes"][0]
    row["provider_hint"] = provider_hint("Rejected input image https://example.org/secret")
    assert row["provider_hint"] == "입력 이미지"
    assert "secret" not in notice(analyze(p,0))
    with pytest.raises(StudioError,match="이미지"):
        retake_settings(p,tmp_path,dict(scene_id="s"))
    with pytest.raises(StudioError,match="첫 화면"):
        retake_settings(p,tmp_path,dict(scene_id="s",retake_direction="책상"))
    assert "moderation_repair" not in retake_settings(p,tmp_path,dict(scene_id="s",retake_direction="첫 화면: 빈 책상"))[1]


def test_terminal_poll_preserves_only_allowed_diagnostic_and_never_submits(tmp_path):
    from types import SimpleNamespace
    from newsflow.character.studio_film import FilmEngine
    p=project()
    p.update(config={"model":"sample"},status="running")
    row=p["scenes"][0]
    row.update(status="submitted")
    row.pop("provider_status")
    client=SimpleNamespace(check=lambda _:SimpleNamespace(
        state="nsfw",facts={"error_message":"Text prompt moderation https://example.com/private"}))
    runtime=SimpleNamespace(film=FilmEngine(lambda _:client))
    ledger=deepcopy(p["ledger"])
    assert StudioRuntime._poll(runtime,tmp_path,p,row)
    assert row["provider_hint"]=="입력 문구" and row["moderation_analysis"]["direction"]
    assert p["status"]=="needs_review" and "private" not in str(p)
    assert p["ledger"]==ledger and row["attempt"]==3


def test_reframe_preserves_timeline_sound_and_original_script():
    scene=dict(dialogue_enabled=False,seconds=5,timed_sections=[
        dict(id="a",action="종이가 떨어진다",seconds=2,camera="와이드",sound="발걸음, 낮은 대화"),
        dict(id="b",action="종이를 줍는다",seconds=3,camera="상반신",music="피아노")])
    old=deepcopy(scene)
    plan=repair_scene(scene,analyze(project(),0))
    assert old==scene and plan["timed_sections"][1]["music"]=="피아노"
    assert [s["end"] for s in plan["shot_timeline"]]==[2,5]
    assert [s["action"] for s in plan["shot_timeline"]]==[s["action"] for s in scene["timed_sections"]]
    assert "낮은 대화" not in str(plan) and "발걸음" in str(plan)
