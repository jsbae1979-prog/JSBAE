"""Check the version a user can see as soon as the first image is ready."""
from types import SimpleNamespace
from io import BytesIO

from PIL import Image
from playwright.sync_api import expect
import pytest

from newsflow.character import studio_projects as projects
from newsflow.character.studio_steps import await_step
from test_cloud_workspace_flow import local_server
from test_model_picker_browser import browser


def test_first_visible_checkpoint_is_still_current_after_worker_release(tmp_path,monkeypatch):
    snapshots = []
    write = projects.save
    def track(folder, record):
        write(folder, record)
        if record.get("approval_step"):
            snapshots.append((record["updated_at"],record["approval_step"]["token"]))
    monkeypatch.setattr(projects,"save",track)
    def advance(folder,p,journal):
        p["stage"]="storyboard"
        p["scenes"]=[dict(id="S1",status="planned",seconds=45,attempt=1)]
        if not await_step(p,"image",0,identity="v1",asset="studio-"+"a"*64+".png"):
            p.update(status="paused",stage="video")
    store=projects.StudioProjects(tmp_path,SimpleNamespace(settings=lambda brief:{},advance=advance))
    try:
        key=store.create(dict(synopsis="춤추는 부부",review_mode="image"))["id"]
        consent=dict(consent=True,external_references=True,max_cost_usd=15)
        store.command(key,"start",consent)
        store._futures[key].result(timeout=10)
        version,token=snapshots[0]
        assert len(snapshots)==1
        approval=dict(consent,step_token=token,expected_updated_at=version)
        for wrong in (dict(step_token="old"),dict(expected_updated_at="old")):
            with pytest.raises(projects.StudioError,match="단계"):
                store.command(key,"resume",{**approval,**wrong})
        store.command(key,"resume",approval)
        store._futures[key].result(timeout=10)
        assert store.read(key)["stage"]=="video"
        with pytest.raises(projects.StudioError):
            store.command(key,"resume",approval)
    finally:
        store.close()


def test_start_image_browser_posts_the_same_step_and_version(app,browser,monkeypatch):
    store=app.state.character_studio
    monkeypatch.setattr(store.runtime,"settings",lambda brief:{})
    key=store.create(dict(synopsis="춤추는 부부",review_mode="image"))["id"]
    p=store.read(key)
    p.update(stage="storyboard",approval=dict(max_cost_usd="15"),
             scenes=[dict(id="S1",status="planned",seconds=45,attempt=1)])
    assert await_step(p,"image",0,identity="v1",asset="studio-"+"b"*64+".png")
    projects.save(store.folder(key),p)
    sent=[]
    def capture(identifier,action,data):
        sent.append((identifier,action,data))
        return {**store.view(key),"approval_step":None,"available_actions":[]}
    monkeypatch.setattr(store,"command",capture)
    data=BytesIO()
    Image.new("RGB",(180,320),"yellow").save(data,"PNG")
    with local_server(app) as origin,browser.new_context() as context:
        context.route("**/*",lambda r:r.continue_() if r.request.url.startswith(origin+"/") else r.abort())
        context.route("**/image-studio/assets/*.png",lambda r:r.fulfill(body=data.getvalue(),content_type="image/png"))
        page=context.new_page()
        page.goto(origin+"/studio/create/character?project="+key)
        button=page.get_by_role("button",name="시작 화면 확인 · 촬영")
        page.get_by_label("줄거리와 참조 자료 전송").check()
        expect(button).to_be_enabled()
        button.click()
        expect(button).not_to_be_visible()
        assert len(sent)==1 and sent[0][:2]==(key,"resume")
        assert sent[0][2]["step_token"]==p["approval_step"]["token"]
        assert sent[0][2]["expected_updated_at"]==p["updated_at"]
