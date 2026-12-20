from pathlib import Path
from urllib.parse import parse_qs
import os
import json
import pytest

from playwright.sync_api import expect
from test_cloud_workspace_flow import local_server
from test_model_picker_browser import browser
from test_news_collection_controls_browser import browser_context


@pytest.mark.parametrize("suffix",[""," (배경 음악은 차분하고 긍정적인 재즈)","\nBGM: 차분하고 긍정적인 재즈"])
def test_theme_caption_edit_and_music_in_image_studio(app,browser,monkeypatch,suffix):
    monkeypatch.setattr('newsflow.studio.resources.studio_dist_root',lambda:Path(os.environ['EDITORIAL_TEST_DIST']))
    # The static mount is chosen when create_app() runs; mount the fixture's bundle explicitly.
    from newsflow.gui.studio_v3 import mount_studio
    app.router.routes[:]=[r for r in app.router.routes if not getattr(r,'path','').startswith('/studio')]
    mount_studio(app)
    with local_server(app) as origin:
        ctx=browser_context(browser,origin)
        page=ctx.new_page(); errors=[]; calls=[]
        page.on('pageerror',lambda err:errors.append(str(err)))
        def module(route):
            data=route.fetch().json(); data['commandsAvailable']=True
            data['catalog']['imageDefaults']=dict(provider='openai',model='gpt-image-1',size='1024x1024',quality='low')
            data['collections']['drafts']=[dict(id=5,status='success',outputId=51,title='기차 여행',prompt='기차 여행'+suffix,
                mediaUrl='/image-studio/5/file',selection=data['catalog']['imageDefaults'])]
            route.fulfill(json=data)
        page.route('**/api/studio/modules/images',module)
        page.route('**/api/image-studio/5/video-ai',lambda r:r.fulfill(json={'id':None,'executionEnabled':True}))
        page.route('**/api/studio/video-models',lambda r:r.fulfill(json={
            'defaults':{'video_model':'mock'},'imageVideoLimitUsd':5,
            'modelsDetailed':[{'id':'mock','audio':{'native':True},'duration_values':[15],'default_resolution':'720p'}]}))
        topic_calls=[]
        def suggest_topic(route):
            topic_calls.append(parse_qs(route.request.post_data))
            if len(topic_calls)==1:
                route.fulfill(status=409,json={'detail':'이전 요청은 재전송하지 않습니다.', 'review_token':'image-only'})
            else:
                route.fulfill(json={'topic':'바닷가 기차가 노을을 지나간다','caption':'오늘은 바다 쪽으로'})
        page.route('**/api/image-studio/topic',suggest_topic)
        def draft(route):
            calls.append(parse_qs(route.request.post_data))
            route.fulfill(status=409,json={'detail':'테스트 종료'})
        page.route('**/image-studio/drafts',draft)
        page.goto(origin+'/studio/images?mode=ai')
        page.get_by_role('button',name='이 이미지로 영상 만들기',exact=True).click()
        stories=[]
        def suggest(route):
            stories.append(parse_qs(route.request.post_data))
            route.fulfill(json={'synopsis':'기차가 언덕을 넘어 바다를 향해 달린다.'})
        page.route('**/api/studio/synopsis',suggest)
        story=page.get_by_role('textbox',name='영상 줄거리',exact=True)
        expect(story).to_have_value('기차 여행')
        music=page.get_by_label('주제에 맞는 배경음악 생성')
        note=page.get_by_role('textbox',name='배경음악 요청',exact=True)
        if suffix:
            expect(note).to_have_value('차분하고 긍정적인 재즈')
            expect(music).to_be_checked()
        else:
            expect(note).to_have_value('')
            expect(music).not_to_be_checked()
        note.fill('느린 피아노와 부드러운 현악기')
        expect(music).to_be_checked()
        page.get_by_role('button',name='AI 줄거리 생성 · Claude').click()
        page.get_by_role('button',name='유료 생성 1회').click()
        apply=page.get_by_role('button',name='줄거리에 적용')
        expect(apply).to_be_visible()
        assert len(stories)==1 and not calls
        expect(story).to_have_value('기차 여행')
        apply.click()
        expect(story).to_have_value('기차가 언덕을 넘어 바다를 향해 달린다.')
        assert json.loads(stories[0]['brief'][0])['image_topic']=='기차 여행'
        expect(note).to_have_value('느린 피아노와 부드러운 현악기')
        def record_video(route):
            if route.request.method=='POST':
                calls.append(parse_qs(route.request.post_data))
                route.fulfill(status=409,json={'detail':'테스트 종료'})
            else:route.fulfill(json={'id':None,'executionEnabled':True})
        page.route('**/api/image-studio/5/video-ai',record_video)
        page.get_by_role('button',name='AI 영상 만들기',exact=True).click()
        expect(page.get_by_role('alert').first).to_be_visible()
        assert calls[-1]['background_music']==['true']
        assert calls[-1]['music_prompt']==['느린 피아노와 부드러운 현악기']
        assert calls[-1]['prompt']==['기차가 언덕을 넘어 바다를 향해 달린다.']
        music.uncheck()
        expect(note).to_have_value('느린 피아노와 부드러운 현악기')
        page.get_by_role('button',name='이미지 전송 · 견적만 확인',exact=True).click()
        expect(page.get_by_role('alert').first).to_be_visible()
        assert calls[-1]['background_music']==['false'] and 'music_prompt' not in calls[-1]
        assert calls[-1]['request_id'] != calls[-2]['request_id']
        music.check()
        sends=[]
        page.route('**/api/image-studio/5/video-ai',lambda route:route.fulfill(json={'id':'example','state':'script_review'}))
        page.route('**/character/example/prepare',lambda route:route.fulfill(json={}))
        page.route('**/api/image-studio/5/video-ai/example',lambda route:route.fulfill(json={'id':'example','state':'quoted','quote':'1.6','quoteHash':'hash'}))
        def sent(route):
            sends.append(route.request.url)
            route.fulfill(json={})
        page.route('**/character/example/submit',sent)
        page.get_by_role('button',name='이미지 전송 · 견적만 확인',exact=True).click()
        expect(page.get_by_role('button',name='견적 확인 · AI 영상 생성',exact=True)).to_be_visible()
        assert not sends
        page.get_by_role('button',name='새로 만들기',exact=True).click()
        page.get_by_role('button',name='AI 주제 무작위 · Claude',exact=True).click()
        expect(page.get_by_text('이전 요청은 재전송하지 않습니다.',exact=True)).to_be_visible()
        assert len(topic_calls)==1
        page.get_by_role('button',name='확인 · 주제 1개 생성',exact=True).click()
        expect(page.get_by_label('이미지 프롬프트',exact=True)).to_have_value('바닷가 기차가 노을을 지나간다')
        assert len(topic_calls)==2 and topic_calls[0]['request_id']==topic_calls[1]['request_id']
        assert topic_calls[1]['review_token']==['image-only']
        caption=page.get_by_label('이미지에 넣을 짧은 문구',exact=True)
        expect(caption).to_have_value('오늘은 바다 쪽으로')
        caption.fill('바다로 가는 길')
        page.get_by_role('button',name='이미지 만들기',exact=True).click()
        expect(page.get_by_role('alert').first).to_be_visible()
        assert '이미지에 넣을 문구(원문 유지): 바다로 가는 길' in calls[-1]['prompt'][0]
        assert not errors
        ctx.close()

