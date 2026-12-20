"""Drive a real StudioProjects worker to a probed MP4 using synthetic supplier outputs."""
from array import array
from copy import deepcopy
import json
from io import BytesIO
import math
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
import wave

import pytest
from PIL import Image

from newsflow.character.authoring import AuthoringAI
from newsflow.character.studio_runtime import StudioRuntime
from newsflow.character.studio_projects import StudioProjects, save
from newsflow.character.studio_speech_review import compare_transcript
from newsflow.intelligence.api_settings import FakeAPIBudgetService
from newsflow.video.ai.clips import probe_clip
from test_api_settings import configured
from test_character_authoring_v3 import Adapter, Store, png
from test_character_registry_v3 import profile
from test_character_studio_director_images import sample
from test_character_studio_film import Recorder


class DirectorTransport(Adapter):
    def _post(self, body, options):
        properties = body["output_config"]["format"]["schema"]["properties"] if "output_config" in body else {}
        if "checks" in properties and "edits" in properties:
            script = json.loads(body["messages"][0]["content"])
            self.candidate = dict(checks=[dict(clip=s["id"],wardrobe="일치",props="판자 위치 일치")
                                          for s in script["scenes"]],edits=[],unresolved="")
        if "still_status" in properties:
            self.candidate = {"still_status":"pass","evidence":"배역과 화면 구성이 맞습니다.","correction":""}
        if "issues" in properties:
            self.candidate = {"pass":True, "issues":[], "correction":""}
            content = body["messages"][0]["content"][0]["text"]
            payload = json.loads(content)
            if payload.get('required_end_relation'):
                relation = 'confirmed' if payload.get('frames_sha256') else 'unclear'
                self.candidate['closing_observations'] = [
                    dict(frame=name,relation=relation,observation='두 사람과 판자 위치 확인')
                    for name in ('near_end','last')]
            if payload.get("linked_story_beat"):
                self.candidate["story_beat_observation"] = {"status":"confirmed","observation":"The planned action is visible."}
            if payload.get("continuation_handoff"):
                self.candidate["next_opening"] = "Both workers face the far bank beside the plank."
            if payload.get("compare_incoming_boundary"):
                self.candidate["boundary_observation"] = {
                    "status":"confirmed", "previous_position":"At the near bank beside the plank.",
                    "opening_position":"At the same bank beside the plank.",
                    "action_and_direction":"The actor advances along the plank toward the opposite bank.",
                }
            if '"speech_review"' in content:
                self.candidate["speech_verdict"] = {
                    "status":"pass","reason":"정중한 표현이며 의미가 같습니다.","planned_line_indices":[0],
                }
        return super()._post(body, options)


class SpeechTransport:
    def korean_voices(self):
        return [{"name":"synthetic"}]

    def synthesize(self, text, target, voice, speed):
        assert text and voice
        rate = 16000
        with wave.open(str(target), "wb") as stream:
            stream.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            samples = array("h", (round(7000 * math.sin(2 * math.pi * 240 * i / rate))
                                  for i in range(rate)))
            stream.writeframes(samples.tobytes())


@pytest.mark.parametrize("seconds,mode",[(40,None),(60,None),(40,"image")])
def test_real_project_worker_casts_reviews_mixes_and_exports(seconds,mode,app,tmp_path,monkeypatch):
    ffmpeg = os.environ.get("NEWSFLOW_FFMPEG") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("NEWSFLOW_FFPROBE") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("Set NEWSFLOW_FFMPEG and NEWSFLOW_FFPROBE to exercise real local encoding.")
    configured(app.state.sessions)
    ffmpeg, ffprobe = Path(ffmpeg), Path(ffprobe)
    app.state.character.ffmpeg, app.state.character.ffprobe = ffmpeg, ffprobe
    registry = app.state.character_studio.runtime.registry
    hero = registry.save(profile(),app.state.image_studio.asset_bytes(png()))
    original = app.state.image_studio.asset(hero["asset"]).read_bytes()
    plan = sample(hero["id"])
    plan["genre"] = "heartwarming"
    cast = [{"character_id":hero["id"],"role":"건축가"}]
    if seconds == 40:
        assistant = registry.save(profile("별","robot"),app.state.image_studio.asset_bytes(png()))
        plan["cast"].append({"id":"assistant","name":"별","role":"조수","appearance":assistant["appearance"],
                             "library_id":assistant["id"]})
        cast.append({"character_id":assistant["id"],"role":"조수"})
    # Four or six 10-second scenes in one place. Two frames on either side
    # of a continuing cut deliberately share the same phase of the motion.
    prototype = plan["scenes"][0]
    plan["scenes"] = []
    for idx in range(seconds // 10):
        row = deepcopy(prototype)
        row.update(id=f"s{idx+1}", seconds=10, transition="continue" if idx else "cut",
                   start=plan["scenes"][-1]["end"] if idx else prototype["start"],
                   caption="강 위에 다리를 이어요.")
        if seconds == 40:
            row["characters"].append("assistant")
        if idx == 1:
            row["dialogue"] = [{"speaker":"visitor","text":"여기서 잡을게요."}]
        plan["scenes"].append(row)
    if seconds == 40:
        from newsflow.character.studio_story_direction import score_weights
        beats = []
        events = ["강 건너의 방문자를 본다", "방문자가 판자의 끝을 잡는다", "둘이 마지막 판자를 맞춘다", "다리를 건너 만난다"]
        for row, event in zip(plan["scenes"], events, strict=True):
            row["story_scene_id"] = row["id"]
            row["staging"] = dict(action_seconds=5, settle_seconds=1,
                                  together=["builder","visitor"], cue_trigger="")
            beats.append(dict(id=row["id"], stage=event, purpose=event, event=event, goal="다리 놓기",
                              motivation="건너편에 닿으려고", emotion="기대", visual_cue=event))
        plan["story"] = dict(summary="강 건너의 두 사람이 만나려고 다리를 놓는다.", hook=events[0],
                             viewer_question="서로 만날 수 있을까?", climax=events[2], ending=events[3],
                             requirements=[dict(source="다리를 짓습니다", story_scene_id=beats[2]["id"])],
                             scenes=beats)
        plan["story_review"] = dict(scores=score_weights("auto", 40), notes=["판자를 함께 잡는 순간이 보인다."],
                                    improvements=[], findings=[])
        plan["scenes"][-1]["end"] = "The two meet on the far bank."
        plan["scenes"][-1]["required_end_relation"] = "The last plank rests on the far bank."
        plan["story_review"]["script_evidence"] = dict(
            opening=dict(clip="s1",quote=prototype["start"]), choice=dict(clip="s2",quote="여기서 잡을게요."),
            focal_character="visitor",result=dict(clip="s4",quote=plan["scenes"][-1]["end"]),handoffs=[])
    director = DirectorTransport("claude_api",plan)
    app.state.character_authoring = AuthoringAI({"claude_api":Store()},
            FakeAPIBudgetService(app.state.sessions),{"claude_api":director})
    image_calls = []
    def image_transport(prompt, key, **options):
        image_calls.append(options)
        buffer = BytesIO()
        dimensions = tuple(map(int, options["selection"]["size"].split("x")))
        Image.new("RGB", dimensions, "#498899").save(buffer, "JPEG")
        return buffer.getvalue(), {"input_tokens":45,"output_tokens":90,"total_tokens":135}
    app.state.image_generation.keys = SimpleNamespace(key=lambda:"fixture-only")
    app.state.image_generation.adapter = SimpleNamespace(generate=image_transport)
    monkeypatch.setattr("newsflow.video.tts.WindowsTTS", SpeechTransport)
    def fixture_speech(_clip, lines, *, ffmpeg, wordless=False):
        # The encoded input is a test tone. These fixed observations exercise
        # the real alignment, semantic decision, and editor without a live model.
        segments = [{"text":"여기서 잡아 드릴게요.","offsets":{"from":500,"to":1500},
                     "tokens":[{"text":"잡아","p":.98}]}] if lines else []
        return compare_transcript(lines,{"result":{"language":"ko"},"transcription":segments},
                                  10,[(.5,1.5)] if lines else [],.99,wordless=wordless,audible=True)
    monkeypatch.setattr("newsflow.character.studio_speech_review.inspect_speech",fixture_speech)
    video = Recorder()
    video.state = "completed"
    video.clip = tmp_path / "supplier-fixture.mp4"
    subprocess.run([str(ffmpeg), "-nostdin", "-v","error","-f","lavfi","-i",
                    "testsrc2=s=180x320:r=12","-f","lavfi","-i","sine=frequency=240:sample_rate=16000",
                    "-t","10","-c:v","libx264","-c:a","aac",
                    "-pix_fmt","yuv420p",str(video.clip)],check=True,timeout=45)
    app.state.character.video_override = video
    real_worker = StudioProjects(app.state.config.data_dir, StudioRuntime(app.state),poll_seconds=.05)
    exceptions = []
    advance = real_worker.runtime.advance
    def record_failure(*args):
        try:
            return advance(*args)
        except Exception as error:
            exceptions.append(error)
            raise
    monkeypatch.setattr(real_worker.runtime,"advance",record_failure)
    try:
        # This recording adapter represents the original single-pass Seedance workflow.
        from newsflow.character.higgsfield_client import MODEL as SEEDANCE
        view = real_worker.create({"synopsis":"강가의 두 사람이 판자를 하나씩 놓아 다리를 짓습니다.","model":SEEDANCE,
                    "duration_seconds":seconds,"style":"판화","cast":cast,"production_mode":"precise",
                    "script_review_required":seconds == 40,"review_mode":mode,
                    "reuse_library":False})
        identifier = view["id"]
        prepare = real_worker.runtime.film.prepare
        def checked_prepare(model,scene,*args,**kwargs):
            checkpoint = real_worker.read(identifier)
            assert checkpoint["current_scene_id"] == scene["id"]
            assert checkpoint["stage"] == "video"
            return prepare(model,scene,*args,**kwargs)
        monkeypatch.setattr(real_worker.runtime.film, "prepare",checked_prepare)
        if seconds == 60:
            legacy = real_worker.read(identifier)
            del legacy["brief"]["production_mode"]
            del legacy["brief"]["script_review_required"]
            del legacy["brief"]["story_direction_version"]
            del legacy["brief"]["script_evidence_version"]
            del legacy["brief"]["staging_version"]
            del legacy["config"]["audio_policy_version"]
            del legacy["config"]["image_review_version"]
            del legacy["config"]["fixed_top_title"]
            del legacy["config"]["safe_title_layout"]
            del legacy["config"]["continuity_audit_version"]
            del legacy["config"]["caption_design_seed"]
            save(real_worker.folder(identifier),legacy)
        approval = {"consent":True,"external_references":True,"max_cost_usd":"20"}
        real_worker.command(identifier,"start",approval)
        real_worker._futures[identifier].result(timeout=300)
        if seconds == 40:
            if exceptions:
                raise exceptions[0]
            preview = real_worker.view(identifier)
            assert preview["available_actions"] == ["approve-script"]
            assert len(preview["script_scenes"]) == 4 and not image_calls and not video.submissions
            assert len(director.bodies) == 2
            assert real_worker.read(identifier)["ledger"]["continuity-audit"]["status"] == "received"
            real_worker.command(identifier,"approve-script",approval)
            real_worker._futures[identifier].result(timeout=300)
            if mode=="image":
                if exceptions:
                    raise exceptions[0]
                held = real_worker.view(identifier)
                assert held["status"]=="paused" and not video.submissions
                assert held["approval_step"]["preview_url"] and held["approval_step"]["kind"]=="image"
                with pytest.raises(ValueError):
                    real_worker.command(identifier,"resume",approval)
                count = len(image_calls)
                real_worker.command(identifier,"resume",dict(approval,expected_updated_at=held["updated_at"],
                                                           step_token=held["approval_step"]["token"]))
                real_worker._futures[identifier].result(timeout=300)
                assert len(image_calls) >= count
                assert len(real_worker.read(identifier)["approved_steps"])==1
        p = real_worker.read(identifier)
        if exceptions:
            raise exceptions[0]
        assert p["status"] == "complete", (p["message"],p["stage"],list(p["ledger"]))
        assert real_worker.view(identifier)["applied_genre"] == "heartwarming"
        folder = real_worker.folder(identifier)
        final = real_worker.media(identifier,p["output"])
        info = probe_clip(final,ffprobe,max_seconds=seconds+.12)
        assert abs(info["duration"]-seconds)<.12 and (info["width"],info["height"])==(1080,1920)
        assert info["video_codec"]=="h264" and info["has_audio"]
        edit = json.loads((folder / "edit-1" / "verified-edit.json").read_bytes())["result"]
        assert edit["captions_added"]
        if seconds == 40:
            assert edit["top_title"] == p["title"]
            for row in p["scenes"][1:]:
                assert 'Start: Both workers face the far bank beside the plank.' in row['request']['prompt']
                assert 'Frame together during the key action' in row['request']['prompt']
            assert all(row["picture_box"][1] >= edit["title_layout"]["band_height"] for row in edit["timeline"])
            assert p["plan"]["caption_design_seed"] == identifier
            assert all(cue["family"] and cue["color"] for cue in edit["caption_layout"])
            assert not edit["voice_added"]
            assert all(row["audio_mode"] == "native" for row in p["scenes"])
            assert all(row["speech_review"]["status"] == "pass" for row in p["scenes"])
            assert p["scenes"][1]["speech_cues"][0]["text"] == "여기서 잡아 드릴게요."
            for kind in ("srt", "ass", "json"):
                sidecar = folder/"edit-1"/edit["sidecars"][kind]
                content = sidecar.read_text(encoding="utf-8-sig")
                if kind == "ass":
                    content = content.replace(r"\N", " ")
                assert "잡아 드릴게요" in content
        else:
            assert "top_title" not in edit
            assert edit["voice_added"] and "sidecars" not in edit
        assert len(edit["timeline"])==len(p["scenes"])==len(video.submissions)==seconds//10
        inspections = director.bodies[2 if seconds==40 else 1:]
        checks = [body for body in inspections if "requested_still" in body["messages"][0]["content"][0]["text"]]
        assert len(checks)==(2 if seconds==40 else 0)
        if checks:
            assert {key for key in p["ledger"] if key.startswith("still:")} == {"still:portrait:visitor","still:s1-t1:start"}
            assert all(body["messages"][0]["content"][1]["source"]["data"] for body in checks)
        video_checks = [body for body in inspections if body not in checks]
        if seconds == 40:
            focused = json.loads(video_checks.pop()['messages'][0]['content'][0]['text'])
            assert len(focused['frames_sha256']) == 2
            assert p['ledger']['s4-t1:qc']['result']['pass'] is False
            key = 's4-t1:qc:closing:'+p['scenes'][-1]['sha256']
            assert p['scenes'][-1]['review']['closing_evidence']['receipt'] == key
            assert p['ledger'][key]['result']['pass'] is True
        for review_body, scene_record in zip(video_checks, p["scenes"], strict=True):
            text = review_body["messages"][0]["content"][0]["text"]
            assert "action_times_seconds" in text
            assert len(scene_record["action_times"]) == 9
        assert len(image_calls)==2 and len(registry.list())==len(cast)+1
        assert registry.get(p["saved_cast"]["visitor"])["asset"] == p["cast_assets"]["visitor"]
        assert app.state.image_studio.asset(hero["asset"]).read_bytes()==original
        for previous, row in zip(p["scenes"],p["scenes"][1:]):
            assert row["status"]=="approved"
            assert row["parent_sha256"] == previous["last_frame_sha256"]
            assert row["metrics"]["boundary_difference"] <= .23
        assert all(entry["status"]=="received" for entry in p["ledger"].values())
    finally:
        real_worker.close()
