import json
import os
import subprocess

import pytest
from filelock import FileLock

from newsflow.character.studio_delete import RECEIPT
from newsflow.character.studio_projects import StudioError, save


def test_windows_operator_delete_uses_local_authenticated_route():
    from bat_distribution.character_studio_access import local_only
    path = "/api/character-studio/projects/" + "f"*32 + "/delete"
    assert local_only("POST", path)
    assert not local_only("GET", path)
    assert not local_only("POST", path.replace("/delete", "/unknown"))


def test_delete_unknown_work_through_studio_preserves_billing_and_shared_files(app, client):
    studio = app.state.character_studio
    created = studio.create({"synopsis":"작은 우산 이야기"})
    identifier = created["id"]
    folder = studio.folder(identifier)
    project = studio.read(identifier)
    project.update(status="error", output="final-1.mp4", output_sha256="a"*64,
                   ledger={"director":{"status":"sending","bound_usd":"0.237","actual_usd":None}})
    save(folder,project)
    (folder/"final-1.mp4").write_bytes(b"project-owned")
    shared = studio.root.parent/"shared-test.png"
    shared.write_bytes(b"shared")
    other = studio.create({"synopsis":"다른 작품"})
    url = "/api/character-studio/projects/"+identifier
    headers = {"Origin":"http://127.0.0.1"}
    token = client.get("/api/character-studio").json()["csrfToken"]
    def submit(data):
        return client.post(url+"/delete",headers=headers,data={"csrf_token":token,"payload":json.dumps(data)})
    view = client.get(url).json()
    assert view["status"]=="needs_confirmation" and view["can_delete"]
    attempt = {"expected_updated_at":view["updated_at"],"confirm":True}
    assert client.post(url+"/delete",data={"payload":json.dumps(attempt)}).status_code == 403
    assert submit({**attempt,"confirm":False}).status_code == 409
    assert submit({**attempt,"expected_updated_at":"stale"}).status_code == 409
    with FileLock(folder/"worker.lock",timeout=0):
        assert submit(attempt).status_code == 409
    assert not (folder/RECEIPT).exists()
    assert submit(attempt).json() == {"deleted":identifier}
    assert submit(attempt).json() == {"deleted":identifier}
    assert client.get(url).status_code == client.get(url+"/assets/final-1.mp4").status_code == 404
    assert {p["id"] for p in studio.listing()} == {other["id"]}
    assert not any(p["id"]=="character-studio:"+identifier for p in
                   client.get("/api/studio/modules/library?section=items").json()["projects"])
    assert shared.read_bytes() == b"shared"
    assert (folder/RECEIPT).is_file() and not (folder/"final-1.mp4").exists()
    record = json.loads((folder/RECEIPT).read_bytes())
    assert record["ledger"]["director"] == project["ledger"]["director"]
    assert "brief" not in record and "title" not in record
    assert client.post(url+"/resume",headers=headers,data={"csrf_token":token,"payload":"{}"}).status_code==409


def test_interrupted_cleanup_retries_and_does_not_follow_links(app, tmp_path, monkeypatch):
    store = app.state.character_studio
    p = store.create({"synopsis":"잠깐 멈춘 작품"})
    folder = store.folder(p["id"])
    target = tmp_path/"outside"
    target.mkdir()
    (target/"original.txt").write_bytes(b"outside")
    sub = folder/"edit-1"
    sub.mkdir()
    link = sub/"linked-dir"
    if os.name == "nt":
        subprocess.run(["cmd","/d","/c","mklink","/J",str(link),str(target)],check=True,capture_output=True)
    else:
        link.symlink_to(target,target_is_directory=True)
    attempt = {"confirm":True,"expected_updated_at":p["updated_at"]}
    import newsflow.character.studio_delete as deletion
    with monkeypatch.context() as patch:
        def busy(_):
            raise PermissionError
        patch.setattr(deletion.shutil,"rmtree",busy)
        with pytest.raises(StudioError,match="파일"):
            store.command(p["id"],"delete",attempt)
        assert store.view(p["id"])["status"] == "delete_pending"
        assert store.listing()[0]["can_delete"]
        with pytest.raises(StudioError):
            store.command(p["id"],"start",{})
    assert store.command(p["id"],"delete",attempt) == {"deleted":p["id"]}
    assert (target/"original.txt").read_bytes() == b"outside"
    assert not store.listing()
