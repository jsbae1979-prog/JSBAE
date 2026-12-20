"""Posting text tests use synthetic content/Fake authoring, never external services."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4
import json
import pytest
from sqlalchemy import select
from newsflow.db.models import AppSetting,IntelligenceRun
from newsflow.publishing.posting_copy import PostingCopy,Suggestion,Copy,digest,platforms_for
from newsflow.publishing.service import PublishingError
from conftest import csrf
from test_single_workspace import video_fixture
from test_library_visibility import post

VALUE={'title':'합성 제목','description':'합성 설명','hashtags':['#합성']}
REFINED={'title':'검토된 제목 🎬','description':'콘텐츠에 맞춰 다듬은 설명 ✨','hashtags':['#테스트','#검토']}

def test_suggestion_emoji_preserves_existing_text_and_limits():
    from newsflow.publishing.posting_copy import _include_emoji
    result={**VALUE,'title':'한 곡만 더','description':'두 사람의 춤'}
    _include_emoji(result,'character')
    assert result=={**VALUE,'title':'한 곡만 더 🎵','description':'두 사람의 춤 🎶'}
    for item in (result,REFINED,{**VALUE,'title':'가'*98,'description':'나'*1499},
                 {**VALUE,'title':'가족 👨‍👩‍👧','description':'오늘의 기록 ❤️'}):
        before=deepcopy(item)
        _include_emoji(item,'character')
        assert item==before

@pytest.fixture
def copy_service(app):
    class AI:
        calls=[]
        fail=False
        def generate(self,instruction,payload,schema,options,**kwargs):
            self.calls.append((deepcopy(payload),kwargs))
            if self.fail:raise TimeoutError()
            assert 'emoji' in instruction
            return Suggestion(title='검토된 제목',description='콘텐츠에 맞춰 다듬은 설명',
                              hashtags=REFINED['hashtags'],notes=['실제 영상과 내용 일치 여부를 확인하세요.'])
    ai=AI();source={'id':'character:'+'a'*32,'kind':'character','title':'합성 제목','content':{'topic':'합성 주제','story':{}}}
    svc=PostingCopy(app.state,ai=ai,source=lambda i:{**deepcopy(source),'id':i})
    app.state.posting_copy=svc
    return svc,ai,source

def test_explicit_review_apply_and_idempotence(copy_service,app,client):
    svc,ai,source=copy_service;identifier=source['id'];h=digest(source);token=uuid4().hex
    initial=svc.view(identifier)
    result=svc.review(identifier,h,0,VALUE,'claude_api',token,True)
    assert svc.review(identifier,h,0,VALUE,'claude_api',token,True)==result and len(ai.calls)==1
    assert svc.view(identifier)['copy']==initial['copy'] and svc.view(identifier)['revision']==0
    data={'csrf_token':csrf(client),'project_id':identifier,'source_hash':h,'revision':'0','review_id':str(result['id'])}
    response=client.post('/api/studio/publishing/copy/apply',data=data)
    assert response.status_code==200,response.text
    assert response.json()['copy']==REFINED and response.json()['approval'] is False
    assert svc.view(identifier)['copy']==REFINED
    assert client.post('/api/studio/publishing/copy/apply',data=data).status_code==409
    assert len(ai.calls)==1

def test_consent_different_content_and_unknown_not_replayed(copy_service):
    svc,ai,source=copy_service;identifier=source['id'];h=digest(source);token=uuid4().hex
    initial=svc.view(identifier)
    with pytest.raises(PublishingError):svc.review(identifier,h,0,VALUE,'claude_api',token,False)
    assert not ai.calls
    ai.fail=True
    with pytest.raises(PublishingError):svc.review(identifier,h,0,VALUE,'claude_api',token,True)
    with pytest.raises(PublishingError):svc.review(identifier,h,0,VALUE,'claude_api',token,True)
    with pytest.raises(PublishingError):svc.review(identifier,h,0,{**VALUE,'title':'다른 제목'},'claude_api',token,True)
    assert len(ai.calls)==1 and svc.view(identifier)['copy']==initial['copy'] and svc.view(identifier)['revision']==0


@pytest.mark.parametrize("platform",["youtube","instagram"])
def test_observed_hashtags_in_review_and_no_second_lookup(copy_service,monkeypatch,platform):
    from newsflow.publishing import hashtag_research
    calls=[]
    def posts(state,topic):
        calls.append(topic)
        return [("1","#검토 #fyp #합성"),("1","#검토 #합성"),("2","#검토 #뉴스"),("3","#검토 #fyp")]
    monkeypatch.setattr(hashtag_research,"_"+platform,posts)
    svc,ai,source=copy_service
    args=(source["id"],digest(source),0,VALUE,"claude_api",uuid4().hex,True,platform)
    result=svc.review(*args)
    assert ai.calls[0][0]["observed_hashtags"]==["#검토"]
    assert "#검토" in result["suggestion"]["notes"][0]
    assert svc.review(*args)==result and calls==["합성"] and len(ai.calls)==1


def test_instagram_without_permission_credits_youtube_evidence(copy_service,monkeypatch):
    from newsflow.publishing import hashtag_research
    def blocked(*args):
        raise PermissionError()
    monkeypatch.setattr(hashtag_research,"_instagram",blocked)
    monkeypatch.setattr(hashtag_research,"_youtube",lambda *args:[("a","#검토"),("b","#검토")])
    svc,ai,source=copy_service
    result=svc.review(source["id"],digest(source),0,VALUE,"claude_api",uuid4().hex,True,"instagram")
    payload=ai.calls[0][0]
    assert payload["platform"]=="instagram" and payload["hashtag_source"]=="youtube"
    assert result["suggestion"]["notes"][0].startswith("YouTube")

def test_source_and_revision_protect_edits(copy_service):
    svc,ai,source=copy_service;identifier=source['id'];h=digest(source)
    svc.save(identifier,h,0,VALUE)
    with pytest.raises(PublishingError):svc.save(identifier,h,0,VALUE)
    source['content']['topic']='바뀐 주제'
    with pytest.raises(PublishingError):svc.save(identifier,h,1,VALUE)
    assert svc.view(identifier)['copy']==VALUE and not ai.calls

@pytest.mark.parametrize('value',[{**VALUE,'title':' '},{**VALUE,'title':'x'*101},{**VALUE,'hashtags':['not-a-tag']},{**VALUE,'hashtags':['#Same','#same']}])
def test_bad_copy_rejected(value):
    with pytest.raises(ValueError):Copy.model_validate(value)

@pytest.mark.parametrize('patch',[{'description':'  '},{'hashtags':[]}])
def test_ai_suggestion_requires_all_three_fields(patch):
    with pytest.raises(ValueError):Suggestion.model_validate({**REFINED,**patch,'notes':[]})

def test_real_selected_source_removed_or_missing_stays_unavailable(app,client):
    row=video_fixture(app,'합성 뉴스 제목');identifier='news:'+str(row['id'])
    svc=PostingCopy(app.state);source=svc.source(identifier)
    assert source['kind']=='news' and source['content']['title']=='합성 뉴스 제목'
    assert platforms_for(source)==['youtube','instagram','tiktok','facebook']
    assert platforms_for({'kind':'image'})==['instagram']
    assert post(client,'remove',[identifier]).status_code==200
    with pytest.raises(PublishingError):svc.source(identifier)

def test_http_csrf_and_wrong_review_target(copy_service,client):
    svc,ai,source=copy_service;identifier=source['id'];h=digest(source)
    body={'csrf_token':csrf(client),'project_id':identifier,'source_hash':h,'revision':'0','copy':json.dumps(VALUE)}
    assert client.post('/api/studio/publishing/copy/save',data={**body,'csrf_token':'bad'}).status_code==403
    assert client.post('/api/studio/publishing/copy/save',data=body).status_code==200
    result=svc.review(identifier,h,1,VALUE,'claude_api',uuid4().hex,True)
    wrong={**body,'csrf_token':csrf(client),'revision':'1','project_id':'character:'+'b'*32,'review_id':str(result['id'])}
    assert client.post('/api/studio/publishing/copy/apply',data=wrong).status_code==409
    assert len(ai.calls)==1


def test_news_copy_survives_large_analysis_records_and_keeps_edits(app,client):
    from newsflow.db.models import RenderJob,VideoProject
    row=video_fixture(app,'성수동 새해 계획 체험')
    identifier='news:'+str(row['id'])
    with app.state.sessions.begin() as s:
        video=s.get(VideoProject,s.get(RenderJob,row['id']).project_id)
        video.snapshot={**video.snapshot,'summary':'성수동에서 실천 계획을 짜 보는 체험입니다.'}
        video.sources={**video.sources,'analysis_result':{'notes':'x'*30000}}
    response=client.get('/api/studio/publishing/copy',params={'project_id':identifier})
    assert response.status_code==200,response.text
    result=response.json()
    assert '성수동' in result['copy']['description'] and result['copy']['hashtags']
    svc=PostingCopy(app.state)
    assert 'analysis_result' not in svc.source(identifier)['content']['sources']
    svc.save(identifier,result['sourceHash'],0,VALUE)
    assert svc.view(identifier)['copy']==VALUE


def test_format_validation_never_saves_or_calls_ai(copy_service,client):
    svc,ai,source=copy_service
    body={'csrf_token':csrf(client),'project_id':source['id'],'source_hash':digest(source),'copy':json.dumps(VALUE)}
    route='/api/studio/publishing/copy/validate'
    assert client.post(route,data=body).json()=={'valid':True,'published':False,'approval':False}
    assert svc.view(source['id'])['revision']==0 and not ai.calls
    assert client.post(route,data={**body,'copy':json.dumps({**VALUE,'hashtags':['invalid']})}).status_code==422
    assert client.post(route,data={**body,'source_hash':'0'*64}).status_code==409
    assert client.post(route,data={**body,'csrf_token':'bad'}).status_code==403
