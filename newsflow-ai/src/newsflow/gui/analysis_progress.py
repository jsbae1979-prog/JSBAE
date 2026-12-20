"""Read-only status for the exact stored curation claim; never invokes AI."""
from datetime import datetime, timezone
import hashlib
import json
from fastapi import HTTPException
from newsflow.db.models import AppSetting, IntelligenceRun
from newsflow.intelligence.curation import WORKSPACE_TOP_K, CURATION_TIMEOUT_SECONDS

def retryable_run(run, session=None):
    """Only a finished, definite failure can receive a fresh, explicit paid request."""
    if not run or run.kind != 'analysis' or run.status != 'failed' or not run.finished_at:
        return False
    result=run.result or {}
    from newsflow.intelligence.curation import CurationValidationError
    reason=result.get('analysis_failure',{}).get('failure_reason')
    if session is not None and result.get('dispatch_state') in ('rejected', 'sent_or_unknown'):
        from sqlalchemy import select
        from newsflow.db.models import APIRequestReservation
        from newsflow.intelligence.api_settings import _read, _unknown_analysis_reviews
        reservation = session.scalar(select(APIRequestReservation).where(
            APIRequestReservation.request_id == f'intelligence:{run.id}'))
        if reservation is not None and reservation.provider == run.provider and reservation.kind == 'analysis':
            if reservation.status in ('unknown', 'reserved'):
                reviews = _unknown_analysis_reviews(session, _read(session, run.provider), [reservation])
                return bool(reviews and reviews[0]['acknowledged'])
            if reservation.status == 'failed' and reservation.finished_at:
                return True
            return False
    return (result.get('dispatch_state') == 'not_sent' or
            reason in {'analysis_schema','result_json','response_text','source_binding'} or
            reason in CurationValidationError.MESSAGES)


def status(sessions, ctx, collection_context_id):
    if collection_context_id != ctx['run_id']:
        raise HTTPException(409, '수집 회차가 바뀌었습니다. 이전 요청의 작업 기록을 확인하세요.')
    ai=ctx['ai']
    identity=['analysis',ctx['run_id'],sorted(a.id for a in ctx['articles']),ai['provider'],ai['model'],WORKSPACE_TOP_K]
    key='curation_once:'+hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()[:36]
    now=datetime.now(timezone.utc)
    result={'state':'pending','runId':None,'elapsedSeconds':0,'canRetry':False,'checkedAt':now.isoformat()}
    with sessions() as session:
        claim=session.get(AppSetting,key)
        if not claim:return result
        try:record=json.loads(claim.value)
        except (TypeError,ValueError):return {**result,'state':'unknown'}
        run=session.get(IntelligenceRun,record['run_id']) if record.get('run_id') else None
        if not run:return {**result,'state':'failed' if record.get('status')=='failed' else 'unknown'}
        start=run.created_at.replace(tzinfo=timezone.utc) if run.created_at.tzinfo is None else run.created_at
        end=run.finished_at or now
        if end.tzinfo is None:end=end.replace(tzinfo=timezone.utc)
        elapsed=max(0,int((end-start).total_seconds()))
        state={'running':'running','success':'success','failed':'failed','unknown':'unknown'}.get(run.status,'unknown')
        if state=='running' and elapsed>CURATION_TIMEOUT_SECONDS+30:state='delayed'
        # Fixed reason text only. Do not return response bodies, prompts, credentials or exception messages.
        reason=(run.result or {}).get('analysis_failure',{}).get('failure_reason')
        detail=('AI 응답을 받았지만 결과 형식 검사를 통과하지 못했습니다.'
                if reason in {'analysis_schema','curation_schema','result_json'} else
                '분석을 완료하지 못했습니다. 저장된 실패 기록을 확인하세요.') if state=='failed' else ''
        if state == 'failed':
            from .analysis_recovery import failure_detail
            detail = failure_detail(session, run, detail)
        needs_review = state == 'failed' and ('과금 기록을 확인' in detail )
        if state == 'failed' and (run.result or {}).get('dispatch_state') == 'sent_or_unknown':
            from sqlalchemy import select
            from newsflow.db.models import APIRequestReservation as R
            receipt = session.scalar(select(R).where(R.request_id == f'intelligence:{run.id}', R.status == 'unknown'))
            if receipt and not retryable_run(run, session):
                needs_review = True
        if state == 'success':
            if (run.result or {}).get('source_repair'):
                detail = run.message
            result['titles'] = [row['feed_copy']['title'] for row in (run.result or {}).get('ranking', [])[:3]
                                if isinstance(row, dict) and isinstance(row.get('feed_copy'), dict)
                                and isinstance(row['feed_copy'].get('title'), str)]
        return {**result,'state':state,'canReviewRisk':needs_review,'runId':run.id,'elapsedSeconds':elapsed,'elapsedMilliseconds':max(0, round((end-start).total_seconds()*1000)),
                'canReview': state == 'failed' and any(isinstance((run.result or {}).get(k), dict)
                                                       for k in ('review_candidate', 'wire_candidate')),
                'canRetry':not needs_review and '처리 중인 요청이 끝난 뒤' not in detail and record.get('status')=='failed' and retryable_run(run, session),
                'startedAt':start.isoformat(),'finishedAt':end.isoformat() if run.finished_at else None,'detail':detail}
