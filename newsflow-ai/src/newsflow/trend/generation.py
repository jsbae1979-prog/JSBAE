"""One-shot trend story generation using the app's budgeted authoring service."""
from decimal import Decimal, InvalidOperation
import re

from newsflow.intelligence.provider import Options
from .creative_brief import INSTRUCTION, make_brief
from .story import Story
from .reference_analysis import ReferenceAnalysis


def generate_story(author, *, topic, references, provider, model, request_id, limit, authorized,
                   reference_analysis=None):
    """The caller owns persistence and reservations; this function never retries."""
    if authorized is not True:
        raise ValueError('저장된 제작 설정을 확인하세요.')
    if provider not in {'openai', 'claude_api'} or not re.fullmatch(r'[a-f0-9]{32}', str(request_id)):
        raise ValueError('스토리 생성 설정을 확인하세요.')
    try:
        ceiling = Decimal(str(limit))
        if not ceiling.is_finite() or ceiling <= 0 or ceiling > 10000:
            raise ValueError
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError('작업당 한도를 확인하세요.') from None
    payload = make_brief(topic, references)
    if reference_analysis is not None:
        if (not isinstance(reference_analysis, dict)
                or reference_analysis.get('video_id') not in {r.video_id for r in references}):
            raise ValueError('분석 결과와 선택한 영상이 일치하지 않습니다.')
        analysis = ReferenceAnalysis.model_validate(reference_analysis.get('analysis'))
        payload['reference_structure'] = analysis.model_dump()
    options = Options(model=model, max_tokens=3000, timeout=120)
    result = author.generate(INSTRUCTION, payload, Story, options, provider=provider,
                             request_id=request_id, consent=True, kind='script',
                             max_reserved_usd=str(ceiling))
    return Story.model_validate(result)
