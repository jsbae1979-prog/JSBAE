"""Separate durable request records for generated-scene speech verification."""
from datetime import timezone
from decimal import Decimal, InvalidOperation
import json
import re
from uuid import uuid4

from sqlalchemy import select
from newsflow.db.models import APIRequestReservation, AppSetting, utcnow
from newsflow.intelligence.api_settings import _read, _limit_reasons, month_start
from newsflow.trend.transcription_ledger import estimate, PRICE_VALID_FROM, PRICE_VALID_UNTIL


class GeneratedSpeechLedger:
    def __init__(self, sessions, *, max_remaining_usd, key_store, clock=utcnow, fake=False):
        self.sessions, self.key_store, self.clock, self.fake = sessions, key_store, clock, fake
        try:
            self.maximum = Decimal(str(max_remaining_usd))
            if not self.maximum.is_finite() or self.maximum <= 0:
                raise ValueError
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError('남은 작업 한도를 확인하세요.') from None

    def reserve(self, *, request_id, binding):
        now = self.clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        try:
            seconds = Decimal(str(binding['seconds']))
            valid = (re.fullmatch(r'[a-f0-9]{32}', request_id)
                     and re.fullmatch(r'[a-f0-9]{32}', binding['run_id'])
                     and re.fullmatch(r'[a-f0-9]{64}', binding['sha256'])
                     and type(binding['position']) is int and 0 <= binding['position'] < 8
                     and binding['model'] == 'gpt-transcribe'
                     and seconds.is_finite() and 0 < seconds <= 60
                     and PRICE_VALID_FROM <= now < PRICE_VALID_UNTIL)
        except (KeyError, TypeError, ValueError, InvalidOperation):
            valid = False
        if not valid:
            raise ValueError('장면 전사 요청과 요금 기준을 확인하세요.')
        # Reserve the maximum accepted scene length; no actual invoice is inferred.
        bound = estimate(Decimal(60))
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            key = 'trend-scene-speech:' + request_id
            if session.scalar(select(APIRequestReservation.id).where(APIRequestReservation.request_id == key)):
                raise ValueError('이미 기록된 장면 전사 요청입니다.')
            settings = _read(session, 'openai')
            rows = list(session.scalars(select(APIRequestReservation).where(APIRequestReservation.provider == 'openai')))
            # A completed but uncertain transcription is a different request.
            # Preserve it and disallow reuse of its request ID; do not let it
            # prevent this separately authorized scene from being checked.
            prior_transcriptions = {row.id for row in rows
                if row.kind == 'transcription' and row.status == 'unknown'
                and row.finished_at is not None and row.request_id != key}
            reasons = _limit_reasons(settings, rows, now, capability='script',
                                     scoped_unknowns=prior_transcriptions)
            def created_utc(row):
                value = row.created_at
                return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
            monthly = sum((Decimal(row.estimated_usd or '0') for row in rows
                           if created_utc(row) >= month_start(now)), Decimal(0))
            if (not self.key_store.status().get('configured') or reasons or bound > self.maximum
                    or (settings.request_limit_usd > 0 and bound > settings.request_limit_usd)
                    or (settings.monthly_limit_usd > 0 and monthly + bound > settings.monthly_limit_usd)
                    or (settings.account_remaining_usd is not None and bound > settings.account_remaining_usd)):
                raise ValueError('음성 전사 설정 또는 작업당 한도를 확인하세요.')
            row = APIRequestReservation(id=uuid4().hex, request_id=key, provider='openai',
                kind='transcription', model='gpt-transcribe', status='reserved', reserved_usd=str(bound),
                bounds={'purpose':'generated_scene_speech', **binding},
                prices={'per_minute_usd':str(estimate(Decimal(60))), 'verified':'2026-12-02'},
                usage={}, test_only=self.fake, created_at=now)
            session.add(row)
            return row.id

    def lookup(self, *, request_id, binding):
        """Read an existing result; uncertain and inflight requests are never retried."""
        key = 'trend-scene-speech:' + request_id
        with self.sessions() as session:
            row = session.scalar(select(APIRequestReservation).where(APIRequestReservation.request_id == key))
            if not row:
                return None
            if row.bounds != {'purpose':'generated_scene_speech', **binding}:
                raise ValueError('이전 장면 전사와 요청이 일치하지 않습니다.')
            if row.status != 'success':
                raise ValueError('이전 장면 전사 결과를 확인하세요. 자동 재전송하지 않습니다.')
            saved = session.get(AppSetting, 'trend.scene-transcript:' + request_id)
            try:
                record = json.loads(saved.value) if saved else None
                if not isinstance(record, dict) or record.get('binding') != binding or not isinstance(record.get('text'), str):
                    raise ValueError
            except (ValueError, TypeError):
                raise ValueError('저장된 장면 전사 기록을 확인하세요.') from None
            return record['text']

    def finish(self, reservation, *, status, text, binding):
        if status not in {'success', 'unknown', 'not_sent'}:
            raise ValueError('장면 전사 상태를 확인하세요.')
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            row = session.get(APIRequestReservation, reservation)
            if not row or row.status != 'reserved' or row.bounds != {'purpose':'generated_scene_speech', **binding}:
                raise ValueError('장면 전사 기록이 일치하지 않습니다.')
            if status == 'success':
                if not isinstance(text, str) or len(text) > 20000:
                    raise ValueError('장면 전사 결과를 확인하세요.')
                row.status, row.estimated_usd = 'success', row.reserved_usd
                row.usage = {'accounting':'estimated_duration_bound'}
                key = 'trend.scene-transcript:' + row.request_id.split(':', 1)[1]
                session.add(AppSetting(key=key, value=json.dumps({'binding':binding,'text':text},ensure_ascii=False)))
            else:
                row.status = 'failed' if status == 'not_sent' else 'unknown'
                if status == 'not_sent': row.estimated_usd = '0'
            row.finished_at = self.clock()
