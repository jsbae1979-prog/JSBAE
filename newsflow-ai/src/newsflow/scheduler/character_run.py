"""Durable character production steps; provider access is supplied separately.

Status checks can dispatch dependent scenes. They are therefore recorded as
operations, and an interrupted check is never automatically sent again.
"""
from copy import deepcopy
from uuid import UUID, uuid5

from newsflow.db.models import ScheduledRun, utcnow
from .content_workflow import WorkflowError, amount

STAGES = ('create', 'script', 'prepare', 'submit', 'check', 'render', 'drafts')
STAGES_V2 = ('plan', *STAGES)
STAGES_V3 = ('concept', 'image', 'register', *STAGES)


def initial(limit, *, automatic_duration=False, automatic_character=False):
    ceiling = amount(limit)
    if ceiling <= 0:
        raise WorkflowError('작업당 한도를 확인하세요.')
    return {'version': 3 if automatic_character else 2 if automatic_duration else 1, 'stage': 0, 'state': 'ready', 'sequence': 0,
            'limit': str(ceiling), 'reserved': '0', 'artifacts': {}}


def stages_for(version):
    if version == 1: return STAGES
    if version == 2: return STAGES_V2
    if version == 3: return STAGES_V3
    raise WorkflowError('캐릭터 예약 버전을 확인하세요.')


class CharacterRun:
    def __init__(self, sessions, adapter):
        self.sessions, self.adapter = sessions, adapter

    def read(self, run_id):
        with self.sessions() as session:
            row = session.get(ScheduledRun, run_id)
            flow = (row.options or {}).get('character_workflow') if row else None
            if not isinstance(flow, dict):
                raise WorkflowError('캐릭터 예약 실행 기록을 확인하세요.')
            return deepcopy(flow)

    def advance(self, run_id):
        flow = self.read(run_id)
        index = flow.get('stage')
        stages = stages_for(flow.get('version'))
        if (type(index) is not int or not 0 <= index <= len(stages)
                or type(flow.get('sequence')) is not int or flow['sequence'] < 0):
            raise WorkflowError('캐릭터 예약 상태를 확인하세요.')
        if flow.get('state') != 'ready' or index == len(stages):
            return str(flow.get('state', 'unknown'))
        stage = stages[index]
        paid = {'concept', 'image', 'plan', 'script', 'submit'}
        quote = amount(self.adapter.quote(stage, deepcopy(flow))) if stage in paid else amount('0')
        if stage in paid and quote <= 0:
            raise WorkflowError('요청의 예상 비용을 확인하세요.')
        total = amount(flow['reserved']) + quote
        if total > amount(flow['limit']):
            raise WorkflowError('작업당 한도를 초과합니다.')
        request_id = uuid5(UUID(run_id), f"character:{stage}:{flow['sequence']}").hex
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            row = session.get(ScheduledRun, run_id)
            if deepcopy(row.options['character_workflow']) != flow:
                raise WorkflowError('캐릭터 예약 상태가 변경됐습니다.')
            current = {**flow, 'state':'inflight', 'request_id':request_id, 'reserved':str(total)}
            row.options = {**row.options, 'character_workflow':current}
            row.updated_at, row.revision = utcnow(), row.revision + 1
        try:
            result = self.adapter.execute(stage, deepcopy(flow), request_id)
            if not isinstance(result, dict) or not result:
                raise WorkflowError('캐릭터 제작 결과를 확인하세요.')
            if stage == 'check' and result.get('status') not in {'running', 'success'}:
                raise WorkflowError('캐릭터 영상 상태를 확인하세요.')
        except Exception:
            return self.finish(run_id, request_id, 'unknown', None)
        return self.finish(run_id, request_id, 'ready', result)

    def finish(self, run_id, request_id, state, result):
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            row = session.get(ScheduledRun, run_id)
            flow = deepcopy(row.options['character_workflow'])
            if flow.get('state') != 'inflight' or flow.get('request_id') != request_id:
                raise WorkflowError('캐릭터 예약 상태가 변경됐습니다.')
            waiting = False
            if result is not None:
                stages = stages_for(flow['version'])
                stage = stages[flow['stage']]
                waiting = stage == 'check' and result['status'] == 'running'
                if not waiting:
                    flow['artifacts'][stage] = result
                    flow['stage'] += 1
                flow['sequence'] += 1
                if flow['stage'] == len(stages): state = 'completed'
            flow['state'] = state
            row.options = {**row.options, 'character_workflow':flow}
            row.updated_at, row.revision = utcnow(), row.revision + 1
            return 'waiting' if waiting else state
