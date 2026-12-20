"""Independent headless browser, synthetic DB/media and Fake Meta only."""
from hashlib import sha256
from pathlib import Path
from time import monotonic, sleep
import pytest
from playwright.sync_api import expect
from test_model_picker_browser import browser
from test_cloud_workspace_flow import local_server
from test_library_visibility import mixed
from test_meta_accounts import Vault, grant, Graph, Delivery, jpeg
from newsflow.db.models import ImagePost
from newsflow.meta.service import MetaConnections, DEFAULTS
from newsflow.meta.publishing import MetaPublishing
from newsflow.meta.media import resolve_content

pytestmark=pytest.mark.usefixtures('synthetic_app_isolation')

@pytest.fixture
def connected(app):
    accounts=MetaConnections(app.state.sessions,app.state.config.data_dir,owner='a'*64,vault=Vault())
    ids=[accounts.accept(grant(),app_id=DEFAULTS['appId']),accounts.accept(grant('102','202'),app_id=DEFAULTS['appId'])]
    publisher=MetaPublishing(accounts,Graph(),lambda key:resolve_content(app.state,key),Delivery())
    app.state.meta_connections=accounts;app.state.meta_publishing=publisher
    return accounts,publisher,ids

def context(browser,origin):
    ctx=browser.new_context(viewport={'width':1366,'height':900})
    ctx.route('**/*',lambda r:r.continue_() if r.request.url.startswith(origin+'/') else r.abort())
    return ctx

@pytest.mark.parametrize("status_delay", [0, 6], ids=["immediate", "delayed-status"])
def test_accounts_metadata_no_external_login_on_open(app,browser,connected,tmp_path,monkeypatch,record_property,status_delay):
    accounts,publisher,ids=connected
    original_status=accounts.status
    reads=[]
    def status():
        reads.append(1)
        if status_delay:
            sleep(status_delay)  # Synthetic latency, not a wait for a passing assertion.
        return original_status()
    monkeypatch.setattr(accounts,'status',status)
    with local_server(app) as origin:
        ctx=context(browser,origin);page=ctx.new_page();calls=[]
        page.on('request',lambda r:calls.append(r.url) if r.method=='POST' else None)
        started=monotonic()
        # The page load event does not imply that the asynchronous account GET completed.
        with page.expect_response(lambda response: response.url==origin+'/api/meta/status'
                and response.request.method=='GET') as received:
            page.goto(origin+'/studio/settings?tab=accounts')
        response=received.value
        record_property('meta_status_http',response.status)
        record_property('meta_status_elapsed_ms',round((monotonic()-started)*1000))
        assert response.status==200, f'Meta metadata GET returned HTTP {response.status}'
        assert response.finished() is None
        payload=response.json()
        labels={account['label'] for account in payload.get('accounts',[])}
        record_property('meta_account_count',len(labels))
        assert labels=={'Synthetic 101','Synthetic 102'}, 'Synthetic account metadata mismatch'
        assert 'synthetic-user-' not in response.text() and 'synthetic-page-' not in response.text()
        panel=page.locator('section').filter(has=page.get_by_role('heading',name='Facebook · Instagram 연결',exact=True)).last
        expect(panel.get_by_role('button',name='계정 관리')).to_have_count(2)
        expect(panel.get_by_label('본인 사용자 토큰')).not_to_be_visible()
        expect(panel.get_by_role('button',name='연결 해제')).not_to_be_visible()
        panel.get_by_role('button',name='계정 추가').click()
        expect(panel.get_by_role('button',name='토큰 확인 · 페이지 조회')).to_be_disabled()
        expect(panel.get_by_label('본인 사용자 토큰')).to_have_attribute('type', 'password')
        panel.get_by_role('button',name='취소',exact=True).click()
        panel.get_by_role('button',name='계정 관리').first.click()
        panel.get_by_text('권한 · 만료일',exact=True).first.click()
        expect(panel.get_by_text('페이지 토큰: 만료일 미지정 · 철회 시 무효',exact=True).first).to_be_visible()
        assert reads==[1] and not calls and not publisher.graph.calls
        assert 'synthetic-user-' not in page.content() and 'synthetic-page-' not in page.content()
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        panel.screenshot(path=str(tmp_path/'meta-accounts.png'))
        ctx.close()

def test_empty_facebook_settings_open_first_connection_without_request(app,browser,connected):
    with local_server(app) as origin:
        ctx=context(browser,origin); page=ctx.new_page(); writes=[]
        page.route('**/api/meta/status',lambda r:r.fulfill(json={'accounts':[], 'executionReady':True}))
        page.on('request',lambda r:writes.append(r.url) if r.method=='POST' else None)
        page.goto(origin+'/studio/settings?tab=accounts&platform=facebook')
        panel=page.locator('.meta-account-summary')
        expect(panel.get_by_label('본인 사용자 토큰')).to_be_visible()
        expect(panel.get_by_role('button',name='계정 추가')).to_have_count(0)
        expect(panel.get_by_role('button',name='토큰 확인 · 페이지 조회')).to_be_disabled()
        expect(panel.get_by_text('Instagram 이미지 자동 업로드',exact=False)).to_have_count(0)
        assert not writes
        ctx.close()

def test_selected_account_and_image_publish_use_fake_only(app,browser,connected,tmp_path):
    accounts,publisher,ids=connected
    projects,_=mixed(app)
    with app.state.sessions.begin() as db:
        row=db.get(ImagePost,int(projects[2].split(':')[1]));row.filename='image-'+'a'*32+'.jpg';row.sha256=sha256(jpeg()).hexdigest()
        app.state.image_posts.outputs.mkdir(parents=True,exist_ok=True)
        (app.state.image_posts.outputs/row.filename).write_bytes(jpeg())
    with local_server(app) as origin:
        ctx=context(browser,origin);page=ctx.new_page()
        page.goto(origin+'/studio/publishing')
        page.locator('.mg-publish-list').get_by_role('button').filter(has_text='합성 게시물').click()
        page.get_by_role('radio',name='Facebook 페이지 게시 대상',exact=True).check()
        account=page.get_by_role('combobox',name='게시 계정',exact=True)
        expect(account.get_by_role('option')).to_have_count(3)
        expect(page.get_by_role('textbox',name='게시 제목',exact=True)).to_have_value('합성 게시물')
        account.select_option(label='Synthetic 101')
        expect(account).to_have_value(str(ids[0])+':facebook')
        panel=page.locator('.mg-meta-targets')
        button=panel.get_by_role('button',name='대상별 게시 준비 저장',exact=True)
        expect(button).to_be_disabled()
        panel.get_by_role('checkbox',name='게시 계정·문구·권리 확인',exact=True).check()
        expect(button).to_be_enabled()
        button.click()
        expect(panel.get_by_text('게시 준비',exact=True)).to_be_visible()
        assert len(publisher.list())==1 and not publisher.graph.calls
        page.on('dialog',lambda dialog:dialog.accept())
        panel.get_by_role('button',name='전송 승인 · 게시',exact=True).click()
        expect(panel.get_by_text('결과 확인 필요',exact=True)).to_be_visible()
        panel.get_by_role('button',name='처리 · 게시 결과 확인',exact=True).click()
        expect(panel.get_by_text('게시 완료',exact=True)).to_be_visible()
        assert len([r for r in publisher.graph.calls if r[0]=='POST'])==1
        selected=publisher.list()[0]['connectionId']
        assert selected==ids[0]
        expected=next(a['pageId'] for a in accounts.accounts() if a['id']==selected)
        assert publisher.graph.calls[0][1]==expected+'/photos'
        panel.screenshot(path=str(tmp_path/'meta-publish.png'))
        page.locator('.mg-publish-list').get_by_role('button').filter(has_text='합성 뉴스 영상').click()
        video_target=page.get_by_role('radio',name='Facebook Reels 검토 대상',exact=True)
        expect(video_target).not_to_be_checked()
        video_target.check()
        expect(panel.locator('label').filter(has_text='Facebook 페이지').get_by_role('checkbox').first).not_to_be_checked()
        expect(button).to_be_disabled()
        ctx.close()


def test_direct_token_selection_no_relay_no_token_echo(app,browser,connected):
    from test_meta_direct import DiscoveryGraph, factory
    accounts,publisher,ids=connected
    graph=DiscoveryGraph();accounts.direct_factory=factory(graph)
    with local_server(app) as origin:
        ctx=context(browser,origin);page=ctx.new_page()
        page.goto(origin+'/studio/settings?tab=accounts')
        panel=page.locator('section').filter(has=page.get_by_role('heading',name='Facebook · Instagram 연결',exact=True)).last
        field=panel.get_by_label('본인 사용자 토큰')
        panel.get_by_role('button',name='계정 추가').click()
        field.fill('synthetic-browser-user')
        panel.get_by_role('button',name='토큰 확인 · 페이지 조회',exact=True).click()
        expect(field).not_to_be_visible()
        panel.get_by_role('button',name='Synthetic 101 · Instagram 연결 포함 선택').click()
        expect(panel.get_by_text('계정 확인 완료 · 연결할 페이지를 선택하세요',exact=True)).to_have_count(0)
        assert accounts.credential(ids[0],'instagram')[1]=='201'
        assert 'synthetic-browser-user' not in page.content()
        assert not publisher.graph.calls and all(c[0]=='GET' for c in graph.calls)
        ctx.close()
