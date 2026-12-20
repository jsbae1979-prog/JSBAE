"""Offline planning estimate for direct GPT Image 2.5 generation and edits.

This is an application budgeting estimate, NOT a provider-enforced charge cap.
The published calculator estimates image output; prompt bytes conservatively
estimate input tokens. Actual response usage and provider invoices differ.
No remote calls, credentials, client-supplied prices or cached-input discounts.
"""
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING

from .catalog import IMAGE_MODELS, validate
from newsflow.publishing.service import PublishingError

VERSION = 'openai-image-2.5-standard-2026-11-29-v2'
SOURCE = 'https://developers.openai.com/api/docs/guides/image-generation'
PRICING_SOURCE = 'https://developers.openai.com/api/docs/models/gpt-image-2.5-flare'
CALCULATOR_SOURCE = 'https://developers.openai.com/api/docs/guides/image-generation#calculating-costs'
TEXT_RATE = Decimal('5')
OUTPUT_RATE = Decimal('30')
IMAGE_INPUT_RATE = Decimal('8')
# Conservative planning allowance; provider token usage and bill remain authoritative.
REFERENCE_TOKEN_ALLOWANCE = 65536
MAX_PROMPT_BYTES = 32000

def current(now):
    # A stale timestamp is not evidence that a supplier's published price changed.
    return isinstance(now, (int, float)) and now >= datetime(2026,11,1,tzinfo=timezone.utc).timestamp()

# OpenAI's GPT Image 2.5 calculator, checked on 2026-11-29. The application
# supports exactly these size/quality choices. Values are estimates, not caps.
OUTPUT_TOKENS = {
    '1024x1280': {'low':173, 'medium':378, 'high':1510},
    '1024x1024': {'low':196, 'medium':439, 'high':1756},
    '1024x1536': {'low':158, 'medium':343, 'high':1372},
    '1536x1024': {'low':158, 'medium':343, 'high':1372},
    '864x1536': {'low':120, 'medium':280, 'high':1078},
}

def output_tokens(size,quality):
    try:
        return OUTPUT_TOKENS[size][quality]
    except (KeyError,TypeError):
        raise PublishingError('지원되는 이미지 크기·품질을 선택하세요.') from None

def estimate(selection,prompt,*,now,reference=False,reference_count=None):
    selected=validate('image',{k:selection[k] for k in ('provider','model','size','quality')})
    if selected['model'] not in IMAGE_MODELS or not current(now):
        raise PublishingError('공식 이미지 단가의 확인 기간이 만료됐습니다. 새 단가 확인이 필요합니다.')
    if not isinstance(prompt,str) or not 0<len(prompt.encode('utf8'))<=MAX_PROMPT_BYTES:
        raise PublishingError('이미지 요청의 문구 길이를 확인하세요.')
    incoming=len(prompt.encode('utf8'))
    outgoing=output_tokens(selected['size'],selected['quality'])
    if type(reference) is not bool:
        raise PublishingError('참조 이미지 비용 계산을 확인하세요.')
    if reference_count is None:
        reference_count = 1 if reference else 0
    if type(reference_count) is not int or not 0 <= reference_count <= 2 or (reference and reference_count == 0):
        raise PublishingError('참조 이미지 수를 확인하세요.')
    image_tokens = REFERENCE_TOKEN_ALLOWANCE * reference_count
    amount=(TEXT_RATE*incoming+IMAGE_INPUT_RATE*image_tokens+OUTPUT_RATE*outgoing)/Decimal(1000000)
    # Keep a disclosed 2x planning reserve, rounded upwards to one US cent.
    # Even this reserve cannot guarantee the supplier's final charge.
    reserve=(amount*2).quantize(Decimal('0.01'),rounding=ROUND_CEILING)
    return {'basis':'app_budget_estimate','pricingVersion':VERSION + ('-reference-allowance-v1' if reference_count else ''),
            'estimatedUsd':str(amount),'reserveUsd':str(reserve),
            'estimatedInputTokens':incoming,'estimatedOutputTokens':outgoing,
            'referenceInputTokenAllowance': image_tokens,
            'referenceInputBasis': 'planning_allowance_not_provider_quote' if reference_count else None,
            'inputBasis':'utf8_bytes_estimate','reserveMultiplier':'2',
            'providerChargeCap':False,'billingVerified':False,
            'source':SOURCE,'pricingSource':PRICING_SOURCE,
            'calculatorSource':CALCULATOR_SOURCE,'pricingCheckedOn':'2026-11-29'}

def usage_cost(usage, *, reference=False):
    """Calculate reported token usage; a provider invoice remains authoritative."""
    if not isinstance(usage,dict):return None
    if any(type(usage.get(k)) is not int or not 0<=usage[k]<=10000000
           for k in ('input_tokens','output_tokens','total_tokens')):return None
    if usage['input_tokens']+usage['output_tokens']!=usage['total_tokens']:return None
    output_details = usage.get('output_tokens_details')
    if output_details is not None:
        if (not isinstance(output_details, dict) or output_details.get('text_tokens') != 0
                or type(output_details.get('image_tokens')) is not int
                or output_details['image_tokens'] != usage['output_tokens']): return None
    details = usage.get('input_tokens_details')
    if details is not None:
        if not isinstance(details, dict): return None
        text, image = details.get('text_tokens'), details.get('image_tokens')
        if (type(text) is not int or type(image) is not int or not 0 <= text <= 10000000
                or not 0 <= image <= 10000000 or text + image != usage['input_tokens']): return None
    elif reference:
        return None
    else:
        text, image = usage['input_tokens'], 0
    return str((TEXT_RATE*text+IMAGE_INPUT_RATE*image+OUTPUT_RATE*usage['output_tokens'])/Decimal(1000000))


def manual_quote(studio, identifier, *, now):
    """Read-only estimate bound to the exact saved draft and price version."""
    import hashlib, json
    row = studio.get(identifier)
    refs = row.options.get('references') or ([row.options['reference']] if row.options.get('reference') else [])
    result = estimate(row.options['selection'], row.result['prompt'], now=now, reference_count=len(refs))
    binding = {'id':identifier, 'selection':row.options['selection'], 'prompt':row.result['prompt'],
               'references':refs, 'amount':result['estimatedUsd'], 'pricingVersion':result['pricingVersion']}
    raw = json.dumps(binding, ensure_ascii=False, sort_keys=True, separators=(',',':')).encode('utf8')
    return {'estimatedUsd': result['estimatedUsd'], 'currency':'USD',
            'fingerprint':hashlib.sha256(raw).hexdigest(), 'basis':'estimate', 'billingVerified':False}
