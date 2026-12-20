"""Exercise two connected channels through local fake transports only."""
from urllib.parse import parse_qs,urlsplit
from playwright.sync_api import expect
from test_cloud_workspace_flow import local_server
from test_model_picker_browser import browser

def test_channel_add_profile_and_target_selection(app,browser):
    channels=[dict(id=n,channel_title=t,channel_handle="@"+t,channel_id="UC"+str(n)*22,
        label="YouTube 연결",status="connected",platform="youtube",ready=True,api_ready=True)
        for n,t in [(1,"NewsFlow7"),(2,"NewsFlowShorts")]]
    news={"id":"news:71","title":"뉴스 보도","kind":"news","technicalStatus":"success","mediaUrl":"/video/jobs/71/file"}
    key="a"*32
    char={"id":"character-studio:"+key,"title":"노란 우산","kind":"character","technicalStatus":"completed","mediaUrl":"/api/character-studio/projects/"+key+"/assets/final-1.mp4"}
    writes=[]
    pending=[False]
    with local_server(app) as origin:
        ctx=browser.new_context()
        def route(r):
            req=r.request;u=urlsplit(req.url);path=u.path;q=parse_qs(u.query)
            if not req.url.startswith(origin+"/"):return r.abort()
            if path=="/api/meta/status": return r.fulfill(json={"accounts":[]})
            if path=="/api/youtube/status":return r.fulfill(json={"accounts":channels,"client_configured":True,"storage_supported":True,"pending":pending[0]})
            if path.startswith("/youtube/connect") and req.method=="POST":
                if path=="/youtube/connect":pending[0]=True
                writes.append((path,parse_qs(req.post_data)));return r.fulfill(json={"saved":True})
            if path=="/api/studio/modules/publishing":
                if "section" in q and q["section"][0] in ("drafts","published"):return r.fulfill(json={"section":q["section"][0],"items":[]})
                return r.fulfill(json=dict(module="publishing",projects=[news,char],collections={"accounts":channels},
                    csrfToken="fixture",commandsAvailable=True,schemaVersion=1))
            if path=="/api/studio/modules/settings":return r.fulfill(json=dict(module="settings",collections={},settings={},csrfToken="fixture",commandsAvailable=True,schemaVersion=1))
            if path=="/api/studio/publishing/copy":return r.fulfill(json={"copy":{"title":"제목","description":"설명","hashtags":["#뉴스"]},"sourceHash":"a"*64,"providers":[],"revision":1})
            if path=="/publishing/unified/review": 
                writes.append((path,parse_qs(req.post_data)));return r.fulfill(json={"can_execute":False,"message":"모의 채널 확인 완료"})
            if path=="/api/studio/image-video-posts":
                if req.method=="POST":
                    writes.append((path,parse_qs(req.post_data)));return r.fulfill(json={"jobs":[]})
                return r.fulfill(json=dict(accounts=channels,jobs=[],sha="a"*64))
            if req.method=="POST":
                raise AssertionError("unexpected POST "+path)
            return r.continue_()
        ctx.route("**/*",route);page=ctx.new_page()
        page.goto(origin+"/studio/settings?tab=accounts&platform=youtube")
        box=page.locator(".youtube-connection")
        expect(box.get_by_text("NewsFlow7 · @NewsFlow7",exact=True)).to_be_visible()
        expect(box.get_by_text("NewsFlowShorts · @NewsFlowShorts",exact=True)).to_be_visible()
        box.get_by_role("button",name="YouTube 채널 추가").click()
        box.get_by_text("채널 ID로 연결 대상 지정",exact=True).click()
        box.get_by_label("연결할 YouTube 채널 ID").fill("UC"+"3"*22)
        box.get_by_label("소유자 Google 계정 이메일 (선택)").fill("owner@example.com")
        box.get_by_role("checkbox").check()
        box.get_by_role("button",name="Google로 채널 연결").click()
        expect(box.get_by_text("Google 창에서 채널 연결을 완료하세요.")).to_be_visible()
        assert writes[-1][1]["expected_channel_id"]==["UC"+"3"*22]
        assert writes[-1][1]["login_hint"]==["owner@example.com"]
        assert "account_id" not in writes[-1][1]
        pending[0]=False
        channels.append(dict(id=3,channel_id="",ready=False,status="error",requested_channel="UC"+"3"*22,message="인증 응답 대기 시간이 만료되었습니다."))
        expect(box.get_by_role("alert")).to_contain_text("인증 응답 대기 시간이 만료되었습니다.",timeout=10000)
        expect(box.get_by_text("Google 창에서 채널 연결을 완료하세요.")).to_have_count(0)
        box.get_by_role("button",name="이 채널 다시 연결").click()
        expect(box.get_by_text("연결할 채널 ID · UC"+"3"*22)).to_be_visible()
        box.get_by_role("button",name="취소",exact=True).click()
        box.get_by_role("button",name="채널 관리").first.click()
        box.get_by_role("button",name="채널 이름·핸들 확인").click()
        expect(box.get_by_text("YouTube 채널 정보를 확인했습니다.")).to_be_visible()
        assert writes[-1][0]=="/youtube/connect/1/profile"
        page.goto(origin+"/studio/publishing?project_id=news:71")
        page.get_by_role("radio",name="YouTube Shorts 검토 대상").check()
        select=page.get_by_role("combobox",name="게시할 YouTube 채널",exact=True)
        expect(select).to_have_value("")
        expect(page.get_by_role("button",name="바로 게시",exact=True)).to_have_count(0)
        select.select_option("1")
        page.get_by_label("아동용 영상인가요?").select_option("no")
        agree=page.get_by_role("checkbox",name="영상·문구·출처·권리를 확인했으며 선택한 공개 범위로 게시합니다.")
        agree.check()
        select.select_option("2");expect(agree).not_to_be_checked()
        page.get_by_label("아동용 영상인가요?").select_option("no");agree.check()
        page.get_by_role("button",name="바로 게시",exact=True).click()
        expect(page.get_by_text("모의 채널 확인 완료")).to_be_visible()
        assert writes[-1][1]["youtube_account"]==["2"]
        page.get_by_role("button",name="캐릭터 쇼츠",exact=True).click()
        page.get_by_role("radio",name="YouTube Shorts",exact=True).check()
        expect(select).to_have_value("")
        select.select_option("1");page.get_by_label("아동용 영상인가요?").select_option("no")
        approve=page.get_by_role("checkbox",name="선택한 계정·영상·문구와 사용 권리를 확인했습니다.")
        approve.check();select.select_option("2");expect(approve).not_to_be_checked()
        approve.check()
        page.get_by_role("button",name="바로 게시",exact=True).click()
        expect(approve).not_to_be_checked()
        assert [(w[0]) for w in writes]==["/youtube/connect","/youtube/connect/1/profile","/publishing/unified/review","/api/studio/image-video-posts"]
        assert writes[-1][1]["account"]==["2"] and writes[-1][1]["project"]==[char["id"]]
        channels[0].update(expired=True,status="not_connected",api_ready=False,ready=False)
        page.goto(origin+"/studio/publishing?project_id=news:71")
        for character in (False,True):
            if character:
                page.get_by_role("button",name="캐릭터 쇼츠",exact=True).click()
            page.get_by_role("radio",name="YouTube Shorts" if character else "YouTube Shorts 검토 대상",exact=True).check()
            expect(select).to_have_value("")
            expect(select.locator("option")).to_have_count(3)
            expect(select.locator("option[value='1']")).to_have_js_property("disabled",True)
            expect(select.locator("option[value='2']")).to_have_js_property("disabled",False)
            expect(page.get_by_role("link",name="NewsFlow7 · @NewsFlow7 다시 연결")).to_have_attribute("href","/studio/settings?tab=accounts&platform=youtube")
            select.select_option("2")
            expect(select).to_have_value("2")
        assert len(writes)==4
        ctx.close()

