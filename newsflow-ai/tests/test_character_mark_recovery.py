"""Offline recovery. No paid retries and no changes to the source project."""

from copy import deepcopy

import pytest
from PIL import Image

from newsflow.character import studio_mark_recovery as recovery
from newsflow.character.studio_marks import audit_effects, completion_message, edit_settings
from newsflow.character.studio_reviewed_output import _reviewed_plan


def inputs():
    take = {
        "clip": "s1-t1.mp4",
        "sha256": "a",
        "seconds": 4,
        "review": {
            "reviewed_marks": [{"at": 1.1, "kind": "alert", "xy": [35, 38, 35, 38]}],
            "effect_audit": {"observed": [{"at": 3, "status": "present"}]},
        },
    }
    cut = {"segments": [{"file": take["clip"], "sha256": "a", "start": 0, "end": 4}]}
    p = {
        "config": {"native_marks_version": 1, "reaction_library_version": 4},
        "id": "test",
        "brief": {"reaction_style": "auto", "genre": "comedy", "reaction_design": "ink"},
        "scenes": [take],
        "plan": {"scenes": [{"action": "깜짝 놀라 멈춘다"}]},
    }
    return p, take, cut


def test_reviewed_cut_carries_effects_by_picture_and_version():
    p, take, cut = inputs()
    before = deepcopy(p)
    result = _reviewed_plan(p, [take], [cut])
    assert all(result[k] == v for k, v in edit_settings(p).items())
    assert result["scenes"][0]["reviewed_marks"] == take["review"]["reviewed_marks"]
    assert result["scenes"][0]["observed_marks"] == [{"at": 3, "status": "present"}]
    assert p == before
    for change in [{"start": 0.5}, {"crop": [0, 0, 100, 100]}, {"file": "other"}, {"sha256": "b"}]:
        edited = _reviewed_plan(p, [take], [{"segments": [{**cut["segments"][0], **change}]}])
        assert not edited["scenes"][0]["reviewed_marks"]
        assert edited["scenes"][0]["recut_picture"]


def test_multiple_review_lines_preserve_native_and_uncertain_veto():
    text = (
        "A1 present\r\n A2 missing alert 30 30 30 30 50 40 | A3 uncertain\nA4 missing glint 30 30 30 30 50 40"
    )
    audit = audit_effects(text, [0.5, 1, 3, 6])
    assert [m["at"] for m in audit["missing"]] == [6]
    assert len(audit["observed"]) == 2


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ("귀가 번쩍 선다", "alert"),
        ("난감한 표정", "sweat"),
        ("손으로 딱 잡는다", "impact"),
        ("안도의 미소", "glint"),
        ("충격에 얼어붙는다", "shock"),
        ("팔을 번쩍 든다", None),
        ("발끈한다", "anger"),
        ("꾸벅꾸벅", "sleep"),
        ("의아하다", "question"),
    ],
)
def test_distinct_acting_cues(action, expected):
    assert recovery._shot_intent({"action": action}, {}) == expected


def test_legacy_policy_does_not_inherit_new_acting_notes():
    p, _, _ = inputs()
    plan = dict(edit_settings(p), source_scenes=[{"id": "a", "performance": "주저하다 → 당황한다"}])
    scene = {"shot_timeline": [{"scene_id": "a", "start": 0, "end": 2, "action": "문을 닫는다"}]}
    assert recovery.policy(plan, [scene])["scenes"][0]["beats"] == [(0, 2, "sweat")]
    assert recovery.policy(plan, [scene], version=1)["scenes"][0]["beats"] == [(0, 2, None)]


def test_off_legacy_and_subtle_genres():
    p, _, _ = inputs()
    for key, value in (
        ("reaction_style", "off"),
        ("reaction_library_version", 3),
        ("local_mark_check", False),
        ("genre", "horror"),
    ):
        assert recovery.policy({**edit_settings(p), key: value}, []) is None


@pytest.fixture
def scan(monkeypatch):
    frames = []
    for i in range(60):
        f = Image.new("L", (180, 320), 190)
        x = 60 + min(5, max(0, i - 15)) * 6
        f.paste(0, (x, 140, x + 24, 185))
        frames.append(f)
    monkeypatch.setattr(recovery, "_frames", lambda *args: frames)
    p, _, _ = inputs()
    check = recovery.policy(edit_settings(p), p["plan"]["scenes"])
    timeline = [
        {"info": {"width": 720, "height": 1280, "duration": 4}, "start": 0, "seconds": 4, "trim_start": 0}
    ]

    def run(existing=(), captions=(), title=0):
        return recovery.recover(None, [None], timeline, check, existing, captions, title)

    return run, check, timeline, frames


def test_motion_fallback_title_and_no_double(scan):
    run, check, rows, _ = scan
    rows[0].update(
        picture_box=[0, 300, 1080, 1620], content_box=[84, 300, 912, 1620], source_crop=[0, 0, 720, 1280]
    )
    marks, failed = run(title=300)
    assert not failed and len(marks) == 1
    assert marks[0]["kind"] == "alert" and marks[0]["design"] == "ink" and marks[0]["origin"][1] >= 420
    assert run(existing=marks)[0] == marks
    assert run(captions=[(0, 4, "대사")])[0] == []
    for state in ["present", "uncertain"]:
        check["scenes"][0]["observed"] = [{"at": 1, "status": state}]
        assert run()[0] == []


def test_no_motion_or_missing_decoder_is_explicit(scan, monkeypatch):
    run, _, _, frames = scan
    frames[:] = [frames[0]] * 60
    assert run() == ([], False)
    monkeypatch.setattr(recovery, "_frames", lambda *args: [])
    assert run() == ([], True)
    for state in ("no_safe_slot", "scan_failed"):
        assert "확인" in completion_message("완성", {"reaction_check": {"status": state}})
    assert completion_message("완성", {}) == "완성"


def test_middle_motion_keeps_approved_cue_and_respects_cut_and_native_veto(scan):
    run, check, rows, frames = scan
    rows[0].update(seconds=20, info={"width": 720, "height": 1280, "duration": 20})
    frames[:] = [frames[0]] * 120 + frames[:] + [frames[-1]] * 120
    scene = check["scenes"][0]
    scene["beats"] = [(0, 6, None), (6, 12, "sweat"), (12, 20, None)]
    existing = [{"start": 0.5, "kind": "alert"}]
    cues, failed = run(existing)
    assert not failed and len(cues) == 2 and cues[0] == existing[0]
    assert cues[1]["kind"] == "sweat" and 8 < cues[1]["start"] < 10
    for status in ("present", "uncertain"):
        scene["observed"] = [{"at": 9, "status": status}]
        assert run(existing)[0] == existing
    scene["observed"] = []
    assert run(existing, captions=[(8, 11, "말")])[0] == existing
    scene["recut"] = True
    assert run(existing)[0] == existing
    scene["recut"] = False
    check["version"] = 2
    assert run(existing)[0] == existing


def test_timed_motion_is_not_inferred_from_camera_or_score():
    p, _, _ = inputs()
    timeline = [
        {"start": i, "end": i + 1, "action": action, "camera": "빠른 트래킹"}
        for i, action in enumerate(
            ("복도를 질주한다", "선물을 건넨다", "헐떡이며 숨을 고른다", "가만히 선다", "달리기 준비")
        )
    ]
    scene = {"shot_timeline": timeline}
    settings = edit_settings(p)
    assert [k for _, _, k in recovery.policy(settings, [scene])["scenes"][0]["beats"]] == [
        "speed",
        "handoff",
        "sweat",
        None,
        None,
    ]
    assert all(k is None for _, _, k in recovery.policy(settings, [scene], version=2)["scenes"][0]["beats"])
    still = [Image.new("L", (180, 320), 130)] * 75
    assert not list(recovery._motion_samples(still, [(0, 2, "speed"), (2, 4, "handoff")], 1))


def test_prop_transfer_waits_for_visible_motion():
    frames = [Image.new("L", (180, 320), 185) for _ in range(45)]
    for i in (4, 31):
        frames[i].paste(20, (68, 150, 101, 185))
    events = list(recovery._motion_samples(frames, [(0, 3, "handoff")], 1))
    assert events and all(29 <= i <= 31 for _, i, _, _ in events)


def test_drop_avoids_obstruction_and_title():
    window = [Image.new("L", (180, 320), 200) for _ in range(10)]
    origin = [510, 1140]
    box = [0, 0, 1080, 1920]
    path = recovery._drop_path(window, box, origin, 0.62, 120)
    assert path[0][1] < path[1][1] and path[1] == origin
    window[0].paste(20, (65, 120, 105, 189))
    assert recovery._drop_path(window, box, origin, 0.62, 120) == [origin, origin]
