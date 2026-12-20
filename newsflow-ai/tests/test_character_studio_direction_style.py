from copy import deepcopy
import json

import pytest

from newsflow.character.studio_direction_style import resolve, shot_seconds
from newsflow.character.studio_script_audit import document
from test_character_studio_rhythm_example import example
from test_character_studio_narrative import editorial_garden, execute
from newsflow.character.studio_kling45 import K45


@pytest.mark.parametrize("selected,genre,recommendation,expected",[
    ("gentle","comedy","slapstick","gentle"),
    ("auto","romance",None,"gentle"),
    ("auto","comedy","cinematic","cinematic"),
    ("auto","comedy",None,"slapstick"),
    ("auto","action",None,"dynamic"),
    ("standard","action","dynamic","standard"),
])
def test_pace_choice(selected,genre,recommendation,expected):
    plan = dict(genre=genre,resolved_directing_style=recommendation,scenes=[{}])
    resolve(plan,dict(directing_style=selected,secondary_genre="fantasy"))
    assert plan["resolved_directing_style"] == plan["scenes"][0]["resolved_directing_style"] == expected


def test_auditor_sees_unpacked_timeline_and_sound_only_for_new_plans():
    project, _ = example()
    plan = project["plan"]
    plan.update(scenes=plan["source_scenes"],story_review={"script_evidence":{}})
    project["brief"].update(music_enabled=True,music_source="native")
    before = deepcopy(project)
    data = document(project)
    assert data["seconds"] == data["timeline"][-1]["end"] == 45
    assert data["story"]["ending"] and data["scenes"][0]["music"]
    assert len(data["timeline"]) == 15 and data["directing_style"] == "slapstick"
    assert data["dialogue_enabled"] is False and data["music_source"] == "native"
    assert project == before
    plan.pop("resolved_directing_style")
    assert set(document(project)) == {"scenes","cast","synopsis","evidence"}


def test_weighted_schedule_and_settle():
    section = dict(seconds=9,shots=[dict(id="a",seconds=7),dict(id="b",seconds=2)])
    assert shot_seconds(section) == [7,2]
    section["staging"] = {"settle_seconds":2.5}
    assert shot_seconds(section) == [6,3]


def test_choice_in_actual_director_envelope_and_protected_old_project():
    brief, raw = editorial_garden()
    _, old = execute(brief,deepcopy(raw))
    assert "resolved_directing_style" not in old["system"]
    brief.update(directing_style="slapstick",model=K45,kling_timeline_version=1)
    raw["resolved_directing_style"] = "gentle"
    plan, body = execute(brief,raw)
    assert plan["resolved_directing_style"] == "slapstick"
    payload = json.loads(body["messages"][0]["content"])
    assert payload["directing_style"] == "slapstick" and payload["dialogue_enabled"] is False
    assert "12-18 shots" in body["system"] and "ONE continuous video request" in body["system"]
    schema = json.loads(body["system"].splitlines()[-1])
    assert "resolved_directing_style" in schema["required"]
    assert {"seconds", "direction"} <= set(schema["$defs"]["Shot"]["required"])
