"""Exercise the operating Studio capability with synthetic stores and no network."""
import asyncio
import json
from contextlib import contextmanager
from types import SimpleNamespace
from io import BytesIO
from pathlib import Path
from PIL import Image

import pytest
from newsflow.character.studio_director import direct, director_quote
from newsflow.character.studio_projects import StudioError, save
from newsflow.config import Settings
from newsflow.intelligence.api_settings import FakeAPIBudgetService
from newsflow.intelligence.credentials import AnthropicKeyStore
from newsflow.main import create_app
from newsflow.news.rss_adapter import FakeRSSAdapter
from newsflow.video.ai.keys import VideoAIKeyStore
from bat_distribution import character_authoring
from bat_distribution.character_studio_access import Access, ScopedVideo, _LAUNCH, _TICK
from bat_distribution.studio_image_access import StudioImageAccess
from test_api_settings import configured
from test_character_authoring_v3 import Adapter


def sample():
    return {'title':'다리 이야기','genre':'adventure','cast':[dict(id='frog',name='콩',role='주인공',appearance='A green frog.')],
            'publishing_copy':dict(title='다리 위 개구리의 손짓',description='길을 잃은 친구를 강둑으로 안내하는 개구리의 이야기.',
                                   hashtags=['#개구리','#다리','#모험']),
            'world':dict(setting='bridge',time='day',lighting='sun',visual_style='Watercolour'),
            'story':dict(summary='개구리가 다리 위에서 길을 잃은 친구를 발견하고 강둑으로 안내한다.',
                         hook='물결 너머 작은 손이 보인다.',viewer_question='친구가 강둑에 닿을까?',
                         climax='개구리가 다리에서 손짓한다.',ending='친구가 강둑에서 답한다.',
                         requirements=[dict(source='다리',story_scene_id='bank')],
                         scenes=[dict(id='bank',stage='발견과 해결',purpose='친구에게 안전한 길을 보인다.',
                                 event='친구가 강둑으로 건넌다.',goal='친구 안내',motivation='길을 잃었다.',
                                 emotion='걱정에서 안도로',visual_cue='맞은편에서 돌아오는 손짓')]),
            'story_review':dict(scores=dict(hook=12,clarity=14,progression=11,emotion=9,genre=8,
                                originality=7,payoff=12,feasibility=9),
                                notes=['강둑에서 답하는 손짓으로 해결이 보인다.'],improvements=[],findings=[],
                                script_evidence=dict(opening=dict(clip='s1',quote='On the bridge.'),
                                    choice=dict(clip='s1',quote='Waves to guide a friend.'),
                                    result=dict(clip='s1',quote='A hand waves back from shore.'),
                                    focal_character='frog',handoffs=[])),
            'scenes':[dict(id='s1',story_scene_id='bank',seconds=8,place='bridge',characters=['frog'],transition='cut',
                      staging=dict(action_seconds=4,settle_seconds=2,together=[],cue_trigger=''),
                      start='On the bridge.',action='Waves to guide a friend.',end='A hand waves back from shore.',camera='Close.')]}


def jpeg():
    out=BytesIO()
    Image.new('RGB',(864,1536),'teal').save(out,'JPEG')
    return out.getvalue()


@pytest.fixture
def installed(tmp_path,monkeypatch):
    import socket
    original = socket.socket.connect
    def local(sock,address):
        if address[0] not in ('::1','127.0.0.1'):
            pytest.fail('network requested')
        return original(sock,address)
    monkeypatch.setattr(socket.socket,'connect',local)
    for k in ('NEWSFLOW_HF_KEY','NEWSFLOW_OPENAI_API_KEY','NEWSFLOW_ANTHROPIC_API_KEY','OPENAI_API_KEY'):
        monkeypatch.delenv(k,raising=False)
    profile = tmp_path/'profile'
    app = create_app(Settings(data_dir=profile),FakeRSSAdapter([]),automatic_start=False)
    configured(app.state.sessions)
    from newsflow.intelligence.credentials import FakeCipher
    class Native(FakeCipher):
        def unprotect(self,data,entropy):
            if data == b'synthetic':
                return bytearray(b'sk-synthetic-test-only-1234567890')
            return super().unprotect(data,entropy)
    for name in (AnthropicKeyStore.FILE,VideoAIKeyStore.FILE):
        (profile/name).write_bytes(b'synthetic')
    from newsflow.intelligence.credentials import AIKeyStore
    (profile/AIKeyStore.FILE).write_bytes(b'synthetic')
    called = []
    def generate(prompt,key,**kwargs):
        called.append(('image',kwargs))
        return jpeg(),dict(input_tokens=2,output_tokens=2,total_tokens=4)
    images = StudioImageAccess(app,profile,Native,adapter=SimpleNamespace(generate=generate))
    images.ready = type('Ready',(),{'account_scope':lambda s:'test','standing_limit':lambda s:'10',
                                   '__call__':lambda s,v:{'modelVerified':True}})()
    adapter = Adapter('claude_api',sample())
    author = character_authoring.CharacterAuthoring(app.state.character,profile,Native,
             budget=FakeAPIBudgetService(app.state.sessions),providers={'claude_api':adapter})
    app.state.character._manual_character_execution_enabled = True
    app.state.character._character_authoring_connection = author
    access = Access(app,profile,Native,images)
    access.bind()
    # sample() is the detailed shooting-script contract, including staging and evidence.
    p = access.projects.create({'synopsis':'다리 이야기','duration_seconds':8,'production_mode':'precise'})
    p = access.projects.read(p['id'])
    folder = access.projects.folder(p['id'])
    p.update(status='running',approval={'max_cost_usd':'10','external_references':True})
    save(folder,p)
    try:
        yield access,p,folder,adapter,called
    finally:
        access.projects.close()
        app.state.engine.dispose()


@contextmanager
def active(a,p):
    token = _LAUNCH.set((a,p['id']))
    work = _TICK.set({'owner':a,'id':p['id'],'uploads':set(),'used':set()})
    caller = character_authoring._REQUEST.set({'owner':a.author_owner,'action':'character_studio','studio':a})
    try:
        yield
    finally:
        character_authoring._REQUEST.reset(caller)
        _TICK.reset(work)
        _LAUNCH.reset(token)


def test_whole_script_review_operating_guard_and_cached_resume(installed,monkeypatch):
    from newsflow.character.studio_projects import Journal
    from newsflow.character import studio_script_audit as audit
    a,p,folder,adapter,_=installed
    plan=sample()
    plan['story_review']={'script_evidence':{}}
    p.update(plan=plan,scenes=[dict(id='s1',status='planned')])
    p['brief']['script_review_required']=True
    answer=dict(checks=[dict(clip="s1",wardrobe="일치",props="같은 다리")],edits=[],unresolved="")
    monkeypatch.setattr(audit,'apply',lambda project,response:plan)
    assert p['config']['continuity_audit_version']==1
    adapter.candidate=answer
    runtime=a.projects.runtime
    journal=Journal(folder,p,a.app.state.sessions)
    with active(a,p):
        runtime.advance(folder,p,journal)
        assert p['status']=='awaiting_script_approval'
        runtime.advance(folder,p,journal)
    assert len(adapter.bodies)==1
    assert p['ledger'][audit.KEY]['status']=='received'


def test_wordless_genre_director_uses_operating_guard_and_denies_changed_project_settings(installed):
    from newsflow.character.studio_director import director_request_settings, StudioPlan
    from newsflow.intelligence.provider import Options
    a,p,folder,adapter,_=installed
    p['brief'].update(genre='adventure',secondary_genre='healing',dialogue_enabled=False,topic='강을 건너는 작은 용기',
                      new_character_description='초록 개구리')
    bound=p['config']['director_bound']
    p['ledger']={'director':{'status':'sending','bound_usd':bound,'actual_usd':None}}
    save(folder,p)
    model=p['config']['director']
    request_id=f"episode:{p['id']}:script:1"
    instruction,fields=director_request_settings(p['brief'])
    payload={'synopsis':p['brief']['synopsis'],**fields}
    def check(prompt,body):
        from newsflow.character.studio_director import director_options
        return a.authorizes(prompt,StudioPlan,director_options(model,p['brief']),
                            'claude_api',request_id,'script',body,None,bound)
    with active(a,p):
        assert payload['topic']=='강을 건너는 작은 용기'
        assert not check(instruction,{**payload,'topic':'다른 주제'})
        assert not check(instruction,{**payload,'dialogue_enabled':True})
        assert not check(instruction,{**payload,'staging_version':0})
        assert not check(instruction,{**payload,'related_stories':[{'title':'다른 작품'}]})
        assert not check(instruction,{**payload,'new_character_description':'파란 고양이'})
        assert not check(instruction+' override',payload)
        result=direct(a.projects.runtime.authoring,a.projects.runtime.registry,p['brief'],model=model,
                      request_id=request_id,consent=True,max_reserved_usd=bound)
    assert result['genre']=='adventure' and result['dialogue_enabled'] is False and len(adapter.bodies)==1
    assert result['cast'][0]['new_character_description']=='초록 개구리'


def test_operating_director_repairs_only_archived_scene_field(installed,monkeypatch):
    from newsflow.character.studio_projects import Journal
    class Cipher:
        def protect(self,data,entropy):
            return bytes(b ^ 0x53 for b in data)
        unprotect=protect
    monkeypatch.setattr('newsflow.intelligence.credentials._native_cipher',Cipher)
    a,p,folder,adapter,_=installed
    prior_id=a.projects.create({'synopsis':'다리 이야기','duration_seconds':8,'production_mode':'precise'})['id']
    prior=a.projects.read(prior_id)
    prior.update(status='complete',plan=sample())
    save(a.projects.folder(prior_id),prior)
    adapter.candidate=sample()
    del adapter.candidate['scenes'][0]['end']
    with active(a,p):
        assert not a.projects.runtime.advance(folder,p,Journal(folder,p))
    assert p['director_repair']['state']=='pending'
    first_context = p['brief']['related_stories']
    assert [row['title'] for row in first_context] == [sample()['title']]
    prior['plan']['title'] = '이후에 변경된 이전 작품 제목'
    save(a.projects.folder(prior_id),prior)
    p=a.projects.read(p['id'])
    adapter.candidate={'values':['A hand waves back from shore.']}
    with active(a,p):
        assert not a.projects.runtime.advance(folder,p,Journal(folder,p))
    assert p['stage']=='plan' and p['plan']['scenes'][0]['end']==adapter.candidate['values'][0]
    assert p['config']['continuity_audit_version']==1 and not p.get('continuity_audit')
    assert len(adapter.bodies)==2 and adapter.bodies[-1]['max_tokens']==1600
    assert all(json.loads(body['messages'][0]['content'])['related_stories']==first_context for body in adapter.bodies)
    assert p['plan']['story_review']['originality']['compared'] == 1


def test_only_authenticated_exact_project_routes_can_lend_worker_context(installed):
    a,p,*_ = installed
    seen = []
    async def auth(scope,receive,send):
        seen.append(('auth',_LAUNCH.get()))
    async def normal(scope,receive,send):
        seen.append(('normal',_LAUNCH.get()))
    get = a.wrap(normal,auth)
    for path,method in [('/api/character-studio','GET'),('/api/character-studio/projects','POST'),
                        (f"/api/character-studio/projects/{p['id']}/set-title",'POST'),
                        (f"/api/character-studio/projects/{p['id']}/start",'POST'),
                        (f"/api/character-studio/projects/{p['id']}/invalid",'POST')]:
        asyncio.run(get({'type':'http','method':method,'path':path},None,None))
    assert seen==[('auth',None),('auth',None),('auth',None),('auth',(a,p['id'])),('normal',None)]
    with pytest.raises(StudioError):
        a.project()
    with pytest.raises(StudioError):
        a.video_keys.key()


@pytest.mark.parametrize("manual",[True,False])
def test_collect_restores_original_error_with_only_receipt_reads(installed,monkeypatch,manual):
    a,p,folder,adapter,image_calls=installed
    receipt={'request_id':'sample-receipt','status_url':'https://platform.higgsfield.ai/requests/sample-receipt/status'}
    ledger={'s1-t1:video':dict(status='received',result=receipt,bound_usd='1',actual_usd=None)}
    p.update(status='error',stage='quality',message='기존 검수 오류',ledger=ledger,
             scenes=[dict(id='S1',attempt=1,status='submitted',target='s1-t1.mp4',receipt=receipt)])
    save(folder,p)
    a.projects.poll_seconds=.01
    calls=[]
    def check_only(model,current,target,facts):
        assert current==receipt and target==folder/'s1-t1.mp4'
        limited=a.video(model)
        assert not hasattr(limited,'submit_scene') and not hasattr(limited,'upload_reference')
        with pytest.raises(StudioError):
            with a.key_for('elevenlabs'): pass
        calls.append(current)
        if len(calls)==1: return 'processing'
        target.write_bytes(b'fixture')
        return 'completed'
    monkeypatch.setattr(a.projects.runtime.film,'poll_with_facts',check_only)
    monkeypatch.setattr(a.projects.runtime,'advance',lambda *args: pytest.fail('should not generate'))
    async def auth(scope,receive,send):
        a.projects.command(p['id'],'collect',{})
    async def noauth(*args): pytest.fail('authentication required')
    if manual:
        asyncio.run(a.wrap(noauth,auth)({'type':'http','method':'POST','path':f"/api/character-studio/projects/{p['id']}/collect"},None,None))
        a.projects._futures[p['id']].result(15)
    else:
        with active(a,p):
            with pytest.raises(StudioError):
                a.projects.runtime.collect(folder,p)
            p.update(status='collecting',collection_return=['needs_review',p['message']])
            save(folder,p)
            a.projects._collect_received(folder,p)
            assert _LAUNCH.get()==(a,p['id'])
            save(folder,p)
    saved=a.projects.read(p['id'])
    assert saved['status']==('error' if manual else 'needs_review') and saved['message']=='기존 검수 오류' and saved['ledger']==ledger
    assert saved['scenes'][0]['status']=='downloaded' and len(calls)==2 and not image_calls
    assert 'collect' not in a.projects.view(p['id'])['available_actions']


@pytest.mark.parametrize('prior,allowed', [('completed',True),('running',False),('reserved',False)])
def test_character_studio_keeps_unrelated_completed_trend_receipt(installed, prior, allowed):
    from sqlalchemy import select
    from newsflow.db.models import APIRequestReservation, ProductionSchedule, ScheduledRun, utcnow
    from newsflow.scheduler.content_workflow import authoring_request_id
    from newsflow.character.studio_projects import NotDispatched
    a,p,folder,adapter,_ = installed
    runtime, sessions = a.projects.runtime, a.app.state.sessions
    old = 'a'*32
    with sessions.begin() as session:
        session.add(ProductionSchedule(id='c'*32,name='test',kind='daily',local_time='10:00',weekdays=[],options={}))
        session.flush()
        session.add(ScheduledRun(id=old,schedule_id='c'*32,scheduled_for=utcnow(),job_id=old,
                     options={'content_workflow':{'mode':'trend_shorts','state':'completed'}},
                     status='running' if prior=='running' else 'completed',message=''))
        session.add(APIRequestReservation(id='d'*32,request_id=authoring_request_id(old,'timed_review'),
                     provider='claude_api',model=p['config']['director'],kind='script',
                     status='reserved' if prior=='reserved' else 'unknown', test_only=False,
                     reserved_usd='0.237',estimated_usd=None,finished_at=None if prior=='reserved' else utcnow(),
                     prices={},bounds={},usage={}))
    model = p['config']['director']
    bound = p['config']['director_bound']
    p['ledger']['director'] = {'status':'sending','bound_usd':bound}
    save(folder,p)
    req=f"episode:{p['id']}:script:1"
    with active(a,p):
        operation = lambda: direct(runtime.authoring,runtime.registry,p['brief'],model=model,request_id=req,
                                   consent=True,max_reserved_usd=bound)
        if allowed:
            result, _ = runtime._directed(operation)
            assert result['title'] == sample()['title']
        else:
            with pytest.raises(NotDispatched, match='접수 기록'):
                runtime._directed(operation)
    with sessions() as session:
        receipt = session.get(APIRequestReservation,'d'*32)
        assert receipt.status == ('reserved' if prior=='reserved' else 'unknown')
        assert receipt.reserved_usd == '0.237' and receipt.estimated_usd is None
        current = session.scalar(select(APIRequestReservation).where(APIRequestReservation.request_id==req))
        if allowed:
            assert current.bounds['retained_completed_trend_requests'] == ['d'*32]
        else:
            assert current is None
    assert len(adapter.bodies) == int(allowed)


@pytest.mark.parametrize('restage',[False,True])
def test_directed_and_image_calls_require_project_intent_and_exact_draft(installed,restage):
    a,p,folder,adapter,called = installed
    runtime = a.projects.runtime
    model = p['config']['director']
    bound = p['config']['director_bound']
    p['ledger']['director'] = {'status':'sending','bound_usd':bound}
    save(folder,p)
    req = f"episode:{p['id']}:script:1"
    with active(a,p):
        result = direct(runtime.authoring,runtime.registry,p['brief'],model=model,
                        request_id=req,consent=True,max_reserved_usd=bound)
        assert result['title']==sample()['title'] and len(adapter.bodies)==1
        with pytest.raises((ValueError,StudioError)):
            direct(runtime.authoring,runtime.registry,p['brief'],model=model,
                    request_id=req,consent=True,max_reserved_usd=bound)
    p['plan']=result
    p['ledger']['director'].update(status='received',result=result)
    with active(a,p):
        images = runtime.images(p)
        member=result['cast'][0]
        style=result['world']['visual_style']
        limit=images.portrait_quote(member,style)['reserveUsd']
        key='portrait:'+member['id']
        p['ledger'][key]={'status':'sending','bound_usd':limit}
        def stamp(d):
            p['ledger'][key]['draft_id']=d
            save(folder,p)
        saved=images.portrait(member,style,consent=True,max_reserved_usd=limit,on_draft=stamp)
        assert saved.startswith('studio-') and len(called)==1
        with pytest.raises(StudioError):
            with a.image_scope(p['ledger'][key]['draft_id']):
                pytest.fail('duplicate')
        p['ledger'][key].update(status='received',result=saved)
        p['cast_assets']={member['id']:saved}
        s=result['scenes'][0]
        p['scenes']=[dict(id=s['id'],attempt=1,status='planned',seconds=s['seconds'])]
        key='s1-t1:start'
        if restage:
            from newsflow.character.studio_endpoint import shooting_scene
            p['scenes'][0].update(attempt=2,retake_motion=dict(start='Frog at the bridge rail.',
                action=s['action'],camera='Across the river.',end=s['end']))
            s=shooting_scene(result,s,p['scenes'][0],None)
            key='s1-t2:start'
        limit=images.storyboard_quote(result,s,p['cast_assets'],style)['reserveUsd']
        p['ledger'][key]={'status':'sending','bound_usd':limit}
        board=images.storyboard(result,s,p['cast_assets'],style,consent=True,reference_consent=True,
                                max_reserved_usd=limit,on_draft=stamp)
        assert board and called[-1][1]['reference']==[images.images.asset(saved).read_bytes()]


@pytest.mark.parametrize("target",["portrait:frog","s1-t1:start","s1-t1:end"])
def test_scoped_still_edit_and_recheck_cached_after_restart(installed,target,monkeypatch):
    from newsflow.character.studio_projects import Journal
    from newsflow.character.studio_image_review import checked_asset, review_input, StillBlocked
    from newsflow.character.studio_costs import project_costs
    a,p,folder,adapter,called = installed
    runtime = a.projects.runtime
    images = runtime.images(p)
    def colored(color):
        buff = BytesIO()
        Image.new('RGB',(864,1536),color).save(buff,'JPEG')
        return images.images.asset_bytes(buff.getvalue())
    reference = colored("green")
    original = colored("blue")
    p["plan"] = sample()
    p["scenes"] = [dict(id='s1',attempt=1,status='planned')]
    if target.endswith(":end"):
        p["scenes"][0]["preview_asset"] = colored("gold")
        p["plan"]["scenes"][0]["end_image_needed"] = True
    if not target.startswith("portrait:"):
        p["cast_assets"] = {"frog":reference}
    p["ledger"][target] = dict(status='received',draft_id=791,result=original,bound_usd='0.07')
    p["brief"].update(dialogue_enabled=False,auto_reshoots=1)
    if target.endswith(":start"):
        p["brief"].update(auto_reshoots=0,auto_image_repair=True)
    save(folder,p)
    send = adapter._post
    def respond(body,options):
        adapter.candidate = (dict(still_status='defect',evidence='팔이 겹칩니다.',correction='Separate the two arms.')
                             if not called else dict(still_status='pass',evidence='팔이 두 개입니다.',correction=''))
        return send(body,options)
    monkeypatch.setattr(adapter,'_post',respond)
    def screen(p):
        with active(a,p):
            return checked_asset(runtime,folder,p,Journal(folder,p,a.app.state.sessions),images,target)
    revised = screen(p)
    expected_reviews = 2 if target.startswith("portrait:") else 3
    assert revised != original and len(adapter.bodies)==expected_reviews and len(called)==1
    if expected_reviews==3:
        assert p["ledger"]["still:"+target+":detail"]["result"]["decision"]["still_status"]=="defect"
    assert called[0][1]["reference"][-1]==images.images.asset(original).read_bytes()
    assert p['ledger']['still:fix:'+target]['result']['asset']==revised
    assert p['ledger'][target]['result']==original
    costs = project_costs(p)
    assert costs['categories']['director']['requests']==expected_reviews and costs['categories']['image']['requests']==2
    assert costs['retake_exposure'] > 0
    if not target.startswith("portrait:"):
        uploads = []
        client = ScopedVideo(a,SimpleNamespace(upload_reference=lambda path:uploads.append(path) or "verified"))
        with active(a,p):
            with pytest.raises(StudioError):
                client.upload_reference(images.images.asset(original))
            assert client.upload_reference(images.images.asset(revised)) == "verified"
            assert uploads==[images.images.asset(revised)]
    if target.endswith(":end"):
        assert review_input(p,images,target)[0]["panels"] == ["SAME FRAME DETAIL","CAST 1","OPENING"]
    saved = a.projects.read(p['id'])
    assert screen(saved)==revised
    saved['plan']['world']['visual_style'] = 'watercolor silhouette'
    with pytest.raises(StillBlocked):
        screen(saved)
    assert len(adapter.bodies)==expected_reviews and len(called)==1


@pytest.mark.parametrize("condition",["uncertain","disabled","duplicate","budget","failed_twice","second_duplicate","unknown"])
def test_still_screen_prevents_unapproved_repairs_and_filming(installed,condition):
    from newsflow.character.studio_projects import Journal
    a,p,folder,adapter,called = installed
    p['config'].pop('board_review_version')  # preserve pre-recheck approval and call counts
    p['config'].pop('continuity_audit_version')  # pre-audit saved storyboard
    p['brief'].pop('kling_timeline_version')  # project predates single-video packing
    runtime = a.projects.runtime
    p.update(plan=sample(), scenes=[dict(id='s1',attempt=1,status='planned',seconds=8,voices=[])])
    store = a.app.state.image_studio
    p["cast_assets"] = {"frog":store.asset_bytes(jpeg())}
    p["plan"]["scenes"][0].update(dialogue=[],sound='water',required_props=['leaf'])
    key='s1-t1:start'
    buff=BytesIO()
    Image.new('RGB',(864,1536),'blue').save(buff,'JPEG')
    original = store.asset_bytes(jpeg() if condition=='duplicate' else buff.getvalue())
    p["ledger"][key] = dict(status='received',draft_id=792,result=original,bound_usd='0.01',actual_usd=None)
    adapter.candidate = dict(still_status='defect',evidence='소품이 잘못됐습니다.',correction='Replace the leaf.')
    if condition=='uncertain':
        adapter.candidate = dict(still_status='uncertain',evidence='가려진 소품',correction='')
    if condition=='disabled':
        p['brief']['auto_reshoots']=0
        p['brief']['auto_image_repair']=False
    if condition=='failed_twice':
        # Saved v1 projects only authorized one image repair.
        p['config'].pop('shot_preflight_version',None)
    if condition=='budget':
        p['approval']['max_cost_usd']='0.01'
    if condition=='unknown':
        p['ledger']['still:'+key]=dict(status='sending',bound_usd='0.2')
    save(folder,p)
    with active(a,p):
        if condition in ('budget','unknown'):
            with pytest.raises(StudioError):
                runtime.advance(folder,p,Journal(folder,p))
            assert not adapter.bodies
        else:
            runtime.advance(folder,p,Journal(folder,p))
            assert p['status']=='needs_review',p['message']
            assert len(adapter.bodies)==(2 if condition in ('failed_twice','second_duplicate') else 1)
    assert len(called)==(2 if condition=='second_duplicate' else int(condition in ('duplicate','failed_twice')))
    assert 's1-t1:video' not in p['ledger']
    if p['status']=='needs_review':
        save(folder,p)
        scene = a.projects.view(p['id'])['scenes'][0]
        assert scene['preview_url'].endswith(p['scenes'][0]['inspection_asset'])
        assert scene['quality_message'] and scene['quality_verdict']=='NEEDS_REVIEW'


def test_pause_between_portrait_and_check_then_reuse_without_new_image(installed,monkeypatch):
    from newsflow.character.studio_projects import Journal, PauseRequested
    a,p,folder,adapter,called = installed
    runtime = a.projects.runtime
    p['config'].pop('continuity_audit_version')  # pre-audit saved portrait
    p.update(plan=sample(),scenes=[dict(id='s1',attempt=1,status='planned',seconds=8)])
    save(folder,p)
    original = runtime._image
    def pause(*args):
        asset = original(*args)
        (folder/'pause').touch()
        return asset
    monkeypatch.setattr(runtime,'_image',pause)
    with active(a,p),pytest.raises(PauseRequested):
        runtime.advance(folder,p,Journal(folder,p))
    assert len(called)==1 and not adapter.bodies and not p['cast_assets']
    monkeypatch.setattr(runtime,'_image',original)
    (folder/'pause').unlink()
    saved = a.projects.read(p['id'])
    adapter.candidate = dict(still_status='pass',evidence='표정과 형태 확인',correction='')
    with active(a,saved):
        runtime.advance(folder,saved,Journal(folder,saved))
    assert len(called)==len(adapter.bodies)==1
    assert saved['cast_assets']['frog']==p['ledger']['portrait:frog']['result']


def test_shared_cast_board_checks_exact_derived_reference_before_image_dispatch(installed):
    from io import BytesIO
    from PIL import Image
    from newsflow.character.higgsfield_client import MODEL
    a,p,folder,_,calls=installed
    p["config"]["model"]=MODEL
    plan=sample()
    left=plan["scenes"][0]
    right={**left,"id":"second-shot"}
    plan["scenes"]=[left,right]
    left.update(characters=["A","B"],place="shop")
    right.update(characters=["A","B"],place="shop",transition="cut",cut_type="camera_cut")
    plan["cast"]=[dict(id=key,role=key,name=key,appearance=key) for key in right["characters"]]
    p["plan"]=plan
    images=a.projects.runtime.images(p)
    for key,color in [("A","blue"),("B","green")]:
        stream=BytesIO()
        Image.new("RGB",(256,256),color).save(stream,"PNG")
        p["cast_assets"][key]=images.images.asset_bytes(stream.getvalue())
    known=p["cast_assets"]["A"]
    p["scenes"]=[dict(id=left["id"],attempt=1,preview_asset=known),dict(id=right["id"],attempt=1)]
    p["ledger"]["s1-t1:start"]=dict(status="received",bound_usd="0.1",actual_usd=None,result=known)
    sheet=images.cast_sheet(p,1)
    direction={**right,"_cast_sheet":sheet}
    style=plan["world"]["visual_style"]
    bound=images.storyboard_quote(plan,direction,p["cast_assets"],style)["reserveUsd"]
    key="s2-t1:start"
    p["ledger"][key]=dict(status="sending",bound_usd=bound,actual_usd=None)
    p["scenes"][1].update(board_reference_mode="cast_sheet_v1",board_reference_asset=sheet)
    def stamp(d):
        p["ledger"][key]["draft_id"]=d
        save(folder,p)
    with active(a,p):
        board=images.storyboard(plan,direction,p["cast_assets"],style,consent=True,reference_consent=True,
                                max_reserved_usd=bound,on_draft=stamp)
        assert board and calls[-1][1]["reference"] == [images.images.asset(sheet).read_bytes()]
    p["scenes"][1]["board_reference_asset"]=known
    save(folder,p)
    count=len(calls)
    with active(a,p), pytest.raises(StudioError):
        with a.image_scope(p["ledger"][key]["draft_id"]):
            pytest.fail("edited sheet identifier")
    assert len(calls)==count


def test_quote_and_submit_bind_the_same_project_and_body(installed):
    a,p,folder,_,calls=installed
    from newsflow.character.higgsfield_client import MODEL as SEEDANCE
    p['config']['model']=SEEDANCE
    p['scenes']=[dict(id='a',attempt=1,seconds=4,status='planned')]
    p['ledger']['s1-t1:video']={'status':'sending','bound_usd':'0.25'}
    save(folder,p)
    backend = SimpleNamespace(estimate=lambda body:'0.25',
                    submit_scene=lambda body,key:calls.append(('video',key)) or {'request_id':'test'})
    client=ScopedVideo(a,backend)
    url='https://example.com/synthetic'
    body={'image_url':url,'duration':4,'prompt':'pan'}
    with active(a,p):
        with pytest.raises(StudioError):
            client.estimate(body)
        _TICK.get()['uploads'].add(url)
        assert client.estimate(body)=='0.25'
        with pytest.raises(StudioError):
            client.submit_scene({**body,'prompt':'changed'},p['id']+'-s1-t1')
    with active(a,p):
        _TICK.get()['uploads'].add(url)
        client.estimate(body)
        assert client.submit_scene(body,p['id']+'-s1-t1')['request_id']=='test'
        with pytest.raises(StudioError):
            client.submit_scene(body,p['id']+'-s1-t1')
    assert calls==[('video',p['id']+'-s1-t1')]


def test_draft_and_final_scope_require_review_and_same_clip(installed):
    from newsflow.character.studio_kling45 import K45
    from newsflow.character.compose import digest
    a,p,folder,_,calls=installed
    assert p["config"]["model"] == K45 and p["config"]["kling_mode"] == "draft"
    assert "1.968" in p["config"]["estimate_note"]
    from newsflow.character.studio_single_video import pack
    p["brief"]["duration_seconds"]=5
    p["plan"]=dict(scenes=[dict(id="pilot",seconds=5,action="walk",characters=["hero"],camera="pan")])
    pack(p)
    p["current_scene_id"]="pilot"
    row = dict(id="pilot",attempt=1,seconds=5,status="planned",video_phase="draft")
    p["scenes"]=[row]
    key=p["id"]+"-s1-t1"
    rid="11111111-1111-4111-8111-111111111111"
    returned=dict(request_id=rid,status_url=f"https://api.higgsfield.ai/requests/{rid}/status")
    body=dict(image_url="https://example.com/test",end_image_url="https://example.com/end",
              draft=True,resolution="480p",duration=5,prompt="test")
    draft=p["ledger"]["s1-t1:draft:video"]=dict(status="sending",bound_usd="0.245")
    backend=SimpleNamespace(estimate=lambda b:"0.245",estimate_final=lambda i,s:"0.985",
        submit_scene=lambda b,k:calls.append(k) or returned)
    client=ScopedVideo(a,backend)
    save(folder,p)
    with active(a,p):
        _TICK.get()["uploads"].update([body["image_url"],body["end_image_url"]])
        client.estimate(body)
        client.submit_scene(body,key)
    draft.update(status="received", result=returned)
    clip=folder/"s1-t1-draft.mp4"
    clip.write_bytes(b"preview")
    clip.with_suffix(".receipt.json").write_text(json.dumps(dict(model=K45,request_id=rid,sha256=digest(clip))))
    row.update(status="draft_passed",clip=clip.name,receipt=returned,sha256=digest(clip),
               request=dict(params=body),review={"pass":True},
               approved_draft=dict(receipt=returned,clip=clip.name,sha256=digest(clip),review_key="s1-t1:draft:qc"))
    save(folder,p)
    with active(a,p),pytest.raises(StudioError):
        client.estimate_final(rid,5)
    p["ledger"]["s1-t1:draft:qc"]=dict(status="received",bound_usd="0.1", result={"pass":True})
    save(folder,p)
    with active(a,p):
        assert client.estimate_final(rid,5)=="0.985"
        p["ledger"]["s1-t1:video"]=dict(status="sending",bound_usd="0.985")
        save(folder,p)
        with pytest.raises(StudioError):
            client.submit_scene({"draft_id":rid[::-1]},key+"-final")
        client.submit_scene({"draft_id":rid},key+"-final")
        with pytest.raises(StudioError):
            client.submit_scene({"draft_id":rid},key+"-final")
    assert calls == [key,key+"-final"]


def test_seedance_retake_requires_approved_previous_endpoint_as_first_quoted_reference(installed):
    from hashlib import sha256
    from newsflow.character.higgsfield_client import MODEL as seedance
    a,p,folder,_,_=installed
    p['config']['model']=seedance
    def clip_row(name,content):
        frame=folder/(name+'-end.png')
        frame.write_bytes(content)
        return {'id':name,'attempt':1,'seconds':4,'status':'approved','last_frame':frame.name,
                'last_frame_sha256':sha256(content).hexdigest()}
    first=clip_row('intro',b'first synthetic endpoint')
    previous=clip_row('bridge',b'previous synthetic endpoint')
    p['scenes']=[first,previous,{'id':'destination','attempt':2,'seconds':4,'status':'planned',
                 'reference_previous':True,'reference_previous_sha256':previous['last_frame_sha256'],
                 'correction':'Hold the reel through the last beat.',
                 'request_parent_id':previous['id'],'request_parent_sha256':previous['last_frame_sha256']}]
    p['ledger']['s3-t2:video']={'status':'sending','bound_usd':'0.30'}
    save(folder,p)
    submits=[]
    backend=SimpleNamespace(upload_reference=lambda path:'https://example.com/'+path.name,
                            estimate=lambda body:'0.30',
                            submit_scene=lambda body,key:submits.append((key,body)) or {'request_id':'authorized-retake'})
    client=ScopedVideo(a,backend)
    key=p['id']+'-s3-t2'
    with active(a,p):
        valid=client.upload_reference(folder/previous['last_frame'])
        other=client.upload_reference(folder/first['last_frame'])
        body={'image_urls':[other,valid],'duration':4,'prompt':p['scenes'][2]['correction']}
        assert client.estimate(body)=='0.30'
        with pytest.raises(StudioError):
            client.submit_scene(body,key)
        body={**body,'image_urls':[valid,other]}
        assert client.estimate(body)=='0.30'
        assert client.submit_scene(body,key)=={'request_id':'authorized-retake'}
        with pytest.raises(StudioError):
            client.submit_scene(body,key)
    assert submits==[(key,body)]


def test_only_current_operator_reviewed_board_can_be_uploaded_on_resume(installed):
    from newsflow.character.studio_image_review import review_input, held_board, accept_board
    a,p,folder,_,calls = installed
    images = a.projects.runtime.images(p)
    asset = images.images.asset_bytes(jpeg())
    buf = BytesIO()
    Image.new("RGB",(864,1536),"blue").save(buf,"JPEG")
    p['cast_assets'] = {'frog':images.images.asset_bytes(buf.getvalue())}
    key = 's1-t3:start'
    row = dict(id='s1',attempt=3,status='planned',inspection_asset=asset)
    p.update(plan=sample(),scenes=[row],status='needs_review',stage='storyboard',current_scene_id='s1',
             operator_events=[dict(stage='storyboard')])
    p['config']['image_review_version'] = 1
    p['ledger'][key] = dict(status='received',draft_id=32,result=asset,bound_usd='0.07')
    receipt = dict(asset=asset,signature=review_input(p,images,key)[2],decision=dict(still_status='defect'))
    p['ledger']['still:'+key] = dict(status='received',result=receipt,bound_usd='0.02')
    row['status'] = 'review'
    accept_board(p,dict(reviewed_board=held_board(p),expected_updated_at=p['updated_at']))
    p.update(status='running',stage='video')
    client = ScopedVideo(a,SimpleNamespace(upload_reference=lambda path:calls.append(path) or "ok"))
    def attempt():
        save(folder,p)
        with active(a,p):
            return client.upload_reference(images.images.asset(asset))
    assert attempt() == 'ok'
    for obj,k,value in [(row,'attempt',4),(receipt,'signature','changed'),(p,'operator_events',[]),
                        (row,'accepted_stills',{}),(p,'current_scene_id','s2'),(row,'status','submitted')]:
        old,obj[k] = obj[k],value
        with pytest.raises(StudioError):
            attempt()
        obj[k] = old
    assert len(calls) == 1


def test_external_audio_verdict_binds_original_wave_text_and_receipt(installed):
    from hashlib import sha256
    from newsflow.character.studio_speech_review import SpeechVerdict, SEMANTIC_DIRECTION
    a,p,folder,*_ = installed
    name = 'speech-1-1.wav'
    audio = folder/name
    audio.write_bytes(b'fixture PCM digest')
    checksum = sha256(audio.read_bytes()).hexdigest()
    planned = [{'speaker':'hero','text':'잡아 주세요.'}]
    observed = ['잡아주세요']
    key = 'speech-check:s1-l1:'+checksum[:16]
    p['plan'] = {'scenes':[{'id':'S1','dialogue':planned}]}
    p['voice_cache'] = {name:{'result':{'path':name,'sha256':checksum},
        'review':{'status':'uncertain','evidence':{'semantic_review_eligible':True,'planned':planned,
                                                  'segments':[{'text':observed[0]}]}}}}
    p['ledger'][key] = {'status':'sending','bound_usd':'0.10'}
    save(folder,p)
    def check(text):
        return a.authorizes(SEMANTIC_DIRECTION,SpeechVerdict,
                            SimpleNamespace(model=p['config']['director'],max_tokens=600,timeout=90),
                            'claude_api',p['id']+':'+key,'analysis',{'plan':planned,'observed':text},None,'0.10')
    with active(a,p):
        assert not check(['다른 대사'])
        assert check(observed)
        with pytest.raises(StudioError):
            check(observed)
    audio.write_bytes(b'changed PCM')
    with active(a,p):
        assert not check(observed)


@pytest.mark.parametrize('transition,cut_type',[('continue','continuous'),('cut','match_cut')])
def test_recheck_only_matches_approved_predecessor_and_recorded_hash(installed,transition,cut_type):
    from hashlib import sha256
    from newsflow.character.studio_director import SceneReview, REVIEW_DIRECTION
    a,p,folder,*_ = installed
    endpoint=folder/'last.jpg'
    endpoint.write_bytes(b'new predecessor')
    digest=sha256(endpoint.read_bytes()).hexdigest()
    p['plan']={'scenes':[{'id':'first'},{'id':'next','transition':transition,'cut_type':cut_type}]}
    p['scenes']=[{'id':'first','attempt':2,'status':'approved','last_frame':endpoint.name,'last_frame_sha256':digest},
                 {'id':'next','attempt':1,'status':'downloaded','recheck':True,'recheck_parent_sha256':digest}]
    key='s2-t1:qc:'+digest[:16]
    p['ledger'][key]={'status':'sending','bound_usd':'0.1'}
    def check(k):
        save(folder,p)
        with active(a,p):
            return a.authorizes(REVIEW_DIRECTION,SceneReview,
                SimpleNamespace(model=p['config']['director'],max_tokens=2000),
                'claude_api',p['id']+':'+k,'analysis',{},b'image','0.1')
    assert check(key)
    assert not check('s2-t1:qc') and not check('s2-t1:qc:'+'b'*16)
    for obj,field,value in ((p['scenes'][0],'status','review'),(p['scenes'][0],'id','other'),
                            (p['scenes'][1],'status','planned'),(p['scenes'][1],'recheck',False),
                            (p['scenes'][1],'recheck_parent_sha256',digest[:16]+'b'*48),
                            (p['plan']['scenes'][1],'transition','unrelated')):
        previous=obj[field]
        obj[field]=value
        assert not check(key)
        obj[field]=previous
    p['plan']['scenes'][1].update(transition='cut',cut_type='camera_cut')
    assert not check(key)
    p['plan']['scenes'][1].update(transition=transition,cut_type=cut_type)
    endpoint.write_bytes(b'other ending')
    assert not check(key)


@pytest.mark.parametrize('timeout',[False,True])
def test_authenticated_command_context_reaches_worker_but_cannot_replay_timeout(installed,timeout):
    a,p,folder,adapter,image_calls = installed
    p.update(status='draft')
    p.pop('approval')
    save(folder,p)
    adapter.fail=timeout
    quote=p['config']['director_bound']
    async def authenticated(scope,receive,send):
        a.projects.command(p['id'],'start',dict(consent=True,external_references=True,max_cost_usd=quote))
    async def unexpected(*args):
        pytest.fail('working Studio path required')
    handler=a.wrap(unexpected,authenticated)
    asyncio.run(handler({'type':'http','method':'POST','path':f"/api/character-studio/projects/{p['id']}/start"},None,None))
    a.projects._futures[p['id']].result(timeout=10)
    saved = a.projects.read(p['id'])
    assert len(adapter.bodies)==1 and not image_calls
    if timeout:
        assert saved['ledger']['director']['status']=='sending'
        assert a.projects.view(p['id'])['available_actions']==[]
        with pytest.raises(StudioError):
            a.projects.command(p['id'],'resume',dict(consent=True,external_references=True,max_cost_usd=quote))
    else:
        assert saved['plan']['title']==sample()['title'] and saved['ledger']['director']['status']=='received'


def test_single_45_seconds_audit_preserves_original_beats_and_one_take(installed,monkeypatch):
    from newsflow.character.studio_story_direction import score_weights
    access, _, _, director, images = installed
    store = access.projects
    key = store.create(dict(synopsis='다리 이야기',duration_seconds=45,production_mode='precise',script_review_required=True,
                            dialogue_enabled=False,top_title_enabled=True))['id']
    candidate = sample()
    candidate['story_review']['scores'] = score_weights('auto',45)
    base = candidate['scenes'][0]
    candidate['scenes'] = [dict(base,seconds=10),dict(base,id='s2',seconds=15,action='Run across the bridge.'),
                           dict(base,id='s3',seconds=20,action='Wait by the pier.')]
    director.candidate = candidate
    post = director._post
    def reply(body,options):
        if 'fresh script supervisor' in body.get('system',''):
            director.candidate=dict(checks=[dict(clip=s['id'],wardrobe='같은 옷',props='다리')
                                             for s in candidate['scenes']],edits=[],unresolved='')
        return post(body,options)
    monkeypatch.setattr(director,'_post',reply)
    async def start(*args):
        store.command(key,'start',dict(consent=True,external_references=True,max_cost_usd='15'))
    async def unexpected(*args):
        pytest.fail('expected authenticated project command')
    handler = access.wrap(unexpected,start)
    asyncio.run(handler({'type':'http','method':'POST','path':f'/api/character-studio/projects/{key}/start'},None,None))
    store._futures[key].result(timeout=15)
    detail = store.view(key)
    assert detail['status']=='awaiting_script_approval',detail['message']
    assert detail['single_video'] and len(detail['scenes'])==1 and len(detail['script_scenes'])==3
    assert [shot['end'] for shot in detail['shot_timeline']]==[10,25,45]
    assert not detail['video_generations'] and not detail['video_finalizations'] and not images
    assert store.read(key)['plan']['top_title_enabled'] and not store.read(key)['plan']['subtitles_enabled']


def test_manual_script_review_persists_until_approved_and_reuses_script_and_budget(installed,monkeypatch):
    from decimal import Decimal
    from newsflow.character.studio_projects import StudioProjects

    access, _, _, director, _ = installed
    store = access.projects
    key = store.create({'synopsis':'다리 이야기','duration_seconds':8,'production_mode':'precise','script_review_required':True})['id']
    runtime = store.runtime
    portrait_calls = []
    def portrait(member,style,**kwargs):
        portrait_calls.append(member['id'])
        kwargs['on_draft'](99)
        return access.app.state.image_studio.asset_bytes(jpeg())
    images = SimpleNamespace(portrait_quote=lambda *args:{'reserveUsd':'1'},
                             save_member=runtime.images(store.read(key)).save_member,
                             portrait=portrait,last_receipt={'observed_usd':'1'})
    images.images = access.app.state.image_studio
    from newsflow.character.studio_images import StudioImages
    images._portrait_prompt = StudioImages._portrait_prompt
    monkeypatch.setattr(runtime,'images',lambda project: images)
    filmed = []
    def film(folder,project,journal,images,index,scene,row,parent):
        filmed.append(scene)
        project.update(stage='complete',status='complete')
        return False
    monkeypatch.setattr(runtime,'_scene',film)

    def run(action,budget):
        async def authenticated(scope,receive,send):
            store.command(key,action,dict(consent=True,external_references=True,max_cost_usd=budget))
        async def unexpected(*args):
            pytest.fail('expected authenticated project command')
        handler = access.wrap(unexpected,authenticated)
        asyncio.run(handler({'type':'http','method':'POST','path':f'/api/character-studio/projects/{key}/{action}'},None,None))
        store._futures[key].result(timeout=15)

    with pytest.raises(StudioError):
        run('approve-script','10')
    original_post=director._post
    def second_read(body,options):
        if 'fresh script supervisor' in body.get('system',''):
            director.candidate=dict(checks=[dict(clip='s1',wardrobe='같은 옷',props='다리')],edits=[],unresolved='')
        return original_post(body,options)
    monkeypatch.setattr(director,'_post',second_read)
    run('start','10')
    saved = store.read(key)
    assert saved['status']=='awaiting_script_approval' and saved['stage']=='script_review'
    assert list(saved['ledger'])==['director','continuity-audit'] and len(director.bodies)==2
    assert saved['continuity_audit']['edit_count']==0
    assert not portrait_calls and not filmed
    # Restart with a stale worker status and the reviewed plan already on disk.
    saved['status']='running'
    save(store.folder(key),saved)
    reopened = StudioProjects(access.profile,runtime)
    try:
        detail = reopened.view(key)
        assert detail['available_actions']==['approve-script'] and detail['script_scenes'][0]['id']=='s1'
        assert detail['script_review_required'] and detail['status']=='awaiting_script_approval'
        for action in ('start','resume','regenerate'):
            with pytest.raises(StudioError):
                reopened.command(key,action,dict(consent=True,external_references=True,max_cost_usd='10'))
        with pytest.raises(StudioError):
            reopened.command(key,'approve-script',{'max_cost_usd':'10'})
    finally:
        reopened.close()
    exposure = Decimal(detail['project_exposure_usd'])
    assert exposure > 0
    with pytest.raises(StudioError):
        run('approve-script',str(exposure/2))
    assert 'script_approved_at' not in store.read(key)
    # This total ceiling covers the image alone, but not the director plus the image.
    run('approve-script',str(max(Decimal('1'),exposure+Decimal('.01'))))
    blocked = store.read(key)
    assert blocked['status']=='error' and '남은 한도' in blocked['message']
    assert blocked['script_approved_at'] and not portrait_calls and not filmed
    director.candidate = dict(still_status='pass',evidence='얼굴과 배역 일치',correction='')
    with pytest.raises(StudioError):
        run('approve-script','10')
    run('resume','10')
    finished = store.read(key)
    assert finished['status']=='complete' and finished['plan']==saved['plan']
    assert finished['ledger']['director']==saved['ledger']['director'] and len(director.bodies)==3
    assert finished['ledger']['continuity-audit']==saved['ledger']['continuity-audit']
    assert portrait_calls==['frog'] and filmed==saved['plan']['scenes']
    assert runtime.registry.get(finished['saved_cast']['frog'])['asset']==finished['cast_assets']['frog']


def test_saved_60_second_truncation_resumes_with_exact_larger_quote_and_script_gate(installed):
    from sqlalchemy import select
    from newsflow.db.models import APIRequestReservation
    from newsflow.character.studio_story_direction import score_weights
    access,p,folder,adapter,images = installed
    original = {'status':'invalid_response','actual_usd':None,'bound_usd':'0.312000',
                'response_diagnostic':{'reason':'output_limit','stop_reason':'max_tokens',
                    'usage':{'prompt_tokens':7520,'completion_tokens':8000}}}
    p.update(status='error',ledger={'director':original},message='출력 한도')
    p['config'].pop('continuity_audit_version')  # saved 8k project predates separate review
    p['brief'].pop('kling_timeline_version')
    p['config'].pop('shot_durations')
    p['brief'].update(duration_seconds=60,script_review_required=True)
    save(folder,p)
    adapter.candidate['scenes'] = [{**sample()['scenes'][0],'id':f's{i+1}','seconds':10} for i in range(6)]
    adapter.candidate['story_review']['scores'] = score_weights('auto',60)
    store = access.projects
    assert store.listing()[0]['available_actions']==['resume'] and not adapter.bodies
    async def authenticated(scope,receive,send):
        store.command(p['id'],'resume',dict(consent=True,external_references=True,max_cost_usd='10'))
    async def unexpected(*args):
        pytest.fail('expected authenticated resume')
    handler = access.wrap(unexpected,authenticated)
    asyncio.run(handler({'type':'http','method':'POST','path':f"/api/character-studio/projects/{p['id']}/resume"},None,None))
    store._futures[p['id']].result(timeout=15)
    after = store.read(p['id'])
    assert after['status']=='awaiting_script_approval',after['message']
    assert after['ledger']['director:prior:1']==original
    assert len(adapter.bodies)==1 and adapter.bodies[0]['max_tokens']==48000 and adapter.bodies[0]['stream']
    assert len(after['plan']['scenes'])==6 and not images
    with access.app.state.sessions() as session:
        row = session.scalar(select(APIRequestReservation).where(
            APIRequestReservation.request_id == f"episode:{p['id']}:script:2"))
        assert row.bounds['completion_tokens']==48000
        assert row.reserved_usd==after['ledger']['director']['bound_usd']


def test_restored_worker_archives_before_local_rule_and_recovers_offline(installed,monkeypatch):
    from newsflow.character import studio_director
    from newsflow.character.studio_projects import Journal
    from newsflow.intelligence.credentials import CredentialError
    access,p,folder,adapter,images = installed
    p['config'].pop('continuity_audit_version')  # archived pre-audit project
    p['brief'].update(save_characters=True,script_review_required=True)
    save(folder,p)
    def unavailable():
        raise CredentialError('global decryption is disabled')
    monkeypatch.setattr('newsflow.intelligence.credentials._native_cipher',unavailable)
    def reject_once(member,style):
        receipt = access.projects.read(p['id'])['ledger']['director']
        assert receipt['status']=='sending'
        assert (folder/receipt['response_archive']['file']).is_file()
        raise studio_director.PlanConstraint('배역 정보의 화풍을 확인하세요.')
    with monkeypatch.context() as local:
        local.setattr(studio_director,'library_profile',reject_once)
        with active(access,p):
            access.projects.runtime.advance(folder,p,Journal(folder,p))
    saved = access.projects.read(p['id'])
    diagnostic = saved['ledger']['director']['response_diagnostic']
    assert diagnostic['storage']=='protected' and '화풍' in diagnostic['issues'][0]
    with active(access,saved):
        for identifier,name in [(p['id'],'director-plan-2.private.json'),('b'*32,diagnostic['file'])]:
            with pytest.raises(StudioError):
                access.crypt_director_reply(folder,identifier,name,None,b'arbitrary',False)
        access.projects.runtime.advance(folder,saved,Journal(folder,saved))
    assert saved['status']=='awaiting_script_approval' and saved['plan']['title']==sample()['title']
    assert len(adapter.bodies)==1 and not images


@pytest.mark.parametrize('outcome',['valid','not_sent_then_valid','invalid'])
def test_library_only_translation_uses_archived_fields_and_matching_reservation(installed,outcome):
    from decimal import Decimal
    from sqlalchemy import select
    from newsflow.character.studio_projects import Journal,ResponseRejected
    from newsflow.db.models import APIRequestReservation
    access,p,folder,adapter,images=installed
    sessions=access.app.state.sessions
    p['brief'].update(save_characters=True,script_review_required=True)
    p['config'].pop('continuity_audit_version')  # legacy library translation
    original='따뜻한 색과 종이 질감'
    appearance='A green frog (콩) with round eyes.'
    adapter.candidate['world']['visual_style']=original
    adapter.candidate['cast'][0]['appearance']=appearance
    save(folder,p)
    def advance():
        with active(access,p):
            return access.projects.runtime.advance(folder,p,Journal(folder,p,sessions))
    assert not advance()
    first=p['ledger']['director'].copy()
    from newsflow.character.studio_costs import project_costs
    p['approval']['max_cost_usd']=str(project_costs(p,sessions)['exposure'] + Decimal('.001'))
    save(folder,p)
    with pytest.raises(StudioError,match='남은 한도'):
        advance()
    assert p['ledger']=={'director':first} and len(adapter.bodies)==1
    p['approval']['max_cost_usd']=str(project_costs(p,sessions)['exposure'] + Decimal('.20'))
    if outcome=='not_sent_then_valid':
        p['ledger']['director:prior:1']=p['ledger'].pop('director')
        p['ledger']['director']={'status':'not_sent','actual_usd':'0','bound_usd':'0.195840'}
        p['director_repair']['state']='attempted'
    save(folder,p)
    p=access.projects.read(p['id'])
    adapter.candidate={'english':['Warm colors with a paper texture.' if outcome!='invalid' else original]}
    if outcome=='invalid':
        with pytest.raises(ResponseRejected):
            advance()
        p=access.projects.read(p['id'])
        with pytest.raises(StudioError):
            advance()
        assert not p.get('plan')
    else:
        assert not advance()
        assert p['status']=='awaiting_script_approval'
        assert p['plan']['world']['visual_style']==original
        member=p['plan']['cast'][0]
        assert member['appearance']==appearance
        from newsflow.character.studio_director import library_profile
        profile=library_profile(member,original)
        assert profile['style_lock']==adapter.candidate['english'][0] and profile['appearance']=='A green frog with round eyes.'
    assert p['ledger']['director:prior:1']==first and not images
    assert len(adapter.bodies)==2 and adapter.bodies[1]['max_tokens']==256
    assert json.loads(adapter.bodies[1]['messages'][0]['content'])=={'fields':{'world.visual_style':original}}
    sequence=3 if outcome=='not_sent_then_valid' else 2
    with sessions() as session:
        row=session.scalar(select(APIRequestReservation).where(APIRequestReservation.request_id==f"episode:{p['id']}:script:{sequence}"))
        assert row.bounds['prompt_tokens']==64000 and row.bounds['completion_tokens']==256
        assert Decimal(row.reserved_usd)==Decimal(p['ledger']['director']['bound_usd'])


def test_installer_includes_scoped_controllers_without_touching_operating_program():
    from bat_distribution.bundle_assembly import CONTROLLER, controller_files
    from bat_distribution.portable_package import CONTROLLERS
    project = Path(__file__).resolve().parents[3]
    for entrypoints in (CONTROLLER,CONTROLLERS):
        files = controller_files(project,entrypoints)
        assert {'character_studio_access.py','studio_image_access.py','character_authoring.py','windows_live.py'} <= set(files)
        assert not any('test' in f for f in files)


def test_voice_scope_allows_only_planned_line_and_output(installed,monkeypatch):
    from bat_distribution import character_studio_access as access_module
    a,p,folder,_,calls=installed
    p['plan']=sample()
    line={'text':'같이 건널까요?','speaker':'frog'}
    p['plan']['scenes'][0]['dialogue']=[line]
    name='speech-1-1.wav'
    p['ledger']['voice:'+name]={'status':'sending','bound_usd':'0'}
    save(folder,p)
    config=dict(enabled=True,voice_id='approved')
    monkeypatch.setattr(access_module,'voice_settings',lambda s:config)
    def synth(*args):
        a.active_key('elevenlabs')
        calls.append('voice')
    monkeypatch.setattr(access_module,'ElevenLabsTTS',lambda *args,**kwargs:
                        SimpleNamespace(subscription=lambda n:{'remaining':10},synthesize_timed=synth))
    with active(a,p):
        with pytest.raises(StudioError):
            a.speech({**config,'voice_id':'other'},name,line)
        voice=a.speech(config,name,line)
        assert voice.subscription(len(line['text']))['remaining']==10
        with pytest.raises(StudioError):
            voice.synthesize_timed('다른 대사',folder/name,'elevenlabs',180)
        voice.synthesize_timed(line['text'],folder/name,'elevenlabs',180)
        with pytest.raises(StudioError):
            voice.synthesize_timed(line['text'],folder/name,'elevenlabs',180)
    assert calls==['voice']

def test_schema_recovery_reaches_windows_adapter_once_after_restart(installed):
    from copy import deepcopy
    from sqlalchemy import select
    from newsflow.character import studio_schema_recovery as recovery
    from newsflow.character.studio_projects import Journal
    from newsflow.db.models import APIRequestReservation, utcnow

    access,p,folder,adapter,_ = installed
    sessions = access.app.state.sessions
    runtime = access.projects.runtime
    bound = director_quote(runtime.authoring,p['config']['director'])['estimated_max_usd']
    source = f"episode:{p['id']}:script:2"
    p['ledger'] = {'director': {'status':'sending','bound_usd':bound,'actual_usd':None,
                                'outcome_diagnostic':{'reason':'schema_complexity','http_status':400}},
                   'director:prior:1':{'status':'not_sent','bound_usd':bound,'actual_usd':'0'}}
    with sessions.begin() as session:
        session.add(APIRequestReservation(id='4'*32, request_id=source, provider='claude_api',
            model=p['config']['director'],kind='script',status='unknown',test_only=False,
            reserved_usd=bound,estimated_usd=None,finished_at=utcnow(),prices={},
            bounds={'character_operation':{'job_id':p['id']}},usage={'search_calls':0}))
    saved = deepcopy(p['ledger'])
    save(folder,p)
    reopened = access.projects.read(p['id'])
    with active(access,reopened):
        runtime.advance(folder,reopened,Journal(folder,reopened,sessions))
    assert len(adapter.bodies)==1 and 'output_config' not in adapter.bodies[0]
    assert reopened.get('plan') and reopened['ledger'][recovery.KEY]['status']=='received'
    assert all(reopened['ledger'][key]==entry for key,entry in saved.items())
    with sessions() as session:
        own = session.scalar(select(APIRequestReservation).where(APIRequestReservation.request_id==recovery.request_id(p['id'])))
        assert own.status == 'success' and own.bounds['replaced_schema_receipt']=='4'*32

def test_closing_review_scope_and_replay(installed,monkeypatch):
    from newsflow.character.compose import digest
    from newsflow.character import studio_closing_review as closing
    from newsflow.character.studio_projects import Journal
    a,p,folder,*_=installed
    clip=folder/'s1-t1.mp4'
    clip.write_bytes(b'same captured take')
    scene=dict(id='final',required_end_relation='The parcel stays in the basket.')
    row=dict(id='final',seconds=5,attempt=1,status='downloaded',sha256=digest(clip),clip=clip.name)
    p.update(status='running',scenes=[row],plan={'scenes':[scene]})
    p['config']['closing_review_version']=1
    qc=folder/'s1-t1-qc'
    qc.mkdir()
    hashes=[]
    frames={}
    for k,color in [('near_end_frame','red'),('last_frame','blue')]:
        path=qc/'input.png'
        Image.new('RGB',(320,480),color).save(path)
        hashes.append(digest(path))
        frames[k]=path.rename(qc/('frame-'+hashes[-1]+'.png'))
    first={'pass':False,'issues':['unclear'],'closing_only_unclear':True,'warnings':[],
           'closing_observations':[], 'closing_evidence':{'required':scene['required_end_relation'],
                                                         'confirmed':False,'frames_sha256':hashes}}
    p['ledger']['s1-t1:qc']=dict(status='received',result=first,bound_usd='0.1',actual_usd='0.01')
    rid,payload,sheet=closing.prepare(folder,p,hashes)
    assert closing.prepare(folder,p,hashes[::-1]) is None
    assert not closing.eligible(p,0,dict(first,material_contradiction=True))
    p['ledger'][rid]=dict(status='sending',bound_usd='0.1',actual_usd=None)
    save(folder,p)
    def allows(key,data):
        with active(a,p):
            return a.authorizes(closing.DIRECTION,closing.SceneReview,
                SimpleNamespace(model=p['config']['director'],max_tokens=closing.TOKENS,timeout=120),
                'claude_api',p['id']+':'+key,'analysis',payload,data,'0.1')
    assert allows(rid,sheet)
    assert not allows(rid,b'wrong') and not allows(rid+'b',sheet)
    def run():
        return closing.recheck(SimpleNamespace(authoring=None),folder,p,Journal(folder,p),first,frames)
    with pytest.raises(StudioError):
        run()
    p['ledger'][rid]['status']='invalid_response'
    assert run() == first
    del p['ledger'][rid]
    monkeypatch.setattr(closing,'_quote',lambda *args:dict(estimated_max_usd='99999'))
    assert not run()['pass'] and rid not in p['ledger']
    observations=[dict(frame=f,relation='confirmed') for f in ('near_end','last')]
    response={'pass':True,'issues':[],'correction':'','material_contradiction':False,'evidence_frames':[],
              'warnings':[],'frames_sha256':hashes,'closing_observations':observations}
    p['ledger'][rid]=dict(status='received',result=response,bound_usd='0.1',actual_usd='0.01')
    assert run()['pass'] and not first['pass']
    observations[0]['relation']='unclear'
    assert not run()['pass']
    clip.write_bytes(b'changed take')
    assert closing.prepare(folder,p,hashes) is None


def test_visual_recheck_authority_binds_review_version_and_exact_saved_clip(installed):
    from newsflow.character.compose import digest
    from newsflow.character.studio_director import SceneReview, REVIEW_DIRECTION
    from newsflow.character.studio_visual_recheck import candidate
    a,p,folder,*_=installed
    clip=folder/'s1-t1.mp4'
    clip.write_bytes(b'saved test capture')
    sha=digest(clip)
    old={'pass':False,'issues':['old low-resolution verdict'],'correction':'review'}
    row=dict(id='first',seconds=5,attempt=1,status='review',sha256=sha,clip=clip.name,review=old,
             speech_checked_sha256=sha,speech_review={'status':'pass'},audio_mode='native')
    p.update(status='needs_review',scenes=[row],plan={'scenes':[{'id':'first'}]})
    p['ledger']['s1-t1:qc']=dict(status='received',result=old,bound_usd='0.1',actual_usd='0.01')
    save(folder,p)
    assert 'resume' in a.projects.view(p['id'])['available_actions']
    _,rid=candidate(p)
    row.update(status='downloaded',visual_recheck=rid)
    p.update(status='running')
    p['ledger'][rid]=dict(status='sending',bound_usd='0.1',actual_usd=None)
    def allows(key):
        save(folder,p)
        with active(a,p):
            return a.authorizes(REVIEW_DIRECTION,SceneReview,
                SimpleNamespace(model=p['config']['director'],max_tokens=2000),
                'claude_api',p['id']+':'+key,'analysis',{},b'quality sheet','0.1')
    assert allows(rid)
    assert not allows('s1-t1:qc') and not allows(rid[:-64]+'f'*64)
    clip.write_bytes(b'wrong clip')
    assert not allows(rid)


def test_group_cast_uses_only_current_ordered_pages(installed):
    from newsflow.character.higgsfield_client import MODEL
    from newsflow.character.studio_images import portrait_pages
    a,p,folder,_,calls=installed
    p["config"]["model"]=MODEL
    plan=sample()
    ids=[f"person{i}" for i in range(12)]
    shot=plan["scenes"][0]
    shot.update(characters=ids,opening_characters=ids)
    plan["cast"]=[dict(id=key,role=key,name=key,appearance=key) for key in ids]
    p.update(plan=plan,current_scene_id=shot["id"],scenes=[dict(id=shot["id"],attempt=1,status="planned")])
    engine=a.projects.runtime.images(p)
    store=engine.images
    for i,identifier in enumerate(ids):
        stream=BytesIO()
        Image.new("RGB",(256,256),(i*20,10,10)).save(stream,"PNG")
        p["cast_assets"][identifier]=store.asset_bytes(stream.getvalue())
    originals=[p["cast_assets"][key] for key in ids]
    pages=portrait_pages(store,originals)
    style=plan["world"]["visual_style"]
    bound=engine.storyboard_quote(plan,shot,p["cast_assets"],style)["reserveUsd"]
    key="s1-t1:start"
    p["ledger"][key]=dict(status="sending",bound_usd=bound,actual_usd=None)
    def stamp(d):
        p["ledger"][key]["draft_id"]=d
        save(folder,p)
    with active(a,p):
        engine.storyboard(plan,shot,p["cast_assets"],style,consent=True,reference_consent=True,
                          max_reserved_usd=bound,on_draft=stamp)
        assert len(pages)==3 and calls[0][1]["reference"]==[store.asset(n).read_bytes() for n in pages]
        uploads=[]
        client=ScopedVideo(a,SimpleNamespace(upload_reference=lambda path:uploads.append(path) or "ok"))
        for page in pages:
            assert client.upload_reference(store.asset(page))=="ok"
        with pytest.raises(StudioError):
            client.upload_reference(store.asset(portrait_pages(store,originals[::-1])[0]))
        assert len(uploads)==3
    shot["opening_characters"]=ids[::-1]
    save(folder,p)
    with active(a,p),pytest.raises(StudioError):
        with a.image_scope(p["ledger"][key]["draft_id"]):
            pytest.fail("must refuse reordered references")
    assert len(calls)==1


@pytest.mark.parametrize("first,second", [("defect","pass"),("uncertain","pass"),("defect","uncertain")])
def test_board_second_look_distinct_and_bounded(installed,monkeypatch,first,second):
    from newsflow.character.studio_projects import Journal
    from newsflow.character.studio_image_review import checked_asset, StillBlocked
    from newsflow.character.studio_costs import project_costs
    a,p,folder,adapter,called=installed
    p.update(plan=sample(),scenes=[dict(id="s1",attempt=1,status="planned")])
    images=a.projects.runtime.images(p)
    asset=images.images.asset_bytes(jpeg())
    key="s1-t1:start"
    p["cast_assets"]={"frog":asset}
    p["ledger"][key]=dict(status="received",draft_id=71,result=asset,bound_usd="0.01")
    p["brief"]["auto_image_repair"]=True
    save(folder,p)
    send=adapter._post
    def respond(body,options):
        status=[first,second][len(adapter.bodies)]
        adapter.candidate=dict(still_status=status,evidence="검수 결과",correction="Move bag" if status=="defect" else "")
        return send(body,options)
    monkeypatch.setattr(adapter,"_post",respond)
    for attempt in range(2):
        current=a.projects.read(p['id'])
        with active(a,current):
            def check():
                return checked_asset(a.projects.runtime,folder,current,Journal(folder,current,a.app.state.sessions),images,key)
            if second=="pass":
                assert check()==asset
            else:
                with pytest.raises(StillBlocked,match="확대 재검수"):
                    check()
        assert len(adapter.bodies)==2 and not called
        assert current["ledger"]["still:"+key]["result"]["decision"]["still_status"]==first
        assert current["ledger"]["still:"+key+":detail"]["result"]["decision"]["still_status"]==second
        assert project_costs(current,a.app.state.sessions)["categories"]["director"]["requests"]==2
        assert not any(k.endswith(":video") for k in current["ledger"])
    assert 'independent_check' not in str(adapter.bodies[0])
    assert 'independent_check' in str(adapter.bodies[1])
