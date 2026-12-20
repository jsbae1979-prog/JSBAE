"""Local review of finished unknown requests from another operation for new news analyses."""
from sqlalchemy import select
from newsflow.db.models import APIRequestReservation, AppSetting
from newsflow.intelligence.api_settings import APISettingsError, _read, _unknown_fingerprint
from newsflow.publishing.request_scope import reviewed_posting_unknowns


def risk_reviews(session, settings, rows):
    reviewed = reviewed_posting_unknowns(session, settings, rows)
    reviews = []
    for r in rows:
        if (r.status != 'unknown' or not r.finished_at or r.test_only or r.provider != settings.provider
                or (r.kind == 'analysis' and r.model == settings.model) or r.id in reviewed):
            continue
        fingerprint = _unknown_fingerprint(r)
        saved = session.get(AppSetting, 'news.analysis-risk:' + r.id)
        reviews.append({'id':r.id, 'request_id':r.request_id, 'model':r.model,
                        'kind':r.kind, 'upper':r.reserved_usd, 'fingerprint':fingerprint,
                        'acknowledged':bool(saved and saved.value == settings.model + ':' + fingerprint)})
    return reviewed, reviews


def approved_ids(session, settings, rows):
    previous, reviews = risk_reviews(session, settings, rows)
    return previous | {r['id'] for r in reviews if r['acknowledged']}


def acknowledge(sessions, provider, *, reservation_id, fingerprint, consent):
    if consent is not True:
        raise APISettingsError('기존 요청의 과금 위험을 확인하세요.')
    with sessions.begin() as session:
        session.connection().exec_driver_sql('BEGIN IMMEDIATE')
        settings = _read(session, provider)
        r = session.get(APIRequestReservation, reservation_id)
        reviews = risk_reviews(session, settings, [r])[1] if r else []
        if not reviews or reviews[0]['fingerprint'] != fingerprint:
            raise APISettingsError('요청 상태가 변경되었습니다. 이전 요청을 다시 확인하세요.')
        session.merge(AppSetting(key='news.analysis-risk:' + r.id, value=settings.model + ':' + fingerprint))
