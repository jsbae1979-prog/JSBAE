"""Character moderation repairs must keep the comedy in the actual supplier payload."""
from copy import deepcopy

import pytest
from test_character_studio_kling_pipeline import setup  # noqa: F401
from test_character_moderation_repair import project
from test_character_studio_film import Recorder, image, scene

from newsflow.character.studio_film import FilmEngine, _check_request
from newsflow.character.studio_kling45 import K45
from newsflow.character.studio_moderation import analyze, notice, repair_scene, retake_report
from newsflow.character.studio_projects import StudioError, retake_settings
from newsflow.character.studio_single_video import compile_prompt, schedule


def chase():
    story = dict(hook="열쇠가 휜다", climax="문이 저절로 열린다", twist="문 너머에 또 문",
                 ending="열쇠가 다시 휜다", scenes=[dict(id="b2",goal="열쇠를 잡는다",emotion="초조")])
    sections = [
        scene("c1", acting=dict(actor="pilot"), action="모루가 열쇠를 돌린다"),
        scene("c2", story_scene_id="b2", seconds=9, characters=["pilot","bird"],
              opening_characters=["bird"], positions="모루는 복도 끝", action="열쇠를 따라가는 추격전",
              camera="행동에 맞춰 전환", sound="발걸음, 낮은 대화", performance="몸 전체 squash",
              shots=[dict(id="a", action="새가 열쇠를 낚는다",camera="와이드",seconds=3),
                     dict(id="b", action="열쇠가 굴러간다",camera="측면 트래킹",seconds=3,
                          direction="새의 눈이 커진다",music="현악기 가속"),
                     dict(id="c", action="새가 쪼그려 앉아 열쇠를 줍는다",camera="상반신",seconds=3)]),
        scene("c3", acting=dict(actor="pilot"), action="모루가 문을 열고 멈칫한다"),
    ]
    return scene("s", seconds=15, timed_sections=sections, timed_story=story, timed_world={},
                 shot_timeline=schedule(sections)[0], resolved_directing_style="slapstick",
                 timed_cast=[dict(id="pilot",name="모루")], audio_mode="native", dialogue_enabled=False,
                 music_source="native", kling_mode="direct")


def refusal():
    p=project()
    p["scenes"][0]["request"]["prompt"] += " 상반신"
    p["history"]=[dict(p["scenes"][0],attempt=2,target="s1-t2.mp4")]
    original=chase()
    p["plan"]=dict(single_video=True,source_scenes=original["timed_sections"],story=original["timed_story"])
    return p


def test_actual_prompt_after_repeated_rejection(tmp_path):
    p=refusal()
    report=analyze(p,0)
    assert "15초 · 5숏" in notice(report) and not report["blocked"]
    original=chase()
    snapshot=deepcopy(original)
    revised=repair_scene(original,report)
    recorder=Recorder()
    payload, evidence=FilmEngine(lambda _:recorder).prepare(K45,revised,image(tmp_path,"start.png","gold"))
    prompt=payload["prompt"]
    assert original==snapshot and not recorder.submissions
    assert evidence["prompt"]==prompt
    assert [s["end"] for s in evidence["shot_timeline"]]==[3,6,9,12,15]
    for text in (prompt,compile_prompt(revised,True,compact=True)):
        _check_request(revised,dict(prompt=text))
        for phrase in ("열쇠가 휜다","문이 저절로 열린다","문 너머에 또 문","열쇠가 다시 휜다",
                       "모루의 목표","열쇠를 따라가는 추격전","행동에 맞춰 전환","측면 트래킹","새의 눈이 커진다",
                       "현악기 가속","발걸음","No intelligible words","At 3s show only: bird"):
            assert phrase in text
        assert text.index("Q3 ") < text.index("모루의 목표") < text.index("Q4 ")
        assert all(s not in text for s in ("각자 자기 공간","결과를 먼저","천천히 무릎","낮은 대화","Keep a clear distance"))


@pytest.mark.parametrize("missing",["문 너머에 또 문","열쇠가 다시 휜다","[6-9s] Q3","측면 트래킹","새의 눈이 커진다","열쇠를 따라가는 추격전","행동에 맞춰 전환"])
def test_missing_beats_stop_before_upload(monkeypatch,tmp_path,missing):
    from newsflow.character import studio_single_video
    revised=repair_scene(chase(),analyze(refusal(),0))
    prompt=compile_prompt(revised,True)
    monkeypatch.setattr(studio_single_video,"compile_prompt",lambda *_:prompt.replace(missing,""))
    recorder=Recorder()
    with pytest.raises(StudioError,match="전송하지"):
        FilmEngine(lambda _:recorder).prepare(K45,revised,image(tmp_path,"start.png","gold"))
    assert not recorder.uploads and not recorder.submissions


@pytest.mark.parametrize("mode",["gentle","absent","outside","acting"])
def test_no_forced_hero_or_fast_cut(mode):
    original=chase()
    part=original["timed_sections"][1]
    if mode=="gentle":
        original["resolved_directing_style"]="gentle"
    if mode=="absent":
        part["characters"]=["bird"]
    if mode=="outside":
        part["positions"]="모루는 화면 밖"
    if mode=="acting":
        part["shots"][1]["action"]="모루가 열쇠를 쫓는다"
    original.update(dialogue_enabled=True,dialogue=[dict(speaker="pilot",text="어디 가!",shot_id="Q5")])
    prompt=compile_prompt(repair_scene(original,analyze(refusal(),0)),True)
    assert "모루의 목표" not in prompt and 'During Q5:' in prompt and '"어디 가!"' in prompt


def test_lock_survives_reload_and_stops_silent_rewrite(tmp_path):
    import json
    p=refusal()
    p["scenes"][0]["moderation_analysis"]=analyze(p,0)
    p=json.loads(json.dumps(p))
    _,settings=retake_settings(p,tmp_path,dict(scene_id="s"))
    p["plan"]["story"]["ending"]="평범하게 끝난다"
    with pytest.raises(StudioError,match="대본"):
        retake_settings(p,tmp_path,dict(scene_id="s",retake_direction="새로운 화면"))
    p["scenes"][0].update(settings)
    with pytest.raises(StudioError,match="반전"):
        retake_report(p,0)


def test_manual_board_replacement_keeps_story_protection_without_reuse():
    p=refusal()
    original=chase()
    original["correction"]="첫 화면: 커다란 열쇠"
    p["scenes"]=[dict(id="s",attempt=3,retake_direction=original["correction"])]
    revised=repair_scene(original,retake_report(p,0))
    assert "moderation_repair" not in p["scenes"][0]
    text=compile_prompt(revised,True)
    assert original["correction"] in text and "문 너머에 또 문" in text


def test_decline_approval_and_resume_keep_original_reveal(setup,tmp_path,monkeypatch):  # noqa: F811
    from newsflow.character.studio_runtime import StudioRuntime
    from newsflow.character.studio_single_video import pack
    from types import SimpleNamespace
    p,_,client,_,tick=setup
    p.update(history=[])
    p["brief"].update(model=K45,duration_seconds=45,kling_timeline_version=1)
    p["config"].update(kling_mode="direct",durations=list(range(3,46)))
    p["plan"].update(resolved_directing_style="slapstick",
                     story=dict(hook="파란 단추",climax="모두 점프",ending="거꾸로 열린 우산"),
                     scenes=[scene(seconds=10),scene("s2",seconds=20,action="빗물이 쏟아진다"),
                             scene("s3",seconds=15,action="우산이 뒤집힌다")])
    pack(p)
    row=p["scenes"][0]
    row["voices"]=[]
    tick()
    monkeypatch.setattr(client,"check",lambda _:SimpleNamespace(state="nsfw"))
    tick()
    assert len(client.submissions)==1 and p["status"]=="needs_review"
    assert row["moderation_analysis"]["story_lock"]["seconds"]==45
    _,settings=retake_settings(p,tmp_path,dict(scene_id=row["id"]))
    StudioRuntime.invalidate(None,p,row["id"])
    row.update(settings)
    p["ledger"]["s1-t2:start"]=deepcopy(p["ledger"]["s1-t1:start"])
    p["status"]="running"
    before=deepcopy(row)
    tick()
    assert len(client.submissions)==2
    prompt=client.submissions[-1][0]["prompt"]
    assert all(word in prompt for word in ("파란 단추","빗물이 쏟아진다","모두 점프","거꾸로 열린 우산","액체"))
    row.clear()
    row.update(before)
    tick()
    assert row["status"]=="submitted" and len(client.submissions)==2

