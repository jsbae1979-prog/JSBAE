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
