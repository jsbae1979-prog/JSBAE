"""Durable per-request audio cost reservation using the existing API ledger."""
from datetime import datetime, timezone
from decimal import Decimal, ROUND_UP
import json
import re
from uuid import uuid4

from sqlalchemy import select
from newsflow.db.models import APIRequestReservation, AppSetting, utcnow
from newsflow.intelligence.api_settings import _read, _limit_reasons, month_start

from .speech_transcription import MODEL, TranscriptionError

# Official model listing checked on 2026-12-02. Expire rather than silently use stale pricing.
RATE_USD_PER_MINUTE = Decimal('0.0045')
PRICE_VALID_FROM = datetime(2026, 12, 1, tzinfo=timezone.utc)
PRICE_VALID_UNTIL = datetime(2027, 1, 2, tzinfo=timezone.utc)


def estimate(seconds):
    return (seconds * RATE_USD_PER_MINUTE / 60).quantize(Decimal('0.000001'), rounding=ROUND_UP)


class TranscriptionLedger:
    def __init__(self, sessions, *, clock=utcnow, fake=False):
        self.sessions, self.clock, self.fake = sessions, clock, fake

    def reserve(self, *, request_id, video_id, seconds, model, max_cost_usd, key_store):
        now = self.clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        if (not re.fullmatch(r'[a-f0-9]{32}', str(request_id)) or
                not re.fullmatch(r'[A-Za-z0-9_-]{11}', str(video_id)) or model != MODEL or
                not PRICE_VALID_FROM <= now < PRICE_VALID_UNTIL):
            raise TranscriptionError('음성 전사 모델과 요금 기준을 확인하세요.')
        # Reserve for the longest accepted clip, not a potentially rounded media duration.
        bound = estimate(Decimal(240))
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            key = 'trend-transcription:' + request_id
            if session.scalar(select(APIRequestReservation.id).where(APIRequestReservation.request_id == key)):
                raise TranscriptionError('이미 기록된 음성 요청입니다. 자동 재전송하지 않습니다.')
            settings = _read(session, 'openai')
            rows = list(session.scalars(select(APIRequestReservation).where(APIRequestReservation.provider == 'openai')))
            # A finished, uncertain transcription belongs to a previous request.
            # Preserve its record and prevent reuse of its request ID, but allow a
            # separately initiated transcription. Active reservations and unknown
            # requests for other capabilities continue to block as before.
            prior_transcriptions = {row.id for row in rows
                if row.kind == 'transcription' and row.status == 'unknown'
                and row.finished_at is not None and row.request_id != key}
            reasons = _limit_reasons(settings, rows, now, capability='script',
                                     scoped_unknowns=prior_transcriptions)
            monthly = sum((Decimal(row.estimated_usd or '0') for row in rows if row.created_at >= month_start(now)), Decimal(0))
            if (not key_store.status().get('configured') or reasons or bound > max_cost_usd
                    or (settings.request_limit_usd > 0 and bound > settings.request_limit_usd)
                    or (settings.monthly_limit_usd > 0 and monthly + bound > settings.monthly_limit_usd)
                    or (settings.account_remaining_usd is not None and bound > settings.account_remaining_usd)):
                raise TranscriptionError('OpenAI 설정 또는 작업당 사용 한도를 확인하세요.')
            reservation = APIRequestReservation(id=uuid4().hex, request_id=key, provider='openai',
                kind='transcription', model=model, status='reserved', reserved_usd=str(bound),
                bounds={'accounting': 'duration_estimate', 'max_seconds': str(seconds), 'video_id': video_id},
                prices={'per_minute_usd': str(RATE_USD_PER_MINUTE), 'verified': '2026-12-02'},
                usage={}, test_only=self.fake, created_at=now)
            session.add(reservation)
            return reservation.id

    def finish(self, reservation_id, *, status, result, video_id, text):
        if status not in {'success', 'unknown', 'not_sent'}:
            raise TranscriptionError('음성 전사 기록을 확인하세요.')
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            row = session.get(APIRequestReservation, reservation_id)
            if not row or row.status != 'reserved' or row.kind != 'transcription' or row.bounds.get('video_id') != video_id:
                raise TranscriptionError('음성 전사 상태가 변경됐습니다.')
            if status == 'success':
                if not isinstance(text, str) or not text or len(text) > 20000:
                    raise TranscriptionError('음성 전사 결과를 확인하세요.')
                # The charge is an upper-bound estimate; provider billing is not claimed.
                row.estimated_usd = row.reserved_usd
                row.usage = {'accounting': 'estimated_duration_bound'}
                session.add(AppSetting(key='trend.transcript:' + row.request_id.split(':', 1)[1],
                    value=json.dumps({'video_id': video_id, 'text': text, 'source': 'audio_transcription'}, ensure_ascii=False)))
                row.status = 'success'
            else:
                row.status = 'failed' if status == 'not_sent' else 'unknown'
                if status == 'unknown' and isinstance(result, dict):
                    reason = result.get('failure_reason')
                    if reason in {'authentication', 'rate_limit', 'request', 'service', 'connection', 'response', 'empty_text', 'unknown'}:
                        row.usage = {'failure_reason': reason}
                if status == 'not_sent':
                    row.estimated_usd = '0'
            row.finished_at = self.clock()
