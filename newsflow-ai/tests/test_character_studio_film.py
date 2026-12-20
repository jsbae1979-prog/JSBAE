"""Provider contract checks with a recording adapter; local FFmpeg checks use real pixels and sound."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from types import SimpleNamespace

from PIL import Image, ImageDraw
import pytest

from newsflow.character.compose import run
from newsflow.character.editing import synthesize_sfx
from newsflow.character.episode_policy import load_sfx_map
from newsflow.character.higgsfield_client import MODEL as SEEDANCE
from newsflow.character.kling import K3, O3
from newsflow.character.studio_film import capabilities, dependent_scenes, FilmEngine


class Recorder:
    def __init__(self):
        self.uploads = []
        self.submissions = []
        self.state = "queued"
        self.clip = None

    def upload_reference(self, path):
        self.uploads.append(sha256(Path(path).read_bytes()).hexdigest())
        return "https://example.com/image-" + str(len(self.uploads)) + "?signature=secret-test"

    def estimate(self, payload):
        return "0.25"

    def submit_scene(self, payload, key):
        self.submissions.append((payload, key))
        return dict(request_id="test-receipt", status_url="https://api.higgsfield.ai/requests/test-receipt/status")

    def check(self, handle):
        assert handle["request_id"] == "test-receipt"
        return SimpleNamespace(state=self.state)

    def fetch(self, status, target, cancel):
        shutil.copyfile(self.clip, target)


def image(folder, name, color):
    path = folder / name
    Image.new("RGB", (180, 320), color).save(path)
    return path


def scene(name="s1", **more):
    return {"id": name, "seconds": 3, "place": "Studio", "camera": "Locked medium shot",
            "characters": ["pilot"], "start": "Pilot holds the bead", "action": "The bead rolls left",
            "end": "The bead stops by the cup", "transition": "cut", "caption": "컵 앞에 멈춘 구슬",
            "dialogue": [], **more}


@pytest.mark.parametrize("model,field,end_field", [(K3, "image_url", "last_image_url"),
                                                    (O3, "first_frame_url", "last_frame_url")])
def test_endpoint_specific_frames_and_sanitized_evidence(tmp_path, model, field, end_field):
    client = Recorder()
    film = FilmEngine(lambda _: client)
    start, end = image(tmp_path, "start.png", "gold"), image(tmp_path, "end.png", "blue")
    payload, receipt = film.prepare(model, scene(correction="Keep bead on tabletop"), start, end=end)
    assert set(receipt["inputs"]) == {field, end_field}
    assert receipt["inputs"][field] == [client.uploads[0]]
    assert "Keep bead on tabletop" in receipt["prompt"]
    assert "signature=" not in json.dumps(receipt) and "signature=" in payload[end_field]
    assert film.estimate(model, payload) == "0.25" and not client.submissions


def test_reference_models_and_native_multishot(tmp_path):
    client = Recorder()
    film = FilmEngine(lambda _: client)
    start, actor = image(tmp_path, "start.png", "white"), image(tmp_path, "cast.png", "blue")
    body, evidence = film.prepare(SEEDANCE, scene(seconds=4), start, references=[actor], audio=False)
    assert body["generate_audio"] is False and "image_url" not in body and len(body["image_urls"]) == 2
    assert evidence["endpoint"] == SEEDANCE
    body, evidence = film.prepare(SEEDANCE, scene(seconds=4,transition="continue"), start, references=[actor])
    assert "Image 1 is the actual preceding endpoint" in body["prompt"]
    assert evidence["inputs"]["image_urls"][0] == evidence["continuity_input"]["sha256"]
    assert evidence["continuity_input"]["role"] == "reference_image"
    shots = [{"id": "a", "action": "Drop bead", "camera": "Wide"}, {"id": "b", "action": "Catch bead", "camera": "Close"}]
    body, _ = film.prepare(K3, scene(shots=shots), start)
    assert [item["duration"] for item in body["multi_prompt"]] == [2, 1]
    assert body["multi_shots"] and "Catch bead" in body["multi_prompt"][1]["prompt"]
    body, _ = film.prepare(K3, scene(shots=shots, transition="continue"), start)
    assert not body["multi_shots"] and "Catch bead" in body["prompt"]
    body, _ = film.prepare(O3, scene(), start, references=[actor], resolution="4k")
    assert body["mode"] == "4k" and len(body["image_urls"]) == 2 and "first_frame_url" not in body
    assert "kling-video/v3.0/std/image-to-video" in [row["id"] for row in capabilities()]


def test_seedance_continuation_preserves_motion_before_compaction():
    from newsflow.character.studio_film import _prompt, _fixed_directions, motion_room
    take = scene(seconds=8, dialogue_enabled=False, transition="continue", observed_opening=True,
                 required_props=["흰 꽃병"], performance="자연스러운 표정", music_source="native",
                 action="왼쪽으로 몸을 돌리며 꽃병을 선반 위에 놓는다. " * 10)
    # Leave room for the full motion only if boilerplate is shortened.
    size = motion_room(_fixed_directions(take,True,True,True,concise=True))
    from newsflow.character.studio_film import _motion_text
    take["performance"] += "x" * (size-len(_motion_text(take))-8)
    prompt = _prompt(take,True,lambda _:pytest.fail("unnecessary paid rewrite"),True,seedance=True)
    assert len(prompt)<=2000 and "이미지 1은 직전 끝 화면" in prompt and "화면 밖 물건" in prompt
    assert all(take[k].strip() in prompt for k in ("start","action","end","camera","performance"))
    assert "흰 꽃병" in prompt


def test_wordless_seedance_trims_only_house_instructions_before_paid_compression(tmp_path):
    from newsflow.character.studio_film import _prompt
    from newsflow.character.studio_underscore import native_theme
    take = scene(seconds=4,dialogue_enabled=False,music_source="native",genre="romance",
                 music="Build to a light finish", sound="soft click", correction="Hold the red bead.",
                 essential_action="Wait for the cup", camera_end="close on the hand",performance="Pose.")
    size = len(_prompt(take,True,None,True,seedance=True))
    take["performance"] += "x" * (2100-size)
    client = Recorder()
    body, receipt = FilmEngine(lambda _:client).prepare(SEEDANCE,take,image(tmp_path,"s.png","red"),
                        compress=lambda _:pytest.fail("unnecessary paid rewrite"))
    for key in ("camera","start","action","end","essential_action","music","sound","correction","camera_end","performance"):
        assert take[key] in body["prompt"]
    assert native_theme("romance") in body["prompt"] and "대사·내레이션·자막 금지" in body["prompt"]
    assert len(body["prompt"]) == receipt["prompt_chars"] <= 2000


def test_semantic_cuts_in_plan_and_prompt(tmp_path):
    from newsflow.character.studio_director import StudioPlan
    from newsflow.character.studio_film import SHOT_TRANSITIONS
    clips = [scene(f"s{i}", cut_type=kind, transition="continue" if kind == "continuous" else "cut")
             for i, kind in enumerate(("camera_cut","continuous","match_cut","location_cut",
                                       "time_transition","fantasy_transition","multi_shot"))]
    clips[-1]["shots"] = [{"id":"wide","action":"Drop bead","camera":"Wide"},
                          {"id":"close","action":"Stop bead","camera":"Insert"}]
    plan = {"title":"구슬", "cast":[{"id":"pilot","name":"윤","role":"주인공","appearance":"pale jacket"}],
            "world":{"setting":"studio","time":"afternoon","lighting":"soft","visual_style":"pastel"},"scenes":clips}
    document = StudioPlan.model_validate(plan).model_dump()
    client = Recorder()
    film = FilmEngine(lambda _:client)
    start = image(tmp_path,"frame.png","teal")
    for item in document["scenes"]:
        body, evidence = film.prepare(K3, item, start)
        assert SHOT_TRANSITIONS[item["cut_type"]] in body["prompt"] and evidence["transition"] == item["cut_type"]
    assert dependent_scenes(document, "s0") == ["s1"]
    clips[0]["cut_type"] = "continuous"
    with pytest.raises(ValueError, match="전환 유형"):
        StudioPlan.model_validate(plan)


def test_rejects_invalid_request_before_upload_and_honors_semantic_compression(tmp_path):
    client = Recorder()
    film = FilmEngine(lambda _: client)
    frame = image(tmp_path, "start.png", "red")
    with pytest.raises(ValueError):
        film.prepare(K3, scene(action="long " * 700), frame)
    with pytest.raises(ValueError):
        film.prepare(K3, scene(), frame, resolution="4k")
    with pytest.raises(ValueError):
        film.prepare(K3, scene(shots=[{"prompt":"a"}, {"prompt":"http://example.org/"}]), frame)
    assert not client.uploads
    body, _ = film.prepare(K3, scene(action="repeated " * 270, correction="Camera stays level"), frame,
                           compress=lambda source: "Hold, release, then stop the bead beside the cup. Wide shot.")
    assert "cup" in body["prompt"] and "Camera stays level" in body["prompt"]
    plan = {"scenes": [scene(), scene("s2", transition="continue"), scene("s3", transition="continue"),
                       scene("s4"), scene("s5", transition="continue")]}
    assert dependent_scenes(plan, "s1") == ["s2", "s3"] and dependent_scenes(plan, "s4") == ["s5"]


def encode_clip(path, x0, x1, ffmpeg, *, first=None):
    frames = path.parent / (path.stem + "-frames")
    frames.mkdir()
    for i in range(36):
        img = Image.new("RGB", (180, 320), (26, 83, 90))
        draw = ImageDraw.Draw(img)
        lx = round(x0 + (x1-x0)*i/35)
        draw.rectangle((0, 210, 180, 320), fill=(74, 39, 34))
        draw.ellipse((lx, 165, lx+45, 211), fill=(255, 208, 54))
        if first and i == 0:
            with Image.open(first) as copy:
                img = copy.convert("RGB")
        img.save(frames / f"f{i:03}.png")
    run([ffmpeg, "-nostdin", "-n", "-v", "error", "-framerate", "12", "-i", "f%03d.png",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path.resolve())], frames)


def test_actual_frame_to_next_request_and_finished_mp4(tmp_path):
    ffmpeg = os.environ.get("NEWSFLOW_FFMPEG") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("NEWSFLOW_FFPROBE") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("Set NEWSFLOW_FFMPEG and NEWSFLOW_FFPROBE for actual local media validation.")
    client = Recorder()
    film = FilmEngine(lambda _: client, Path(ffmpeg), Path(ffprobe))
    first, second = tmp_path / "a.mp4", tmp_path / "b.mp4"
    encode_clip(first, 10, 80, ffmpeg)
    a, b = scene(), scene("s2", transition="continue")
    review_dir = tmp_path / "qc"
    while len(str(review_dir)) < 280:
        review_dir /= "continued-scene-analysis"
    first_art = film.inspect(first, review_dir, a)
    assert first_art["status"] == "pass" and len(first_art["frames"]) == 3
    assert len(first_art["action_frames"]) == len(first_art["action_times"]) == 9
    assert first_art["action_times"] == sorted(set(first_art["action_times"]))
    assert all(Path(frame).is_file() for frame in first_art["action_frames"])
    body, params = film.prepare(K3, b, first_art["last_frame"])
    assert params["inputs"]["image_url"] == [first_art["last_frame_sha256"]] == client.uploads
    encode_clip(second, 80, 115, ffmpeg, first=first_art["last_frame"])
    client.clip = second
    handle = film.submit(K3, body, "a" * 32)
    output = tmp_path / "received.mp4"
    assert film.poll(K3, handle, output) == "queued" and not output.exists()
    client.state = "completed"
    assert film.poll(K3, handle, output) == "completed"
    client.state = "failed"
    assert film.poll(K3, handle, output) == "completed"
    with pytest.raises(ValueError, match="다른 공급사"):
        film.poll(O3, handle, output)
    check = film.inspect(output, tmp_path / "qc", b, previous_frame=first_art["last_frame"])
    assert check["status"] == "pass" and check["metrics"]["boundary_difference"] < .02
    assert len(client.submissions) == 1
    tone = tmp_path / "fixture-tone.wav"
    synthesize_sfx(tone, next(iter(load_sfx_map().values())))
    mix = dict(voices=[dict(scene_id="s1", path=tone, start_seconds=.7, text="여기에")],
               effects=[dict(scene_id="s2", path=tone, start_seconds=1)], music=tone)
    result = film.compose({"scenes": [a, b]}, [first, second], tmp_path / "result", **mix)
    assert result["captions_added"] and result["voice_added"] and result["music_added"] and result["effects_added"]
    assert result["caption_cues"][0][0] == .7
    assert result["media"]["has_audio"] and result["media"]["width"] == 1080
    assert abs(result["media"]["duration"] - 6) < .1 and (tmp_path / "result/final.mp4").is_file()
    assert result["timeline"][1]["trim_start"] > 0 and check["metrics"]["sample_count"] >= 34
    assert film.compose({"scenes": [a,b]},[first, second],tmp_path / "result",**mix)["sha256"] == result["sha256"]
    with pytest.raises(ValueError, match="편집 내용"):
        film.compose({"scenes": [a,b]},[first, second],tmp_path / "result")


def test_bad_ending_is_not_a_valid_continuation(tmp_path):
    ffmpeg = os.environ.get("NEWSFLOW_FFMPEG") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("NEWSFLOW_FFPROBE") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("FFmpeg media validation requires local executables.")
    film = FilmEngine(lambda _: None, Path(ffmpeg), Path(ffprobe))
    bad = tmp_path / "black.mp4"
    run([ffmpeg,"-nostdin","-v","error","-f","lavfi","-i","color=c=black:size=180x320:r=12:d=3",
         "-c:v","libx264","-pix_fmt","yuv420p",str(bad)], tmp_path)
    previous = image(tmp_path,"previous.png","white")
    evidence = film.inspect(bad,tmp_path/"qc",scene(transition="continue"),previous_frame=previous)
    assert evidence["status"] == "review"
    assert set(evidence["issues"]) == {"black_last_frame","no_observed_motion","continuity_jump"}


@pytest.mark.parametrize("count", [4, 7])
def test_full_length_local_assembly(tmp_path, count):
    ffmpeg = os.environ.get("NEWSFLOW_FFMPEG") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("NEWSFLOW_FFPROBE") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("FFmpeg media validation requires local executables.")
    # Color bars exercise the duration/codec/timeline independently of AI direction.
    movie = tmp_path / "fixture.mp4"
    run([ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i", "smptebars=s=160x288:r=10:d=10",
         "-f", "lavfi", "-i", "sine=f=440:d=10", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
         str(movie)], tmp_path)
    film = FilmEngine(lambda _: None, Path(ffmpeg), Path(ffprobe))
    scenes = [scene(f"s{i}", seconds=10, caption=f"장면 {i+1}") for i in range(count)]
    scenes[1].update(cut_type="time_transition")
    scenes[2].update(cut_type="fantasy_transition")
    out = film.compose({"scenes":scenes}, [movie]*count, tmp_path/"assembled")
    assert out["media"]["duration"] == 10 * count and out["media"]["has_audio"]
    assert out["caption_cues"][-1][1] == pytest.approx(10 * count - .12)

def test_executed_closeups_get_boundary_bursts_even_when_other_motion_peaks_dominate():
    from newsflow.character.studio_film_edit import shot_boundaries

    peaks = [0,2,4,32,34,36,53,55,57]
    assert shot_boundaries(peaks,60,[]) == peaks
    actual = shot_boundaries(peaks,60,[2,2,1])
    assert actual == sorted(set(actual)) and len(actual) == 9
    assert [22,24,26] in [actual[i:i+3] for i in (0,3,6)]
    assert [46,48,50] in [actual[i:i+3] for i in (0,3,6)]
