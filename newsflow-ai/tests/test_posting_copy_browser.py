"""Visible UI flow with synthetic content and Fake AI review only."""
from hashlib import sha256
from uuid import uuid4
import re
from playwright.sync_api import expect
from test_model_picker_browser import browser
from test_cloud_workspace_flow import local_server
from test_library_visibility import mixed
from test_posting_copy import VALUE, REFINED
from newsflow.db.models import ImagePost
from newsflow.publishing.posting_copy import PostingCopy,Suggestion

def test_copy_review_apply_and_image_platform_filter(app,browser,monkeypatch,tmp_path):
    ids,_=mixed(app)
    with app.state.sessions.begin() as s:
        post=s.get(ImagePost,int(ids[2].split(':')[1]));raw=b'SYNTHETIC IMAGE ONLY'
        post.filename='image-'+uuid4().hex+'.jpg';post.sha256=sha256(raw).hexdigest()
        app.state.image_posts.outputs.mkdir(parents=True,exist_ok=True)
        (app.state.image_posts.outputs/post.filename).write_bytes(raw)
    class AI:
        calls=[]
        def generate(self,instruction,payload,schema,options,**kwargs):
            self.calls.append((payload,kwargs))
            return Suggestion(**REFINED,notes=['합성 API 검토'])
    ai=AI();app.state.posting_copy=PostingCopy(app.state,ai=ai)
    monkeypatch.setattr('newsflow.publishing.posting_copy.APIBudgetService.posting_copy_readiness',lambda *a,**k:{'ready':True})
    with local_server(app) as origin:
        ctx=browser.new_context(viewport={'width':1366,'height':768})
        ctx.route('**/*',lambda r:r.continue_() if r.request.url.startswith(origin+'/') else r.abort())
        ctx.route('**/api/meta/status',lambda r:r.fulfill(json={'accounts':[{'id':uuid4().hex,'label':'합성 계정','instagramReady':True,'instagramName':'test','facebookReady':True}],'publications':[],'executionReady':True}))
        page=ctx.new_page();posts=[]
        page.on('request',lambda r:posts.append(r.url) if r.method=='POST' else None)
        page.goto(origin+'/studio/publishing')
        candidates=page.locator('.mg-publish-list');candidates.get_by_role('button').filter(has_text='합성 게시물').click()
        platforms=page.locator('.mg-publish-platforms')
        expect(platforms.get_by_role('radio')).to_have_count(4)
        expect(platforms.get_by_role('radio',name='YouTube Shorts 게시 대상')).to_be_disabled()
        expect(platforms.get_by_role('radio',name='TikTok 게시 대상')).to_be_disabled()
        page.get_by_label('게시 제목',exact=True).fill('합성 게시 제목')
        page.get_by_label('게시 설명',exact=True).fill('저장할 설명')
        expect(page.get_by_role('button',name='문구 형식 검사',exact=True)).to_have_count(0)
        editor=page.locator('.mg-publish-editor')
        right=page.locator('.mg-publish-right')
        expect(editor.get_by_role('checkbox',name='콘텐츠·권리·출처 검토 완료')).to_have_count(0)
        reviewed=right.get_by_role('checkbox',name='게시 계정·문구·권리 확인')
        expect(reviewed).to_be_visible()
        prepare=right.get_by_role('button',name='대상별 게시 준비 저장')
        expect(prepare).to_be_disabled()
        platforms.get_by_role('radio',name='Facebook 페이지 게시 대상').check()
        platforms.get_by_role('radio',name='Instagram 피드 게시 대상').check()
        expect(platforms.get_by_role('radio',name='Facebook 페이지 게시 대상')).not_to_be_checked()
        reviewed.check()
        expect(prepare).to_be_enabled()
        page.get_by_label('게시 설명',exact=True).fill('수정된 설명')
        expect(reviewed).not_to_be_checked()
        expect(prepare).to_be_disabled()
        page.get_by_role('button',name='저장',exact=True).click()
        expect(page.get_by_role('status').filter(has_text='게시 문구를 저장했습니다.')).to_be_visible()
        page.get_by_role('button',name='AI 문구 다듬기',exact=True).click()
        dialog=page.get_by_role('dialog',name='AI 게시 문구 검토',exact=True)
        dialog.get_by_role('button',name='취소',exact=True).click();assert not ai.calls
        page.get_by_role('button',name='AI 문구 다듬기',exact=True).click()
        dialog.get_by_role('button',name='검토 요청 · 유료',exact=True).click()
        expect(page.locator('.mg-copy-suggestion')).to_contain_text(REFINED['title'])
        expect(page.get_by_label('게시 제목',exact=True)).to_have_value('합성 게시 제목')
        assert len(ai.calls)==1
        page.screenshot(path=str(tmp_path/'posting-copy-suggestion.png'),full_page=True)
        page.get_by_role('button',name='수정안 적용·저장',exact=True).click()
        expect(page.get_by_label('게시 제목',exact=True)).to_have_value(REFINED['title'])
        expect(page.get_by_label('게시 설명',exact=True)).to_have_value(REFINED['description'])
        expect(page.get_by_label('게시 해시태그',exact=True)).to_have_value(' '.join(REFINED['hashtags']))
        page.reload()
        candidates.get_by_role('button').filter(has_text='합성 게시물').click()
        expect(page.get_by_label('게시 제목',exact=True)).to_have_value(REFINED['title'])
        for width,height in [(1366,768),(1920,1080)]:
            page.set_viewport_size({'width':width,'height':height})
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            page.screenshot(path=str(tmp_path/f'posting-copy-{width}.png'),full_page=True)
        candidates.get_by_role('button').filter(has_text='합성 뉴스 영상').click()
        expect(platforms.get_by_role('radio')).to_have_count(4)
        expect(platforms.get_by_role('radio',name='Instagram Reels 검토 대상')).to_be_visible()
        platforms.get_by_role('radio',name='YouTube Shorts 검토 대상').check()
        candidates.get_by_role('button').filter(has_text='합성 게시물').click()
        expect(platforms.get_by_role('radio')).to_have_count(4)
        expect(platforms.get_by_role('radio',name='Instagram 피드 게시 대상')).not_to_be_checked()
        expect(page.get_by_role('button',name='저장',exact=True)).to_be_enabled()
        pending=[]
        page.route('**/api/studio/publishing/copy/save',lambda r:pending.append(r))
        page.get_by_role('button',name='저장',exact=True).click()
        page.wait_for_timeout(100)
        assert len(pending)==1
        page.get_by_label('게시 제목',exact=True).fill('저장 요청 뒤 입력한 제목')
        pending[0].fulfill(json={'revision':3,'copy':{**VALUE,'title':'검토한 게시 제목'},'approval':False})
        expect(page.get_by_role('status').filter(has_text='이후 입력한 변경 내용은 아직 저장하지 않았습니다.')).to_be_visible()
        expect(page.get_by_label('게시 제목',exact=True)).to_have_value('저장 요청 뒤 입력한 제목')
        # Choosing the fixture news video can separately prepare its local cover.
        paths=[p.removeprefix(origin) for p in posts]
        cover='/api/studio/video-covers/news-'+str(ids[0].split(':')[1])
        assert paths.count(cover)<=1
        assert [p for p in paths if p!=cover]==[
            '/api/studio/publishing/copy/'+name for name in ('save','review','apply','save')]
        assert len(ai.calls)==1
        ctx.close()
