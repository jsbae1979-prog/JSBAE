"""Evidence-based visual review and bounded local editing without a provider."""

import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from newsflow.character.studio_director import review_scene
from test_character_authoring_v3 import build
from test_character_studio_director_images import sample
from test_character_studio_single_video_qc import film as film, timeline


def _plan():
    plan = sample()
    scene = plan["scenes"][0]
    scene.update(shot_timeline=timeline(0,1,2,4), action_times=[.4,1.2,1.7,3],
                 rhythm={"strong_changes_seconds":[1,2]}, audio_mode="native")
    plan.update(single_video=True, dialogue_enabled=False, scenes=[scene], source_scenes=[dict(scene)], audio_policy_version=2,
                music_source="native", top_title_enabled=False)
    return plan


def _review(tmp_path, plan, **finding):
    frame = tmp_path / "frame.png"
    Image.new("RGB", (180,320), "gray").save(frame)
    scene = plan["scenes"][0]
    scene.update(near_end_frame=frame,near_end_seconds=3.4)
    anatomy = dict(status="edge_only", edge="right", samples=[2,3], clear_margins=True,
                   observation="오른쪽 끝에 일시적인 잔상이 보입니다.")
    anatomy.update(finding)
    author, adapter, _ = build("claude_api", {"pass":True,"issues":[],"correction":"","anatomy":anatomy,
        "story_beat_observation":{"status":"confirmed","observation":"다리 건너기에 성공했습니다."}})
    review = review_scene(author,plan,scene,[frame]*7,model="claude-sonnet-4-6",consent=True,request_id="qc:shape")
    payload = json.loads(adapter.bodies[0]["messages"][0]["content"][0]["text"])
    assert payload["near_end_seconds"] == 3.4
    return review


def test_visible_anatomy_defect_cannot_hide_behind_pass(tmp_path):
    review = _review(tmp_path,_plan(),status="material",observation="두 화면에서 목이 늘어났습니다.")
    assert not review["pass"] and "목" in review["issues"][0] and review["correction"]
    assert "picture_reframe" not in review and not review["evidence_frames"]


@pytest.mark.parametrize("finding", [
    {"samples":[2]}, {"samples":[3,4]}, {"samples":[2,10]}, {"clear_margins":False},
    {"status":"uncertain"}, {"persists_to_last":True}, {"edge":"none"},
])
def test_partial_or_uncertain_evidence_only_warns(tmp_path,finding):
    review = _review(tmp_path,_plan(),**finding)
    assert review["pass"] and review["warnings"] and "picture_reframe" not in review


def test_require_aligned_motion_and_protect_titles(tmp_path):
    plan = _plan()
    plan["top_title_enabled"] = True
    assert "picture_reframe" not in _review(tmp_path,plan)
    plan["top_title_enabled"] = False
    plan["scenes"][0]["rhythm"] = {}
    assert "picture_reframe" not in _review(tmp_path,plan)
    plan["scenes"][0]["rhythm"] = {"strong_changes_seconds":[1,2]}
    review = _review(tmp_path,plan,samples=[4],persists_to_last=True)
    assert review["picture_reframe"] == {"start":2,"end":4,"side":"right"}


def test_crop_only_reviewed_interval_and_keep_mix(tmp_path,film):
    path = tmp_path / "right.mp4"
    subprocess.run([film.ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "color=white:s=144x256:r=12:d=4,drawbox=x=134:y=0:w=10:h=256:color=black:t=fill",
                    "-f","lavfi","-i","sine=f=440:d=4","-c:v","libx264","-c:a","aac",path], check=True)
    plan = _plan()
    scene = plan["scenes"][0]
    qc = film.inspect(path, tmp_path / "qc", scene)
    assert Path(qc["near_end_frame"]).is_file()
    scene["picture_reframe"] = _review(tmp_path,plan)["picture_reframe"]
    result = film.compose(plan,[path],tmp_path/"edit")
    assert result["timeline"][0]["picture_reframe"] == {"start":1,"end":2,"side":"right"}
    assert result["audio_levels"]["active_seconds"] == pytest.approx(4,abs=.05)
    pixels = subprocess.check_output([film.ffmpeg, "-v","error","-i",tmp_path/"edit"/"final.mp4",
        "-vf","fps=1,crop=24:24:1030:900,scale=1:1,format=gray","-f","rawvideo","-"])
    assert [v > 128 for v in pixels] == [False,True,False,False]
