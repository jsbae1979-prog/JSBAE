import json
from urllib.parse import parse_qs
from playwright.sync_api import expect
from test_cloud_workspace_flow import local_server
from test_model_picker_browser import browser


def test_story_choice_manual_and_claude_with_independent_overrides(app,browser):
    requests=[]
    projects=[]
    with local_server(app) as origin:
        ctx=browser.new_context(viewport={"width":1280,"height":850})
        ctx.route("**/*",lambda r:r.continue_() if r.request.url.startswith(origin+"/") else r.abort())
        def studio(r):
            if r.request.method=="GET":
                return r.fulfill(json=dict(library=[],models=[dict(id="mock",label="Test")],csrfToken="mock",projects=[]))
            projects.append(json.loads(parse_qs(r.request.post_data)["payload"][0]))
            r.fulfill(status=409,json={"detail":"테스트 종료"})
        ctx.route("**/api/character-studio**",studio)
        def suggest(r):
            request=parse_qs(r.request.post_data)
            requests.append(request)
            if len(requests)==1:
                return r.fulfill(status=409,json={"detail":"이전 요청 확인","review_token":"check"})
            r.fulfill(json={"synopsis":"기차 안에서 우연히 만난 두 친구가 서로의 이름을 묻는다.",
                            "genre":"heartwarming","secondary_genre":"daily","dialogue":True})
        ctx.route("**/api/studio/synopsis",suggest)
        page=ctx.new_page()
        page.goto(origin+"/studio/characters")
        page.set_default_timeout(5000)
        story=page.get_by_role("textbox",name="줄거리",exact=True)
        main=page.get_by_role("combobox",name="주 장르",exact=True)
        sub=page.get_by_role("combobox",name="보조 장르",exact=True)
        speech=page.get_by_role("combobox",name="캐릭터 대사",exact=True)
        captions=page.get_by_role("checkbox",name="발화 자막")
        story.fill("고양이가 말없이 마법의 보물을 찾아 떠난다.")
        expect(main.locator("option:checked")).to_have_text("자동 · 판타지")
        expect(sub.locator("option:checked")).to_have_text("자동 · 모험")
        expect(speech.locator("option:checked")).to_have_text("자동 · OFF")
        expect(captions).to_be_disabled()
        story.fill("친구와 대화하다가 실수로 문을 닫는다.")
        expect(speech.locator("option:checked")).to_have_text("자동 · ON")
        expect(captions).to_be_enabled()
        story.fill("")
        page.get_by_role("button",name="AI 줄거리 생성 · Claude").click()
        assert not requests
        page.get_by_role("button",name="유료 생성 1회").click()
        page.get_by_role("button",name="이전 요청 유지 · 새 줄거리만 생성").click()
        page.get_by_role("button",name="줄거리에 적용").click()
        assert not projects and len(requests)==2
        assert requests[0]["request_id"]==requests[1]["request_id"]
        assert requests[1]["review_token"]==["check"]
        expect(main.locator("option:checked")).to_have_text("자동 · 감동")
        expect(sub.locator("option:checked")).to_have_text("자동 · 일상")
        main.select_option("romance")
        speech.select_option("off")
        sub.select_option("")
        story.fill("기차에서 만난 두 친구가 서로의 이름을 묻는다.")
        expect(main).to_have_value("romance")
        expect(captions).to_be_disabled()
        speech.select_option("auto")
        expect(captions).to_be_enabled()
        speech.select_option("off")
        page.get_by_role("button",name="제작 준비",exact=True).click()
        expect(page.get_by_role("alert").first).to_be_visible()
        assert len(projects)==1 and len(requests)==2
        data=projects[0]
        assert data["genre"]=="romance" and data["secondary_genre"] is None
        assert not data["dialogue_enabled"] and not data["subtitles_enabled"]
        ctx.close()


def test_character_topic_suggest_then_analyze_and_edit(app,browser):
    requests=[]
    projects=[]
    topic="마지막 우산을 서로에게 양보하는 두 친구"
    plot="우산을 서로 건네던 두 친구가 결국 한 우산 아래에서 웃는다."
    with local_server(app) as origin:
        ctx=browser.new_context(viewport={"width":1150,"height":830})
        ctx.route("**/*",lambda r:r.continue_() if r.request.url.startswith(origin+"/") else r.abort())
        def studio(r):
            if r.request.method=="GET":
                return r.fulfill(json=dict(library=[],models=[dict(id="mock",label="Test")],csrfToken="mock",projects=[]))
            projects.append(json.loads(parse_qs(r.request.post_data)["payload"][0]))
            r.fulfill(status=409,json={"detail":"테스트 종료"})
        ctx.route("**/api/character-studio**",studio)
        def suggest(r):
            body=json.loads(parse_qs(r.request.post_data)['brief'][0])
            requests.append(body)
            if body.get('task')=='topic':
                return r.fulfill(json=dict(topic=topic))
            r.fulfill(json=dict(synopsis=plot,genre='heartwarming',secondary_genre='daily',dialogue=False))
        ctx.route("**/api/studio/synopsis",suggest)
        page=ctx.new_page()
        page.set_default_timeout(5000)
        page.goto(origin+"/studio/characters")
        subject=page.get_by_role('textbox',name='주제',exact=True)
        text=page.get_by_role('textbox',name='줄거리',exact=True)
        main=page.get_by_role("combobox",name="주 장르",exact=True)
        sub=page.get_by_role("combobox",name="보조 장르",exact=True)
        expect(main).to_be_visible()
        assert main.bounding_box()['y']==sub.bounding_box()['y']<subject.bounding_box()['y']
        def click(label):
            page.get_by_role('button',name=label,exact=True).click()
        click('AI 주제 추천 · Claude')
        assert not requests
        expect(page.get_by_role("button", name="입력 내용 활용")).to_be_disabled()
        click('유료 생성 1회')
        assert requests[0]['topic_mode']=='fresh'
        expect(page.get_by_text(topic,exact=True)).to_be_visible()
        expect(subject).to_have_value('')
        click('주제에 적용')
        expect(subject).to_have_value(topic)
        expect(text).to_have_value('')
        subject.fill('비 오는 날의 작은 배려')
        click('AI 줄거리 생성 · Claude')
        click('유료 생성 1회')
        click('줄거리에 적용')
        assert requests[1]['topic']=='비 오는 날의 작은 배려' and not requests[1]['idea']
        expect(text).to_have_value(plot)
        expect(page.get_by_role('combobox',name='캐릭터 대사',exact=True).locator('option:checked')).to_have_text('자동 · OFF')
        click('AI 주제 추천 · Claude')
        click('입력 내용 활용')
        click('유료 생성 1회')
        click('주제에 적용')
        assert requests[-1]['idea']==plot and requests[-1]["topic_mode"]=="guided"
        expect(text).to_have_value(plot)
        click('제작 준비')
        expect(page.get_by_role('alert').first).to_be_visible()
        assert projects[0]['topic']==topic and projects[0]['synopsis']==plot and len(requests)==3
        click('AI 주제 추천 · Claude')
        click('유료 생성 1회')
        expect(page.get_by_text(topic,exact=True)).to_be_visible()
        assert requests[-1]['topic_mode']=='fresh' and not {'topic','idea'} & requests[-1].keys()
        expect(text).to_have_value(plot)
        click('닫기')
        expect(text).to_have_value(plot)
        main.select_option("mystery")
        sub.select_option("comedy")
        page.get_by_role("combobox",name="캐릭터 대사",exact=True).select_option("off")
        click('AI 주제 추천 · Claude')
        click('유료 생성 1회')
        click('새 주제 적용 · 줄거리 비우기')
        expect(text).to_have_value('')
        expect(subject).to_have_value(topic)
        click('AI 줄거리 생성 · Claude')
        click('유료 생성 1회')
        click('줄거리에 적용')
        assert requests[-1]['topic']==topic and not requests[-1]['idea']
        for data in requests[-2:]:
            assert data['genre']=='mystery' and data['secondary_genre']=='comedy' and not data['dialogue']
        expect(main).to_have_value('mystery')
        expect(sub).to_have_value('comedy')
        main.select_option('comedy')
        expect(sub).to_have_value('auto')
        assert sub.locator('option[value="comedy"]').count()==0
        ctx.close()
