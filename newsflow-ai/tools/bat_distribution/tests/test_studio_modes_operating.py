"""Synthetic Windows path through the same paid-request guards, with no paid traffic."""
import json
import pytest
from newsflow.character.studio_projects import Journal, save
from newsflow.character.studio_director import prepare_director, StudioPlan
from newsflow.character.studio_images import StudioImages
from newsflow.character.studio_audio_policy import scene_audio
from newsflow.character.studio_film import capabilities
from PIL import Image
from test_character_studio_access import active, installed, sample


def story(mode):
    raw = sample()
    raw.pop("story_review")
    raw.pop("story")
    raw.pop("scenes")
    raw.update(title="물방울 극장",story_summary="콩이 다리 위에서 물방울을 튕기자 물안개에 무지개가 뜬다.",
               duration_seconds=8, resolved_directing_style="gentle",
               publishing_copy=dict(title="콩의 작은 극장",description="한 방울이 만든 무지개",hashtags=["#무지개"]))
    span = dict(opening_characters=["frog"], dialogue=[], music="bright bells",required_props=["물방울"])
    frame = dict(location="다리",characters=["frog"], start="콩과 물방울",end="물안개에 뜬 무지개",
                 transition="camera_cut",sound="물 소리")
    if mode == "auto":
        span.update(frame,key_events=["물방울을 튕긴다","무지개가 뜬다"])
    else:
        span.update(boards=[dict(frame,seconds=3,action="물방울을 튕긴다",camera="넓게",end="물안개"),
                            dict(frame,seconds=5,action="무지개가 뜬다",camera="가까이",start="물안개")])
    raw["clips"] = [span]
    return raw


@pytest.mark.parametrize("mode", ["auto","storyboard"])
def test_registered_mode_to_paid_boundary(installed, mode, tmp_path, monkeypatch):
    from newsflow.intelligence.credentials import FakeCipher
    monkeypatch.setattr("newsflow.intelligence.credentials._native_cipher",FakeCipher)
    access,_,_,adapter,image_calls = installed
    raw = story(mode)
    project = access.projects.create(dict(synopsis=raw["story_summary"],production_mode=mode,genre="adventure",
                              directing_style="dynamic",duration_seconds=8,review_mode="script",
                              kling_mode="direct",dialogue_enabled=False,top_title_enabled=True))
    folder = access.projects.folder(project["id"])
    p = access.projects.read(project["id"])
    p.update(status="running",approval={"max_cost_usd":"10","external_references":True})
    save(folder,p)
    runtime = access.projects.runtime
    adapter.candidate = raw
    sessions = access.app.state.sessions
    with active(access,p):
        runtime.advance(folder,p,Journal(folder,p,sessions))
    assert len(adapter.bodies)==1 and not image_calls
    first = adapter.bodies[0]
    assert "delivery_lengths" in first["messages"][0]["content"]
    schema = json.loads(first["system"].splitlines()[-1])
    assert "Shot" not in schema["$defs"] and ("Board" in schema["$defs"]) == (mode=="storyboard")
    adapter.candidate = dict(checks=[dict(clip="S1",wardrobe="같음",props="물방울")],edits=[],unresolved="")
    with active(access,p):
        runtime.advance(folder,p,Journal(folder,p,sessions))
    assert p["status"]=="awaiting_script_approval"
    save(folder,p)
    resumed = access.projects.read(p["id"])
    assert access.projects.view(p["id"])["available_actions"] == ["approve-script"]
    assert resumed["continuity_audit"]["edit_count"] == 0
    assert len(adapter.bodies)==2 and not image_calls
    assert resumed["brief"]["production_mode"]==mode
    plan = resumed["plan"]
    assert plan["top_title_enabled"] and not plan["subtitles_enabled"]
    scene = plan["scenes"][0]
    assert scene["resolved_directing_style"]=="dynamic"
    still,refs = StudioImages._board(plan,scene,{"frog":"portrait"},"Watercolour","start")
    assert refs==["portrait"] and ("Storyboard framing" in still)==(mode=="storyboard")
    assert "무지개" not in still
    first_frame = tmp_path/"first.png"
    Image.new("RGB",(432,768),"blue").save(first_frame)
    model = p["config"]["model"]
    scene.update(scene_audio(plan,scene,p["brief"],capabilities(model)),kling_mode="direct")
    # No approval to upload even a reference. Inspect the body only on a recording transport.
    from test_character_studio_film import FilmEngine, Recorder
    video = Recorder()
    body, evidence = FilmEngine(lambda _: video).prepare(model,scene,first_frame)
    assert not video.submissions
    assert evidence["production_mode"]==mode and body["duration"]==8
    assert "무지개" in body["prompt"] and "No intelligible words" in body["prompt"]
    assert ("넓게" in body["prompt"])==(mode=="storyboard")
    assert not image_calls and not any(k.endswith(":video") for k in p["ledger"])


def test_mode_rejects_tampered_cast_or_changed_schema(installed):
    a,p,folder,_,_ = installed
    p["brief"]["production_mode"]="auto"
    model = p["config"]["director"]
    bound = p["config"]["director_bound"]
    p["ledger"]={"director":{"status":"sending","bound_usd":bound,"actual_usd":None}}
    save(folder,p)
    instruction,payload,schema,opts = prepare_director(a.projects.runtime.registry,p["brief"],model=model)[-1]
    def allowed(form,data):
        return a.authorizes(instruction,form,opts,"claude_api",f"episode:{p['id']}:script:1","script",data,None,bound)
    with active(a,p):
        assert not allowed(StudioPlan,payload)
        assert not allowed(schema,dict(payload,library=[{"id":"unexpected"}]))
        assert not allowed(schema,dict(payload,delivery_lengths=[4,4]))
        assert allowed(schema,payload)
