"""Repair local curation bookkeeping only while the owner locks are held."""
import json

from sqlalchemy import select
from newsflow.db.models import AppSetting, APIRequestReservation, IntelligenceRun, utcnow


def reconcile_claims(session):
    for claim in session.scalars(select(AppSetting).where(AppSetting.key.like("curation_once:%"))):
        try:
            record = json.loads(claim.value)
        except (TypeError, ValueError):
            continue
        if not isinstance(record, dict) or record.get('status') != 'running':
            continue
        run_id = record.get('run_id')
        if not run_id:
            # The run ID is persisted by on_run before reservation or dispatch.
            if record.get('kind') == 'analysis':
                claim.value = json.dumps({**record, 'status': 'failed'})
            continue
        run = session.get(IntelligenceRun, run_id)
        if not run or run.kind != 'analysis' or run.provider not in ('claude_api', 'openai'):
            continue
        request = session.scalar(select(APIRequestReservation).where(
            APIRequestReservation.request_id == f'intelligence:{run.id}'))
        if request and (request.provider != run.provider or request.kind != 'analysis'):
            continue
        if request and request.status == 'reserved':
            result = run.result or {}
            proven = run.status == 'failed' and (
                result.get('dispatch_state') == 'not_sent' or
                (result.get('dispatch_state') == 'rejected' and result.get('http_status') in (401,403,429)))
            if proven and not any((request.usage or {}).values()):
                request.status, request.estimated_usd = 'failed', '0.000000'
                request.usage = {'prompt_tokens':0,'completion_tokens':0,'search_calls':0}
            else:
                request.status = 'unknown'
            request.finished_at = utcnow()
        if run.status in ('running', 'interrupted', 'unknown'):
            run.status, run.finished_at = 'failed', run.finished_at or utcnow()
            run.message = '기사 분석 도중 이전 실행이 종료되었습니다.'
            run.result = {**(run.result or {}), 'failure_code': 'interrupted',
                          'dispatch_state': 'sent_or_unknown' if request else 'not_sent'}
        if run.status in ('success', 'failed'):
            claim.value = json.dumps({**record, 'status': run.status})


def failure_detail(session, run, fallback):
    from newsflow.intelligence.api_settings import (
        _read, _unknown_analysis_reviews, _confirmed_rejections, _limit_reasons)
    from newsflow.intelligence.news_request_review import approved_ids

    result = run.result or {}
    if result.get('dispatch_state') == 'not_sent':
        if run.message != '진행 중이거나 결과 불명인 API 요청이 있어 새 호출을 차단합니다.':
            return 'API 전송 전에 중단됐습니다. 기사와 모델 설정을 확인한 뒤 다시 분석할 수 있습니다.'
        rows = list(session.scalars(select(APIRequestReservation).where(
            APIRequestReservation.provider == run.provider,
            APIRequestReservation.status.in_(['reserved', 'unknown']))))
        settings = _read(session, run.provider)
        reviewed = {r['id'] for r in _unknown_analysis_reviews(session, settings, rows) if r['acknowledged']}
        if any(r.status == 'reserved' for r in rows):
            return '이번 요청은 전송되지 않았습니다. 같은 API에서 처리 중인 요청이 끝난 뒤 다시 분석하세요.'
        if _limit_reasons(settings, rows, utcnow(), capability='analysis', acknowledged=reviewed,
                          rejected=_confirmed_rejections(session, rows),
                          scoped_unknowns=approved_ids(session, settings, rows)):
            return '이번 요청은 전송되지 않았습니다. 설정에서 이전 API 요청의 처리·과금 기록을 확인한 뒤 새 분석을 승인하세요.'
        return '이전 API 요청 때문에 전송 전에 중단됐습니다. 현재 차단이 해소되어 ‘다시 분석하기’를 사용할 수 있습니다.'
    if result.get('http_status') in (401, 403):
        return 'Claude가 인증 또는 권한을 거절했습니다. API 키와 모델 접근 권한을 확인한 뒤 다시 분석하세요.'
    if result.get('http_status') == 429:
        return 'Claude의 요청 한도에 도달했습니다. 잠시 뒤 다시 분석하세요.'
    if result.get('failure_code') in ('interrupted', 'ai_timeout', 'ai_unavailable'):
        return '응답을 확인하기 전에 연결이 끊겼습니다. 설정에서 공급사 사용량과 결과 불명 기록을 검토한 뒤 새 분석을 승인하세요.'
    if (result.get('analysis_failure') or {}).get('failure_reason'):
        from newsflow.intelligence.provider import AnalysisResponseError
        from newsflow.intelligence.curation import CurationValidationError
        reason = result['analysis_failure']['failure_reason']
        why = CurationValidationError.MESSAGES.get(reason) or AnalysisResponseError.MESSAGES.get(reason)
        diagnostic = result['analysis_failure']
        if reason == 'curation_numbers':
            field = {'summary': '기사 요약', 'reason': '선정 이유', 'feed_title': '피드 제목',
                     'feed_description': '피드 설명'}.get(diagnostic.get('number_field'))
            check = diagnostic.get('number_check') or {}
            rank, count = check.get('position'), check.get('unmatched_count')
            if field and type(rank) is int and type(count) is int:
                why = f'TOP {rank} {field}에서 배정된 기사에 없는 수치 {count}개가 발견됐습니다.'
                if check.get('origin_hint') == 'other_article_only':
                    why += ' 다른 기사의 수치가 섞였습니다.'
        action = ('저장된 응답을 검토하세요.' if 'wire_candidate' in result or 'review_candidate' in result
                  else '사용량을 확인한 뒤 다시 분석하세요.')
        return (why or '분석 응답 검증에 실패했습니다.') + ' ' + action
    return fallback
