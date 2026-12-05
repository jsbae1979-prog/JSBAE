import json
from contextlib import contextmanager
from decimal import Decimal
from types import SimpleNamespace

from newsflow.scheduler.content_runner import accepted_scene
from newsflow.scheduler.content_workflow import ContentWorkflow, PAID, stages_for


def test_reviewed_plan_reaches_video_within_the_original_allowance():
    flow = dict(mode='trend_shorts', independent_review_enabled=True,
                image_first_enabled=True, audio_first_enabled=True)
    assert 'timed_review' not in stages_for(flow)
    flow['timed_review_enabled'] = True
    stages = stages_for(flow)
    index = stages.index('timed_review')
    assert stages[index-1:index+2] == ('narration_audio','timed_review','video')
    assert 'timed_review' in PAID
    original = dict(draft_id=1, request_id='b'*32, plan_hash='1'*64)
    reviewed = dict(original, request_id='c'*32, plan_hash='2'*64)
    evidence = dict(original_plan=original, plan=reviewed, checked_scenes=[1,2], corrections=[2])
    flow.update(stage=index, state='inflight', request_id='c'*32, limit='20', reserved='3',
                artifacts=dict(narration_audio=original, prepare_video=dict(total='18',video_reserve_usd='12')))
    run = SimpleNamespace(options={'content_workflow':flow}, revision=1)
    @contextmanager
    def begin():
        yield SimpleNamespace(get=lambda *args:run,
                              connection=lambda:SimpleNamespace(exec_driver_sql=lambda command:None))
    scheduler = ContentWorkflow(SimpleNamespace(begin=begin), None)
    assert scheduler._finish('a'*32,'c'*32,'ready',evidence) == 'ready'
    saved = run.options['content_workflow']
    assert stages[saved['stage']] == 'video'
    assert saved['artifacts']['narration_audio'] == reviewed
    assert saved['artifacts']['timed_review']['original_plan'] == original
    media = saved['artifacts']['prepare_video']
    assert media['video_reserve_usd'] == '11'
    assert Decimal(media['total']) + Decimal(saved['reserved']) == 20


def test_only_an_accepted_scene_of_the_current_plan_can_be_polled_again():
    run = SimpleNamespace(id='a'*32)
    flow = dict(mode='trend_shorts', audio_first_enabled=True, state='ready',
                artifacts=dict(narration_audio={'plan_hash':'1'*64},video={'image_first_run_id':run.id}))
    flow['stage'] = stages_for(flow).index('wait_video')
    journal = dict(plan_hash='1'*64,scenes=[dict(state='downloaded'),
                   dict(state='submitted',provider_request_id='accepted-11'),dict(state='pending')])
    session = SimpleNamespace(get=lambda *args:SimpleNamespace(value=json.dumps(journal)))
    assert accepted_scene(session,run,flow) == 'accepted-11'
    journal['plan_hash'] = '2'*64
    assert accepted_scene(session,run,flow) is None
    journal['plan_hash'] = '1'*64
    journal['scenes'][1]['state'] = 'unknown'
    assert accepted_scene(session,run,flow) is None
