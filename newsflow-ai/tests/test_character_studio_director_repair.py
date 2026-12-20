import json
from types import SimpleNamespace
import pytest

from newsflow.character.studio_director import plan_repair_feedback
from newsflow.character.studio_projects import Journal, ResponseRejected, StudioError
from newsflow.character.studio_runtime import StudioRuntime
from test_character_studio_director_images import build, sample


def setup_project(monkeypatch, answer, ceiling='2', version=2):
    author, adapter, budget = build('claude_api',answer)
    reserve = budget.reserve
    def reserved(**kwargs):
        row = reserve(**kwargs)
        row.reserved_usd = '0.70'
        return row
    budget.reserve = reserved
    monkeypatch.setattr('newsflow.character.studio_director.director_quote',lambda *_:{'estimated_max_usd':'.70'})
    runtime = object.__new__(StudioRuntime)
    runtime.authoring, runtime.registry = author, None
    p = {'id':'a'*32,'brief':{'synopsis':'다리 이야기','duration_seconds':8},
         'config':{'director':'claude-sonnet-4-6','durations':[4],'audio_policy_version':version},
         'approval':{'max_cost_usd':ceiling},'ledger':{}}
    return runtime,p,adapter,budget


def rejected():
    plan = sample()
    plan['scenes'][0]['dialogue'] = [{'speaker':'nobody','text':'https://example.invalid/?signature=DO_NOT_COPY'}]
    return plan


def test_invalid_director_response_resumes_once_with_safe_feedback_and_prior_exposure(tmp_path,monkeypatch):
    runtime,p,adapter,budget = setup_project(monkeypatch,rejected())
    assert not runtime.advance(tmp_path,p,Journal(tmp_path,p))
    assert p['ledger']['director']['status']=='invalid_response' and p['director_repair']['state']=='pending'
    # Simulate a fresh process reopening the atomically saved journal after the first response.
    p = json.loads((tmp_path/'project.json').read_text('utf-8'))
    adapter.candidate = sample()
    assert not runtime.advance(tmp_path,p,Journal(tmp_path,p))
    assert p['plan']['title'] and p['ledger']['director:prior:1']['bound_usd']=='0.70'
    assert p['ledger']['director']['status']=='received'
    payload = json.loads(adapter.bodies[1]['messages'][0]['content'])
    assert '대사 화자' in str(payload['correct_previous_plan']['issues'])
    assert 'DO_NOT_COPY' not in str(payload) and payload['correct_previous_plan']['previous_scene_seconds']==[4,4]
    assert [x['request_id'].rsplit(':',1)[-1] for x in budget.reservations]==['1','2']


def test_repair_failure_and_overlap_do_not_buy_third_request(tmp_path,monkeypatch):
    runtime,p,adapter,_ = setup_project(monkeypatch,rejected())
    journal = Journal(tmp_path,p)
    runtime.advance(tmp_path,p,journal)
    with pytest.raises(ResponseRejected):
        runtime.advance(tmp_path,p,journal)
    with pytest.raises(StudioError,match='자동 보정'):
        runtime.advance(tmp_path,p,journal)
    assert len(adapter.bodies)==2


def test_budget_includes_prior_rejected_response(tmp_path,monkeypatch):
    runtime,p,adapter,_ = setup_project(monkeypatch,rejected(),ceiling='1.2')
    journal = Journal(tmp_path,p)
    runtime.advance(tmp_path,p,journal)
    with pytest.raises(StudioError,match='승인액'):
        runtime.advance(tmp_path,p,journal)
    assert len(adapter.bodies)==1 and p['ledger']['director']['status']=='invalid_response'


def test_older_pending_repair_never_substitutes_full_rewrite_for_unreadable_archive(tmp_path,monkeypatch):
    runtime,p,adapter,_=setup_project(monkeypatch,rejected())
    journal=Journal(tmp_path,p)
    runtime.advance(tmp_path,p,journal)
    record=p['ledger']['director']['response_diagnostic']
    (tmp_path/record['file']).write_bytes(b'{"damaged":true}')
    with pytest.raises(StudioError,match='보관된 감독 원본'):
        runtime.advance(tmp_path,p,journal)
    assert len(adapter.bodies)==1


@pytest.mark.parametrize('reason',['envelope','output_limit','authentication','connection','timeout','request_rejected'])
def test_non_schema_failure_is_never_an_edit_request(reason):
    author = SimpleNamespace(last_usage=dict(prompt_tokens=20,completion_tokens=99),
        last_candidate=rejected(),response_received=True,last_reservation=object(),
        last_failure={'reason':reason,'stage':'response','response_received':True})
    assert plan_repair_feedback(author,ValueError('ignore this string')) is None
    author.last_failure['reason']='schema'
    author.last_usage=None
    assert plan_repair_feedback(author,ValueError('ignore this string')) is None


def test_previous_audio_version_keeps_manual_handling(tmp_path,monkeypatch):
    runtime,p,adapter,_ = setup_project(monkeypatch,rejected(),version=1)
    with pytest.raises(ResponseRejected):
        runtime.advance(tmp_path,p,Journal(tmp_path,p))
    assert 'director_repair' not in p and len(adapter.bodies)==1


def test_recognized_refusal_envelope_never_uses_schema_correction(tmp_path,monkeypatch):
    runtime,p,adapter,_ = setup_project(monkeypatch,{'refusal':'Unable to comply'})
    with pytest.raises(ResponseRejected):
        runtime.advance(tmp_path,p,Journal(tmp_path,p))
    assert 'director_repair' not in p and len(adapter.bodies)==1


def test_wrong_scene_duration_is_corrected_without_echoing_dialogue(tmp_path,monkeypatch):
    candidate = sample()
    candidate['scenes'][0]['seconds']=12
    runtime,p,adapter,_ = setup_project(monkeypatch,candidate)
    runtime.advance(tmp_path,p,Journal(tmp_path,p))
    assert p['director_repair']['state']=='pending' and p['director_repair']['feedback']['previous_scene_seconds']==[12,4]
    assert '길이' in str(p['director_repair']['feedback']['issues'])
