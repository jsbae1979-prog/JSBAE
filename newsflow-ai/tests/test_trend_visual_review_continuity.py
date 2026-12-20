from copy import deepcopy
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from newsflow.scheduler import content_workflow as workflow
from newsflow.trend.generated_visual_review import review_payload


@pytest.mark.parametrize('variant', ['valid', 'other_request', 'other_run', 'unfunded', 'not_ready', 'no_context'])
def test_visual_review_uses_only_its_own_approved_prior(monkeypatch, variant):
    run_id = uuid4().hex
    flow = {'mode': 'trend_shorts', 'state': 'ready', 'stage': 4, 'reserved': '2',
            'artifacts': {'prepare_video': {'visual_review_reserve_usd': '.21'},
                          'video': {'image_first_run_id': run_id}}}
    row = SimpleNamespace(id=run_id, status='running', schedule_id=1, options={'content_workflow': flow})
    policy = {'mode': 'trend_shorts', 'limit': '5', 'analysis_provider': 'claude_api', 'analysis_model': 'model'}
    session = SimpleNamespace(get=lambda cls, key: row)
    monkeypatch.setattr(workflow, 'validate_authorization', lambda schedule, run: policy)
    monkeypatch.setattr(workflow, 'reviewed_prior_ids', lambda *args: {'saved-fingerprint'})
    request_id = workflow.visual_review_request_id(run_id)
    if variant == 'other_request':
        request_id = uuid4().hex
    if variant == 'other_run':
        flow['artifacts']['video']['image_first_run_id'] = uuid4().hex
    if variant == 'unfunded':
        flow['artifacts']['prepare_video']['visual_review_reserve_usd'] = '0'
    if variant == 'not_ready':
        flow['state'] = 'inflight'
    token = workflow.active_trend_run.set(None if variant == 'no_context' else run_id)
    try:
        ids = workflow.scoped_prior_ids(session, [], request_id, 'claude_api', 'model', 'script')
    finally:
        workflow.active_trend_run.reset(token)
    assert ids == ({'saved-fingerprint'} if variant == 'valid' else set())


def test_review_carries_both_sides_of_cut_and_locked_action():
    beat = {'action': '밑창을 발에 고정한다', 'start_seconds': 1, 'end_seconds': 3}
    directions = [{'position': 0, 'end_state': '손에 든 밑창'},
                  {'position': 1, 'start_state': '발에 고정된 밑창', 'location_link': 'same_moment'}]
    plan = {'story': {}, 'scenes': [{'position': 0}, {'position': 1, 'timed_beat': beat}],
            'directions': {'scenes': directions}}
    saved = deepcopy(plan)
    data = review_payload(plan, b'frames')
    left, right = data['shot_boundaries']
    assert left['end_state'] == directions[0]['end_state']
    assert right['start_state'] == directions[1]['start_state']
    assert right['reviewed_beat'] == beat and right['scene'] == 2
    assert plan == saved
    directions.reverse()
    with pytest.raises(ValueError):
        review_payload(plan, b'frames')


@pytest.mark.parametrize(('attempt','variant','allowed'), [
    (4, 'second',True), (5,'third',True), (5,'second',False),
    (4,'third',False), (5,'other_plan',False), (5,'missing_claim',False), (5,'other_scene',False)])
def test_extra_review_belongs_to_current_scene_revision(monkeypatch,attempt,variant,allowed):
    from newsflow.db.models import AppSetting
    from newsflow.trend.scene_inspection import request_key
    run_id = uuid4().hex
    request = request_key(run_id,'opening',1,attempt)
    prepared = {'scene_inspection_version':1,'image_reserves':['.1','.1'],'visual_review_reserve_usd':'1'}
    flow = {'mode':'trend_shorts','state':'ready','stage':4,'reserved':'2',
            'artifacts':{'prepare_video':prepared,'narration_audio':{'plan_hash':'a'*64},
                         'video':{'image_first_run_id':run_id}}}
    refinements = {'review':request_key(run_id,'opening',1,1)}
    if variant != 'second':
        refinements['second_review'] = request_key(run_id,'opening',1,4)
    row = SimpleNamespace(id=run_id,status='running',schedule_id=1,options={'content_workflow':flow})
    frames = {'plan_hash':('b' if variant=='other_plan' else 'a')*64,
              'scenes':[{'position':0},{'position':1,'direction_refinement':refinements}]}
    if variant == 'other_scene':
        frames['scenes'][0]['direction_refinement'] = frames['scenes'][1].pop('direction_refinement')
    settings = {'trend.keyframes:'+run_id:SimpleNamespace(value=json.dumps(frames))}
    if variant != 'missing_claim':
        settings['trend.check:'+request] = SimpleNamespace(value='{}')
    session = SimpleNamespace(get=lambda cls,key:settings.get(key) if cls is AppSetting else row)
    policy = {'mode':'trend_shorts','limit':'5','analysis_provider':'claude_api','analysis_model':'model'}
    monkeypatch.setattr(workflow,'validate_authorization',lambda *_:policy)
    token = workflow.active_trend_run.set(run_id)
    try:
        assert bool(workflow.scoped_authoring_run(session,request,'claude_api','model','script')) is allowed
    finally:
        workflow.active_trend_run.reset(token)
