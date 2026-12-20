"""Trace the authored clip through the real compilers with offline media and transport."""
from array import array
import json
import math
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from newsflow.character.higgsfield_client import HiggsfieldVideoClient, MODEL as SEEDANCE
from newsflow.character.studio_audio_policy import scene_audio
from newsflow.character.studio_film import FilmEngine, capabilities
from newsflow.character.studio_images import StudioImages
from test_character_studio_director_images import sample
from test_character_studio_film import image


@pytest.mark.parametrize("spoken", [True, False])
@pytest.mark.parametrize("music_source", ["post", "native"])
def test_same_shot_reaches_storyboards_and_seedance_submit(tmp_path, spoken, music_source):
    plan = sample()
    plan.update(dialogue_enabled=spoken, genre="adventure", secondary_genre="mystery", music_source=music_source)
    scene = plan["scenes"][0]
    scene.update(story_scene_id="crossing", dialogue_enabled=spoken, camera_start="Low at the left bank",
                 camera_end="Overhead on the far bank", performance="Brows relax after the plank holds.",
                 required_end_relation="Plank bears on both ledges", audio_cue="Crease timber as the weight shifts",
                 music="gentle", vocal_reactions=[{"speaker":"visitor","text":"soft gasp","shot_id":"landing"}],
                 shots=[{"id":"lift","action":"Lift the plank","camera":"Low angle"},
                        {"id":"landing","action":"Test the plank","camera":"Overhead"}],
                 dialogue=[{"speaker":"visitor","text":"이제 건너자.","shot_id":"landing"}] if spoken else [])
    refs = {"builder":"one", "visitor":"two"}
    for kind, other in (("start","end"), ("end","start")):
        still, links = StudioImages._board(plan, scene, refs, "woodcut", kind)
        assert links == ["one","two"] and scene["camera_" + kind] in still
        assert scene["camera_" + other] not in still
        assert (scene["required_end_relation"] in still) == (kind == "end")
    policy = scene_audio(plan, scene, {"dialogue_enabled":spoken}, capabilities(SEEDANCE))
    sent = {}
    def transport(host, method, path, data, headers, timeout):
        if path == "/files/generate-upload-url":
            return 200, json.dumps({"upload_url":"https://example.org/upload", "public_url":"https://example.org/ref",
                                    "upload_headers":{"Content-Type":"image/png"}}).encode()
        if method == "PUT" and path == "/upload":
            assert data.startswith(b"\x89PNG")
            return 200, b""
        sent[path] = json.loads(data)
        if path == "/estimate/" + SEEDANCE:
            return 200, b'{"usd":"0.25"}'
        assert path == "/" + SEEDANCE and headers["Idempotency-Key"] == "aabbccdd"
        return 200, b'{"request_id":"test-receipt","status_url":"https://api.higgsfield.ai/requests/test-receipt/status","status":"queued"}'
    client = HiggsfieldVideoClient(lambda: "synthetic-only", requester=transport)
    film = FilmEngine(lambda _: client)
    body, evidence = film.prepare(SEEDANCE, {**scene, **policy}, image(tmp_path,"river.png","blue"))
    assert film.estimate(SEEDANCE, body) == "0.25"
    film.submit(SEEDANCE, body, "aabbccdd")
    submitted = sent["/" + SEEDANCE]
    assert submitted == sent["/estimate/" + SEEDANCE]
    prompt = submitted["prompt"]
    assert submitted["generate_audio"] and "image_urls" in submitted and "multi_prompt" not in submitted
    assert ("electric bass at 112 BPM" in prompt) == (music_source == "native")
    assert ("or music" in prompt) == (music_source == "post")
    assert len(prompt) <= 2000 and evidence["story_scene_id"] == "crossing"
    assert evidence["clip_id"] == scene["id"] and evidence["planned_shot_ids"] == ["lift","landing"]
    assert all(scene[k] in prompt for k in ("camera_start","camera_end","performance","audio_cue","required_end_relation"))
    assert prompt.index("lift: Lift") < prompt.index("landing: Test")
    assert "During landing: Nonverbal reaction" in prompt
    if spoken:
        assert prompt.count("이제 건너자.") == 1 and "During landing: visitor" in prompt
    else:
        assert "No intelligible words" in prompt and "이제 건너자." not in prompt


def test_final_wordless_score_obeys_clip_cues_and_keeps_native_audio(tmp_path):
    ffmpeg = os.environ.get("NEWSFLOW_FFMPEG") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("NEWSFLOW_FFPROBE") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("local FFmpeg required")
    clip = tmp_path / "fixture.mp4"
    subprocess.run([ffmpeg, "-v","error", "-f","lavfi", "-i","color=c=green:s=180x320:r=10",
                    "-f","lavfi", "-i","sine=f=810", "-t","1", "-c:v","libx264", "-c:a","aac",str(clip)], check=True)
    scenes = [dict(id=f"c{i}", story_scene_id="discovery", seconds=1, transition="cut", audio_mode="native",
                   dialogue=[], music=cue) for i,cue in enumerate(("off","driving - lift", "gentle - settle"))]
    plan = dict(dialogue_enabled=False, audio_policy_version=2, music_enabled=True, genre="adventure", scenes=scenes)
    engine = FilmEngine(None, Path(ffmpeg), Path(ffprobe))
    directory = tmp_path / "edited"
    result = engine.compose(plan, [clip] * 3, directory)
    segments = result["music"]["segments"]
    assert [(s["start"],s["end"],s["mood"]) for s in segments] == [(0,1,None),(1,2,"driving"),(2,3,"gentle")]
    assert result["sidecars"] == {} and all(r["use_native_audio"] for r in result["timeline"])
    assert [r["story_scene_id"] for r in result["timeline"]] == ["discovery"] * 3
    raw = subprocess.check_output([ffmpeg,"-v","error","-i",str(directory / result["file"]),
                                   "-ac","1","-ar","8000","-f","s16le","pipe:1"])
    samples = array("h", raw)
    def amplitude(second, freq):
        part = samples[round(second*8000):round(second*8000)+1600]
        phase = math.tau*freq/8000
        return abs(sum(x*complex(math.cos(i*phase),math.sin(i*phase)) for i,x in enumerate(part))) / len(part)
    assert min(amplitude(t,810) for t in (.3,1.3,2.3)) > 100
    # Both cues contain D3 bass. Its signal enters after the directed pause.
    assert min(amplitude(t,146.83) for t in (1.3,2.3)) > amplitude(.3,146.83) + 30
