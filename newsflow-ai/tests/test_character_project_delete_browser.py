"""Workspace confirmation, conflict recovery and library refresh using synthetic records."""
from urllib.parse import parse_qs, urlsplit
import json
from playwright.sync_api import expect
from test_cloud_workspace_flow import local_server
from test_model_picker_browser import browser


def test_delete_from_project_rows_without_touching_other_projects(app,browser):
    candidates = [dict(id=char*32,title=title,status="complete",stage="complete",scenes=[],
                       available_actions=[],updated_at="v1",can_delete=True) for char,title in
                  (("a","선택한 작품"),("b","다른 작품"),("c","실행 중인 작품"))]
    candidates[2].update(status="running",can_delete=False,delete_block_reason="제작 중입니다.")
    rows={p["id"]:p for p in candidates}
    writes=[]
    library_reads=[]
    first,second,active=candidates
    with local_server(app) as origin:
        context=browser.new_context()
        context.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
        def studio(route):
            req=route.request
            base="/api/character-studio"
            path=urlsplit(req.url).path
            if path==base:
                return route.fulfill(json=dict(library=[],models=[],projects=list(rows.values()),csrfToken="mock-token"))
            ident=path.split("/")[4]
            if req.method=="GET":return route.fulfill(json=rows[ident])
            assert path==base+"/projects/"+ident+"/delete"
            form=parse_qs(req.post_data)
            assert form["csrf_token"]==["mock-token"]
            data=json.loads(form["payload"][0])
            assert data["confirm"] is True
            writes.append((ident,data["expected_updated_at"]))
            if rows[ident]["updated_at"]!=data["expected_updated_at"]:
                return route.fulfill(status=409,json={"detail":"작품이 변경되었습니다. 목록을 확인하세요."})
            del rows[ident]
            return route.fulfill(json={"deleted":ident})
        context.route("**/api/character-studio**",studio)
        def library(route):
            library_reads.append(len(rows))
            route.fulfill(json=dict(schemaVersion=1,module="library",csrfToken="mock-token",commandsAvailable=True,
              collections={}, projects=[dict(id="character-studio:"+p["id"],title=p["title"],kind="character",
              technicalStatus="completed",updatedAt=p["updated_at"]) for p in rows.values()]))
        context.route("**/api/studio/modules/library*",library)
        catalog=context.new_page();catalog.goto(origin+"/studio/library")
        card=catalog.locator('[data-content-id="own-character-studio:'+second["id"]+'"]')
        expect(card).to_be_visible()
        page=context.new_page();page.goto(origin+"/studio/characters?project="+first["id"])
        expect(page.get_by_role("button",name="실행 중인 작품 삭제")).to_be_disabled()
        remove=page.get_by_role("button",name="다른 작품 삭제",exact=True)
        remove.click()
        dialog=page.get_by_role("dialog",name="작품을 완전히 삭제할까요?")
        expect(dialog.get_by_text(second["title"],exact=True)).to_be_visible()
        expect(dialog.get_by_role("button",name="취소")).to_be_focused()
        page.keyboard.press("Escape")
        expect(dialog).not_to_be_visible()
        assert not writes
        remove.click();rows[second["id"]]={**second,"updated_at":"v2"}
        dialog.get_by_role("button",name="완전 삭제",exact=True).click()
        expect(dialog.get_by_role("alert")).to_contain_text("작품이 변경")
        expect(dialog.get_by_role("button",name="완전 삭제",exact=True)).to_be_disabled()
        dialog.get_by_role("button",name="닫기",exact=True).click()
        remove.click();dialog.get_by_role("button",name="완전 삭제",exact=True).dblclick()
        expect(remove).to_have_count(0)
        expect(card).to_have_count(0)
        assert page.url.endswith("?project="+first["id"])
        page.get_by_role("button",name="선택한 작품 삭제",exact=True).click()
        dialog.get_by_role("button",name="완전 삭제",exact=True).click()
        expect(page.get_by_role("heading",name="새 이야기",exact=True)).to_be_visible()
        assert urlsplit(page.url).query==""
        assert writes==[(second["id"],"v1"),(second["id"],"v2"),(first["id"],"v1")]
        assert list(rows)==[active["id"]] and 2 in library_reads
        context.close()
