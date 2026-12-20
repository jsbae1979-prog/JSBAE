from copy import deepcopy

import pytest
from test_character_studio_film import Recorder, image, scene
from test_character_studio_kling_pipeline import setup  # noqa: F401

from newsflow.character.studio_audio_policy import apply_verified_audio, scene_audio
from newsflow.character.studio_director import director_request_settings
from newsflow.character.studio_film import SEEDANCE, FilmEngine
from newsflow.character.studio_kling45 import K45, _generation
from newsflow.character.studio_projects import StudioError
from newsflow.character.studio_runtime import confirmed_reshoot
from newsflow.character.studio_single_video import (
    PlanConstraint,
    align_voices,
    pack,
    public_timeline,
    schedule,
    timed_scene,
    valid_take,
)


def project(p, seconds, mode="direct"):
    p["brief"].update(duration_seconds=seconds, kling_timeline_version=1, model=K45)
    p["config"].update(model=K45, kling_mode=mode, durations=list(range(3,46)))
    p["approval"]["max_cost_usd"]="40"
    p["plan"]["scenes"] = [
        scene(seconds=2),
        scene("s2",seconds=seconds-12, action="Run across the bridge",camera="track left"),
        scene("s3",seconds=10,end="Reach the island",action="wave",sound="birds"),
    ]
    pack(p)


@pytest.mark.parametrize("seconds", [44,45])
@pytest.mark.parametrize("mode", ["direct","draft"])
def test_one_billable_generation_and_separate_finalize(setup,seconds,mode):  # noqa: F811
    p,_,client,_,tick=setup
    project(p,seconds,mode)
    row=p["scenes"][0]
    row["voices"]=[]
    client.estimate_final=lambda rid,duration: str(duration*.197)
    assert len(p["scenes"])==1
    for _ in range(6 if mode=="draft" else 3):
        tick()
    assert row["status"]=="approved"
    body=client.submissions[0][0]
    assert set(body)=={"duration","image_url","draft","resolution","prompt"}
    assert body["duration"]==seconds and body["draft"]==(mode=="draft")
    assert "Run across the bridge" in body["prompt"] and "Reach the island" in body["prompt"]
    assert f"[{seconds-10}-{seconds}s]" in body["prompt"]
    assert len(client.submissions)==1+(mode=="draft")
    if mode=="draft":
        assert set(client.submissions[-1][0])=={"draft_id"}
    data=public_timeline(p,True)
    assert data["video_generations"]==1 and data["video_finalizations"]==int(mode=="draft")
    assert len(data["shot_timeline"])==3 and data["shot_timeline"][-1]["end"]==seconds
    assert valid_take(p,0,seconds) and not valid_take(p,0,seconds-1)
    assert row["seconds"]==seconds


def test_drift_stops_before_submitting(setup):  # noqa: F811
    p,_,client,_,tick=setup
    project(p,45)
    p["plan"]["source_scenes"][1]["seconds"]-=1
    with pytest.raises(StudioError):
        tick()
    assert not client.submissions


@pytest.mark.parametrize("model,seconds,version",[(K45,46,1),(K45,44,None),(SEEDANCE,45,1)])
def test_existing_and_split_projects_untouched(model,seconds,version):
    p=dict(brief=dict(duration_seconds=seconds,model=model,kling_timeline_version=version),
           config=dict(model=model),plan=dict(scenes=[scene(),scene("s2")]))
    old=deepcopy(p)
    pack(p)
    assert p==old and not public_timeline(p,True)


def test_speech_prompt_preserves_order_and_camera(tmp_path):
    p=dict(brief={},config={},approval={},plan=dict(world={"style":"watercolor"},cast=[]),ledger={},scenes=[])
    project(p,45)
    sections=p["plan"]["source_scenes"]
    sections[1].update(shots=[dict(id="left",action="run",camera="wide"),
                              dict(id="right",action="stop",camera="overhead")],
                       dialogue=[dict(speaker="pilot",shot_id="left",text="저기 봐!"),
                                 dict(speaker="pilot",shot_id="right",text="다 왔어!")])
    sections[2]["performance"]="눈물을 글썽인다. "*240
    p["plan"]=dict(scenes=sections,world={"style":"watercolor"},cast=[])
    pack(p)
    take=timed_scene(p["plan"],p["plan"]["scenes"][0])
    take.update(native_dialogue=take["dialogue"],kling_mode="direct")
    client=Recorder()
    body,evidence=FilmEngine(lambda _:client).prepare(K45,take,image(tmp_path,"start.png","blue"))
    _generation(body)
    text=body["prompt"]
    assert 2000<len(text)==evidence["prompt_chars"]
    assert text.index("저기 봐!") < text.index("다 왔어!")
    assert "During Q2" in text and "During Q3" in text and "overhead" in text and "Speak listed Korean" in text
    sections[1]["dialogue"].reverse()
    with pytest.raises(PlanConstraint):
        schedule(sections)


def test_wordless_prompt_and_hybrid_timing(tmp_path):
    p=dict(brief={},config={},approval={},plan=dict(world={},cast=[]),ledger={},scenes=[])
    project(p,44)
    take=timed_scene(p["plan"],p["plan"]["scenes"][0])
    take.update(dialogue_enabled=False,music_source="native")
    body,_=FilmEngine(lambda _:Recorder()).prepare(K45,take,image(tmp_path,"opening.png","blue"))
    assert all(w in body["prompt"] for w in ("No intelligible words","sighs","Original instrumental","birds"))
    take.update(dialogue_enabled=True,dialogue=[dict(speaker="narrator",shot_id="Q2",text="어느 날"),
                                                dict(speaker="pilot",shot_id="Q3",text="도착!")])
    take.update(scene_audio(dict(cast=[dict(id="pilot")]),take,{},dict(audio=True,native_spoken_prompt=True)))
    voices=[dict(duration=1.1)]
    align_voices(voices,take)
    row=dict(audio_mode="hybrid", voices=voices,sha256="a")
    apply_verified_audio(row,dict(cues=[dict(start=35,end=36)]),44)
    assert voices[0]["start_seconds"]==2
    with pytest.raises(StudioError):
        apply_verified_audio(row,dict(cues=[dict(start=2,end=3)]),44)


def test_no_reshoot_using_unrelated_cuts():
    timeline=schedule([scene(seconds=3),scene("s2",seconds=42)])[0]
    times=[2.9,3,3.1,10,14,18,22,28,41]
    review={"pass":False,"material_contradiction":True,"evidence_frames":[1,2]}
    assert not confirmed_reshoot([],review,times,timeline)
    review["evidence_frames"]=[2,3]
    assert confirmed_reshoot([],review,times,timeline)


def test_compact_preserves_all_timed_actions_and_exact_words():
    from newsflow.character.studio_single_video import compile_prompt
    sections=[scene(str(i),seconds=3, action=f"run to gate {i}", required_props=["a"*390+str(j) for j in range(11)])
              for i in range(15)]
    sections[-1]["dialogue"]=[dict(speaker="pilot",text="도착했어!")]
    p=dict(brief=dict(model=K45,kling_timeline_version=1,duration_seconds=45),config=dict(model=K45),
           plan=dict(scenes=sections,cast=[],world={}),ledger={},scenes=[])
    pack(p)
    take=timed_scene(p["plan"],p["plan"]["scenes"][0])
    prompt=compile_prompt(take,True)
    assert len(prompt)<52000 and '"도착했어!"' in prompt and "[42-45s]" in prompt
    assert all(f"run to gate {i}" in prompt for i in range(15))
    for i,part in enumerate(take["timed_sections"]):
        part["required_props"]=[f"prop {i}-{j}"+"a"*380 for j in range(11)]
    with pytest.raises(PlanConstraint):
        compile_prompt(take,True)


def test_director_sees_timed_shots_not_multi_prompt():
    instruction,settings=director_request_settings(dict(model=K45,story_direction_version=1,
                        kling_timeline_version=1,duration_seconds=45))
    assert "ONE continuous video request" in instruction
    assert settings["film_capabilities"]["timed_shots_in_prompt"]
    assert settings["film_capabilities"]["multishot"] is False
