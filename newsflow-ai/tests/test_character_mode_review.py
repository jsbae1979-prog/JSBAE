"""Offline review contracts for the same story under different directing policies."""
from copy import deepcopy
import json
from types import SimpleNamespace

from PIL import Image
import pytest

from newsflow.character import studio_image_review as still
from newsflow.character import studio_script_audit as audit
from newsflow.character.studio_director import review_scene, review_instruction, REVIEW_DIRECTION
from newsflow.character.studio_projects import StudioError, Journal
from newsflow.character.studio_runtime import StudioRuntime, confirmed_reshoot
from test_character_authoring_v3 import build


def story(mode):
    events = ['봄에 편지를 묻는다.', '겨울에 같은 편지를 찾는다.']
    summary = '여우가 봄에 묻어 둔 편지를 겨울에 찾아 읽는다.'
    boards = [
        dict(seconds=6, characters=['fox'], location='숲', start='푸른 나무', action=events[0],
             end='작은 흙더미', camera='넓게', sound='새소리', transition='cut'),
        dict(seconds=4, characters=['fox'], location='숲', start='흰 눈', action=events[1],
             end='펼쳐진 편지', camera='가까이', sound='바람', transition='time_transition')]
    scene = dict(id='c1', production_mode=mode, seconds=10, transition='cut', place='숲',
                 characters=['fox'], key_events=events, required_props=['편지'],
                 start=boards[0]['start'], end=boards[-1]['end'], action=' → '.join(events))
    plan = dict(production_mode=mode, story_summary=summary, key_events=events, scenes=[scene],
                dialogue_enabled=False, subtitles_enabled=False, music_enabled=True, music_source='native',
                resolved_directing_style='dynamic', world={'visual_style':'2D'},
                cast=[dict(id='fox',name='여우',role='집배원',appearance='red fox',wardrobe='scarf')])
    if mode == 'storyboard':
        plan['boards'] = boards
        scene['boards'] = deepcopy(boards)
    return dict(id='a'*32,brief=dict(production_mode=mode,synopsis=summary,script_review_required=True,
                                      dialogue_enabled=False, subtitles_enabled=False, music_enabled=True,
                                      music_source='native'), ledger={},status='running',stage='plan',plan=plan,
                config=dict(continuity_audit_version=1, director='claude-sonnet-4-6', image_review_version=1),
                scenes=[dict(id='c1',status='planned',attempt=1)],approval={'max_cost_usd':'2'})


def answer():
    return dict(checks=[dict(clip='c1',wardrobe='같은 목도리',props='같은 편지')], edits=[], unresolved='')


@pytest.mark.parametrize('mode', ['auto','storyboard'])
def test_audit_modes_wait_for_script_approval_and_reuse_response(tmp_path, monkeypatch, mode):
    p = story(mode)
    author, adapter, _ = build('claude_api', answer())
    monkeypatch.setattr(author.budget,'reserve',lambda **kw:SimpleNamespace(id='fake',reserved_usd='.86'))
    monkeypatch.setattr('newsflow.character.studio_director._quote', lambda *a:{'estimated_max_usd':'.86'})
    runtime = SimpleNamespace(authoring=author, _directed=lambda fn:(fn(),'.03'))
    journal = Journal(tmp_path,p)
    StudioRuntime.advance(runtime,tmp_path,p,journal)
    assert p['status'] == 'awaiting_script_approval'
    StudioRuntime.advance(runtime,tmp_path,p,journal)
    assert len(adapter.bodies) == 1 and list(p['ledger']) == [audit.KEY]
    body = adapter.bodies[0]
    payload = json.loads(body['messages'][0]['content'])
    assert payload == audit.document(p)
    assert body['system'] == audit._instruction(mode) != audit.DIRECTION
    assert 'timeline' not in payload and 'camera' not in payload['scenes'][0]
    assert ('boards' in payload['scenes'][0]) == (mode == 'storyboard')
    assert payload['dialogue_enabled'] is False and payload['music_source'] == 'native'


def test_audit_preserves_authoritative_events_and_updates_both_board_views():
    p = story('storyboard')
    old = deepcopy(p)
    result = answer()
    result['edits'] = [dict(clip='c1',field='start',before='나무',after='소나무'),
                       dict(clip='c1',field='end',before='편지',after='하얀 편지')]
    changed = audit.apply(p,result)
    assert changed['boards'] == changed['scenes'][0]['boards']
    assert changed['boards'][0]['start'] == '푸른 소나무'
    assert changed['boards'][-1]['end'] == '펼쳐진 하얀 편지'
    for field in ('key_events','story_summary'):
        assert changed[field] == old['plan'][field]
    for field in ('action','shot_direction','camera'):
        result['edits'][1].update(field=field)
        with pytest.raises(StudioError):
            audit.apply(p,result)
    assert old == p


def test_precise_audit_preserves_legacy_digest_and_instructions():
    from test_studio_script_audit import case
    p,_ = case()
    earlier = audit.document(p)
    p['brief']['production_mode'] = 'precise'
    assert audit.document(p) == earlier
    assert audit._instruction('precise') == audit._instruction(None) == audit.DIRECTION
    assert review_instruction('precise') == review_instruction(None) == REVIEW_DIRECTION
    assert still._inspection_direction({}) == still.DIRECTION


@pytest.mark.parametrize('mode', ['precise', 'auto', 'storyboard'])
@pytest.mark.parametrize('style', [None, 'Photorealistic live action'])
def test_clip_review_authorization_matches_saved_style(tmp_path, mode, style):
    from bat_distribution.character_studio_access import Access
    p = story(mode)
    p['scenes'][0]['status'] = 'downloaded'
    key = 's1-t1:qc'
    p['ledger'][key] = {'status':'sending', 'bound_usd':'0.798'}
    if style:
        p['plan']['render_style'] = style
    path = tmp_path / 'test.png'
    Image.new('RGB',(270,480),'teal').save(path)
    class ProbeComplete(Exception):
        pass
    def probe(instruction, payload, schema, options, **kw):
        access = SimpleNamespace(project=lambda:p, sending=lambda plan,k,consume:plan['ledger'][k])
        def permitted(text, data):
            return Access.authorizes(access,text,schema,options,kw['provider'],kw['request_id'],
                                     kw['kind'],data,kw['image_bytes'],kw['max_reserved_usd'])
        assert permitted(instruction, payload)
        assert not permitted(instruction + ' extra', payload)
        assert not permitted(instruction,dict(payload,required_render_style='mismatched'))
        if style:
            assert not permitted(review_instruction(mode), payload)
        else:
            assert instruction == review_instruction(mode)
        raise ProbeComplete
    with pytest.raises(ProbeComplete):
        review_scene(SimpleNamespace(generate=probe),p['plan'],p['plan']['scenes'][0],
                     [path]*4,model=p['config']['director'],request_id=p['id']+':'+key,
                     consent=True,max_reserved_usd='0.798')


@pytest.mark.parametrize('mode', ['auto','storyboard'])
def test_reviewing_the_same_still_allows_flexible_staging(tmp_path,mode):
    p = story(mode)
    p.update(cast_assets={},ledger={'s1-t1:start':dict(status='received',result='a',draft_id=1)})
    path = tmp_path/'board.png'
    Image.new('RGB',(270,480),'tan').save(path)
    images = SimpleNamespace(_board=lambda *a:('푸른 나무',[]),images=SimpleNamespace(asset=lambda _:path))
    payload,photo,_,_ = still.review_input(p,images,'s1-t1:start')
    assert photo and payload['production_mode'] == mode
    assert still._inspection_direction(payload) != still.DIRECTION
    assert ('storyboard boundary' in still._inspection_direction(payload)) == (mode == 'storyboard')


@pytest.mark.parametrize('mode',['auto','storyboard'])
@pytest.mark.parametrize('status',['optional_difference','contradicted','unclear'])
def test_clip_review_requires_key_events_without_retrying_style_variance(tmp_path,mode,status):
    p = story(mode)
    scene = p['plan']['scenes'][0]
    scene['action_times'] = [n+0.5 for n in range(9)]
    path = tmp_path/'still.png'
    Image.new('RGB',(270,480),'tan').save(path)
    material = status != 'optional_difference'
    raw = {'pass':False, 'issues':['차이가 있습니다.'],'correction':'Show the correct letter.',
           'material_contradiction':material, 'evidence_frames':[1,2] if material else [],
           'story_beat_observation':{'status':status,'observation':'마지막 편지의 위치 확인'}}
    author,adapter,_ = build('claude_api',raw)
    verdict = review_scene(author,p['plan'],scene,[path]*13,request_id='qc:mode',consent=True,
                           model=p['config']['director'])
    body = adapter.bodies[0]
    payload = json.loads(body['messages'][0]['content'][0]['text'])
    assert body['system'].startswith(review_instruction(mode))
    assert payload['linked_story_beat']['required_story_events'] == scene['key_events']
    assert 'timed_shots' not in payload and 'camera' not in payload['scene']
    assert ('boards' in payload) == (mode == 'storyboard')
    assert payload['settings']['dialogue_enabled'] is False
    assert verdict['pass'] is (status == 'optional_difference')
    assert confirmed_reshoot([],verdict,scene['action_times']) is (status == 'contradicted')


@pytest.mark.parametrize('mode',['auto','storyboard'])
@pytest.mark.parametrize('split',[False,True])
def test_ensemble_story_context_and_all_references_fit_wire_limit(tmp_path,mode,split):
    from newsflow.character.authoring import request_body
    from newsflow.intelligence.api_providers import MAX_CURATION_REQUEST_BYTES
    from newsflow.intelligence.provider import Options
    p = story(mode)
    plan = p['plan']
    summary = '한' * 400
    plan['story_summary'] = summary
    ids = ['fox'+str(i) for i in range(15)]
    plan['cast'] = [dict(id=actor, name=actor, role='우체부', appearance='여' * 400, wardrobe='옷' * 200)
                    for actor in ids]
    first = plan['scenes'][0]
    first.update(characters=ids,opening_characters=ids)
    for board in first.get('boards', []):
        board.update(characters=ids)
    if split:
        plan['scenes'].append(dict(first,id='c2',transition='continue',start=first['end'],
                                   compare_incoming_boundary=True))
    options = Options(model=p['config']['director'],max_tokens=audit.TOKENS,timeout=180)
    content = request_body(audit._instruction(mode),audit.document(p),audit.Audit,options,'claude_api')
    assert json.loads(content['messages'][0]['content'])['story_summary'] == summary
    scene = plan['scenes'][-1]
    scene['action_times'] = [i/2 for i in range(1,10)]
    path = tmp_path/'still.png'
    Image.new('RGB',(270,480),'teal').save(path)
    raw = {'pass':True,'issues':[],'correction':'',
           'story_beat_observation':{'status':'confirmed','observation':'필수 사건 확인'}}
    if split:
        raw['boundary_observation'] = dict(status='confirmed',previous_position='숲',
                                           opening_position='숲',action_and_direction='왼쪽으로 이동')
    author,adapter,_ = build('claude_api',raw)
    verdict = review_scene(author,plan,scene,[path]*(27+int(split)),model=p['config']['director'],
                           request_id='qc:group',consent=True)
    body = adapter.bodies[0]
    assert verdict['pass']
    assert len(json.dumps(body,ensure_ascii=False,separators=(',',':')).encode()) <= MAX_CURATION_REQUEST_BYTES
    payload = json.loads(body['messages'][0]['content'][0]['text'])
    assert payload['linked_story_beat']['story_context'] == summary
    assert payload['linked_story_beat']['clip_count'] == 1+int(split)
    assert [x['identity'] for x in payload['reference_roles']][-15:] == ids
    assert len(payload['featured_cast']) == 15
