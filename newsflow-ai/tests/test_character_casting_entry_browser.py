"""Register an owned image and prepare a mixed cast on the normal Studio screen."""
from playwright.sync_api import expect

from test_character_registry_v3 import image, profile
from test_cloud_workspace_flow import local_server
from test_model_picker_browser import browser


def test_departments_belong_only_to_the_chosen_series(app, browser):
    import json
    registry = app.state.character_studio.runtime.registry
    member = registry.save(profile("두리"), registry.images.asset_bytes(image("gold")))
    group = {"series":"직장생활", "name":"기획팀", "cast":{member["id"]:"기획팀 막내"}}
    (registry.root/"series-cast.json").write_text(json.dumps({"version":1,"groups":[group],
        "series_styles":{"부부":"실사풍"}}))
    with local_server(app) as origin, browser.new_context() as ctx:
        ctx.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
        page = ctx.new_page()
        page.goto(origin + "/character")
        page.get_by_text("시리즈 · 이전 작품 설정 불러오기",exact=True).click()
        teams = page.locator(".cw-teams")
        expect(teams).to_have_count(0)
        picker = page.get_by_role("combobox", name="시리즈 선택")
        picker.select_option("부부")
        style=page.get_by_role("combobox",name="그림체",exact=True)
        expect(style).to_be_enabled()
        expect(style.locator("option:checked")).to_have_text("시리즈 기본 · 실사풍")
        style.select_option("수채화")
        expect(page.get_by_text("이번 작품은 시작 이미지부터 영상까지 수채화",exact=False)).to_be_visible()
        style.select_option("자동")
        expect(style.locator("option:checked")).to_have_text("시리즈 기본 · 실사풍")
        picker.select_option("직장생활")
        expect(style.locator("option:checked")).to_have_text("자동")
        expect(page.get_by_role("combobox",name="그림체",exact=True)).to_be_enabled()
        role = teams.get_by_role("button",name="기획팀 막내")
        expect(role).to_have_attribute("aria-pressed","false")
        role.click()
        expect(role).to_have_attribute("aria-pressed","true")
        picker.select_option("")
        expect(teams).to_have_count(0)
        picker.select_option("직장생활")
        expect(role).to_have_attribute("aria-pressed","false")

        picker.select_option("부부")
        style.select_option("2D 애니메이션")
        page.get_by_label("줄거리",exact=True).fill("우산을 함께 쓰고 돌아오는 두 사람.")
        page.get_by_role("button",name="제작 준비",exact=True).click()
        expect(page.get_by_role("heading", name="대본 생성",exact=True)).to_be_visible()
        studio=app.state.character_studio
        saved=studio.read(studio.listing()[0]["id"])["brief"]
        assert saved["series_name"]=="부부" and saved["style"]=="2D 애니메이션"
        assert "Hand-drawn" in saved["render_style"]


def test_visible_upload_random_and_description_survive_preparation(app, browser, monkeypatch):
    studio = app.state.character_studio
    monkeypatch.setattr(studio.runtime, "settings", lambda brief: {})
    extra = studio.runtime.registry.save(profile("별이"), app.state.image_studio.asset_bytes(image("gold")))
    description = "빗방울을 모으는 작은 우산 수리공"
    with local_server(app) as origin, browser.new_context(viewport={"width":1100, "height":800}) as context:
        context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
        page = context.new_page()
        posts = []
        page.on("request", lambda r: posts.append(r.url.removeprefix(origin)) if r.method == "POST" else None)
        page.goto(origin + "/character")
        register = page.get_by_text("내 이미지로 캐릭터 등록", exact=True)
        random = page.get_by_role("radio", name="무작위", exact=True)
        expect(register).to_be_visible()
        expect(random).to_be_visible()
        random.check()
        page.get_by_label("새 캐릭터 설명", exact=True).fill(description)
        register.click()
        page.get_by_label("원본 이미지", exact=True).set_input_files({"name":"cast.png","mimeType":"image/png","buffer":image()})
        page.get_by_label("이름", exact=True).fill("물방울")
        appearance = page.get_by_label("외형 특징 (영어, 선택)", exact=True)
        appearance.fill("파란 우산을 쓴 둥근 여행자")
        page.get_by_role("button", name="캐릭터 등록", exact=True).click()
        expect(page.get_by_text("외형 특징은 영어로 입력하거나 비워 두세요.", exact=False)).to_be_visible()
        appearance.fill("")
        assert not posts
        page.get_by_role("button", name="캐릭터 등록", exact=True).click()
        expect(page.get_by_text("보관함에 저장하고 배역에 추가했습니다.", exact=True)).to_be_visible()
        assert posts == ["/api/studio/characters/library", "/api/studio/characters/profiles/save"]
        opener = page.get_by_role("button", name="출연 캐릭터 자동 캐스팅", exact=True)
        opener.click()
        dialog = page.get_by_role("dialog", name="출연 캐릭터 자동 캐스팅", exact=True)
        expect(dialog).to_be_visible()
        expect(page.get_by_role("checkbox", name="물방울", exact=True)).to_be_checked()
        page.get_by_label("물방울의 배역", exact=True).fill("손님")
        dialog.get_by_role("checkbox", name="별이", exact=True).check()
        dialog.get_by_label("별이의 배역", exact=True).fill("조수")
        page.keyboard.press("Escape")
        expect(opener).to_be_focused()
        page.set_viewport_size({"width":390,"height":844})
        opener.click()
        expect(dialog.get_by_label("별이의 배역", exact=True)).to_have_value("조수")
        assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        dialog.get_by_role("button", name="별이 삭제", exact=True).click()
        expect(dialog.get_by_text("‘별이’ 캐릭터 등록을 삭제할까요?", exact=True)).to_be_visible()
        dialog.get_by_role("button", name="취소", exact=True).click()
        assert not any(url.endswith("/delete") for url in posts)
        dialog.get_by_role("button", name="별이 삭제", exact=True).click()
        studio.runtime.registry.save(profile("별이"), extra["asset"], extra["id"], extra["revision"])
        dialog.get_by_role("button", name="등록 삭제 확인", exact=True).click()
        expect(dialog.get_by_role("alert")).to_be_visible()
        expect(dialog.get_by_role("button", name="등록 삭제 확인", exact=True)).to_be_disabled()
        assert studio.runtime.registry.get(extra["id"])["revision"] == extra["revision"] + 1
        dialog.get_by_role("button", name="취소", exact=True).click()
        expect(dialog.get_by_label("별이의 배역", exact=True)).to_have_value("조수")
        dialog.get_by_role("button", name="별이 삭제", exact=True).click()
        dialog.get_by_role("button", name="등록 삭제 확인", exact=True).click()
        expect(dialog.get_by_text("별이 캐릭터 등록을 삭제했습니다.", exact=True)).to_be_visible()
        expect(dialog.get_by_role("checkbox", name="별이", exact=True)).to_have_count(0)
        assert posts.count("/api/studio/characters/profiles/" + extra["id"] + "/delete") == 2
        expect(dialog.get_by_label("물방울의 배역", exact=True)).to_have_value("손님")
        dialog.get_by_role("button", name="선택 완료", exact=True).click()
        expect(opener).to_be_focused()
        page.get_by_label("줄거리", exact=True).fill("여행자가 비바람 속에서 부러진 우산을 고친다.")
        page.get_by_role("button", name="제작 준비", exact=True).click()
        expect(page.get_by_text("새 캐릭터 설명 · " + description, exact=True)).to_be_visible()
        record = studio.read(studio.listing()[0]["id"])
        member, = studio.runtime.registry.list()
        assert record["brief"]["cast"] == [{"character_id":member["id"], "role":"손님"}]
        assert record["brief"]["casting_mode"] == "random"
        assert record["brief"]["new_character_kind"] == "auto"
        expect(page.get_by_text("새 캐릭터 · 설명에 맞춘 무작위 캐스팅", exact=True)).to_be_visible()
        assert record["brief"]["new_character_description"] == description
        assert record["ledger"] == {}
        page.reload()
        expect(page.get_by_text("새 캐릭터 설명 · " + description, exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="AI 대본 만들기", exact=True)).to_be_disabled()
