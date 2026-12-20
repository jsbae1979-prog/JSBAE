import json
import sys
from decimal import Decimal
from types import SimpleNamespace

import pytest

from newsflow.character.studio_costs import claude_amount
from newsflow.character.studio_director import director_diagnostic_message, director_reply, recovered_plan
from newsflow.character.studio_projects import Journal, ResponseRejected, StudioError, save
from test_character_studio_director_repair import setup_project
from test_character_studio_director_images import sample


def test_text_blocks_reassembled_before_validation_without_another_call(tmp_path,monkeypatch):
    runtime,p,adapter,budget = setup_project(monkeypatch,sample())
    def split(body,options):
        adapter.bodies.append(body)
        adapter.last_usage={'prompt_tokens':12,'completion_tokens':40}
        text=json.dumps(sample())
        return {'stop_reason':'end_turn','content':[{'type':'text','text':text[:57]},{'type':'text','text':text[57:]}]}
    adapter._post=split
    runtime.advance(tmp_path,p,Journal(tmp_path,p))
    assert p['plan']['title'] and len(adapter.bodies)==1
    assert director_reply({'content':[{'type':'tool_use','input':'private'}]}) is None


def test_continuing_in_a_more_specific_position_and_cut_to_new_angle_keep_the_action():
    from copy import deepcopy
    from newsflow.character.studio_director import StudioPlan
    raw=sample()
    one,two=raw['scenes']
    one['place']='극장 2층 복도, 길고 좁은 초록 복도'
    two['place']='극장 길고 좁은 초록 복도, 상단 출발 지점'
    two['end']='두 사람이 기둥을 지나 문을 향해 달린다. 문 옆에 가방이 보인다.'
    three={**deepcopy(two),'id':'third','start':'두 사람이 기둥을 지나 문을 향해 달린다. 가방이 넘어진다.',
           'transition':'cut','cut_type':'continuous','camera_start':'로우 앵글, 가방을 중심으로'}
    raw['scenes'].append(three)
    before=deepcopy(raw)
    scenes=StudioPlan.model_validate(raw).scenes
    assert raw==before and scenes[1].place==scenes[0].place and scenes[1].cut_type=='continuous'
    assert scenes[2].transition=='cut' and scenes[2].cut_type=='camera_cut'
    assert all(a.action==b['action'] and a.start==b['start'] and a.end==b['end'] for a,b in zip(scenes,raw['scenes']))
    three['start']='전혀 다른 시각의 도착 장면.'
    with pytest.raises(ValueError,match='전환 유형'):
        StudioPlan.model_validate(raw)
    two['place']='옆 건물 길고 좁은 초록 복도, 상단 출발 지점'
    with pytest.raises(ValueError,match='같은 장소'):
        StudioPlan.model_validate(raw)


@pytest.mark.parametrize(('stop','text','reason'),[('end_turn','{"title":',"json"),
    ('refusal','rejected',"refusal")])
def test_failed_response_saved_privately_no_repost(tmp_path, monkeypatch,stop,text,reason):
    class Cipher:
        def protect(self,data,entropy):return bytes(b ^ 0xab for b in data)
        unprotect=protect
    monkeypatch.setattr('newsflow.intelligence.credentials._native_cipher',Cipher)
    runtime,p,adapter,budget = setup_project(monkeypatch,sample())
    def malformed(body,options):
        adapter.bodies.append(body)
        adapter.last_usage={'prompt_tokens':3343,'completion_tokens':5687}
        return {'stop_reason':stop,'content':[{'type':'text','text':text}],'private_header':'private-marker'}
    adapter._post=malformed
    with pytest.raises(ResponseRejected):
        runtime.advance(tmp_path,p,Journal(tmp_path,p))
    entry=p['ledger']['director']
    diagnostic=entry['response_diagnostic']
    assert diagnostic['reason']==reason and diagnostic['usage']['completion_tokens']==5687
    assert (tmp_path/diagnostic['file']).is_file() and 'private-marker' not in str(p)
    with pytest.raises(StudioError,match='전송하지 않았습니다'):
        runtime.advance(tmp_path,p,Journal(tmp_path,p))
    assert len(adapter.bodies)==1


def test_metered_output_limit_doubles_once_after_restart_with_cumulative_budget(tmp_path,monkeypatch):
    runtime,p,adapter,budget = setup_project(monkeypatch,sample())
    options = []
    def truncated(body,opts):
        options.append(opts)
        adapter.bodies.append(body)
        adapter.last_usage={'prompt_tokens':7520,'completion_tokens':opts.max_tokens}
        return {'stop_reason':'max_tokens','content':[{'type':'text','text':'{"title":'}]}
    adapter._post = truncated
    p['brief']['duration_seconds'] = 60
    assert not runtime.advance(tmp_path,p,Journal(tmp_path,p))
    p = json.loads((tmp_path/'project.json').read_bytes())
    first = p['ledger']['director']
    assert first['response_diagnostic']['max_tokens']==20000 and first['status']=='invalid_response'
    p['approval']['max_cost_usd']='.9'
    with pytest.raises(StudioError,match='남은 한도'):
        runtime.advance(tmp_path,p,Journal(tmp_path,p))
    assert p['ledger']=={'director':first} and len(adapter.bodies)==1
    p['approval']['max_cost_usd']='2'
    with pytest.raises(ResponseRejected):
        runtime.advance(tmp_path,p,Journal(tmp_path,p))
    assert p['ledger']['director:prior:1']==first
    with pytest.raises(StudioError):
        runtime.advance(tmp_path,p,Journal(tmp_path,p))
    assert [o.max_tokens for o in options]==[20000,40000] and all(o.timeout==600 for o in options)
    assert all(body['stream'] is True for body in adapter.bodies)
    assert [r['request_id'].rsplit(':',1)[1] for r in budget.reservations]==['1','2']


def test_interrupted_replacement_keeps_its_reservation_and_is_never_replayed(tmp_path,monkeypatch):
    runtime,p,adapter,budget = setup_project(monkeypatch,sample())
    original = {'status':'invalid_response','actual_usd':None,'bound_usd':'.70',
                'response_diagnostic':{'reason':'output_limit','stop_reason':'max_tokens',
                                       'usage':{'prompt_tokens':7520,'completion_tokens':8000}}}
    p['ledger'] = {'director':original}
    adapter.fail = True
    with pytest.raises(StudioError):
        runtime.advance(tmp_path,p,Journal(tmp_path,p))
    assert p['ledger']['director:prior:1']==original and p['ledger']['director']['status']=='sending'
    reopened = json.loads((tmp_path/'project.json').read_bytes())
    with pytest.raises(StudioError):
        runtime.advance(tmp_path,reopened,Journal(tmp_path,reopened))
    assert len(adapter.bodies)==len(budget.reservations)==1 and adapter.bodies[0]['max_tokens']==16000


def test_legacy_failed_director_has_actionable_diagnosis_without_generating(app,client):
    store=app.state.character_studio
    identifier=store.create({'synopsis':'30초 독립 작품','duration_seconds':30})['id']
    p=store.read(identifier)
    p.update(status='error',ledger={'director':{'status':'invalid_response','actual_usd':None,'bound_usd':'0.312000'}})
    save(store.folder(identifier),p)
    view=client.get('/api/character-studio/projects/'+identifier).json()
    assert '본문과 세부 검사 원인이 기록되지 않았습니다' in view['message']
    assert 'resume' not in view['available_actions']


def test_legacy_missing_end_turn_draft_is_explicitly_terminal(app):
    store=app.state.character_studio
    key=store.create({'synopsis':'새 작품 원고를 검토합니다.','script_review_required':True})['id']
    project=store.read(key)
    receipt={'status':'invalid_response','actual_usd':None,'bound_usd':'0.312000'}
    project.update(status='error',ledger={
        'director:prior:1':{**receipt,'response_diagnostic':{'reason':'output_limit','stop_reason':'max_tokens',
                                                            'usage':{'prompt_tokens':7520,'completion_tokens':8000}}},
        'director':{**receipt,'response_diagnostic':{'reason':'plan_constraint','stop_reason':'end_turn',
                                                     'usage':{'prompt_tokens':7560,'completion_tokens':8454}}}})
    save(store.folder(key),project)
    view=store.view(key)
    assert view['available_actions']==[] and '저장되지 않아' in view['message'] and '새 작품' in view['message']
    with pytest.raises(StudioError):
        store.command(key,'resume',{'external_references':True,'max_cost_usd':'10','consent':True})
    assert store.read(key)['ledger']==project['ledger']


@pytest.mark.skipif(sys.platform!='win32',reason='Production response files use Windows user DPAPI')
def test_genuine_dpapi_reply_revalidated_offline_after_restart(tmp_path,monkeypatch):
    from newsflow.character import authoring
    runtime,p,adapter,budget=setup_project(monkeypatch,sample())
    with monkeypatch.context() as first:
        def temporarily_unreadable(_document,_provider):
            raise authoring.AuthoringResponseError('json')
        first.setattr(authoring,'response_object',temporarily_unreadable)
        with pytest.raises(ResponseRejected):
            runtime.advance(tmp_path,p,Journal(tmp_path,p))
    p=json.loads((tmp_path/'project.json').read_bytes())
    entry=p['ledger']['director']
    private=tmp_path/entry['response_diagnostic']['file']
    assert private.is_file() and sample()['title'].encode('utf8') not in private.read_bytes()
    assert not runtime.advance(tmp_path,p,Journal(tmp_path,p))
    assert p['stage']=='casting' and p['plan']['title']==sample()['title']
    assert len(adapter.bodies)==1 and len(budget.reservations)==1
    assert entry['status']=='invalid_response'


@pytest.mark.skipif(sys.platform!='win32',reason='Genuine current-user DPAPI binding')
def test_long_protected_reply_is_bound_to_project_attempt_and_digest(tmp_path):
    from newsflow.character.studio_director_archive import store
    project={'id':'a'*32}
    candidate={**sample(),'title':'긴 대본 '*12000}
    reply={'stop_reason':'end_turn','content':[{'type':'text','text':json.dumps(candidate,ensure_ascii=False)}]}
    record=store(tmp_path,project,'director',2,reply)
    from newsflow.character.studio_director import saved_candidate
    assert saved_candidate(tmp_path,project,record)==candidate
    assert saved_candidate(tmp_path,{'id':'b'*32},record) is None
    original=tmp_path/record['file']
    wrong='director-plan-3.private.json'
    (tmp_path/wrong).write_bytes(original.read_bytes())
    assert saved_candidate(tmp_path,project,{'file':wrong}) is None
    protected=json.loads(original.read_bytes())
    assert len(protected['parts'])>2
    protected['parts'][0],protected['parts'][1]=protected['parts'][1],protected['parts'][0]
    original.write_text(json.dumps(protected),encoding='utf8')
    assert saved_candidate(tmp_path,project,record) is None


def test_library_rule_diagnostics_survive_protection_failure_without_exposing_candidate(tmp_path,monkeypatch):
    from newsflow.intelligence.credentials import CredentialError
    raw=sample()
    raw['world']['visual_style']='비공개 화풍'
    runtime,p,adapter,_=setup_project(monkeypatch,raw)
    p['brief']['save_characters']=True
    def unavailable():
        raise CredentialError('should never be recorded')
    monkeypatch.setattr('newsflow.intelligence.credentials._native_cipher',unavailable)
    with pytest.raises(ResponseRejected):
        runtime.advance(tmp_path,p,Journal(tmp_path,p))
    with pytest.raises(StudioError):
        runtime.advance(tmp_path,p,Journal(tmp_path,p))
    diagnostic=p['ledger']['director']['response_diagnostic']
    assert diagnostic['storage']=='unavailable' and 'file' not in diagnostic
    assert 'world.visual_style' in diagnostic['issues'][0] and '영어' in diagnostic['issues'][0]
    assert '비공개 화풍' not in json.dumps(diagnostic,ensure_ascii=False)
    assert '저장되지 않아' in director_diagnostic_message(p['ledger']['director'])
    assert len(adapter.bodies)==1 and 'director_repair' not in p


def test_failed_receipt_settles_calculated_usage_only_with_its_exact_project_tariff_and_request():
    pid='a'*32
    key=f'episode:{pid}:script:1'
    entry={'status':'invalid_response','bound_usd':'0.312000'}
    row=SimpleNamespace(bounds={'character_operation':{'version':1,'action':'story','job_id':pid,'key':'e'*64}},
         status='failed',provider='claude_api',model='claude-sonnet-4-6',kind='script',finished_at=True,
         request_id=key,usage={'prompt_tokens':3343,'completion_tokens':5687,'search_calls':0},
         prices={'input':'3','output':'15','search':'10'},estimated_usd='0.095334',reserved_usd='0.312000')
    project={'id':pid,'config':{'director':row.model}}
    assert claude_amount(row,project,entry,request_id=key)==Decimal('0.095334')
    assert claude_amount(row,project,entry,request_id=key+'2') is None
    row.status='unknown'
    assert claude_amount(row,project,entry,request_id=key) is None
    row.status='failed'
    row.bounds['character_operation']['job_id']='b'*32
    assert claude_amount(row,project,entry,request_id=key) is None
