from playwright.sync_api import expect

from test_cloud_workspace_flow import local_server
from test_model_picker_browser import browser


def test_edit_caption_text_from_finished_project(app,browser,monkeypatch):
    studio = app.state.character_studio
    key = "a"*32
    project = dict(id=key,title="자막 검토",status="complete",stage="complete",updated_at="v1",
                   caption_version="a"*64,caption_lines=[[.4,1.2,"나비야"]],scenes=[],
                   available_actions=["save-captions"])
    monkeypatch.setattr(studio,"listing",lambda:[project])
    monkeypatch.setattr(studio,"view",lambda _:project)
    calls=[]
    def save(identifier,action,fields):
        calls.append((identifier,action,fields))
        return {**project,"available_actions":[],"message":"수정한 자막으로 새 버전을 저장했습니다."}
    monkeypatch.setattr(studio,"command",save)
    with local_server(app) as origin:
        context=browser.new_context()
        context.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
        page=context.new_page()
        page.goto(origin+"/studio/create/character?project="+key)
        page.get_by_text("자막 문구 수정",exact=True).click()
        button=page.get_by_role("button",name="수정한 자막으로 새 버전 저장")
        expect(button).to_be_disabled()
        page.get_by_label("0.4–1.2초").fill("나비야!")
        button.click()
        expect(button).not_to_be_visible()
        assert calls == [(key,"save-captions",dict(expected_updated_at="v1",expected_sha256="a"*64,
                                                    changes=[dict(index=0,text="나비야!")]))]
        context.close()
