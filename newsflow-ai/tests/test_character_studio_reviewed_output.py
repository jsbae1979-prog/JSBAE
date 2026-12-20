from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from newsflow.character import studio_manual_edit
from newsflow.character.studio_reviewed_output import confirm_sources, save_reviewed, suggested_edit
from newsflow.character.studio_projects import StudioError


def test_recent_takes_require_received_ledger_and_preserve_other_cuts():
    def take(i, attempt, status):
        return dict(id=f"S{i}",attempt=attempt,status=status,clip=f"s{i}-t{attempt}.mp4",
                    sha256=f"hash-{i}-{attempt}",seconds=5,receipt={"request_id":f"{i}-{attempt}"})
    first, approved, recent=take(1,1,"approved"),take(2,1,"approved"),take(2,2,"review")
    project={"scenes":[first,recent],"history":[approved],"ledger":{
        r["clip"][:-4]+":video":{"status":"received","result":r["receipt"]} for r in (first,approved,recent)}}
    base=suggested_edit(project)
    assert base["scenes"][1]["audio_file"]=="s2-t1.mp4"
    base["scenes"][0]["segments"][0]["start"]=0.3
    project.update(output_sha256="prev",reviewed_edits=[{"sha256":"prev","recipe":base}])
    chosen=suggested_edit(project,latest=True)
    assert chosen["scenes"][0]==base["scenes"][0]
    assert chosen["scenes"][1]["audio_file"]=="s2-t2.mp4"
    assert suggested_edit(project)==base
    project["ledger"]["s2-t2:video"]["status"]="submitted"
    assert suggested_edit(project,latest=True) is None
    project["ledger"]["s2-t2:video"]["status"]="received"
    recent["status"]="submitted"
    assert suggested_edit(project,latest=True) is None


def test_reviewed_output_is_project_bound_and_versioned(tmp_path,monkeypatch):
    data=b"original fixture take"
    h=sha256(data).hexdigest()
    receipt={"request_id":"owned"}
    row=dict(id="S1",status="review",clip="s1-t1.mp4",sha256=h,receipt=receipt,attempt=1,seconds=10)
    project=dict(id="episode",status="error",stage="quality",message="Previous QC",generation=1,
                 config={"model":"Kling"},ledger={"s1-t1:video":{"status":"received","result":receipt}},
                 plan={"scenes":[dict(id="S1",seconds=10)]},updated_at="v1",scenes=[row],history=[],
                 output="final-1.mp4",output_sha256="old")
    (tmp_path/"final-1.mp4").write_bytes(b"preserve")
    (tmp_path/row["clip"]).write_bytes(data)
    (tmp_path/"s1-t1.receipt.json").write_text(json.dumps(dict(model="Kling",request_id="owned",sha256=h)))
    recipe=suggested_edit(project)
    forged=deepcopy(recipe)
    forged["scenes"][0]["segments"][0]["file"]="../s1-t1.mp4"
    with pytest.raises(StudioError): confirm_sources(project,tmp_path,forged)
    bad=deepcopy(project); bad["ledger"]["s1-t1:video"]["result"]={"request_id":"other"}
    with pytest.raises(StudioError): confirm_sources(bad,tmp_path,recipe)
    assert confirm_sources(project,tmp_path,recipe)==[]
    def render(engine,plan,folder,work,recipe,voices):
        (work/"final.mp4").write_bytes(b"reviewed")
        return dict(file="final.mp4",sha256=sha256(b"reviewed").hexdigest())
    monkeypatch.setattr(studio_manual_edit,"render_reviewed_cut",render)
    monkeypatch.setattr("newsflow.character.studio_reviewed_output.probe_clip",lambda *a,**kw:
                        dict(width=1080,height=1920,video_codec="h264",duration=10,has_audio=True))
    svc=SimpleNamespace(runtime=SimpleNamespace(film=SimpleNamespace(ffprobe=None)))
    options=dict(reviewed=True,expected_updated_at="v1",recipe=recipe)
    save_reviewed(svc,tmp_path,project,options)
    assert project["output"]=="final-2.mp4" and project["prior_outputs"]==["final-1.mp4"]
    assert (tmp_path/"final-1.mp4").read_bytes()==b"preserve"
    assert project["scenes"][0]["status"]=="review" and project["reviewed_edits"][0]["source_message"]=="Previous QC"
    save_reviewed(svc,tmp_path,project,options)
    assert len(project["reviewed_edits"])==1
    for enabled,version in [(True,3),(False,4)]:
        updated = {**options,"top_title_enabled":enabled}
        save_reviewed(svc,tmp_path,project,updated)
        assert project["generation"] == version
        assert project["plan"]["top_title_enabled"] is enabled
        assert project["brief"]["top_title_enabled"] is enabled
        assert project["config"]["fixed_top_title"] is enabled
        save_reviewed(svc,tmp_path,project,updated)
        assert project["generation"] == version


def test_studio_command_serves_reviewed_output_and_requires_signed_local_form(app,client,monkeypatch):
    from newsflow.character.studio_projects import save
    import newsflow.character.studio_reviewed_output as service
    store=app.state.character_studio
    identifier=store.create({"synopsis":"저녁 공원 이야기","duration_seconds":10})["id"]
    p=store.read(identifier)
    folder=store.folder(identifier)
    raw=b"fixture footage"
    h=sha256(raw).hexdigest()
    row=dict(id="S1",status="downloaded",clip="s1-t1.mp4",sha256=h,receipt={"request_id":"rx"},attempt=1,seconds=10)
    (folder/"s1-t1.mp4").write_bytes(raw)
    (folder/"s1-t1.receipt.json").write_text(json.dumps({"model":p["config"]["model"],"request_id":"rx","sha256":h}))
    p.update(plan={"scenes":[dict(id="S1",seconds=10)]},scenes=[row],stage="quality",status="error",
             ledger={"s1-t1:video":{"status":"received","result":row["receipt"],"bound_usd":"1","actual_usd":None}})
    save(folder,p)
    def render(engine,plan,folder,work,recipe,voices):
        (work/"final.mp4").write_bytes(b"verified clip")
        return {"file":"final.mp4","sha256":sha256(b"verified clip").hexdigest()}
    monkeypatch.setattr(studio_manual_edit,"render_reviewed_cut",render)
    monkeypatch.setattr(service,"probe_clip",lambda *a,**kw: dict(duration=10,video_codec="h264",width=1080,height=1920,has_audio=True))
    url=f"/api/character-studio/projects/{identifier}"
    view=client.get(url).json()
    assert "save-edit" in view["available_actions"]
    token=client.get("/api/character-studio").json()["csrfToken"]
    payload=json.dumps(dict(recipe=view["edit_suggestion"],reviewed=True,expected_updated_at=view["updated_at"]))
    assert client.post(url+"/save-edit",data={"payload":payload}).status_code==403
    response=client.post(url+"/save-edit",data={"payload":payload,"csrf_token":token},
                         headers={"Origin":"http://127.0.0.1"})
    assert response.status_code==200, response.text
    assert client.get(response.json()["output_url"]).content==b"verified clip"


def test_original_sound_edit_removes_external_voice_and_caption_outputs(tmp_path, monkeypatch):
    from newsflow.character import studio_reviewed_output as reviewed
    data = b"native audio take"
    clip = tmp_path / "s1-t1.mp4"
    clip.write_bytes(data)
    h = sha256(data).hexdigest()
    receipt = {"request_id":"request"}
    (tmp_path/"s1-t1.receipt.json").write_text(json.dumps(dict(model="model",request_id="request",sha256=h)))
    (tmp_path/"speech-1-1.wav").write_bytes(b"separate")
    voice = dict(path="speech-1-1.wav",sha256=sha256(b"separate").hexdigest(),scene_id="S1")
    row = dict(id="S1",seconds=6,clip=clip.name,attempt=1,sha256=h,receipt=receipt,status="approved",
               audio_mode="hybrid",speech_checked_sha256=h,speech_review={"status":"pass","cues":[]},voices=[voice])
    project = dict(generation=1, updated_at="v1",status="complete",stage="complete",message="",config={"model":"model"},
                   ledger={"s1-t1:video":{"status":"received","result":receipt}},scenes=[row],history=[],
                   plan={"audio_policy_version":2,"scenes":[{"id":"S1","seconds":6}]})
    recipe = dict(suggested_edit(project),original_sound_without_subtitles=True)
    def render(engine,plan,folder,work,recipe,voices):
        assert voices == [] and plan["scenes"][0]["audio_mode"] == "native"
        assert plan["omit_caption_files"] and not plan["subtitles_enabled"]
        movie = work/"final.mp4"
        movie.write_bytes(data)
        return {"file":movie.name,"sha256":h,"sidecars":{}}
    monkeypatch.setattr(studio_manual_edit,"render_reviewed_cut",render)
    monkeypatch.setattr(reviewed,"probe_clip",lambda *a,**kw:dict(width=1080,height=1920,video_codec="h264",duration=6,has_audio=True))
    service = SimpleNamespace(runtime=SimpleNamespace(film=SimpleNamespace(ffprobe=None)))
    save_reviewed(service,tmp_path,project,dict(reviewed=True,expected_updated_at="v1",recipe=recipe))
    assert project["output"] == "final-2.mp4" and "caption_directory" not in project
    assert project["scenes"][0]["voices"] == [voice]
