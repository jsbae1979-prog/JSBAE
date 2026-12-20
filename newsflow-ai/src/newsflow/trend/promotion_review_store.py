"""Durable, single-attempt approval records for one search-result AI review.

This layer performs no provider calls itself. Its caller supplies a verified
quote and executes a claimed request under the existing provider authority.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from uuid import uuid4

from newsflow.db.models import AppSetting
from .promotion_ai import INSTRUCTION, MAX_OUTPUT_TOKENS, candidate_payload

PREFIX = 'trend.promotion-review:'


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':')).encode('utf8')).hexdigest()


def _now(clock):
    value = clock()
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError('광고 판별 시각을 확인하세요.')
    return value.astimezone(timezone.utc)


class PromotionReviewStore:
    def __init__(self, sessions, *, clock=lambda: datetime.now(timezone.utc)):
        self.sessions, self.clock = sessions, clock

    def prepare(self, candidates, *, provider, model, estimate_usd):
        from decimal import Decimal, InvalidOperation
        if provider not in {'openai', 'claude_api'} or not isinstance(model, str) or not model:
            raise ValueError('광고 판별 모델을 확인하세요.')
        try:
            amount = Decimal(str(estimate_usd))
            if not amount.is_finite() or amount <= 0:
                raise ValueError
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError('예상 비용을 확인할 수 없습니다.') from None
        payload = candidate_payload(candidates)
        request_id = uuid4().hex
        now = _now(self.clock)
        bound = {'request_id': request_id, 'provider': provider, 'model': model,
                 'candidate_hash': _digest(payload), 'estimate_usd': str(amount),
                 'instruction_hash': hashlib.sha256(INSTRUCTION.encode('utf8')).hexdigest(),
                 'max_output_tokens': MAX_OUTPUT_TOKENS,
                 'expires_at': (now + timedelta(minutes=10)).isoformat()}
        record = {'version': 1, 'bound': bound, 'quote_token': _digest(bound),
                  'payload': payload, 'state': 'prepared'}
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            session.add(AppSetting(key=PREFIX + request_id,
                value=json.dumps(record, ensure_ascii=False, sort_keys=True)))
        return {'request_id': request_id, 'quote_token': record['quote_token'],
                'estimate_usd': str(amount), 'currency': 'USD', 'candidate_count': len(payload['videos'])}

    def claim(self, request_id, quote_token, *, consent, provider, model, estimate_usd):
        if (consent is not True or not re.fullmatch(r'[a-f0-9]{32}', str(request_id))
                or not re.fullmatch(r'[a-f0-9]{64}', str(quote_token))):
            raise ValueError('이번 광고 판별 비용 동의를 확인하세요.')
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            row = session.get(AppSetting, PREFIX + request_id)
            try:
                record = json.loads(row.value) if row else {}
                bound = record['bound']
                expires = datetime.fromisoformat(bound['expires_at'])
                if (record.get('version') != 1 or record.get('state') != 'prepared'
                        or bound['request_id'] != request_id or record['quote_token'] != quote_token
                        or _digest(bound) != quote_token or _digest(record['payload']) != bound['candidate_hash']
                        or bound['provider'] != provider or bound['model'] != model
                        or bound['instruction_hash'] != hashlib.sha256(INSTRUCTION.encode('utf8')).hexdigest()
                        or bound['max_output_tokens'] != MAX_OUTPUT_TOKENS
                        or bound['estimate_usd'] != str(estimate_usd)
                        or expires.tzinfo is None or _now(self.clock) >= expires):
                    raise ValueError
                candidate_payload(record['payload']['videos'])
            except (KeyError, TypeError, ValueError):
                raise ValueError('검색 결과나 예상 비용이 바뀌었거나 이미 요청했습니다.') from None
            record['state'] = 'claimed'
            row.value = json.dumps(record, ensure_ascii=False, sort_keys=True)
        return record['payload']['videos']

    def finish(self, request_id, *, decisions=None):
        from .promotion_ai import Decisions
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            row = session.get(AppSetting, PREFIX + request_id)
            try:
                record = json.loads(row.value) if row else {}
                if record.get('state') != 'claimed':
                    raise ValueError
                if decisions is None:
                    record['state'] = 'unknown'
                else:
                    result = Decisions.model_validate(decisions)
                    if {item.video_id for item in result.items} != {r['video_id'] for r in record['payload']['videos']}:
                        raise ValueError
                    record['state'], record['decisions'] = 'completed', result.model_dump()
                row.value = json.dumps(record, ensure_ascii=False, sort_keys=True)
            except (KeyError, TypeError, ValueError):
                raise ValueError('광고 판별 기록을 확인하세요.') from None
