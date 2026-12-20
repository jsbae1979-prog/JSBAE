"""Exercise the director form, execution rail and automatic scene preview without providers."""
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import json
import os
from playwright.sync_api import expect
from test_cloud_workspace_flow import local_server
from test_model_picker_browser import browser
from newsflow.character.studio_kling45 import K45


def test_kling_preview_distinguishes_draft_from_final(app,browser):
    ident="c"*32
    base="/api/character-studio/projects/"+ident
    scene=dict(id="S1",status="draft_passed",video_phase="draft",video_url=base+"/assets/draft.mp4")
    project=dict(id=ident,title="우산을 건네는 친구",stage="video",status="paused",scenes=[scene],
                 model=K45,kling_mode="draft",current_scene_id="S1",available_actions=["resume","approve-clip"],
                 listen_clip=dict(scene_id="S1",number=1,sha256="mock",clip="draft"))
    catalog=dict(library=[],models=[dict(id=K45,label="Kling 4.5 Preview",native_music=True)],
                 projects=[project],csrfToken="mock")
    with local_server(app) as origin,browser.new_context(viewport={"width":390,"height":844}) as context:
        context.route("**/*",lambda r:r.continue_() if r.request.url.startswith(origin+"/") else r.abort())
        def fixture(route):
            assert route.request.method=="GET"
            path=urlsplit(route.request.url).path
            if path.endswith(".mp4"):return route.fulfill(status=404)
            return route.fulfill(json=project if path==base else catalog)
        context.route("**/api/character-studio**",fixture)
        page=context.new_page()
        page.goto(origin+"/studio/characters?project="+ident)
        preview=page.get_by_role("region",name="영상 미리보기")
        expect(preview.get_by_label("1번 장면 · 480p 시안",exact=True)).to_have_attribute("src",scene["video_url"])
        expect(page.get_by_role("link",name="1번 장면 · 시안 검수 통과")).to_be_visible()
        expect(page.get_by_text("0/1장면 완료")).to_be_visible()
        expect(page.get_by_text("원본 음향 확인",exact=False)).not_to_be_visible()
        expect(page.get_by_role("button",name="이어서 제작")).to_be_disabled()
        scene.update(status="approved",video_phase="final",video_url=base+"/assets/final.mp4")
        project.update(available_actions=[],listen_clip=None)
        page.reload()
        expect(preview.get_by_label("1번 장면 · 1080p 본편",exact=True)).to_have_attribute("src",scene["video_url"])
        expect(page.get_by_text("1/1장면 완료")).to_be_visible()
        assert page.locator(".cw-studio").evaluate("el => el.scrollWidth <= el.clientWidth + 1")


def test_production_controls_follow_the_current_scene(app,browser):
    ident="b"*32
    base="/api/character-studio/projects/"+ident
    poster="/image-studio/assets/studio-"+("a"*64)+".png"
    project=dict(id=ident,title="노란 우산의 모험",stage="plan",status="draft",scenes=[],available_actions=["start"],
                 genre="auto",script_scenes=[],subtitles_enabled=True,top_title_enabled=True,can_delete=True,updated_at="v0")
    writes=[]
    models=[dict(id=K45,label="Kling 4.5 Preview",native_music=True)]
    optional_art=os.getenv("CODEX_UI_SAMPLE_IMAGE")
    capture=os.getenv("CODEX_UI_CAPTURE_DIR")
    with local_server(app) as origin:
        context=browser.new_context(viewport={"width":1440,"height":900})
        context.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
        if optional_art:
            context.route("**"+poster,lambda r:r.fulfill(path=optional_art,content_type="image/png"))
        def fixture(route):
            req=route.request;path=urlsplit(req.url).path
            if path.endswith(".mp4"):return route.fulfill(status=404)
            if req.method=="GET":
                result=project if path==base else {"library":[],"models":models,"csrfToken":"mock","projects":[project] if writes else []}
                return route.fulfill(json=result)
            data=json.loads(parse_qs(req.post_data)["payload"][0]);action=path.rsplit("/",1)[1]
            writes.append(action)
            if action=="projects":
                assert data["expression_tone"]=="playful"
                assert data["model"]==K45 and data["kling_mode"]=="draft" and data["music_source"]=="native"
                project.update(expression_tone=data["expression_tone"],synopsis=data["synopsis"])
            elif action=="start":
                assert data["consent"] is True and data["max_cost_usd"]==1
                project.update(status="running",stage="storyboard",available_actions=["pause"],current_scene_id="S2",
                    # A previous final exists during regeneration. It must not displace the current storyboard.
                    output_url=base+"/assets/final-1.mp4",scenes=[
                    {"id":"S1","status":"approved","seconds":6},{"id":"S2","status":"submitted","seconds":6,"preview_url":poster},
                    {"id":"S3","status":"planned","seconds":6}],message="2번 장면의 촬영을 준비하고 있습니다.")
            elif action=="pause":project.update(status="paused",available_actions=["resume"])
            else:raise AssertionError(action)
            return route.fulfill(json=project)
        context.route("**/api/character-studio**",fixture)
        page=context.new_page();page.goto(origin+"/studio/characters")
        main=page.locator(".cw-main");execution=page.get_by_role("region",name="영상 제작",exact=True)
        prepare=execution.get_by_role("button",name="제작 준비",exact=True)
        expect(prepare).to_be_disabled()
        if capture: execution.screenshot(path=Path(capture)/"kling-model.png",animations="disabled")
        page.set_viewport_size({"width":390,"height":844})
        expect(execution.get_by_role("radio",name="480p 시안 검수 후 1080p 제작")).to_be_checked()
        assert page.locator(".cw-studio").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        if capture: execution.screenshot(path=Path(capture)/"kling-model-mobile.png",animations="disabled")
        page.set_viewport_size({"width":1440,"height":900})
        expect(main.get_by_label("캐릭터 표정")).to_have_value("auto")
        main.get_by_label("캐릭터 표정").select_option("playful")
        main.get_by_label("줄거리",exact=True).fill("바람에 날아간 노란 우산을 찾으러 떠나는 이야기")
        prepare.click()
        expect(main.get_by_text("발랄·장난기",exact=True)).to_be_visible()
        start=execution.get_by_role("button",name="자동 제작 시작",exact=True)
        expect(start).to_be_disabled()
        execution.get_by_label("이 작품의 총비용 상한").fill("1")
        execution.get_by_label("줄거리와 참조 자료 전송").check(); start.click()
        expect(execution.get_by_text("2번 장면 · 스토리보드 중",exact=True)).to_be_visible()
        expect(execution.get_by_text("1/3장면 완료 · 공급사 접수 1장면",exact=True)).to_be_visible()
        preview=page.get_by_role("region",name="영상 미리보기")
        expect(preview.get_by_role("img",name="2번 장면 스토리보드")).to_have_attribute("src",poster)
        assert preview.locator("video").count()==0
        a=main.bounding_box();b=execution.bounding_box();c=preview.bounding_box()
        assert b["x"]>=a["x"]+a["width"] and abs(c["x"]-b["x"])<2 and 0<=c["y"]-b["y"]-b["height"]<=20
        if capture:page.screenshot(path=Path(capture)/"production-desktop.png",animations="disabled")
        page.set_viewport_size({"width":390,"height":844});page.reload()
        expect(execution.get_by_role("button",name="일시정지")).to_be_visible()
        assert execution.bounding_box()["y"] < preview.bounding_box()["y"] < main.bounding_box()["y"]
        assert page.locator(".cw-studio").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        if capture:page.screenshot(path=Path(capture)/"production-mobile.png",animations="disabled")
        execution.get_by_role("button",name="일시정지").click()
        expect(execution.get_by_role("button",name="이어서 제작")).to_be_disabled()
        project.update(status="running",available_actions=["pause"]);page.reload()
        expect(preview.get_by_role("img",name="2번 장면 스토리보드")).to_be_visible()
        project.update(status="complete",stage="complete",output_url=base+"/assets/final-2.mp4",available_actions=[])
        expect(preview.get_by_label("완성 영상",exact=True)).to_have_attribute("src",project["output_url"],timeout=8000)
        assert writes==["projects","start","pause"]
        context.close()
