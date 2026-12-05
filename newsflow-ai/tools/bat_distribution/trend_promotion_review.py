"""Scoped, explicitly approved AI review of one stored public search result."""
from newsflow.intelligence.api_settings import _prices, read_api_settings
from newsflow.intelligence.api_providers import MAX_REQUEST_BYTES
from newsflow.intelligence.settings import read_studio_settings
from newsflow.trend.promotion_ai import MAX_OUTPUT_TOKENS, review_candidates
from newsflow.trend.promotion_review_store import PromotionReviewStore
from .character_authoring import _REQUEST


def _settings(app):
    selection = read_studio_settings(app.state.sessions)
    provider, model = selection['provider'], selection['model']
    if provider not in {'openai', 'claude_api'}:
        raise ValueError('AI 광고 판별 모델을 설정하세요.')
    settings = read_api_settings(app.state.sessions, provider)
    owner = app.state.character._character_authoring_connection
    if settings.model != model:
        raise ValueError('AI 광고 판별 모델 설정을 확인하세요.')
    readiness = owner.authoring.budget.readiness(provider, owner.authoring.keys.get(provider), capability='script')
    if readiness.get('ready') is not True:
        raise ValueError('AI 광고 판별 연결과 사용 설정을 확인하세요.')
    amount = owner.authoring.budget._cost({'prompt_tokens': MAX_REQUEST_BYTES,
        'completion_tokens': MAX_OUTPUT_TOKENS, 'search_calls': 0}, _prices(settings))
    if amount <= 0:
        raise ValueError('광고 판별 예상 비용을 확인할 수 없습니다.')
    return owner, provider, model, str(amount)


def prepare(app, candidates):
    owner, provider, model, amount = _settings(app)
    from newsflow.character.authoring import request_body
    from newsflow.intelligence.provider import Options
    from newsflow.trend.promotion_ai import INSTRUCTION, Decisions, candidate_payload
    # Match the actual wire size and provider schema before offering a quote.
    request_body(INSTRUCTION, candidate_payload(candidates), Decisions,
                 Options(model=model, max_tokens=MAX_OUTPUT_TOKENS, timeout=120), provider)
    quote = PromotionReviewStore(app.state.sessions).prepare(candidates, provider=provider,
                                                             model=model, estimate_usd=amount)
    return {**quote, 'provider': provider, 'model': model}


def execute(app, *, request_id, quote_token, consent):
    if consent is not True or _REQUEST.get() is not None:
        raise ValueError('이번 광고 판별 실행을 확인하세요.')
    owner, provider, model, amount = _settings(app)
    store = PromotionReviewStore(app.state.sessions)
    rows = store.claim(request_id, quote_token, consent=True, provider=provider, model=model, estimate_usd=amount)
    payload = {'videos': rows}
    context = {'owner':owner, 'action':'trend_promotion_review', 'model':model,
               'request_id':request_id, 'payload':payload, 'limit':amount}
    token = _REQUEST.set(context)
    try:
        result = review_candidates(owner.authoring, rows, provider=provider, model=model,
                                   request_id=request_id, authorized=True, max_cost_usd=amount)
        store.finish(request_id, decisions=result['decisions'])
        return result
    except Exception:
        store.finish(request_id)
        raise ValueError('AI 광고 판별 결과를 확인하지 못했습니다. 기존 검색 결과를 유지합니다.') from None
    finally:
        _REQUEST.reset(token)
