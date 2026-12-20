"""Durable per-scene image request state; no provider or UI calls here."""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
from uuid import UUID, uuid5

from newsflow.db.models import AppSetting


def _money(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or not 0 <= amount <= 10000:
            raise ValueError
        return amount
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError('작업당 비용을 확인하세요.') from None


def _key(identifier):
    if not isinstance(identifier, str) or not re.fullmatch(r'[a-f0-9]{32}', identifier):
        raise ValueError('장면 작업을 확인하세요.')
    return 'trend.keyframes:' + identifier


def _plan_hash(plan):
    if not isinstance(plan, dict) or not re.fullmatch(r'[a-f0-9]{64}', str(plan.get('sha256', ''))):
        raise ValueError('장면 계획을 확인하세요.')
    payload = {k: v for k, v in plan.items() if k != 'sha256'}
    actual = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
        separators=(',', ':')).encode('utf-8')).hexdigest()
    if actual != plan['sha256']:
        raise ValueError('장면 계획이 변경됐습니다.')
    return actual


def _selection_hash(selection):
    if not isinstance(selection, dict) or not selection:
        raise ValueError('이미지 모델 설정을 확인하세요.')
    try:
        data = json.dumps(selection, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
        if len(data) > 4000:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError('이미지 모델 설정을 확인하세요.') from None
    return hashlib.sha256(data).hexdigest()


class KeyframeJournal:
    def __init__(self, sessions):
        self.sessions = sessions

    def create(self, identifier, plan, *, reserves, limit, selection, authorized):
        if authorized is not True:
            raise ValueError('작업 설정을 확인하세요.')
        key, digest, selection_digest = _key(identifier), _plan_hash(plan), _selection_hash(selection)
        scenes = plan.get('scenes')
        if (not isinstance(scenes, list) or not 2 <= len(scenes) <= 8 or not isinstance(reserves, list)
                or len(reserves) != len(scenes) or [s.get('position') for s in scenes] != list(range(len(scenes)))):
            raise ValueError('장면과 비용 계획을 확인하세요.')
        limits = [_money(value) for value in reserves]
        maximum = _money(limit)
        # A continuation always starts from the previous clip. Some models
        # also support a separately generated destination frame.
        if (not maximum or sum(limits) > maximum or any(
                (scene.get('image_role') in {'start', 'destination'} and cost <= 0)
                or (scene.get('image_role') == 'previous_frame' and cost != 0)
                or scene.get('image_role') not in {'start', 'destination', 'previous_frame'}
                or scene.get('connection') not in {'cut', 'continue'}
                for scene, cost in zip(scenes, limits, strict=True))):
            raise ValueError('장면 이미지 비용이 작업당 한도를 초과합니다.')
        value = {'version': 1, 'plan_hash': digest, 'selection_hash': selection_digest, 'limit': str(maximum),
                 'scenes': [{'position': i, 'image_role': scene['image_role'], 'reserve': str(cost), 'state': 'pending'}
                            for i, (scene, cost) in enumerate(zip(scenes, limits, strict=True))]}
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            row = session.get(AppSetting, key)
            if row:
                old = json.loads(row.value)
                if old.get('plan_hash') != digest or old.get('selection_hash') != selection_digest or old.get('limit') != str(maximum) or [
                    (scene.get('original') or scene)['reserve'] for scene in old['scenes']] != [str(cost) for cost in limits]:
                    raise ValueError('이미 기록된 다른 장면 작업입니다.')
                return deepcopy(old)
            session.add(AppSetting(key=key, value=json.dumps(value, ensure_ascii=False)))
        return deepcopy(value)

    def verify_plan(self, identifier, plan, selection):
        digest = _plan_hash(plan)
        with self.sessions() as session:
            row = session.get(AppSetting, _key(identifier))
            value = json.loads(row.value) if row else None
        if (not isinstance(value, dict) or value.get('plan_hash') != digest
                or value.get('selection_hash') != _selection_hash(selection)):
            raise ValueError('장면 계획과 작업 기록이 일치하지 않습니다.')
        return deepcopy(value)

    def transition(self, identifier, position, *, expected, state, fields=None):
        allowed = {('pending', 'claimed'), ('claimed', 'prepared'), ('claimed', 'failed'),
                   ('prepared', 'requesting'), ('prepared', 'failed'),
                   ('requesting', 'success'), ('requesting', 'failed'), ('requesting', 'unknown'),
                   ('unknown', 'success')}
        if (expected, state) not in allowed or type(position) is not int:
            raise ValueError('장면 작업 상태를 확인하세요.')
        fields = fields or {}
        if not isinstance(fields, dict):
            raise ValueError('장면 작업 기록을 확인하세요.')
        if state == 'prepared' and (set(fields) != {'draft_id'} or type(fields['draft_id']) is not int or fields['draft_id'] < 1):
            raise ValueError('이미지 초안 기록을 확인하세요.')
        if state == 'success' and (set(fields) != {'asset', 'sha256', 'run_id'}
                or not isinstance(fields['asset'], str) or not re.fullmatch(r'studio-[a-f0-9]{64}\.png', fields['asset'])
                or not re.fullmatch(r'[a-f0-9]{64}', str(fields['sha256']))
                or fields['asset'] != 'studio-' + fields['sha256'] + '.png'
                or type(fields['run_id']) is not int or fields['run_id'] < 1):
            raise ValueError('생성한 장면 이미지 기록을 확인하세요.')
        if state not in {'prepared', 'success'} and fields:
            raise ValueError('장면 작업 기록을 확인하세요.')
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            row = session.get(AppSetting, _key(identifier))
            if not row:
                raise ValueError('장면 작업 기록이 없습니다.')
            journal = json.loads(row.value)
            if not 0 <= position < len(journal['scenes']):
                raise ValueError('장면 번호를 확인하세요.')
            scene = journal['scenes'][position]
            if scene['state'] != expected:
                raise ValueError('이미 처리했거나 결과를 확인해야 하는 장면입니다.')
            if state == 'requesting' and scene.get('repair_prompt'):
                from .scene_inspection import check_corrective_call_limit
                check_corrective_call_limit(session,identifier,position,'image')
            if state == 'claimed':
                if scene.get('image_role') not in {'start', 'destination'}:
                    raise ValueError('이어지는 장면은 앞 영상의 마지막 프레임을 사용합니다.')
                suffix = ':correction' if scene.get('repair_prompt') else ''
                scene['request_id'] = uuid5(UUID(identifier), f'image:{position}{suffix}').hex
            scene.update(fields, state=state)
            row.value = json.dumps(journal, ensure_ascii=False)
            return deepcopy(scene)
