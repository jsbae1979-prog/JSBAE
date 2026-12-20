"""Cross-story tests for matching real actions, hidden props and planned shots."""

from copy import deepcopy

import pytest

from newsflow.character.studio_citation_recovery import ground_movements
from newsflow.character.studio_director import PlanConstraint, check_staging
from newsflow.character.studio_kling45 import K45
from newsflow.character.studio_single_video import public_timeline
from newsflow.character.studio_story_direction import _check_script_evidence


@pytest.mark.parametrize("ending", ["지고", "지며"])
def test_inflected_cue_preserves_literal_action(ending):
    action = "장난감이 바닥에 떨어" + ending + " 소녀가 놀라 뛴다"
    s = {
        "id": "x",
        "characters": ["child"],
        "staging": {"together": [], "cue_trigger": "장난감이 바닥에 떨어진다"},
        "action": action,
        "essential_action": "",
        "shots": [],
        "audio_cue": "쿵",
    }
    check_staging(s)
    assert s["staging"]["cue_trigger"] == "장난감이 바닥에 떨어" + ending
    assert s["action"] == action


@pytest.mark.parametrize(
    "action",
    [
        "장난감이 바닥에 떨어지지 않는다",
        "간판이 바닥에 떨어지고 멈춘다",
        "장난감이 바닥에 떨어지고 싶은 척한다",
        "장난감이 바닥에 떨어지고 멈춘다. 장난감이 바닥에 떨어지며 구른다",
    ],
)
def test_wrong_or_ambiguous_events_are_not_cues(action):
    s = {
        "id": "x",
        "characters": ["child"],
        "staging": {"together": [], "cue_trigger": "장난감이 바닥에 떨어진다"},
        "action": action,
        "essential_action": "",
        "shots": [],
        "audio_cue": "쿵",
    }
    with pytest.raises(PlanConstraint):
        check_staging(s)


def example():
    a = {
        "id": "garden",
        "characters": ["girl"],
        "place": "정원",
        "start": "소녀가 꽃을 들고 있다",
        "action": "꽃 한 장이 물 위로 날아간다",
        "end": "꽃 한 장이 날리고, 소녀는 남은 다발을 안은 채 서 있다",
        "required_end_relation": "소녀는 남은 다발을 두 팔로 안고 서 있다",
    }
    b = {
        "id": "bench",
        "characters": ["girl", "bird"],
        "opening_characters": ["bird"],
        "place": "정원",
        "cut_type": "camera_cut",
        "start": "새가 날개를 편다",
        "positions": "소녀: 뒤쪽, 새: 의자 위",
        "action": "소녀는 남은 꽃 다발을 안은 채 뒤에서 서 있다.",
        "end": "소녀는 남은 꽃을 안은 채 멈춰 있다",
        "cast_identity": {"girl": "여행자 / 소녀"},
    }
    c = {
        "id": "branch",
        "characters": ["bird"],
        "start": "새가 날아온다",
        "required_props": ["노란 바구니"],
        "action": "새가 가지 위 바구니를 건드린다. 바구니가 넘어지며 열매가 연못으로 굴러간다.",
        "shots": [{"action": "바구니가 넘어지며 열매가 연못으로 굴러간다"}],
        "end": "새가 놀란다",
    }
    held = {
        "item": "꽃 다발",
        "outgoing": {"clip": "garden", "quote": a["action"]},
        "incoming": {"clip": "bench", "quote": "소녀가 남은 꽃 다발을 두 팔로 안고 있다"},
        "outgoing_state": "소녀 두 팔로 안음",
        "incoming_state": "소녀 두 팔로 나머지를 안음",
        "change": {"clip": "garden", "quote": a["action"]},
    }
    movement = {
        "item": "노란 바구니",
        "outgoing": {"clip": "branch", "quote": "새가 가지 위 바구니를 건드린다"},
        "incoming": {"clip": "branch", "quote": "열매가 연못으로 굴러간다"},
        "outgoing_state": "바구니 직립",
        "incoming_state": "열매 이동",
        "change": {"clip": "branch", "quote": c["shots"][0]["action"]},
    }
    evidence = {
        "opening": {"clip": "garden", "quote": a["start"]},
        "choice": {"clip": "branch", "quote": "바구니를 건드린다"},
        "result": {"clip": "branch", "quote": c["end"]},
        "focal_character": "bird",
        "handoffs": [held, movement],
    }
    return {"scenes": [a, b, c], "story_review": {"warnings": [], "script_evidence": evidence}}


def test_quoted_action_is_recovered_without_rewriting_clips():
    plan = example()
    original = deepcopy(plan["scenes"])
    ground_movements(plan)
    once = deepcopy(plan)
    ground_movements(plan)
    assert once == plan and original == plan["scenes"]
    review = plan["story_review"]
    _check_script_evidence(review, plan["scenes"])
    (link,) = review["script_evidence"]["handoffs"]
    assert link["incoming"]["quote"] in original[1]["action"]
    assert link["change"] is None and link["incoming_state"] == link["outgoing_state"]
    assert review["warnings"]


@pytest.mark.parametrize(
    "delta",
    [
        {"place": "강가"},
        {"cut_type": "time_transition"},
        {"opening_characters": ["girl"]},
        {"action": "소녀는 남은 꽃 다발을 안은 채 서 있다. 소녀가 꽃을 건네준다."},
        {"end": "소년이 꽃을 안은 채 서 있다"},
        {"start": "소녀가 오른손에 꽃 다발을 쥐었다"},
        {"cast_identity": {"girl": "친구 / 소년"}},
        {"action": "소녀가 꽃 다발을 주워 든다"},
        {"end": "소녀는 남은 꽃을 든 채 달려간다"},
    ],
)
def test_hidden_state_does_not_excuse_a_change(delta):
    plan = example()
    plan["scenes"][1].update(delta)
    ground_movements(plan)
    with pytest.raises(PlanConstraint, match="소품 연결"):
        _check_script_evidence(plan["story_review"], plan["scenes"])


@pytest.mark.parametrize(
    "delta",
    [
        {"shots": []},
        {"action": "새가 가지 위 바구니를 건드린다. 바구니가 넘어지지 않는다."},
        {"required_props": []},
    ],
)
def test_unsupported_internal_change_is_not_removed(delta):
    plan = example()
    plan["scenes"][2].update(delta)
    ground_movements(plan)
    with pytest.raises(PlanConstraint, match="장면 내부"):
        _check_script_evidence(plan["story_review"], plan["scenes"])


def test_unpaid_preview_never_packs_or_sends():
    clips = [
        {"id": "intro", "seconds": 4, "action": "움직임", "camera": "wide"},
        {"id": "end", "seconds": 5, "action": "도착", "camera": "close"},
    ]
    p = {
        "stage": "plan",
        "brief": {"model": K45, "kling_timeline_version": 1, "duration_seconds": 9},
        "plan": {"scenes": clips},
        "config": {"model": K45},
        "ledger": {},
    }
    before = deepcopy(p)
    assert "shot_timeline" not in public_timeline(p, False)
    result = public_timeline(p, True)
    assert result["video_generations"] == 0 and result["shot_timeline"][-1]["end"] == 9 and p == before
