"""One newly reviewed character story request; no provider calls here."""
from dataclasses import asdict, dataclass
import re
from newsflow.character.story_review import StoryReviewRequest, fingerprint
from newsflow.character.schema import CharacterError
from newsflow.intelligence.api_providers import MAX_REQUEST_BYTES
from newsflow.intelligence.api_settings import APISettingsError, _prices, _read, _reasons
from newsflow.db.models import utcnow

@dataclass(frozen=True)
class StoryCostRequest:
    service: object
    job_id: str
    token: str = ''
    consent: bool = False

    def context(self, *, writing=False):
        return StoryReviewRequest(self.service,self.job_id).context(writing=writing)

def _document(budget, settings, context):
    if settings.provider != context['provider'] or settings.model != context['model']:
        raise APISettingsError('스토리 모델이 변경됐습니다.')
    usd = budget._cost({'prompt_tokens':MAX_REQUEST_BYTES,'completion_tokens':4000,'search_calls':0}, _prices(settings))
    if usd <= 0: raise APISettingsError('스토리 예상 비용을 확인하세요.')
    body={'scope':'one_character_story','context':context,'settings':asdict(settings),'estimated_max_usd':str(usd)}
    return {'token':fingerprint(body),'estimated_max_usd':str(usd),'model':context['model']}

def preview(service, authoring, job_id):
    try:
        request=StoryCostRequest(service,job_id); context=request.context()
        budget=authoring.budget; store=authoring.keys.get(context['provider'])
        with budget.sessions() as session:
            settings=_read(session,context['provider'])
            reasons=_reasons(settings,store.status() if store else {},'script',utcnow(),fake=budget.test_only)
            reasons=[reason for reason in reasons if reason!='1회 실행 비용 한도 필요']
            if reasons: raise APISettingsError('스토리 모델 연결을 확인하세요.')
            document=_document(budget,settings,context)
        return {'ready':True,**document}
    except (APISettingsError,CharacterError,ValueError,TypeError,KeyError,OSError,AttributeError,ArithmeticError):
        return {'ready':False,'message':'스토리 모델과 요금 정보를 확인하세요. 유료 요청은 보내지 않았습니다.'}

def consume(budget, settings, review, *, request_id, kind, model, max_output_tokens):
    if (not isinstance(review,StoryCostRequest) or review.consent is not True
            or not isinstance(review.token,str) or not re.fullmatch(r'[a-f0-9]{64}',review.token)
            or kind!='script' or model!=settings.model or max_output_tokens!=4000):
        raise APISettingsError('이번 스토리의 예상 비용 승인을 확인하세요.')
    context=review.context(writing=True)
    if context['request_id']!=request_id or _document(budget,settings,context)['token']!=review.token:
        raise APISettingsError('스토리나 비용 정보가 변경됐습니다. 다시 확인하세요.')
