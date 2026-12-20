import json
import os
from pathlib import Path
import shutil
import subprocess
from hashlib import sha256
import math
from array import array

import pytest
from newsflow.character.studio_film import FilmEngine
from newsflow.character.studio_speech_captions import measured_cues


def test_trim_shift_and_rate_are_applied_to_native_speech():
    cues = [{"text":"가는 중이야.", "speaker":"보리", "start":0.1, "end":0.65}]
    mapped = measured_cues(cues, "s2", offset=4, trim=.15, duration=3, scale=1.2, source="native")
    assert mapped == [dict(text="가는 중이야.", speaker="보리", scene_id="s2",
                           start=4, end=4.6, source="native")]
    with pytest.raises(ValueError):
        measured_cues([{**cues[0],"end":float("nan")}], "s2", offset=0, trim=0, duration=3, source="native")


@pytest.mark.parametrize("mode,native_music,reactions", [("native",False,False),("external",False,False),
    ("hybrid",False,False),("hybrid",True,False),("hybrid",False,True)])
def test_export_measured_speech_and_keep_the_selected_tracks(tmp_path,mode,native_music,reactions):
    ffmpeg = os.environ.get("NEWSFLOW_FFMPEG") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("NEWSFLOW_FFPROBE") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("local FFmpeg required")
    engine = FilmEngine(None,Path(ffmpeg),Path(ffprobe))
    video = tmp_path/"s1.mp4"
    subprocess.run([ffmpeg,"-v","error","-f","lavfi","-i","testsrc2=s=180x320:r=12",
                    "-f","lavfi","-i","sine=f=300","-t","2","-c:v","libx264","-c:a","aac",str(video)], check=True)
    scene = dict(id="s1",seconds=2,transition="cut",audio_mode=mode,caption="이 문장을 추정하면 안 됩니다.",
                 speech_cues=[dict(text="갑시다.",speaker="단비",start=.1,end=.5)])
    scene["directed_effect"] = {"effect_id":"ding","start_seconds":.65}
    plan = dict(audio_policy_version=2,subtitles_enabled=mode!="external",music_enabled=mode!="hybrid",scenes=[scene])
    if reactions:
        plan.update(audible_reactions=True)
    if native_music:
        plan.update(music_source="native",music_enabled=True)
    plan.update(fixed_top_title=True, title="반납 도장의 행방")
    expected = [] if mode=="external" else ["갑시다."]
    voice = []
    if mode!="native":
        wav = tmp_path/"voice.wav"
        subprocess.run([ffmpeg,"-v","error","-f","lavfi","-i","sine=f=880","-t","0.5",str(wav)],check=True)
        voice = [dict(scene_id="s1",path=wav,start_seconds=1,text="계획문",
                      speech_cues=[dict(text="도착!",speaker="구름",start=.1,end=.4)])]
        expected.append("도착!")
    output = tmp_path/"cut"
    result = engine.compose(plan,[video],output,voices=voice)
    assert result["top_title"] == plan["title"]
    metadata = json.loads((output/result["sidecars"]["json"]).read_text("utf-8"))["cues"]
    assert [c["text"] for c in metadata] == expected
    if voice:
        assert (metadata[-1]["start"],metadata[-1]["end"]) == (1.1,1.4)
    assert result["captions_added"] == plan["subtitles_enabled"]
    assert result["music_added"] == (plan["music_enabled"] and not native_music)
    if native_music:
        assert result["music"] == {"source":"native_mix","retained_scene_ids":["s1"]}
    if result["music_added"]:
        assert result["music"]["source"] == "original_procedural"
    assert result["timeline"][0]["use_native_audio"] == (mode!="external")
    effect = result["scene_effects"][0]
    if mode=="external":
        assert result["effects_added"] and effect["source"]=="local_cc0" and effect["effect_id"]=="ding"
        assert effect["timeline_start"] == pytest.approx(.65,abs=.01)
        assert sha256((output/effect["file"]).read_bytes()).hexdigest()==effect["sha256"]
    else:
        assert not result["effects_added"] and effect["reason"]=="retained_original_sound"
    if mode == "hybrid":
        raw = subprocess.check_output([ffmpeg,"-v","error","-i",str(output/"final.mp4"),
                                       "-ac","1","-ar","8000","-f","s16le","pipe:1"])
        samples = array("h",raw)
        def power(second, frequency):
            chunk = samples[round(second*8000):round(second*8000)+1600]
            phase = math.tau*frequency/8000
            return math.hypot(sum(y*math.sin(i*phase) for i,y in enumerate(chunk)),
                              sum(y*math.cos(i*phase) for i,y in enumerate(chunk)))/len(chunk)
        assert power(.2,300) > 100 and power(1.68,300) > 100
        if native_music or reactions:
            assert .2 < power(1.12,300) / power(.2,300) < .4
        else:
            assert power(1.12,300) < power(.2,300)*.03
        assert power(1.12,880) > 100
    for kind in ("ass","srt"):
        sidecar = (output/result["sidecars"][kind]).read_text("utf-8-sig")
        assert all(text in sidecar for text in expected)
        assert scene["caption"] not in sidecar and "계획문" not in sidecar
    if mode == "native":
        subtitle = output/result["sidecars"]["ass"]
        original = subtitle.read_bytes()
        subtitle.unlink()
        assert engine.compose(plan,[video],output,voices=voice)["sha256"] == result["sha256"]
        assert subtitle.read_bytes() == original


def test_music_direction():
    from newsflow.character.studio_underscore import underscore_mood
    assert underscore_mood([dict(music="코믹하고 경쾌하게")]) == "playful"
    assert underscore_mood([dict(music="긴장감을 유지한다")]) == "suspense"
    assert underscore_mood([dict(music="No music.")]) is None


def test_reviewed_plan_uses_selected_take_only_and_rejects_stale_stt():
    from newsflow.character.studio_reviewed_output import _reviewed_plan
    from newsflow.character.studio_projects import StudioError
    project = {"plan":{"audio_policy_version":2,"music_source":"native","scenes":[dict(id="s1",seconds=3)]},
               "scenes":[dict(id="s1",seconds=3,speech_cues=[dict(text="다른 촬영분")])]}
    cuts = [{"audio_sha256":"selected"}]
    selected = dict(id="s1",sha256="selected",audio_mode="hybrid",speech_source_sha256="selected",
                    speech_review={"status":"pass","cues":[dict(text="확인한 촬영분")]})
    plan = _reviewed_plan(project,[selected],cuts)
    assert plan["music_source"] == "native"
    assert plan["scenes"][0]["speech_cues"] == [dict(text="확인한 촬영분")]
    with pytest.raises(StudioError):
        _reviewed_plan(project,[{**selected,"speech_source_sha256":"other"}],cuts)


def test_sparse_external_tracks_come_from_selected_audio_take(tmp_path):
    from newsflow.character.studio_reviewed_output import confirm_sources, reviewable
    ledger = {}
    def take(n):
        data = f"clip {n}".encode()
        sha = sha256(data).hexdigest()
        request = {"request_id":str(n)}
        name = f"s1-t{n}"
        (tmp_path/(name+".mp4")).write_bytes(data)
        (tmp_path/(name+".receipt.json")).write_text(json.dumps(dict(request_id=str(n),model="test",sha256=sha)))
        ledger[name+":video"] = {"status":"received","result":request}
        return dict(id="s1",seconds=2,attempt=n,clip=name+".mp4",sha256=sha,receipt=request,status="approved")
    chosen, current = take(1), take(2)
    file = tmp_path/"speech-1-3.wav"
    file.write_bytes(b"selected fixture")
    chosen["voices"] = [dict(scene_id="s1",path=file.name,sha256=sha256(file.read_bytes()).hexdigest())]
    p = dict(history=[chosen],scenes=[current],config={"model":"test"},ledger=ledger)
    recipe = dict(scenes=[dict(id="s1",segments=[dict(file=chosen["clip"],sha256=chosen["sha256"])],
                               audio_file=chosen["clip"],audio_sha256=chosen["sha256"])],voices=[])
    assert [v["path"] for v in confirm_sources(p,tmp_path,recipe)] == [file]
    assert not reviewable(p)
    p["plan"] = {"scenes":[{"id":"s1"}]}
    assert reviewable(p)
    current.pop("seconds")
    assert not reviewable(p)
def test_reviewed_wordless_take_rechecks_actual_audio_without_changing_old_decision(tmp_path, monkeypatch):
    from hashlib import sha256
    from newsflow.character.studio_projects import StudioError
    from newsflow.character.studio_reviewed_output import review_music_only_takes
    from newsflow.character import studio_speech_review

    clip = tmp_path / "s2-t1.mp4"
    clip.write_bytes(b"verified-source")
    checksum = sha256(clip.read_bytes()).hexdigest()
    project = {"plan":{"audio_policy_version":2, "scenes":[{"id":"S2", "dialogue":[]}]}}
    saved = {"audio_mode":"native", "speech_review":{"status":"uncertain"}, "speech_checked_sha256":checksum}
    cuts = [{"audio_file":clip.name, "audio_sha256":checksum}]
    called = []
    def inspect(path, lines, **opts):
        called.append((path, lines, opts["wordless"]))
        return {"status":"pass", "reason":"음향 확인", "cues":[]}
    monkeypatch.setattr(studio_speech_review, "inspect_speech", inspect)
    selected = [saved]
    evidence = review_music_only_takes(project, tmp_path, selected, cuts, None)
    assert evidence["S2"]["sha256"] == checksum and called == [(clip, [], True)]
    assert selected[0]["speech_review"]["status"] == "pass" and saved["speech_review"]["status"] == "uncertain"
    clip.write_bytes(b"changed")
    with pytest.raises(StudioError):
        review_music_only_takes(project, tmp_path, [saved], cuts, None)
