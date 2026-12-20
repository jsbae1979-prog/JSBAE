"""A local title change must never reacquire the production worker or resubmit footage."""
import json
from filelock import FileLock
import pytest

from newsflow.character.studio_projects import StudioError, save
from newsflow.character.studio_title_preference import begin_edit


def test_preference_survives_active_worker_and_is_frozen_per_edit(app):
    store=app.state.character_studio
    project=store.create({"synopsis":"우편함 옆에서 만난 두 친구","dialogue_enabled":False})
    key=project["id"]
    folder=store.folder(key)
    assert project["top_title_enabled"] and project["title_preference_revision"]==0
    p=store.read(key)
    p.update(status="running",stage="video",plan={"title":"새 이야기","scenes":[],"top_title_enabled":True})
    save(folder,p)
    journal=(folder/"project.json").read_bytes()
    receipt=folder/"s1-t1.receipt.json"
    receipt.write_bytes(b"existing receipt")
    def change(value,rev):
        return store.command(key,"set-title",{"top_title_enabled":value,"expected_revision":rev})
    with FileLock(folder/"worker.lock"):
        view=change(False,0)
        assert (view["status"],view["top_title_enabled"],view["title_preference_revision"])==("running",False,1)
        assert not view["dialogue_enabled"] and not view["subtitles_enabled"]
        assert change(False,0)["title_preference_revision"]==1
        with pytest.raises(StudioError,match="다른 화면"): change(True,0)
        assert (folder/"project.json").read_bytes()==journal
        assert receipt.read_bytes()==b"existing receipt"
        p["stage"]="editing"
        begin_edit(folder,p)
        assert p["plan"]["top_title_enabled"] is False
        view=change(True,1)
        assert view["title_for_next_edit"] and view["top_title_enabled"]
        p=store.read(key)
        begin_edit(folder,p)
        assert p["plan"]["top_title_enabled"] is False
        p["generation"]+=1
        begin_edit(folder,p)
        assert p["plan"]["top_title_enabled"] is True and not p["ledger"]
    assert receipt.read_bytes()==b"existing receipt"


def test_edit_that_already_has_evidence_keeps_recorded_title(app):
    store=app.state.character_studio
    project=store.create({"synopsis":"각자의 길에서 만나는 친구","top_title_enabled":False})
    key=project["id"]
    folder=store.folder(key)
    store.command(key,"set-title",{"top_title_enabled":True,"expected_revision":0})
    p=store.read(key)
    p["plan"]={"title":"다시 만나는 길","scenes":[],"top_title_enabled":False}
    work=folder/"edit-1"
    work.mkdir()
    (work/"verified-edit.json").write_text("{}")
    begin_edit(folder,p)
    assert p["plan"]["top_title_enabled"] is False
    assert store.view(key)["top_title_enabled"] is True


def test_title_change_requires_local_csrf_and_supports_old_projects(app,client):
    store=app.state.character_studio
    key=store.create({"synopsis":"작은 서점의 깜짝 손님"})["id"]
    p=store.read(key)
    del p["brief"]["top_title_enabled"]
    del p["config"]["fixed_top_title"]
    save(store.folder(key),p)
    path=f"/api/character-studio/projects/{key}/set-title"
    payload=json.dumps({"top_title_enabled":True,"expected_revision":0})
    assert store.view(key)["top_title_enabled"] is False
    assert client.post(path,data={"payload":payload}).status_code==403
    token=client.get("/api/character-studio").json()["csrfToken"]
    response=client.post(path,data={"payload":payload,"csrf_token":token},headers={"Origin":"http://127.0.0.1"})
    assert response.status_code==200 and response.json()["top_title_enabled"]
    assert response.json()["available_actions"]==["start"] and store.read(key)["ledger"]=={}
