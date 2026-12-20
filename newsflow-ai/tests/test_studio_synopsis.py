import json
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import Mock

from fastapi.testclient import TestClient
from newsflow.db.models import APIRequestReservation, utcnow
from newsflow.intelligence.api_settings import image_topic_consent
from bat_distribution import character_authoring as access


def test_studio_synopsis_windows_scope_and_review(app, monkeypatch):
    from decimal import Decimal
    settings = SimpleNamespace(provider='claude_api', model='claude-sonnet-4-6',
        input_price_per_1m=Decimal(3),output_price_per_1m=Decimal(15),
        search_price_per_1k=Decimal(10),request_limit_usd=Decimal(1))
    monkeypatch.setattr("newsflow.intelligence.api_settings.read_api_settings",lambda *_: settings)
    owner = SimpleNamespace(service=app.state,request=access._REQUEST.get)
    ledger=Mock()
    ledger.reserve_character.return_value=SimpleNamespace(id='test',reserved_usd='0.198')
    adapter=SimpleNamespace()
    calls=[]
    story=dict(synopsis="길을 잃은 작은 별이 등불을 따라 집을 찾는다.",genre="fantasy",
               secondary_genre="adventure",dialogue=False)
    def respond(body, options):
        calls.append(body)
        adapter.last_usage=dict(prompt_tokens=100,completion_tokens=40,search_calls=0)
        return dict(stop_reason='end_turn',content=[dict(type='text',text=json.dumps(story))])
    adapter._post=respond
    app.state.character_authoring=access._Authoring(owner,
        {"claude_api": SimpleNamespace(status=lambda:dict(configured=True))},ledger,{"claude_api":adapter})
    with TestClient(access._Requests(owner,app,app),base_url='http://127.0.0.1') as client:
        client.get("/")
        fields=dict(request_id=uuid4().hex,brief=json.dumps(dict(studio="character",seconds=30)))
        def post():
            return client.post('/api/studio/synopsis', data=fields, headers={'Accept':'application/json'})
        assert post().status_code==403
        fields.update(consent='true')
        assert post().status_code==403
        assert not calls
        fields.update(csrf_token=client.cookies["newsflow_csrf"])
        result=post()
        assert result.status_code==200,result.text
        assert result.json()==story
        assert calls[0]['model']==settings.model and calls[0]['max_tokens']==400
        assert 'dialogue' in calls[0]['output_config']['format']['schema']['properties']
        assert ledger.reserve_character.call_args.kwargs["request_id"]=="synopsis:"+fields["request_id"]
        assert ledger.finish.call_args.kwargs["status"]=="success"
        with app.state.sessions.begin() as session:
            from newsflow.character.request_scope import operation_for
            previous = 'episode:' + uuid4().hex + ':script:1'
            op = operation_for(kind='script', instruction='', payload={}, model=settings.model,request_id=previous)
            session.add(APIRequestReservation(id='episode',request_id=previous,provider='claude_api',
                kind='script',model=settings.model,status='unknown',reserved_usd='0.312000',
                bounds={'character_operation':op},prices={},finished_at=utcnow()))
            session.add(APIRequestReservation(id='past',request_id=uuid4().hex,provider='claude_api',
                kind='script',model=settings.model,status='unknown',reserved_usd='0.237000',
                bounds={},prices={},finished_at=utcnow()))
            take = uuid4().hex + ':s1-t2:qc'
            qc_op = operation_for(kind='analysis', instruction='', payload={}, model=settings.model, request_id=take)
            session.add(APIRequestReservation(id='take',request_id=take,provider='claude_api',
                kind='analysis',model=settings.model,status='unknown',reserved_usd='0.798000',
                bounds={'character_operation':qc_op},prices={},finished_at=utcnow()))
        fields.update(request_id=uuid4().hex,brief=json.dumps(dict(studio="image",image_topic="작은 별")))
        review=post()
        assert review.status_code==409 and '1.347' in review.json()['detail'] and len(calls)==1
        fields.update(review_token=review.json()['review_token'],brief=json.dumps(dict(studio="image",image_topic="새벽 기차")))
        changed=post()
        assert changed.status_code==409 and len(calls)==1
        fields.update(review_token=changed.json()['review_token'])
        story.clear()
        story.update(synopsis="새벽 기차가 산을 돌아 해 뜨는 바닷가에 멈춘다.")
        assert post().json()==story
        assert len(calls)==2 and image_topic_consent.get() is None
        assert "dialogue" not in calls[1]['output_config']['format']['schema']['properties']
        assert "15" in calls[1]['messages'][0]['content']
        fields.update(brief='{"studio":"unknown"}')
        assert post().status_code==422 and len(calls)==2
        fields.update(request_id=uuid4().hex,review_token='',brief=json.dumps(dict(studio='image',task='topic')))
        assert post().status_code==422 and len(calls)==2
        fields.update(brief=json.dumps(dict(studio='character',task='topic',seconds=30)))
        fields['review_token']=post().json()['review_token']
        story.clear()
        story.update(topic='새벽 첫차에 남겨진 편지')
        assert post().json()==story
        assert 'topic' in calls[-1]['output_config']['format']['schema']['properties']
        assert 'synopsis' not in calls[-1]['output_config']['format']['schema']['properties']
        fields.update(brief=json.dumps(dict(studio='character',topic=story['topic'],seconds=30)))
        changed=post()
        assert changed.status_code==409 and len(calls)==3
        fields.update(request_id=uuid4().hex,review_token='')
        fields['review_token']=post().json()['review_token']
        story.clear()
        story.update(synopsis='편지를 주운 기관사가 첫차에서 오래된 친구를 만난다.',genre='daily',
                     secondary_genre=None,dialogue=True)
        assert post().json()==story
        submitted=json.loads(calls[-1]['messages'][0]['content'])
        assert submitted['topic']=='새벽 첫차에 남겨진 편지' and '발상 단서' not in submitted
        assert 'Analyze topic' in calls[-1]['system'] and len(calls)==4

        # Go through the Windows authority, including the existing pending-cost confirmation.
        fields.update(request_id=uuid4().hex,review_token='',brief=json.dumps(dict(studio='character',
            task='topic',topic_mode='fresh',idea='기존 줄거리',topic='기존 주제',seconds=30)))
        fields['review_token']=post().json()['review_token']
        story.clear()
        story.update(first='정전된 도서관에서 범인을 찾는 마술사',second='대회에 대신 출전한 문어',third='달에서 배달을 시작한 펭귄')
        assert post().json()=={'topic':story['first']}
        assert len(calls)==5 and calls[-1]['temperature']==.85
        submitted=json.loads(calls[-1]['messages'][0]['content'])
        assert not {'topic','idea','분야','발상 단서'} & submitted.keys()
        assert len(set(submitted['candidate_genres']))==3 and submitted['recent_topics']==[]
        fields.update(request_id=uuid4().hex,review_token='')
        fields['review_token']=post().json()['review_token']
        assert post().json()['topic'] in (story['second'],story['third'])
        assert len(calls)==6
        assert json.loads(calls[-1]['messages'][0]['content'])['recent_topics']==[story['first']]
        fields.update(request_id=uuid4().hex,review_token='')
        fields['review_token']=post().json()['review_token']
        story.update(second=story['first'],third=story['first']+'!')
        refusal=post()
        assert refusal.status_code==409 and '유사' in refusal.json()['detail'] and len(calls)==7

        # An independent image request needs its own review. No old episode is sent.
        image_fields=dict(request_id=uuid4().hex,csrf_token=fields["csrf_token"],consent='true')
        def image_post():
            return client.post('/api/image-studio/topic',data=image_fields,headers={'Accept':'application/json'})
        review=image_post()
        assert review.status_code==409 and '확인 · 주제 1개 생성' in review.json()['detail']
        assert '1.347' in review.json()['detail'] and len(calls)==7
        image_fields.update(review_token=fields['review_token'])
        assert image_post().status_code==409 and len(calls)==7
        image_fields.update(review_token=review.json()['review_token'])
        story.clear()
        story.update(topic='구름 위 우체국에서 편지를 배달하는 다람쥐',caption='하늘에서 온 편지')
        assert image_post().json()==story and len(calls)==8
        assert ledger.reserve_character.call_args.kwargs["request_id"]=="image-topic:"+image_fields["request_id"]
        with app.state.sessions() as session:
            assert session.get(APIRequestReservation,'episode').status=='unknown'
            assert session.get(APIRequestReservation,'past').status=='unknown'
            assert session.get(APIRequestReservation,'take').status=='unknown'


def test_topic_saved_separately_and_used_for_script_direction(app):
    from newsflow.character.studio_director import director_request_settings
    store=app.state.character_studio
    p=store.create(dict(topic='  오래된   시계 ',synopsis='멈춘 시계를 고치던 두 친구가 서로의 안부를 묻는다.'))
    saved=store.read(p['id'])['brief']
    assert store.view(p['id'])['topic']==saved['topic']=='오래된 시계'
    assert saved['synopsis']==p['synopsis'] and p['title']==saved['topic']
    _,settings=director_request_settings(saved)
    assert settings['topic']==saved['topic']
    saved.pop('topic')
    assert 'topic' not in director_request_settings(saved)[1]


def test_unconfirmed_episode_is_only_reviewable_for_a_different_operation():
    from newsflow.intelligence.api_settings import image_topic_review
    from newsflow.character.request_scope import operation_for
    from decimal import Decimal
    settings=SimpleNamespace(provider='claude_api', model='claude-sonnet-4-6',
        input_price_per_1m=Decimal(3),output_price_per_1m=Decimal(15),
        search_price_per_1k=Decimal(10),request_limit_usd=Decimal(1))
    request_id='episode:'+uuid4().hex+':script:1'
    op=operation_for(kind='script',instruction='',payload={},model=settings.model,request_id=request_id)
    row=APIRequestReservation(id='old',request_id=request_id,provider=settings.provider,
        kind='script',model=settings.model,status='unknown',reserved_usd='0.312000',
        bounds={'character_operation':op},prices={},finished_at=utcnow(),test_only=False)
    new='synopsis:'+uuid4().hex
    assert image_topic_review(None,settings,[row],new)['ids']=={'old'}
    image='image-topic:'+uuid4().hex
    assert image_topic_review(None,settings,[row],image)['ids']=={'old'}
    assert image_topic_review(None,settings,[row],image)['token']!=image_topic_review(None,settings,[row],new)['token']
    import copy
    qc=copy.copy(row)
    qc.request_id=uuid4().hex+':s1-t2:qc'
    qc.kind='analysis'
    qc.id='qc'
    qc.bounds={'character_operation':operation_for(kind='analysis',instruction='',payload={},model=settings.model,request_id=qc.request_id)}
    accepted=image_topic_review(None,settings,[row,qc],new)
    assert accepted['ids']=={'old','qc'} and accepted['token']!=image_topic_review(None,settings,[row],new)['token']
    qc.status='reserved'
    assert not image_topic_review(None,settings,[row,qc],new)
    qc.status='unknown'
    qc.request_id='other-analysis'
    assert not image_topic_review(None,settings,[row,qc],new)
    row.status='reserved'
    assert not image_topic_review(None,settings,[row],new)
    assert not image_topic_review(None,settings,[row],image)
    row.status='unknown'
    op['job_id']=uuid4().hex
    assert not image_topic_review(None,settings,[row],new)
    assert not image_topic_review(None,settings,[row],image)
    row.request_id='synopsis:'+uuid4().hex
    assert not image_topic_review(None,settings,[row],new)
    assert not image_topic_review(None,settings,[row],image)


def test_two_story_choices_one_authorized_windows_request(app, monkeypatch):
    from decimal import Decimal
    settings = SimpleNamespace(provider='claude_api', model='claude-sonnet-4-6',
        input_price_per_1m=Decimal(3),output_price_per_1m=Decimal(15),
        search_price_per_1k=Decimal(10),request_limit_usd=Decimal(1))
    monkeypatch.setattr("newsflow.intelligence.api_settings.read_api_settings",lambda *_: settings)
    owner = SimpleNamespace(service=app.state,request=access._REQUEST.get)
    ledger=Mock()
    ledger.reserve_character.return_value=SimpleNamespace(id='test',reserved_usd='0.198')
    adapter=SimpleNamespace()
    calls=[]
    story=dict(synopsis="길을 잃은 작은 별이 등불을 따라 집을 찾는다.",genre="fantasy",
               secondary_genre="adventure",dialogue=False)
    story=dict(candidates=[dict(story,strength="시작 장면의 반전"),dict(story,synopsis="별이 거울 속에서 또 다른 자신을 보고 웃는다.",strength="거울로 이어지는 결말")],recommended=1)
    def respond(body, options):
        calls.append(body)
        adapter.last_usage=dict(prompt_tokens=100,completion_tokens=40,search_calls=0)
        return dict(stop_reason='end_turn',content=[dict(type='text',text=json.dumps(story))])
    adapter._post=respond
    app.state.character_authoring=access._Authoring(owner,
        {"claude_api": SimpleNamespace(status=lambda:dict(configured=True))},ledger,{"claude_api":adapter})
    with TestClient(access._Requests(owner,app,app),base_url='http://127.0.0.1') as client:
        client.get("/")
        fields=dict(request_id=uuid4().hex,brief=json.dumps(dict(studio="character",seconds=30,compare=True)))
        def post():
            return client.post('/api/studio/synopsis', data=fields, headers={'Accept':'application/json'})
        assert post().status_code==403
        fields.update(consent='true')
        assert post().status_code==403
        assert not calls
        fields.update(csrf_token=client.cookies["newsflow_csrf"])
        result=post()
        assert result.status_code==200,result.text
        assert result.json()==story
        assert calls[0]['model']==settings.model and calls[0]['max_tokens']==400
        assert 'candidates' in calls[0]['output_config']['format']['schema']['properties']
        assert ledger.reserve_character.call_args.kwargs["request_id"]=="synopsis:"+fields["request_id"]
        assert ledger.finish.call_args.kwargs["status"]=="success"
        assert len(calls)==1
