import json
from hashlib import sha256
from types import SimpleNamespace
from contextlib import nullcontext
import pytest

from newsflow.character import studio_script_audit as audit
from newsflow.character.request_scope import operation_for
from newsflow.character.studio_projects import Journal, StudioError
from test_studio_script_audit import case


def failed_review():
    p, result = case()
    p['audit_view_version'] = 2
    data = audit.document(p)
    p['audit_source'] = sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    p['ledger'][audit.KEY] = {'status':'invalid_response','bound_usd':'.86'}
    rid = p['id']+':'+audit.KEY
    op = operation_for(kind='analysis',instruction=audit.LEGACY_DIRECTION,payload=data,
                       model=p['config']['director'], request_id=rid)
    receipt = SimpleNamespace(status='failed',finished_at=True,kind='analysis',request_id=rid,
        provider='claude_api',model=p['config']['director'],bounds={'character_operation':op},
        usage={'prompt_tokens':1000, 'completion_tokens':100, 'search_calls':0},
        prices={'input':'3','output':'15','search':'10'},reserved_usd='.86',estimated_usd='.0045')
    return p,result,receipt,lambda:nullcontext(SimpleNamespace(scalar=lambda _:receipt,scalars=lambda _:[receipt]))


@pytest.mark.parametrize('mode',['unknown','incorrect_amount','wrong_input','changed','already_pending','second_failure'])
def test_no_unsafe_audit_retry(tmp_path,mode):
    p,result,row,sessions = failed_review()
    if mode == 'unknown': row.status='unknown'
    if mode == 'incorrect_amount': row.estimated_usd='.0004'
    if mode == 'wrong_input': row.bounds['character_operation']['key']='e'*64
    if mode == 'changed': p['brief']['synopsis']+='!'
    if mode == 'already_pending': p['ledger'][audit.CONCISE_KEY]={'status':'sending'}
    if mode == 'second_failure': p['ledger'][audit.CONCISE_KEY]={'status':'invalid_response'}
    with pytest.raises(StudioError):
        audit.run(None,p,Journal(tmp_path,p,sessions))


def test_settled_failure_allows_one_review_and_reuses_receipt(tmp_path,monkeypatch):
    p,result,row,sessions = failed_review()
    calls = []
    def send(*a,**kw):
        calls.append(kw['request_id'])
        return result
    rt=SimpleNamespace(authoring=SimpleNamespace(generate=send),_directed=lambda fn:(fn(),"0.04"))
    monkeypatch.setattr("newsflow.character.studio_director._quote",lambda *args:dict(estimated_max_usd="0.86"))
    p['approval']['max_cost_usd']='.90'
    audit.run(rt,p,Journal(tmp_path,p,sessions))
    assert p['ledger'][audit.KEY]['status']=='invalid_response'
    assert p['continuity_audit']['key']==audit.CONCISE_KEY
    assert calls == [p['id']+':'+audit.CONCISE_KEY]
    assert p['plan']['scenes'][0]['start']
    with pytest.raises(StudioError):
        audit.run(rt,p,Journal(tmp_path,p,sessions))
    assert len(calls)==1
