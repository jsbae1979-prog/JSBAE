"""Local-only coverage of timed single-video inspections and edits."""

import itertools
import os
import shutil
import subprocess
from array import array
from pathlib import Path

import pytest
from PIL import Image

from newsflow.character.studio_film import FilmEngine
from newsflow.character.studio_film_edit import _timed_actions


def timeline(*edges):
    return [
        {"id": f"shot-{i}", "scene_id": f"beat-{i}", "start": a, "end": b, "action": "move", "camera": "wide"}
        for i, (a, b) in enumerate(itertools.pairwise(edges), 1)
    ]


def test_timed_action_peaks_and_longer_lists():
    diffs = [0] * 35
    diffs[20] = 0.8
    samples = _timed_actions(timeline(0, 3), diffs)
    assert len(set(samples)) == 9 and 21 in samples
    samples = _timed_actions(timeline(*range(16)), [0] * 179)
    assert [i // 12 for i in samples] == [0, 2, 4, 5, 7, 9, 10, 12, 14]


@pytest.fixture
def film():
    ffmpeg = os.environ.get("NEWSFLOW_FFMPEG") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("NEWSFLOW_FFPROBE") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("local FFmpeg required")
    return FilmEngine(None, Path(ffmpeg), Path(ffprobe))


def fixture_clip(film, path, seconds, audio):
    # Linear brightness gives every sampled image a checkable timestamp.
    args = [
        film.ffmpeg,
        "-nostdin",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=white:s=144x256:r=12:d={seconds},fade=in:d={seconds}",
    ]
    if audio:
        args += ["-f", "lavfi", "-i", audio, "-c:a", "aac"]
    subprocess.run([*args, "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p", path], check=True)
    return path


@pytest.mark.parametrize("mode", ["auto", "storyboard"])
def test_no_timeline_still_checks_sound_and_ending(tmp_path, film, mode):
    path = fixture_clip(film, tmp_path / "short.mp4", 3, None)
    scene = dict(seconds=3, production_mode=mode, dialogue_enabled=False, audio_mode="native")
    qc = film.inspect(path, tmp_path / "qc", scene)
    assert qc["issues"] == ["audio_missing"]
    assert Path(qc["near_end_frame"]).is_file() and 2 < qc["near_end_seconds"] < 3


def test_full_length_actual_tiles_include_brief_inserts_and_native_levels(tmp_path, film):
    path = fixture_clip(film, tmp_path / "long.mp4", 45, "sine=f=440")
    shots = timeline(0, 0.5, 9, 10, 19, 22, 34, 38, 44.25, 45)
    scene = {"seconds": 45, "shot_timeline": shots, "dialogue_enabled": False, "audio_mode": "native"}
    qc = film.inspect(path, tmp_path / "qc", scene)
    assert qc["status"] == "pass"
    assert qc["metrics"]["sample_count"] == 540
    assert [s["action_samples"] for s in qc["metrics"]["shot_samples"]] == [[i] for i in range(1, 10)]
    times = qc["action_times"]
    assert len(times) == 9 and times == sorted(set(times))
    assert all(s["start"] <= t < s["end"] for s, t in zip(shots, times, strict=True))
    for frame, seconds in zip(qc["frames"] + qc["action_frames"], [0, 22.5, 45] + times, strict=True):
        with Image.open(frame) as image:
            assert image.convert("L").getpixel((50, 50)) == pytest.approx(255 * seconds / 45, abs=4)
    audio = qc["metrics"]["audio"]
    assert audio["seconds"] == pytest.approx(45, abs=0.03)
    assert audio["active_seconds"] == pytest.approx(45, abs=0.05)
    assert audio["rms_dbfs"] == pytest.approx(-21, abs=0.5)
    assert audio["full_scale_samples"] == 0 and not audio["type_of_sound_verified"]
    scene.update(id="take", transition="cut", dialogue=[], speech_cues=[])
    plan = dict(single_video=True, scenes=[scene], source_scenes=[
        dict(seconds=19, music="gentle"), dict(seconds=26, music="playful")],
        dialogue_enabled=False, audio_policy_version=2, music_source="post")
    result = film.compose(plan, [path], tmp_path / "complete")
    assert result["media"]["duration"] == pytest.approx(45, abs=.1)
    assert result["music"]["segments"][-1]["start"] == 19
    assert result["media"]["width"] == 1080 and result["media"]["height"] == 1920
    assert not result["captions_added"]


@pytest.mark.parametrize(
    "audio, issue", [(None, "audio_missing"), ("anullsrc", "audio_silent"), ("sine=f=440,volume=20", None)]
)
def test_short_wordless_audio_evidence(tmp_path, film, audio, issue):
    path = fixture_clip(film, tmp_path / "short.mp4", 3, audio)
    scene = {
        "seconds": 3,
        "shot_timeline": timeline(0, 0.25, 1, 3),
        "dialogue_enabled": False,
        "audio_mode": "native",
    }
    qc = film.inspect(path, tmp_path / "qc", scene)
    assert len(qc["action_frames"]) == len(set(qc["action_times"])) == 9
    if issue:
        assert qc["status"] == "review" and qc["issues"] == [issue] and qc["issue_labels"]
        dubbed = film.inspect(
            path, tmp_path / "qc", {**scene, "dialogue_enabled": True, "audio_mode": "external"}
        )
        assert dubbed["status"] == "pass"
    else:
        assert qc["metrics"]["audio"]["full_scale_samples"] > 0
        assert qc["metrics"]["audio"]["peak_dbfs"] == pytest.approx(0, abs=0.01)


def test_wordless_native_mix_and_timed_external_voice(tmp_path, film):
    video = fixture_clip(film, tmp_path / "short.mp4", 3, "sine=f=300")
    scene = {
        "id": "film",
        "seconds": 3,
        "shot_timeline": timeline(0, 1.5, 3),
        "audio_mode": "native",
        "dialogue": [],
        "speech_cues": [],
        "caption": "제작 지시문",
        "transition": "cut",
    }
    plan = {
        "audio_policy_version": 2,
        "dialogue_enabled": False,
        "music_source": "native",
        "subtitles_enabled": True,
        "scenes": [scene],
    }
    voice = tmp_path / "voice.wav"
    subprocess.run([film.ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=f=880:d=0.5", voice], check=True)
    export = tmp_path / "wordless"
    result = film.compose(plan, [video], export, music=voice)
    assert result["music"]["source"] == "native_mix" and not result["music_added"]
    assert not result["captions_added"] and not result["sidecars"] and not list(export.glob("captions.*"))
    assert result["audio_levels"]["active_seconds"] == pytest.approx(3, abs=0.1)
    assert not result["audio_levels"]["type_of_sound_verified"]
    scene.update(audio_mode="external")
    plan.update(dialogue_enabled=True, music_enabled=False, subtitles_enabled=False)
    track = {
        "scene_id": "film",
        "path": voice,
        "start_seconds": 1.5,
        "speech_cues": [{"start": 0.1, "end": 0.4, "text": "여기야"}],
    }
    export = tmp_path / "dub"
    result = film.compose(plan, [video], export, voices=[track])
    assert result["caption_cues"] == [(1.6, 1.9, "여기야")]
    assert result["audio_levels"]["active_seconds"] == pytest.approx(0.5, abs=0.1)
    assert not result["captions_added"] and not result["music_added"]
    raw = subprocess.check_output(
        [
            film.ffmpeg,
            "-v",
            "error",
            "-i",
            export / "final.mp4",
            "-ac",
            "1",
            "-ar",
            "8000",
            "-f",
            "s16le",
            "pipe:1",
        ]
    )
    samples = array("h", raw)
    assert max(samples[:11200]) < 65 and max(samples[12800:15200]) > 1000
    with pytest.raises(ValueError, match="종료 시각"):
        film.compose(plan, [video], tmp_path / "overrun", voices=[dict(track, start_seconds=2.7)])
