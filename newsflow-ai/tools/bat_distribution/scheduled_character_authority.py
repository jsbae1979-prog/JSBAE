"""Narrow provider scopes for one durable scheduled character operation."""
from contextlib import contextmanager
from copy import deepcopy
from threading import current_thread
from uuid import UUID, uuid5
import re

from newsflow.db.models import ProductionSchedule, ScheduledRun
from newsflow.scheduler.content_workflow import WorkflowError, amount
from newsflow.scheduler.character_run import STAGES, STAGES_V2, stages_for
from newsflow.scheduler.character_authority import _ACTIVE as SCRIPT_AUTHORITY
from .character_authoring import _REQUEST as AUTHORING_REQUEST
from .character_quote_only import _REQUEST as QUOTE_REQUEST
from .character_manual_execution import _REQUEST as VIDEO_REQUEST


@contextmanager
def character_step(app, run_id, job_id, stage):
    scheduler = getattr(app.state, 'scheduler', None)
    if (not scheduler or scheduler.thread is not current_thread() or scheduler.stop.is_set()
            or stage not in {'script', 'prepare', 'submit', 'check', 'render'}
            or not isinstance(job_id, str) or not re.fullmatch(r'[a-f0-9]{32}', job_id)):
        raise WorkflowError('캐릭터 예약 실행 범위를 확인하세요.')
    with app.state.sessions() as session:
        run = session.get(ScheduledRun, run_id)
        schedule = session.get(ProductionSchedule, run.schedule_id) if run else None
        policy = deepcopy((schedule.options or {}).get('character_authorization')) if schedule else None
        saved = deepcopy((run.options or {}).get('character_authorization')) if run else None
        flow = deepcopy((run.options or {}).get('character_workflow')) if run else None
    if (not schedule or schedule.status not in {'active', 'finished'} or not run or run.status != 'running'
            or not isinstance(policy, dict) or saved != policy or not isinstance(flow, dict)
            or policy.get('version') not in {1,2,3} or policy.get('authorized') is not True
            or policy.get('mode') != 'character_shorts' or flow.get('state') != 'inflight'
            or flow.get('version') != policy.get('version')
            or flow.get('stage') != stages_for(flow.get('version')).index(stage)):
        raise WorkflowError('활성 캐릭터 예약과 실행 단계를 확인하세요.')
    sequence = flow.get('sequence')
    if (type(sequence) is not int or sequence < 0
            or flow.get('request_id') != uuid5(UUID(run_id), f'character:{stage}:{sequence}').hex
            or (flow.get('artifacts', {}).get('create') or {}).get('job_id') != job_id
            or amount(flow.get('limit')) != amount(policy.get('limit'))
            or amount(flow.get('reserved')) > amount(flow['limit'])):
        raise WorkflowError('예약된 작업과 한도를 확인하세요.')
    frozen = ((flow.get('artifacts',{}).get('register') or {}).get('character')
              if flow.get('version') == 3 else policy.get('character')) or {}
    job = app.state.character.read(job_id)
    identity = job.get('character') or {}
    settings=policy.get('settings')
    if flow.get('version') in {2,3}:
        from newsflow.character.kling import check, snapshot
        from newsflow.character.duration_plan import apply_duration
        plan=(flow.get('artifacts') or {}).get('concept' if flow.get('version') == 3 else 'plan',{})
        selected,_=apply_duration(check(settings),plan.get('story'))
        settings=snapshot(selected)
    if (job.get('id') != job_id or job.get('character_id') != frozen.get('character_id')
            or identity.get('revision') != frozen.get('revision')
            or (identity.get('reference_image') or {}).get('sha256') != frozen.get('reference_sha256')
            or job.get('studio_selection') != settings
            or amount(str(job.get('episode_limit'))) != amount(policy['limit'])):
        raise WorkflowError('예약된 캐릭터와 모델 설정이 변경됐습니다.')
    tokens = []
    try:
        if stage == 'script':
            owner = app.state.character._character_authoring_connection
            tokens.append((AUTHORING_REQUEST, AUTHORING_REQUEST.set({'owner':owner,'action':'script','job_id':job_id})))
        elif stage == 'prepare':
            owner = app.state.character._character_quote_only
            tokens.append((QUOTE_REQUEST, QUOTE_REQUEST.set((owner,job_id))))
            tokens.append((SCRIPT_AUTHORITY, SCRIPT_AUTHORITY.set(('prepare',job_id,run_id))))
        elif stage == 'render':
            tokens.append((SCRIPT_AUTHORITY, SCRIPT_AUTHORITY.set(('render',job_id,run_id))))
        else:
            owner = app.state.character._manual_character_execution
            tokens.append((VIDEO_REQUEST, VIDEO_REQUEST.set((owner,job_id,stage))))
        yield
    finally:
        for variable, token in reversed(tokens): variable.reset(token)


@contextmanager
def character_plan_step(app, run_id, request_id, payload):
    from newsflow.scheduler.character_reservation import validate_authorization, verify_character, next_topic
    from newsflow.character.duration_plan import planning_payload
    from newsflow.character.registry import CharacterRegistry
    from newsflow.character.topics import TopicStore
    from newsflow.character.kling import check
    scheduler=getattr(app.state,'scheduler',None)
    if not scheduler or scheduler.thread is not current_thread() or scheduler.stop.is_set():
        raise WorkflowError('캐릭터 예약 실행 범위를 확인하세요.')
    with app.state.sessions() as session:
        run=session.get(ScheduledRun,run_id)
        schedule=session.get(ProductionSchedule,run.schedule_id) if run else None
        policy=validate_authorization(schedule,run)
        flow=deepcopy(run.options['character_workflow'])
    if (run.status!='running' or policy.get('version')!=2 or flow.get('state')!='inflight'
            or flow.get('stage')!=0 or flow.get('request_id')!=request_id
            or request_id!=uuid5(UUID(run_id),f"character:plan:{flow['sequence']}").hex
            or amount(flow['reserved'])>amount(flow['limit'])):
        raise WorkflowError('캐릭터 이야기 계획 범위를 확인하세요.')
    registry=CharacterRegistry(app.state.config.data_dir,app.state.image_studio)
    profile=verify_character(registry,policy['character'])
    topic=next_topic(TopicStore(app.state.config.data_dir),app.state.character,policy['character']['character_id'])
    if payload!=planning_payload(profile,topic['topic']):
        raise WorkflowError('예약된 이야기 주제를 확인하세요.')
    owner=app.state.character._character_authoring_connection
    context={'owner':owner,'action':'duration','model':check(policy['settings'])['script_model'],
             'request_id':request_id,'payload':deepcopy(payload)}
    token=AUTHORING_REQUEST.set(context)
    try: yield
    finally: AUTHORING_REQUEST.reset(token)


def _auto_scope(app, run_id, stage, request_id):
    from newsflow.scheduler.character_reservation import validate_authorization
    scheduler = getattr(app.state, 'scheduler', None)
    if not scheduler or scheduler.thread is not current_thread() or scheduler.stop.is_set():
        raise WorkflowError('캐릭터 예약 실행 범위를 확인하세요.')
    with app.state.sessions() as session:
        run = session.get(ScheduledRun, run_id)
        schedule = session.get(ProductionSchedule, run.schedule_id) if run else None
        policy = validate_authorization(schedule, run)
        flow = deepcopy(run.options['character_workflow'])
        status = run.status
    if (status != 'running' or policy['version'] != 3 or flow.get('state') != 'inflight'
            or flow.get('stage') != stages_for(3).index(stage) or flow.get('request_id') != request_id
            or request_id != uuid5(UUID(run_id), f"character:{stage}:{flow['sequence']}").hex
            or amount(flow['reserved']) > amount(flow['limit'])):
        raise WorkflowError('자동 캐릭터 제작 범위를 확인하세요.')
    return policy, flow


@contextmanager
def character_concept_step(app, run_id, request_id, payload):
    from newsflow.character.auto_character import planning_payload
    from newsflow.character.kling import check
    policy, _ = _auto_scope(app, run_id, 'concept', request_id)
    if payload != planning_payload(): raise WorkflowError('캐릭터 기획 요청을 확인하세요.')
    owner = app.state.character._character_authoring_connection
    context = {'owner':owner, 'action':'concept', 'model':check(policy['settings'])['script_model'],
               'request_id':request_id, 'payload':deepcopy(payload)}
    token = AUTHORING_REQUEST.set(context)
    try: yield
    finally: AUTHORING_REQUEST.reset(token)


@contextmanager
def character_image_step(app, run_id, request_id, draft_id):
    from newsflow.character.auto_character import reference_prompt
    from newsflow.creation.catalog import snapshot
    from .studio_image_access import _REQUEST as IMAGE_REQUEST
    policy, flow = _auto_scope(app, run_id, 'image', request_id)
    studio = app.state.image_studio
    draft = studio.get(draft_id)
    if (draft.result.get('prompt') != reference_prompt(flow['artifacts']['concept'])
            or draft.options.get('selection') != snapshot('image', policy['image_selection'])
            or draft.options.get('purpose') != 'character_reference'
            or draft.options.get('reference') is not None):
        raise WorkflowError('자동 캐릭터 참조 이미지 요청을 확인하세요.')
    owner = studio.generation.owner
    token = IMAGE_REQUEST.set({'owner':owner, 'draft':draft_id, 'used':False})
    try: yield
    finally: IMAGE_REQUEST.reset(token)
