"""Higgsfield-first comic accents. No external calls."""
import json
import subprocess

import pytest
from test_character_authoring_v3 import build
from test_character_studio_film import Recorder, image, scene
from test_character_studio_kling_pipeline import setup as setup
from test_character_studio_reframe import _plan, film as film
from test_character_studio_single_video import project

from newsflow.character.studio_director import director_request_settings, review_scene
from newsflow.character.studio_film import FilmEngine, K3, O3, SEEDANCE, K45
from newsflow.character.studio_marks import filming_policy, direct_effects, audit_effects


def policy(**changes):
    return filming_policy({"config":{"native_marks_version":1},
                           "brief":dict({"reaction_style":"auto","genre":"comedy"},**changes)})


@pytest.mark.parametrize("model", [K3,O3,SEEDANCE,K45])
def test_only_visual_prompt_changes(tmp_path,model):
    client = Recorder()
    engine = FilmEngine(lambda _:client)
    first = image(tmp_path,"first.png","gold")
    setup = scene(seconds=5,dialogue_enabled=False)
    plain, evidence = engine.prepare(model,setup,first)
    active, record = engine.prepare(model,dict(setup,native_marks=policy(reaction_design="ink")),first)
    assert "native_marks" not in evidence and record["native_marks"]["design"]=="ink"
    assert record["prompt"]==active["prompt"] and active["prompt"].startswith(plain["prompt"])
    assert "ink visual accents" in active["prompt"] and "No text" in active["prompt"]
    assert active.keys()==plain.keys() and not client.submissions


def test_timeline_and_single_submission(setup):
    p,_,client,_,tick=setup
    project(p,45)
    p["brief"].update(reaction_style="bold",reaction_design="pop")
    p["config"]["native_marks_version"]=1
    p["scenes"][0]["voices"]=[]
    for _ in range(3):
        tick()
    assert len(client.submissions)==1
    body=client.submissions[0][0]
    assert "pop-art visual accents" in body["prompt"] and body["duration"]==45
    assert p["scenes"][0]["request"]["native_marks"]["level"]=="bold"
    assert p["scenes"][0]["status"]=="approved"


def test_off_legacy_limits_and_multishot():
    assert not policy(reaction_style="off")
    assert not filming_policy({"brief":{"reaction_style":"comic"},"config":{}})
    assert policy(genre="romance")["level"]=="soft"
    body = {"prompt":"x"*1999}
    assert not direct_effects(body,policy(),2000) and body["prompt"]=="x"*1999
    body["multi_prompt"]=[{"duration":3,"prompt":"x"*512},{"duration":2,"prompt":"Run"}]
    assert direct_effects(body,policy(),2000)
    assert body["multi_prompt"][0]["prompt"]=="x"*512
    assert body["multi_prompt"][1]["prompt"].startswith("Run\nAcross shots: Choose")


def test_auto_director_leaves_design_and_timing_to_video():
    base = dict(dialogue_enabled=False, genre="comedy")
    instruction, settings = director_request_settings(dict(base,reaction_style="auto"))
    assert "Let the video model choose optional visual accents" in instruction
    assert settings["dialogue_enabled"] is False
    assert director_request_settings(dict(base,reaction_style="off")) == director_request_settings(base)
    body = {"prompt":"Two actors trade glances.","multi_prompt":[
        {"duration":2,"prompt":"Slow glance"},{"duration":8,"prompt":"Look away"}]}
    assert direct_effects(body,policy(),2000)
    assert "form, size, placement, onset and duration" in body["prompt"]
    assert "scene-appropriate visual accents" in body["prompt"]
    assert all(word not in body["prompt"] for word in
               ("glints","petals","stars","speed trails","dust","ink ","pop-art","dimensional"))
    assert [s["prompt"] for s in body["multi_prompt"]]==["Slow glance","Look away"]


@pytest.mark.parametrize("style,design,expected", [
    ("soft","volume","subtle dimensional"), ("bold","pop","bold pop-art"),
    ("comic","ink","playful ink")])
def test_bounded_prompt_keeps_user_choices(style,design,expected):
    original = "x"*1820
    body = {"prompt":original}
    assert direct_effects(body,policy(reaction_style=style,reaction_design=design),2000)
    assert body["prompt"].startswith(original+"\nChoose "+expected+" visual accents")
    assert len(body["prompt"])<=2000 and "No text" in body["prompt"]


def test_suppress_neighbor_even_on_conflicting_types():
    raw = ("A1 missing wind 25 27 26 27 43 47|A2 present|A3 uncertain|"
           "A4 missing alert 25 27 26 27 43 47|A5 missing orbit 32 27 31 27 45 55|"
           "A6 glint 25 27 25 27 45 47")
    audit = audit_effects(raw,[1.,1.5,3.,3.6,6.,9.])
    assert [v['kind'] for v in audit['missing']]==["orbit"]
    assert len(audit["observed"])==2


def test_context_and_explicit_missing_only(tmp_path,film):
    path=tmp_path/"clip.mp4"
    subprocess.run([film.ffmpeg,"-v","error","-f","lavfi","-i","testsrc2=s=180x320:r=24:d=4",
                    "-f","lavfi","-i","sine=f=440:d=4","-c:v","libx264","-c:a","aac",path],check=True)
    plan=_plan()
    plan.update(genre="comedy",reaction_style="comic")
    clip=plan["scenes"][0]
    clip.update(seconds=4,native_marks=policy())
    result=film.inspect(path,tmp_path/"review",clip)
    frames = result["frames"]+result["action_frames"]
    times=result["action_times"]
    assert len(times)==len(result["effect_context"])==9
    clip.update(action_times=times,effect_context=result["effect_context"])
    author,adapter,_=build("claude_api",{"pass":True,"issues":[],"correction":"",
        "comic_cues":"A1 present|A2 missing alert 30 30 32 29 51 44|A8 missing wind 36 37 37 37 52 42 I2 W32 B40,40,62,62",
        "story_beat_observation":{"status":"confirmed","observation":"행동 확인"}})
    review=review_scene(author,plan,clip,frames,model="claude-sonnet-4-6",consent=True,request_id="qc:effect")
    assert len(adapter.bodies)==1 and review["pass"]
    prompt=json.loads(adapter.bodies[0]["messages"][0]["content"][0]["text"])
    assert "A2 present" in prompt["optional_comic_direction"]
    assert review["effect_audit"]["observed"]==[dict(at=times[0],status="present")]
    cue,=review["reviewed_marks"]
    assert cue["kind"]=="wind" and cue["protect"]==[[40,40,62,62]]
