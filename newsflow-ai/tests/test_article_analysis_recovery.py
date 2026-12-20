import io
import json
import urllib.error
from types import SimpleNamespace

import pytest
from newsflow.gui.analysis_recovery import reconcile_claims
from newsflow.gui.analysis_progress import retryable_run
from newsflow.news.analysis_candidates import shortlist
from newsflow.intelligence.api_providers import AnthropicProvider
from newsflow.intelligence.provider import Options, ProviderAuthError, ProviderRateLimitError, ProviderTimeoutError
from newsflow.db.models import APIRequestReservation, AppSetting, IntelligenceRun, utcnow
from test_news_analysis_scope import sessions, configured, Store, MODEL, claim, reserve
from newsflow.intelligence.api_settings import FakeAPIBudgetService


@pytest.mark.parametrize('responses,expected,count', [
    ([401], ProviderAuthError, 1), ([403], ProviderAuthError, 1),
    ([429, 200], None, 2), ([429, 429], ProviderRateLimitError, 2),
    ([0], ProviderTimeoutError, 1), ([429, 0], ProviderTimeoutError, 2),
])
def test_only_explicit_rate_rejection_can_retry(monkeypatch, responses, expected, count):
    p = AnthropicProvider(lambda: 'fixture-key-not-real')
    codes = iter(responses)
    calls = []
    def send(*args):
        code = next(codes)
        calls.append(code)
        if code == 200:
            return b'{"usage":{"input_tokens":3,"output_tokens":1}}'
        if code == 0:
            raise TimeoutError()
        raise urllib.error.HTTPError('', code, '', {'Retry-After':'1'}, io.BytesIO())
    monkeypatch.setattr(p, '_open', send)
    monkeypatch.setattr(p.cancel_event, 'wait', lambda delay: False)
    body = {'output_config':{'format':{'schema':{'properties':{'article_groups':{}}}}}}
    if expected:
        with pytest.raises(expected):
            p._post(body, Options(MODEL))
    else:
        assert p._post(body, Options(MODEL))['usage']['input_tokens'] == 3
    assert len(calls) == count
    assert p.last_retried == (count == 2)


def test_recovery_page_only_reads_unresolved_requests(app, monkeypatch):
    from starlette.testclient import TestClient
    from newsflow.distribution.local_access import LaunchSession, LocalAccess
    from bat_distribution.operation import OperatingRequests

    sessions = app.state.sessions
    configured(sessions)
    budget = FakeAPIBudgetService(sessions)
    old = budget.reserve(provider='claude_api', kind='script', request_id='old:recovery-page',
                         model=MODEL, max_output_tokens=100, key_store=Store())
    budget.finish(old.id, status='unknown')
    with sessions.begin() as db:
        db.get(APIRequestReservation, old.id).test_only = False
    monkeypatch.setattr('newsflow.gui.curation_routes.read_studio_settings',
                        lambda _: {'provider':'claude_api', 'model':MODEL})
    launch = LaunchSession(18779)
    url = '/news/curation/request-review'
    with TestClient(OperatingRequests(LocalAccess(app, launch)), base_url=launch.origin,
                    client=('127.0.0.1', 43210)) as client:
        assert client.get(url).status_code == 403
        client.cookies.set(launch.cookie_name, launch.claim(launch.launch_url().split('#')[1]))
        response = client.get(url)
        assert response.status_code == 200
        assert 'old:recovery-page' in response.text
        assert '요청 당시 최대' in response.text
        assert client.post(url).status_code in (403, 422)
    with sessions() as db:
        assert db.get(APIRequestReservation, old.id).status == 'unknown'
    assert not budget.readiness('claude_api', Store(), 'analysis')['ready']


@pytest.mark.parametrize('with_request', [False, True])
def test_restart_distinguishes_unsubmitted_and_possibly_submitted(sessions, with_request):
    configured(sessions)
    request_id = claim(sessions)
    run_id = int(request_id.split(':')[1])
    if with_request:
        request = reserve(FakeAPIBudgetService(sessions), request_id)
    with sessions.begin() as s:
        s.add(AppSetting(key='curation_once:fixture', value=json.dumps({'status':'running','run_id':run_id})))
    with sessions.begin() as s:
        reconcile_claims(s)
        reconcile_claims(s)
    with sessions() as s:
        run = s.get(IntelligenceRun, run_id)
        assert json.loads(s.get(AppSetting, 'curation_once:fixture').value)['status'] == 'failed'
        assert retryable_run(run, s) == (not with_request)
        if with_request:
            assert s.get(APIRequestReservation, request.id).status == 'unknown'


def test_corrupt_article_does_not_displace_valid_source():
    def row(n,title,url):
        return SimpleNamespace(id=n, category='기타', published_at=None, title=title, url=url)
    chosen, info = shortlist([row(1,'기사','https://example.org/1'),row(2,'', 'https://example.org/2'),
                              row(3,'제목','https://[invalid')])
    assert [a.id for a in chosen] == [1]
    assert info['skippedArticleIds'] == [2,3]


def test_crash_between_auth_rejection_and_ledger_close(sessions):
    configured(sessions)
    request_id = claim(sessions)
    run_id = int(request_id.split(':')[1])
    receipt = reserve(FakeAPIBudgetService(sessions), request_id)
    with sessions.begin() as s:
        run = s.get(IntelligenceRun, run_id)
        run.status, run.finished_at = 'failed', utcnow()
        run.result = {'dispatch_state':'rejected','http_status':401}
        s.add(AppSetting(key='curation_once:auth', value=json.dumps({'status':'running','run_id':run_id})))
    with sessions.begin() as s:
        reconcile_claims(s)
        assert s.get(APIRequestReservation, receipt.id).status == 'failed'
        assert retryable_run(s.get(IntelligenceRun, run_id), s)


def test_other_finished_unknown_explicit_review_is_bound_to_unchanged_entry(sessions):
    from newsflow.intelligence.api_settings import APISettingsError, _unknown_fingerprint
    from newsflow.intelligence.news_request_review import acknowledge
    configured(sessions)
    b = FakeAPIBudgetService(sessions)
    old = b.reserve(provider='claude_api',kind='script',request_id='other:1234',model=MODEL,
                    max_output_tokens=100,key_store=Store())
    b.finish(old.id,status='unknown')
    with sessions.begin() as s:
        row=s.get(APIRequestReservation,old.id)
        row.test_only=False
        fingerprint=_unknown_fingerprint(row)
    kwargs=dict(reservation_id=old.id,fingerprint=fingerprint)
    with pytest.raises(APISettingsError):
        acknowledge(sessions,'claude_api',consent=False,**kwargs)
    acknowledge(sessions,'claude_api',consent=True,**kwargs)
    assert b.readiness('claude_api',Store(),'analysis')['ready']
    assert not b.readiness('claude_api',Store(),'script')['ready']
    with sessions.begin() as s:
        row=s.get(APIRequestReservation,old.id)
        assert row.status=='unknown'
        row.estimated_usd='0.001'
    assert not b.readiness('claude_api',Store(),'analysis')['ready']
