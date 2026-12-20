"""Real Windows Studio GUI, disposable project store and in-process fake production work."""
from urllib.parse import urlparse
import json

from playwright.sync_api import expect
from test_cloud_workspace_flow import local_server
from test_model_picker_browser import browser


def test_workspace_creates_casts_persists_and_starts_one_project(app, browser, monkeypatch):
    from newsflow.character.higgsfield_client import MODEL as SEEDANCE
    from newsflow.character.kling import K3
    from newsflow.character.studio_kling45 import K45
    from test_character_episode_automation import image, profile

    studio = app.state.character_studio
    member = studio.runtime.registry.save(profile("연두", "rabbit"), app.state.image_studio.asset_bytes(image("blue")))
    calls = []
    def settings(brief):
        return {"estimate_usd": "0.50"}
    def advance(folder, project, journal):
        calls.append(project["brief"])
        if not project.get("plan"):
            project.update(status="awaiting_script_approval",stage="script_review",plan={
                "cast":[], "scenes":[{"id":"s1","seconds":5,"action":"길잡이가 바람에 날린 지도를 펼친다.","dialogue":[]}]})
            return
        assert project.get("script_approved_at")
        project.update(status="complete", stage="complete", message="테스트 작품 저장 완료",
                       scenes=[{"id":"s1", "status":"approved", "attempt":1,"caption":"완성된 장면", "seconds":5}])
    monkeypatch.setattr(studio.runtime, "settings", settings)
    monkeypatch.setattr(studio.runtime, "advance", advance)
    with local_server(app) as origin:
        context = browser.new_context(viewport={"width":1100,"height":800})
        context.route("**/*",lambda route: route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
        page = context.new_page()
        errors = []
        page.on("pageerror",lambda err: errors.append(str(err)))
        page.goto(origin+"/character")
        expect(page.get_by_role("heading",name="캐릭터 쇼츠 제작실",exact=True)).to_be_visible()
        expect(page.get_by_label("촬영 시작 방식")).to_have_value("image")
        expect(page.get_by_label("촬영 시작 방식").locator("option:checked")).to_have_text("대본과 시작 이미지 확인")
        page.get_by_label("촬영 시작 방식").select_option("script")
        expect(page.get_by_role("radio",name="AI 자동 추천")).to_be_checked()
        page.get_by_label("줄거리",exact=True).fill("소풍에서 바람에 날린 지도를 되찾는 여행자")
        title_option = page.get_by_role("checkbox", name="영상 상단에 제목 고정")
        expect(title_option).to_be_checked()
        title_option.uncheck()
        page.get_by_text("음성·음악·재촬영",exact=True).click()
        music_source = page.get_by_label("배경음악 제작 방식")
        expect(music_source).to_have_value("native")
        model = page.get_by_label("Higgsfield 모델")
        expect(model).to_have_value(K45)
        expect(model.locator("option:checked")).to_contain_text("4.5")
        draft = page.get_by_role("radio", name="480p 시안 검수 후 1080p 제작")
        expect(draft).to_be_checked()
        length = page.get_by_label("영상 길이")
        assert length.locator("option").evaluate_all("items => items.map(el => el.value)") == [
            "", *map(str,range(3,46)), "60", "90", "120", "180"]
        length.select_option("44")
        expect(page.get_by_text("시안 생성 1회 + Claude 검수 통과 시 본편 확정 1회")).to_be_visible()
        expect(page.get_by_text("44초 기준 예상 영상비 $10.824")).to_be_visible()
        length.select_option("30")
        expect(page.get_by_text("30초 기준 예상 영상비 $7.38")).to_be_visible()
        page.get_by_role("radio",name="1080p 바로 제작").check()
        expect(page.get_by_text("30초 기준 예상 영상비 $5.91")).to_be_visible()
        length.select_option("45")
        expect(page.get_by_text("본편 생성 1회 · 별도 확정 없음")).to_be_visible()
        length.select_option("60")
        expect(page.get_by_text("본편 생성 1회 · 별도 확정 없음")).not_to_be_visible()
        expect(page.get_by_text("60초는 2개 클립으로 나눠 촬영합니다.")).to_be_visible()
        page.get_by_role("radio", name="정밀 연출", exact=True).check()
        expect(page.get_by_text("45초를 넘으면 장면별로 나눠 촬영합니다.")).to_be_visible()
        page.get_by_role("radio", name="AI 자율 연출", exact=True).check()
        length.select_option("30")
        model.select_option(K3)
        expect(draft).not_to_be_visible()
        expect(music_source).to_have_value("post")
        expect(music_source.locator('option[value=native]')).to_have_js_property("disabled",True)
        expect(page.get_by_text("선택한 영상 모델에서는 편집할 때 배경음악을 추가합니다.")).to_be_visible()
        expect(model).to_have_value(K3)
        expect(length).to_have_value("30")
        model.select_option(SEEDANCE)
        expect(model.locator("option:checked")).to_contain_text("Seedance 2.0")
        expect(draft).not_to_be_visible()
        expect(music_source).to_have_value("native")
        page.get_by_role("checkbox",name="배경음악",exact=True).uncheck()
        expect(music_source).not_to_be_visible()
        page.get_by_role("checkbox",name="배경음악",exact=True).check()
        expect(music_source).to_have_value("native")
        page.get_by_role("button",name="출연 캐릭터 자동 캐스팅",exact=True).click()
        page.get_by_role("checkbox",name="연두",exact=True).check()
        page.get_by_label("연두의 배역").fill("길잡이")
        page.get_by_role("button",name="선택 완료",exact=True).click()
        page.get_by_role("button",name="제작 준비",exact=True).click()
        expect(page.get_by_role("heading",name="대본 생성",exact=True)).to_be_visible()
        identifier = studio.listing()[0]["id"]
        assert studio.read(identifier)["brief"]["cast"] == [{"character_id":member["id"],"role":"길잡이"}]
        assert studio.read(identifier)["brief"]["top_title_enabled"] is False
        assert studio.read(identifier)["brief"]["music_source"] == "native"
        assert studio.read(identifier)["brief"]["model"] == SEEDANCE
        assert studio.read(identifier)["brief"]["directing_style"] == "auto"
        assert not calls and len(studio.listing()) == 1
        page.reload()
        expect(page.get_by_role("heading",name="대본 생성",exact=True)).to_be_visible()
        expect(page.get_by_text("배경음악 ON · 장면과 함께 생성",exact=False)).to_be_visible()
        expect(page.get_by_text("소풍에서 바람에 날린 지도를 되찾는 여행자",exact=True).last).to_be_visible()
        assert urlparse(page.url).query == "project="+identifier
        start = page.get_by_role("button",name="AI 대본 만들기",exact=True)
        expect(start).to_be_disabled()
        page.get_by_label("이 작품의 총비용 상한 (USD)").fill("1")
        page.get_by_label("Claude 대본 생성 비용",exact=False).check()
        start.click()
        expect(page.get_by_text("길잡이가 바람에 날린 지도를 펼친다.",exact=True)).to_be_visible()
        page.reload()
        shoot=page.get_by_role("button",name="이 대본으로 영상 제작",exact=True)
        expect(shoot).to_be_disabled()
        assert len(calls)==1
        page.get_by_label("대본을 확인했고",exact=False).check()
        shoot.click()
        expect(page.get_by_text("1/1장면 완료")).to_be_visible(timeout=10000)
        assert len(calls) == 2 and calls[0]["music_source"] == "native"
        page.set_viewport_size({"width":390,"height":844})
        assert page.locator(".cw-studio").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        assert not errors
        context.close()


def test_music_source_without_native_music_in_catalog(app, browser, monkeypatch):
    from newsflow.character import studio_film
    models = [item for item in studio_film.capabilities() if not item["native_music"]]
    monkeypatch.setattr(studio_film, "capabilities", lambda: models)
    with local_server(app) as origin, browser.new_context() as context:
        context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
        page = context.new_page()
        page.goto(origin+"/character")
        page.get_by_text("음성·음악·재촬영",exact=True).click()
        source = page.get_by_label("배경음악 제작 방식")
        expect(source).to_have_value("post")
        expect(source.locator('option[value=native]')).to_have_js_property("disabled",True)
        expect(page.get_by_text("선택한 영상 모델에서는 편집할 때 배경음악을 추가합니다.")).to_be_visible()


def test_live_progress_shows_receipts_and_stopped_scene_on_return(app,browser,monkeypatch):
    studio=app.state.character_studio
    ident="c"*32
    project=dict(id=ident,title="실시간 작품",status="running",stage="video",message="",
                 available_actions=[],scenes=[dict(id="S1",status="submitted"),dict(id="S2",status="approved")])
    monkeypatch.setattr(studio,"listing",lambda:[project.copy()])
    monkeypatch.setattr(studio,"view",lambda key:project.copy())
    with local_server(app) as origin:
        context=browser.new_context(viewport={"width":390,"height":844})
        page=context.new_page()
        page.goto(origin+"/studio/create/character")
        panel=page.get_by_role("region",name="영상 제작",exact=True)
        expect(panel.get_by_text("촬영 결과 기다리는 중",exact=True)).to_be_visible()
        expect(panel.get_by_text("1/2장면 완료 · 공급사 접수 1장면")).to_be_visible()
        project.update(status="needs_review",stage="quality",message="화분이 잘 보이지 않습니다.")
        project["scenes"][0]["status"]="review"
        expect(panel.get_by_text("자동 제작이 멈췄습니다.")).to_be_visible(timeout=10000)
        expect(panel.get_by_text("1번 장면 검수 필요",exact=True)).to_be_visible()
        # A halted job now opens its explanation automatically.
        expect(panel.get_by_text("멈춘 이유 보기")).to_be_visible()
        expect(panel.get_by_text(project["message"])).to_be_visible()
        panel.get_by_role("link",name="1번 장면 · 검수 필요").click()
        assert urlparse(page.url).fragment=="cw-scene-S1"
        context.close()


def test_project_script_is_separate_from_scene_captions(app,monkeypatch):
    from newsflow.character.studio_projects import save
    studio=app.state.character_studio
    monkeypatch.setattr(studio.runtime,"settings",lambda brief:{})
    topic="회의 도중 온천 여행을 상상하는 지연"
    project=studio.create({"synopsis":topic})
    ident=project["id"]
    record=studio.read(ident)
    record["plan"]={"cast":[{"id":"lead","name":"지연"}],"scenes":[
        {"id":"S1","place":"회의실","action":"지연이 눈을 감는다.","seconds":6,
         "dialogue":[{"speaker":"lead","kind":"inner_monologue","text":"딱 하루만."}],"caption":"엉뚱한 자막"},
        {"id":"S2","place":"온천","action":"온천물에 발을 담근다.","seconds":4,"dialogue":[],
         "vocal_reactions":[{"speaker":"lead","text":"아—!","kind":"vocal_reaction","emotion":"놀람"}]}]}
    save(studio.folder(ident),record)
    view=studio.view(ident)
    assert view["synopsis"]==topic
    assert view["script_scenes"][0]["dialogue"]==[{"speaker":"지연","kind":"inner_monologue","text":"딱 하루만."}]
    assert view["script_scenes"][1]["action"]=="온천물에 발을 담근다."
    assert view["script_scenes"][1]["dialogue"]==[{"speaker":"지연","text":"아—!","kind":"vocal_reaction","emotion":"놀람"}]
    assert "엉뚱한 자막" not in str(view["script_scenes"])
    assert "script_scenes" not in studio.listing()[0]


def test_automatic_filming_can_be_selected_for_one_new_project(app,browser,monkeypatch):
    from newsflow.character.studio_kling45 import K45
    studio=app.state.character_studio
    monkeypatch.setattr(studio.runtime,"settings",lambda brief:{"model":brief["model"],"kling_mode":brief["kling_mode"]})
    with local_server(app) as origin, browser.new_context() as context:
        context.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
        page=context.new_page()
        page.goto(origin+"/studio/create/character")
        page.get_by_label("줄거리",exact=True).fill("밤 기차를 기다리던 두 사람이 잃어버린 표를 돌려준다.")
        group = page.get_by_role("group",name="연출 스타일",exact=True)
        expect(group.get_by_role("radio")).to_have_count(6)
        for name in ("일반적인 연출","빠르고 역동적인 연출","과장된 슬랩스틱 코미디","잔잔하고 감성적인 연출","시네마틱 영화 연출"):
            radio = group.get_by_role("radio",name=name,exact=True)
            radio.check()
            expect(radio).to_be_checked()
        page.get_by_role("combobox", name="그림체", exact=True).select_option("수채화")
        page.get_by_label("주 장르").select_option("romance")
        page.set_viewport_size({"width":390,"height":844})
        assert group.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        page.set_viewport_size({"width":1240,"height":900})
        page.get_by_label("촬영 시작 방식").select_option("auto")
        page.get_by_label("영상 길이").select_option("44")
        page.get_by_role("radio",name="1080p 바로 제작").check()
        page.get_by_text("음성·음악·재촬영",exact=True).click()
        page.get_by_label("배경음악 제작 방식").select_option("post")
        page.get_by_role("button",name="제작 준비",exact=True).click()
        expect(page.get_by_role("heading",name="제작 승인",exact=True)).to_be_visible()
        expect(page.get_by_role("button",name="자동 제작 시작")).to_be_disabled()
        saved=studio.listing()[0]
        assert studio.read(saved["id"])["brief"]["model"] == K45
        assert studio.read(saved["id"])["brief"]["duration_seconds"] == 44
        assert studio.read(saved["id"])["brief"]["kling_mode"] == "direct"
        assert studio.read(saved["id"])["brief"]["script_review_required"] is False
        assert studio.read(saved["id"])["brief"]["music_source"] == "post"
        assert studio.read(saved["id"])["brief"]["directing_style"] == "cinematic"
        assert studio.read(saved["id"])["brief"]["style"] == "수채화"
        assert studio.read(saved["id"])["brief"]["genre"] == "romance"
        page.reload()
        expect(page.get_by_role("region",name="작품 연출")).to_contain_text("시네마틱 영화 연출")
        expect(page.locator(".cw-production-model")).to_contain_text("1080p 바로 제작")
        expect(page.locator(".cw-saved-settings").get_by_text("전체 자동 제작",exact=True)).to_be_visible()
        expect(page.get_by_role("button",name="자동 제작 시작",exact=True)).to_be_disabled()
        page.get_by_role("button",name="새 작품",exact=True).first.click()
        expect(page.get_by_label("촬영 시작 방식")).to_have_value("image")
        expect(page.get_by_role("radio",name="AI 자동 추천")).to_be_checked()
        expect(page.get_by_role("radio",name="480p 시안 검수 후 1080p 제작")).to_be_checked()
        expect(page.get_by_label("배경음악 제작 방식")).to_have_value("native")
        assert studio.read(saved["id"])["brief"]["music_source"] == "post"


def test_kling_shots_and_paid_requests_are_separate_from_script_scenes(app, browser, monkeypatch):
    from newsflow.character.studio_kling45 import K45

    studio = app.state.character_studio
    project = dict(
        id="d"*32, title="막차", model=K45, kling_mode="draft", single_video=True,
        status="awaiting_script_approval", stage="script_review", available_actions=["approve-script"],
        approved_usd="50", video_generations=0, video_finalizations=0,
        directing_style="auto", resolved_directing_style="dynamic", direction_notes=["동작 전환 시점은 예상입니다."],
        scenes=[dict(id=key, status="planned") for key in ("S1","S2")],
        script_scenes=[
            dict(id="S1", place="대합실", seconds=14, dialogue=[], action="표를 잃어버린다."),
            dict(id="S2", place="승강장", seconds=30, dialogue=[], action="표를 돌려받는다."),
        ],
        shot_timeline=[
            dict(id="A", scene_id="S1", start=0, end=14, action="표가 날아간다.", camera="이동"),
            dict(id="B", scene_id="S2", start=14, end=27.5, action="표를 줍는다.", camera="고정"),
            dict(id="C", scene_id="S2", start=27.5, end=44, action="손을 내민다.", camera="근접 촬영",direction="표를 건넨 뒤 미소 짓는다."),
        ],
    )
    monkeypatch.setattr(studio, "listing", lambda:[project])
    monkeypatch.setattr(studio, "view", lambda key:project)
    calls = []

    def command(key, action, data):
        calls.append((key,action,data))
        return {**project, "available_actions":[], "status":"paused"}

    monkeypatch.setattr(studio, "command", command)
    with local_server(app) as origin, browser.new_context() as context:
        context.route("**/*",lambda r:r.continue_() if r.request.url.startswith(origin+"/") else r.abort())
        page = context.new_page()
        page.goto(origin+"/studio/create/character?project="+project["id"])
        direction = page.get_by_role("region",name="작품 연출")
        expect(direction).to_contain_text("AI 추천 · 빠르고 역동적인 연출")
        expect(direction).to_contain_text("동작 전환 시점은 예상입니다.")
        expect(page.get_by_text("영상 1편 · 대본 2장면 · 3숏")).to_be_visible()
        expect(page.get_by_text("누적 영상 요청 · 생성 0회 · 본편 확정 0회")).to_be_visible()
        expect(page.get_by_role("list", name="영상 진행 상황")).not_to_be_visible()
        timeline = page.get_by_role("region", name="시간대별 숏")
        expect(timeline.get_by_role("listitem")).to_have_count(3)
        last = timeline.get_by_role("listitem").last
        for phrase in ("27.5–44초", "대본 장면 2", "손을 내민다.", "연출 · 표를 건넨 뒤 미소 짓는다.", "카메라 · 근접 촬영"):
            expect(last.get_by_text(phrase, exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="이 대본으로 영상 제작")).to_be_disabled()
        project.update(status="needs_review", stage="quality", available_actions=["regenerate"],
                       scenes=[dict(id="full", status="review", seconds=44, video_phase="final")],
                       video_generations=2, video_finalizations=1)
        page.set_viewport_size({"width":390, "height":844})
        page.reload()
        expect(page.get_by_text("표를 돌려받는다.", exact=True)).to_be_visible()
        expect(page.get_by_text("누적 영상 요청 · 생성 2회 · 본편 확정 1회")).to_be_visible()
        expect(page.get_by_text("1번 장면", exact=False)).not_to_be_visible()
        expect(page.get_by_role("button", name="이 장면 재생성")).not_to_be_visible()
        page.get_by_role("button", name="전체 영상 재생성").click()
        expect(page.get_by_text("특정 숏만 다시 만들 수 없습니다.",exact=False)).to_be_visible()
        submit = page.get_by_role("button", name="전체 영상 다시 만들기")
        expect(submit).to_be_disabled()
        assert page.locator(".cw-studio").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        page.get_by_label("줄거리와 참조 자료 전송").check()
        submit.click()
        expect(submit).not_to_be_visible()
        assert len(calls)==1 and calls[0][1]=="regenerate" and calls[0][2]["scene_id"]=="full"


def test_rejected_board_requires_changed_scene_and_resumes_same_project(app,browser,monkeypatch):
    studio = app.state.character_studio
    identifier = 'a' * 32
    direction = dict(start='회의실 입구', action='문을 연다', end='안쪽을 본다', positions='문 앞')
    project = dict(id=identifier,title='이미지 교정',status='error',stage='storyboard',approved_usd='20',
                   scenes=[dict(id='S1',status='approved'),dict(id='S2',status='planned'),dict(id='S3',status='planned')],
                   available_actions=['resume'],rejected_draft_id=760,rejected_frame='start',
                   revision_scenes=[dict(id=key,**direction) for key in ('S2','S3')])
    monkeypatch.setattr(studio,'listing',lambda:[project])
    monkeypatch.setattr(studio,'view',lambda key:project if key == identifier else None)
    seen = []
    def resume(key,action,data):
        seen.append((key,action,data))
        return {**project,'available_actions':[], 'revision_scenes':[],'status':'paused'}
    monkeypatch.setattr(studio,'command',resume)
    with local_server(app) as origin:
        context = browser.new_context()
        context.route('**/*',lambda route:route.continue_() if route.request.url.startswith(origin+'/') else route.abort())
        page = context.new_page()
        page.goto(origin+'/studio/create/character?project='+identifier)
        consent=page.get_by_label('줄거리와 참조 자료 전송',exact=False)
        submit=page.get_by_role('button',name='이어서 제작')
        consent.check()
        expect(submit).to_be_disabled()
        page.get_by_role('textbox',name='2번 장면 첫 화면',exact=True).fill('닫힌 회의실 문 앞에 멈춘다.')
        expect(consent).not_to_be_checked()
        assert page.get_by_label('1번 장면 첫 화면').count() == 0
        consent.check()
        submit.click()
        expect(submit).not_to_be_visible()
        assert seen==[(identifier,'resume',{'consent':True,'external_references':True,'max_cost_usd':20,
                   'rejected_draft_id':760,'scene_revisions':[{'id':'S2','start':'닫힌 회의실 문 앞에 멈춘다.'}]})]
        context.close()


def test_local_edit_accepts_only_matching_scene_recipe(app,browser,monkeypatch):
    studio=app.state.character_studio
    identifier='b'*32
    base={'scenes':[{'id':'A','segments':[{'start':0,'end':3}]}],'voices':[]}
    revised={'scenes':[{'id':'A','segments':[{'start':0.2,'end':2.8}]}],'voices':[]}
    latest={'scenes':[{'id':'A','segments':[{'file':'s1-t2.mp4','start':0,'end':3}]}],'voices':[]}
    project=dict(id=identifier,title='편집본',status='error',stage='quality',updated_at='v1',top_title_enabled=True,
                 scenes=[{'id':'A','status':'downloaded'}],available_actions=['save-edit'],edit_suggestion=base,
                 latest_edit=latest,latest_edit_unreviewed=['A'])
    monkeypatch.setattr(studio,'listing',lambda:[project])
    monkeypatch.setattr(studio,'view',lambda _:project)
    calls=[]
    def save(key,action,data):
        calls.append((key,action,data))
        return {**project,'available_actions':[],'status':'complete'}
    monkeypatch.setattr(studio,'command',save)
    with local_server(app) as origin:
        context=browser.new_context()
        context.route('**/*',lambda route:route.continue_() if route.request.url.startswith(origin+'/') else route.abort())
        page=context.new_page(); page.goto(origin+'/studio/create/character?project='+identifier)
        recent=page.get_by_label('최근 촬영분으로 편집')
        expect(recent).not_to_be_checked()
        expect(page.get_by_text('최근 촬영분 중 검수 미완료 · 1번 장면')).to_be_visible()
        recent.check()
        expect(page.get_by_text('1개 장면 · 최근 촬영분 · 추가 API 비용 없음')).to_be_visible()
        page.get_by_text('다른 편집안 불러오기').click()
        upload=page.get_by_label('검토할 편집안 파일')
        save_button=page.get_by_role('button',name='검토한 편집본 저장')
        for filename,document in [('invalid.json',{}),('reviewed.json',revised)]:
            upload.set_input_files({'name':filename,'mimeType':'application/json','buffer':json.dumps(document).encode()})
            if filename=='invalid.json': expect(save_button).to_be_disabled()
            else: expect(page.get_by_text('1개 장면 · reviewed.json · 추가 API 비용 없음')).to_be_visible()
        save_button.click();expect(save_button).not_to_be_visible()
        assert calls==[(identifier,'save-edit',{'reviewed':True,'expected_updated_at':'v1','recipe':revised,'top_title_enabled':True})]
        context.close()

def test_narrative_preview_is_optional_and_detail_only(app, browser, monkeypatch):
    from newsflow.character.studio_projects import save
    from test_character_studio_narrative import execute, garden

    studio = app.state.character_studio
    brief, candidate = garden()
    plan, _ = execute(brief, candidate)
    monkeypatch.setattr(studio.runtime, "settings", lambda brief: {})
    # The garden fixture is a detailed scene-by-scene director plan.
    identifier = studio.create({"synopsis": brief["synopsis"], "dialogue_enabled":brief["dialogue_enabled"],
                                "production_mode":"precise"})["id"]
    project = studio.read(identifier)
    project.update(plan=plan, title=plan["title"])
    save(studio.folder(identifier), project)
    assert "story_outline" not in studio.listing()[0]
    with local_server(app) as origin, browser.new_context() as context:
        context.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
        page = context.new_page()
        page.goto(origin + "/studio/create/character?project=" + identifier)
        preview = page.get_by_text("스토리 설계·검토 보기", exact=True)
        expect(preview).to_be_visible()
        ending = page.get_by_text(plan["story"]["ending"], exact=True)
        expect(ending).not_to_be_visible()
        preview.click()
        expect(ending).to_be_visible()
        expect(page.get_by_text("나누는 이웃", exact=True)).to_be_visible()
        expect(page.get_by_text("제작 전 내부 평가 100/100", exact=True)).to_be_visible()
        expect(page.get_by_text("4장면 · 총 30초 · 무대사",exact=True)).to_be_visible()
        expect(page.get_by_text("음향 연출 · Breath before the drop.",exact=True).first).to_be_visible()
        expect(page.get_by_text("2→3번 장면 연속 동작 예정",exact=True)).to_be_visible()
        preview.click()
        expect(ending).not_to_be_visible()


def test_review_previews_stored_audio_and_distinguishes_consent_from_recovery(app,browser,monkeypatch):
    from newsflow.character.studio_projects import save
    studio=app.state.character_studio
    monkeypatch.setattr(studio.runtime,"settings",lambda brief:{"estimate_note":"첫 촬영 영상비 참고액 US$10.41. 이미지와 검수 별도."})
    ident=studio.create({"synopsis":"영사기사가 극장의 종을 울린다.","script_review_required":True})["id"]
    record=studio.read(ident)
    record.update(status="awaiting_script_approval",stage="script_review",title="종이 울리는 밤",plan={
        "cast":[{"id":"k","name":"단이","role":"영사기사"}],
        "scenes":[{"id":"s1","seconds":7,"action":"단이가 종을 울린다.","sound":"종소리와 복도 발걸음",
                   "audio_cue":"대사 직전 짧은 숨","music":"현악기 여운","directed_effect":{"effect_id":"ding","start_seconds":2},
                   "dialogue":[{"speaker":"k","text":"이제 시작해요!","emotion":"설렘","pace":"천천히"}]}],
        "publishing_copy":{"title":"마지막 종소리","description":"도시 극장의 마지막 밤.","hashtags":["#극장","#모험"]}})
    save(studio.folder(ident),record)
    with local_server(app) as origin, browser.new_context() as context:
        context.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
        page=context.new_page();page.goto(origin+"/studio/create/character?project="+ident)
        for phrase in ("단이","영사기사","이제 시작해요!","설렘 · 천천히","효과음 · 2초에 알림음","음악 · 현악기 여운",
                       "환경·행동음 · 종소리와 복도 발걸음","음향 연출 · 대사 직전 짧은 숨","첫 촬영 영상비 참고액 US$10.41. 이미지와 검수 별도."):
            expect(page.get_by_text(phrase,exact=True).first).to_be_visible()
        page.get_by_text("게시 제목·설명·해시태그",exact=True).click()
        for phrase in ("마지막 종소리","도시 극장의 마지막 밤.","#극장 #모험"):
            expect(page.get_by_text(phrase,exact=True)).to_be_visible()
        expect(page.get_by_role("button",name="이 대본으로 영상 제작")).to_be_disabled()
    record["operator_events"]=[{"action":"approve-script"},{"action":"resume"}]
    save(studio.folder(ident),record)
    assert studio.view(ident)["manual_interventions"]==1
