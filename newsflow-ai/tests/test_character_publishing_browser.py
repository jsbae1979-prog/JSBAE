"""Local candidate selection and draft preparation; no platform or generation request."""
import json
import re
from urllib.parse import parse_qs,urlsplit
from playwright.sync_api import expect
from test_cloud_workspace_flow import local_server
from test_model_picker_browser import browser


def test_character_candidates_refresh_and_prepare_selected_copy(app,browser):
    def candidate(key,title):
        ident=key*32
        return dict(id="character-studio:"+ident,kind="character",title=title,technicalStatus="completed",
            updatedAt="2026-12-12",href="/studio/characters?project="+ident,
            mediaUrl=f"/api/character-studio/projects/{ident}/assets/final-1.mp4")
    red=candidate("1","빨간 연을 잡아라");office=candidate("2","회의실 온천");yellow=candidate("3","노란 우산")
    rows=[red,office];pending=True
    writes=[]
    with local_server(app) as origin:
        ctx=browser.new_context(viewport={"width":1366,"height":860})
        def fixture(route):
            req=route.request;url=urlsplit(req.url);path=url.path
            if not req.url.startswith(origin+"/"):return route.abort()
            if path=="/api/studio/modules/publishing":
                return route.fulfill(json=dict(module="publishing",schemaVersion=1,csrfToken="local",projects=rows,
                    characterStudioPending=pending,collections={},commandsAvailable=True))
            if path=="/api/studio/publishing/copy":
                key=parse_qs(url.query)["project_id"][0];row=next(x for x in rows if x["id"]==key)
                value=dict(title=row["title"],description=row["title"]+"의 이야기",hashtags=["#모험","#캐릭터쇼츠"])
                return route.fulfill(json=dict(providers=[],sourceHash="c"*64,revision=1,copy=value))
            if path=="/api/studio/image-video-posts" and req.method=="GET":
                assert parse_qs(url.query)["project"][0] in [x["id"] for x in rows]
                return route.fulfill(json=dict(accounts=[{"platform":"youtube","id":"demo","channel_id":"UC"+"a"*22,"label":"테스트 채널","expired":False}],
                    jobs=[],sha="b"*64))
            if path=="/api/studio/publishing/copy/prepare":
                assert req.method=="POST"
                form=parse_qs(req.post_data)
                writes.append((path,form))
                return route.fulfill(json=dict(copy=json.loads(form["copy"][0]),sourceHash="c"*64,revision=2,
                    preparation=json.loads(form["preparation"][0])))
            if path=="/api/meta/status":return route.fulfill(json={"accounts":[],"publications":[]})
            if req.method=="POST":
                writes.append((path,{}));return route.abort()
            return route.continue_()
        ctx.route("**/*",fixture)
        page=ctx.new_page();page.goto(origin+"/studio/publishing?project="+office["id"].split(":")[1])
        title=page.get_by_label("게시 제목",exact=True);desc=page.get_by_label("게시 설명",exact=True)
        expect(title).to_have_value(office["title"])
        page.locator(".mg-tabs").get_by_role("button",name="캐릭터 쇼츠",exact=True).click()
        listing=page.locator(".mg-publish-content .mg-publish-list")
        expect(listing.get_by_role("button")).to_have_count(2)
        expect(desc).to_have_value("회의실 온천의 이야기")
        desc.fill("초안을 작성하는 중")
        pending=False;rows.insert(0,yellow)
        expect(listing.get_by_role("button")).to_have_count(3,timeout=20000)
        expect(desc).to_have_value("초안을 작성하는 중")
        expect(title).to_have_value(office["title"])
        listing.get_by_role("button",name=re.compile("노란 우산")).click()
        expect(desc).to_have_value("노란 우산의 이야기")
        expect(page.get_by_label("게시 해시태그",exact=True)).to_have_value("#모험 #캐릭터쇼츠")
        expect(page.locator(".mg-publish-editor video")).to_have_attribute("src",yellow["mediaUrl"])
        panels=page.locator(".mg-publish-right")
        expect(panels.get_by_role("radio")).to_have_count(4)
        panels.get_by_role("radio",name="YouTube Shorts",exact=True).check()
        expect(panels.get_by_role("button",name="바로 게시",exact=True)).to_be_disabled()
        expect(panels.get_by_label("공개 범위")).to_have_value("private")
        page.get_by_role("button",name=re.compile("콘텐츠·권리·출처 확인 후 게시 준비 저장")).click()
        expect(page.get_by_text("게시 준비를 저장했습니다.",exact=True)).to_be_visible()
        assert len(writes)==1 and writes[0][0]=="/api/studio/publishing/copy/prepare"
        assert writes[0][1]["project_id"]==[yellow["id"]]
        assert json.loads(writes[0][1]["preparation"][0])["platforms"]==["youtube"]
        ctx.close()
