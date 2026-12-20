from test_character_studio_covers import movie
from types import SimpleNamespace
from playwright.sync_api import expect
from test_model_picker_browser import browser
from test_cloud_workspace_flow import local_server
from test_video_covers import pair
from newsflow.character import studio_covers
from bat_distribution.operation import OperatingRequests

def test_library_to_publish_poster(app,browser,movie):
    studio,data,folder=movie
    pair(SimpleNamespace(folder=folder,project=data))
    with local_server(OperatingRequests(app)) as origin:
        context=browser.new_context(viewport={"width":1366,"height":768})
        context.route("**/*",lambda r:r.continue_() if r.request.url.startswith(origin+"/") else r.abort())
        page=context.new_page()
        errors=[]
        page.on("pageerror",lambda e:errors.append(str(e)))
        page.on("response",lambda r:print(r.status,r.url.split("?")[0]) if r.status>=400 else None)
        page.goto(origin+"/studio/library")
        picker=page.locator(".nf-covers")
        b=picker.get_by_role("button",name="썸네일 B 선택")
        expect(b).to_be_visible(timeout=6500)
        b.click()
        expect(b).to_have_attribute("aria-pressed","true")
        assert studio_covers.read(folder,data)["selected"]=="b"
        page.goto(origin+"/studio/publishing")
        expect(b).to_have_attribute("aria-pressed","true")
        expect(picker.locator("img").first).to_be_visible()
        assert not errors
        context.close()
