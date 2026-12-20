"""Non-billable inspections for timed clips. No provider calls."""
import subprocess

import pytest
from PIL import Image
from test_character_studio_single_video_qc import film as film  # noqa: PLC0414 - pytest fixture
from test_character_studio_single_video_qc import fixture_clip, timeline

from newsflow.character.studio_film_edit import _timed_actions
from newsflow.character.studio_rhythm_qc import rhythm_evidence


def test_planned_windows_distinguish_boundary_deltas_from_motion_and_sound():
    scene = {
        "shot_timeline": timeline(0, 1, 2, 3),
        "timed_sections": [{"id": "beat-3", "directed_effect": {"start_seconds": .15}}],
    }
    diffs = [0] * 35
    diffs[11], diffs[28] = .6, .04
    powers = [0] * 60
    powers[45] = 8192**2
    report = rhythm_evidence(scene, diffs, powers)
    assert report["strong_changes_seconds"] == [1]
    assert report["early_change_seconds"] == 1
    assert report["shot_windows"][1] == ["shot-2", 0, None, None]
    assert report["shot_windows"][-1] == ["shot-3", .00364, 2.417, -12]
    assert report["planned_effects"] == [["beat-3", 2.15, 2.25, 100]]
    for mix in ([], [0]*60, [1200**2]*60, [0, 2200**2] + [0]*58):
        report = rhythm_evidence(scene, [0] * 35, mix)
        assert report["early_change_seconds"] is None
        assert report["planned_effects"] == [["beat-3", 2.15, None, None]]


@pytest.mark.parametrize("count", [12, 15, 18, 20, 45])
def test_action_sheet_coverage_and_legacy_limit(count):
    shots = timeline(*(round(i * 45 / count) for i in range(count + 1)))
    motion = [0] * 539
    assert len(_timed_actions(shots, motion)) == 9
    selected = _timed_actions(shots, motion, limit=min(count,18))
    assert len(set(selected)) == min(count, 18)
    covered = [n for n, shot in enumerate(shots)
               if any(shot["start"] <= i/12 < shot["end"] for i in selected)]
    assert len(covered) == min(count, 18)
    assert covered[0] == 0 and covered[-1] == count-1


def test_long_film_no_visible_cuts_still_passes_technical_inspection(tmp_path, film):
    path = fixture_clip(film, tmp_path / "long.mp4", 45, "sine=f=440")
    shots = timeline(*range(0, 37, 3), *range(37, 42), 45)
    scene = {
        "seconds": 45, "shot_timeline": shots, "resolved_directing_style": "slapstick",
        "dialogue_enabled": False, "audio_mode": "native",
    }
    qc = film.inspect(path, tmp_path / "qc", scene)
    assert qc["status"] == "pass" and qc["semantic_review"] == "not_assessed"
    assert len(qc["action_frames"]) == len(qc["action_times"]) == len(shots) == 18
    assert all(len(s["action_samples"]) == 1 for s in qc["metrics"]["shot_samples"])
    report = qc["metrics"]["rhythm"]
    assert not report["strong_changes_seconds"] and len(report["shot_windows"]) == 18
    for shot, time, frame in zip(shots, qc["action_times"], qc["action_frames"], strict=True):
        assert shot["start"] <= time < shot["end"]
        with Image.open(frame) as tile:
            assert tile.convert("L").getpixel((50, 50)) == pytest.approx(255 * time / 45, abs=4)


def test_audio_stream_start_delay_preserved_in_effect_window(tmp_path, film):
    path = tmp_path / "delayed.mp4"
    subprocess.run([
        film.ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i",
        "color=white:s=144x256:r=12:d=3,fade=in:d=3", "-itsoffset", "2.15", "-f", "lavfi", "-i",
        "sine=frequency=440:duration=0.3", "-c:a", "aac", "-c:v", "libx264", "-pix_fmt", "yuv420p", path,
    ], check=True)
    scene = {
        "id": "film", "transition": "cut", "audio_mode": "native",
        "seconds": 3, "shot_timeline": timeline(0, 1, 2, 3), "resolved_directing_style": "dynamic",
        "timed_sections": [{"id": "beat-3", "directed_effect": {"start_seconds": .1}}],
    }
    qc = film.inspect(path, tmp_path / "qc", scene)
    report = qc["metrics"]["rhythm"]
    assert report["shot_windows"][0][-1] is None
    assert report["shot_windows"][-1][-1] == pytest.approx(-21, abs=1)
    assert report["planned_effects"][0][1] == 2.1
    assert report["planned_effects"][0][2] == pytest.approx(2.15, abs=.06)
    plan = {
        "single_video": True, "audio_policy_version": 2, "dialogue_enabled": False,
        "music_source": "native", "scenes": [scene],
    }
    export = tmp_path / "export"
    film.compose(plan, [path], export)
    finished = film.inspect(export / "final.mp4", tmp_path / "final-qc", scene)
    assert finished["metrics"]["rhythm"]["planned_effects"][0][2] == pytest.approx(2.15, abs=.06)
