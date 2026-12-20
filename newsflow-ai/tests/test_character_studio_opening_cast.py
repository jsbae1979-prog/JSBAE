from copy import deepcopy
import pytest
from newsflow.character.studio_director import Scene
from newsflow.character.studio_images import StudioImages
from newsflow.character.studio_single_video import timed_scene, compile_prompt
from test_character_studio_rhythm_example import example


@pytest.mark.parametrize("opening,expected", [(["min"],["a"]),([],[]),(None,["a","b"])])
def test_opening_uses_only_visible_references_and_keeps_later_entrance(opening,expected):
    project, scene = example()
    plan = project["plan"]
    first = plan["source_scenes"][0]
    first.update(start="책상 위의 타이머",opening_characters=opening)
    plan["scenes"][0]["start"]=first["start"]
    assets = {"min":"a","paper":"b"}
    before=deepcopy(plan)
    prompt,refs = StudioImages._board(plan,plan["scenes"][0],assets,"3D","start")
    assert refs==expected and f"exactly {len(expected)} featured" in prompt
    if opening is not None:
        assert "Life-size flat" not in prompt
    assert StudioImages._board(plan,plan["scenes"][0],assets,"3D","end")[1]==["a","b"]
    motion = compile_prompt(timed_scene(plan,scene),True)
    assert "Life-size flat" in motion
    assert ("Keep paper off screen" in motion)==(opening==["min"])
    assert before==plan


@pytest.mark.parametrize("ids",[["min","min"],["other"]])
def test_illegal_opening_cast(ids):
    p,_ = example()
    part=p["plan"]["source_scenes"][0]
    part["opening_characters"]=ids
    with pytest.raises(ValueError,match="시작 화면"):
        Scene.model_validate({k:v for k,v in part.items() if k in Scene.model_fields})
