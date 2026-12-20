"""Offline transport and journal pricing regression tests for long studio requests."""
from decimal import Decimal
import json
from types import SimpleNamespace
import pytest

from newsflow.character.authoring import request_body
from newsflow.character.request_scope import operation_for
from newsflow.character.schema import CharacterError
from newsflow.character.studio_director import StudioPlan, SceneReview, director_quote
from newsflow.character.studio_script_audit import Audit
from newsflow.intelligence.api_providers import StudioTextRequest, MAX_REQUEST_BYTES
from newsflow.intelligence.api_settings import FakeAPIBudgetService
from newsflow.intelligence.provider import Options
from test_api_settings import configured

MODEL = 'claude-sonnet-4-6'
OPTIONS = Options(model=MODEL,max_tokens=40000,timeout=120)


def size(value):
    return len(json.dumps(value,ensure_ascii=False,separators=(',',':')).encode())


def test_measured_quote_and_reservation_match(app):
    configured(app.state.sessions)
    author = SimpleNamespace(budget=FakeAPIBudgetService(app.state.sessions))
    rid = 'episode:'+'a'*32+':script:1'
    payload = {'synopsis':'골목의 모험', 'library':[{'appearance':'홍색 우비 '*4400}]}
    request = ('감독',payload,StudioPlan,OPTIONS)
    body = request_body(*request,provider='claude_api')
    assert isinstance(body,StudioTextRequest)
    assert size(body) == body.input_bound > MAX_REQUEST_BYTES
    assert json.loads(body['messages'][0]['content']) == payload
    quote = director_quote(author,MODEL,40000,(request,))
    op = operation_for(kind='script',instruction='감독',payload=payload,model=MODEL,request_id=rid)
    reserved = author.budget.reserve_character(operation=op,provider='claude_api',request_id=rid,kind='script',
        model=MODEL,max_output_tokens=40000,studio_input_bytes=body.input_bound,
        key_store=SimpleNamespace(status=lambda:{'configured':True}))
    assert reserved.reserved_usd == Decimal(quote['estimated_max_usd']) > Decimal('.792')


@pytest.mark.parametrize('schema',[StudioPlan,Audit])
def test_small_and_oversize(schema):
    def send(text):
        return request_body('감독',{'synopsis':text},schema,OPTIONS,'claude_api')
    b = send('가')
    assert type(b) is dict
    expanded = send('가'+'a'*(64053-size(b)))
    assert size(expanded) == expanded.input_bound > MAX_REQUEST_BYTES
    with pytest.raises(CharacterError):
        send('글'*66000)


def test_non_story_contract_unchanged():
    with pytest.raises(CharacterError):
        request_body('화면 검수',{'synopsis':'가'*23000},SceneReview,OPTIONS,'claude_api')
