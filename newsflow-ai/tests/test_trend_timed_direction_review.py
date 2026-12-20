from copy import deepcopy

import pytest

from newsflow.trend.timed_direction_review import TimedReview, align_multishot, review_input


def test_claude_timed_review_keeps_positive_end_time_constraint_local():
    from newsflow.character.authoring import wire_schema

    end_time = wire_schema(TimedReview, 'claude_api')['$defs']['ShotCorrection']['properties']['end_seconds']
    assert 'exclusiveMinimum' not in end_time
    assert '"exclusiveMinimum": 0' in end_time['description']
    correction = dict(scene_number=1, framing='손', action='건넨다', start_seconds=0, end_seconds=0)
    with pytest.raises(ValueError):
        TimedReview.model_validate(dict(checked_scenes=[1, 2], corrections=[correction]))


def plan():
    return {
        'story': {'title':'우산', 'scenes': [
            {'visual':'우산 손잡이', 'movement':'손을 내민다', 'caption':'여기요', 'narration':'여기요'},
            {'visual':'두 사람', 'movement':'함께 비를 피한다', 'caption':'', 'narration':''}]},
        'directions': {'scenes': [{'position':0}, {'position':1}]},
        'scenes':[{'position':0, 'seconds':5}, {'position':1, 'seconds':5}],
        'audio_timing':{'speed':1.25, 'scenes': [
            {'position':0, 'video_seconds':5, 'render_seconds':4, 'seconds':2.5},
            {'position':1, 'video_seconds':5, 'render_seconds':3, 'seconds':0.1}]}}


def test_review_uses_playback_time_and_treats_silent_scene_as_silent():
    cues = [[{'text':'여기요','start_ms':500,'end_ms':2000}], []]
    data = review_input(plan(), cues)
    first, second = data['scenes']
    assert first['speech_cues'] == [[0.4,1.6,'여기요']]
    assert first['spoken_seconds'] == 2 and second['spoken_seconds'] == 0
    assert second['screen_seconds'] == 3
    cues[0][0]['text'] = '갑시다'
    with pytest.raises(ValueError):
        review_input(plan(), cues)


def test_director_beat_preserves_words_and_detailed_motion_with_local_times():
    from newsflow.trend.timed_direction_review import ShotCorrection, apply_review
    scene_plan = plan()
    scene_plan['sha256'] = 'before'
    for scene in scene_plan['scenes']:
        scene.update(image_prompt='image\n{}',motion_prompt='video\n{}')
    locked = dict(scene_number=1, start_seconds=.5, end_seconds=3.5, framing='둘의 손을 같은 화면에',
                  action='손잡이를 건네고, 상대가 받아 빗속으로 나가는 동작을 이어 보여준다. ' * 4)
    assert len(locked['action'].strip()) > 110
    payload = review_input(scene_plan, [[],[]], {'shot':locked})
    result = apply_review(scene_plan, payload, TimedReview(checked_scenes=[1,2],corrections=[
        ShotCorrection.model_validate(dict(locked, action='다른 연출'))]))
    assert result['scenes'][0]['timed_beat']['action'] == locked['action'].strip()
    assert result['story'] == scene_plan['story'] and result['audio_timing'] == scene_plan['audio_timing']
    assert result['scenes'][1] == scene_plan['scenes'][1]
    with pytest.raises(ValueError):
        review_input(scene_plan, [[],[]], {'shot':dict(locked,end_seconds=5)})


def test_review_rejects_beat_in_unused_clip_tail_and_requires_full_coverage():
    data = review_input(plan(), [[],[]])
    edit = dict(scene_number=2, framing='손 클로즈업',action='손잡이를 잡는다',start_seconds=1,end_seconds=3)
    review = dict(checked_scenes=[1,2],corrections=[edit])
    TimedReview.model_validate(review).check_coverage(data)
    for bad in [dict(review, checked_scenes=[1,1]),dict(review, corrections=[edit,edit]),
                dict(review,corrections=[dict(edit,end_seconds=4)])]:
        with pytest.raises(ValueError):
            TimedReview.model_validate(bad).check_coverage(data)


def test_multishot_keeps_directed_beat_or_uses_continuous_view():
    single={'prompt':'전체 동작'}
    multi={'multi_shots':True, 'multi_prompt':[{'duration':3,'prompt':'두 사람'},{'duration':3,'prompt':'손잡이'}]}
    beat=dict(start_seconds=4,end_seconds=5,framing='접사',action='손잡이를 건넨다')
    result=align_multishot(single,deepcopy(multi),beat)
    assert result['multi_prompt'][0]==multi['multi_prompt'][0]
    assert '1–2s' in result['multi_prompt'][1]['prompt'] and '손잡이를 건넨다' in result['multi_prompt'][1]['prompt']
    assert align_multishot(single,deepcopy(multi),dict(beat,start_seconds=2)) == single


def test_one_review_approval_matches_prior_request_and_operation(monkeypatch):
    from decimal import Decimal
    from types import SimpleNamespace
    from uuid import uuid4
    from newsflow.scheduler import content_workflow as workflow
    from newsflow.intelligence import api_settings
    from newsflow.db.models import ScheduledRun

    run_id = uuid4().hex
    original = workflow.authoring_request_id(run_id, 'timed_review')
    flow = dict(mode='trend_shorts', state='inflight', timed_review_enabled=True, reserved='4', limit='20',
                artifacts={'narration_audio':{'plan_hash':'abc'}},
                approved_timed_retry=dict(original=original, measured_plan='abc', max_usd='.237'))
    flow['stage'] = workflow.stages_for(flow).index('timed_review')
    request = flow['request_id'] = workflow.stage_request_id(run_id, 'timed_review', flow)
    assert request != original
    prior = SimpleNamespace(kind='script',provider='claude_api',model='claude-sonnet-4-6',
                            request_id=original,status='unknown',finished_at=True,test_only=False)
    run = SimpleNamespace(options={'content_workflow':flow},status='running',id=run_id,schedule_id='schedule')
    session = SimpleNamespace(get=lambda cls, key: run if cls is ScheduledRun else object())
    monkeypatch.setattr(workflow,'validate_authorization',lambda *args: dict(timed_review_enabled=True,analysis_model=prior.model))
    monkeypatch.setattr(api_settings,'_unknown_fingerprint',lambda row:'frozen')
    grant = dict(run_id=run_id, operation_key='one', fingerprint='frozen')
    def check(g=grant, request_id=request, cost='.237'):
        return workflow.approved_review_prior(session,g,request_id,{'key':'one'},[prior],
                                              prior.provider,prior.model,Decimal(cost),3000)
    assert check() is prior
    for invalid in [dict(g=dict(grant,fingerprint='changed')),dict(g=dict(grant,operation_key='other')),
                    dict(request_id=original),dict(cost='.238')]:
        with pytest.raises(workflow.WorkflowError):
            check(**invalid)
