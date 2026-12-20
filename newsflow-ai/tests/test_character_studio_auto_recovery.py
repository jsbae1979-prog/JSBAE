"""Unpaid regression cases for silent story planning and late prop callbacks."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from newsflow.character.studio_director import (
    PlanConstraint, check_staging, plan_repair_feedback, reconcile_timing,
)
from newsflow.character.studio_story_direction import _returning_prop
from test_character_studio_staging import staged_garden


def test_sound_event_retains_subject_and_exact_action():
    _, raw = staged_garden()
    clip = raw['scenes'][2]
    clip.update(action='기사님이 앞자리에서 고개를 돌려 작은 지도를 내밀고 웃는다.', shots=[],
                essential_action='차가 멈춘다.')
    cue = '기사님이 고개를 돌리며 작은 지도를 내민다'
    clip['staging']['cue_trigger'] = cue
    check_staging(clip)
    assert clip['staging']['cue_trigger'] == '기사님이 앞자리에서 고개를 돌려 작은 지도를 내밀고'
    for changed in ('손님이 고개를 돌리며 작은 지도를 내민다', '기사님이 고개를 돌리며 작은 가방을 내민다'):
        clip['staging']['cue_trigger'] = changed
        with pytest.raises(PlanConstraint):
            check_staging(clip)
    clip['staging']['cue_trigger'] = cue
    clip['action'] = clip['action'].replace('웃는다', '웃지 않는다')
    with pytest.raises(PlanConstraint):
        check_staging(clip)


def test_end_movement_needs_visible_evidence_and_a_positive_action():
    _, raw = staged_garden()
    clip = raw['scenes'][2]
    clip.update(action='소년이 빨간 연을 들고 달린다.', essential_action='', shots=[])
    clip['end'] = '소년이 빨간 연을 들고 뛰기 시작한다.'
    clip['staging']['cue_trigger'] = clip['end'][:-1]
    check_staging(clip)
    for end in ('소녀가 라디오를 켜기 시작한다', '소년이 빨간 연을 들고 서 있다'):
        clip['end'] = clip['staging']['cue_trigger'] = end
        with pytest.raises(PlanConstraint):
            check_staging(clip)


def test_shortening_holds_does_not_shorten_actions_or_lose_effects():
    scene = dict(seconds=5, staging=dict(action_seconds=3,settle_seconds=2),
                 shots=[], dialogue=[], directed_effect=dict(start_seconds=3))
    clips = [deepcopy(scene) for _ in range(3)]
    clips[1]['directed_effect']['start_seconds'] = 4
    with pytest.raises(PlanConstraint):
        reconcile_timing(clips,[4,5],13)
    reconcile_timing(clips,[4,5],13,trim_holds=True)
    assert [s['seconds'] for s in clips] == [4,5,4]
    assert all(s['staging']['action_seconds']==3 for s in clips)
    assert [s['staging']['settle_seconds'] for s in clips] == [1,2,1]
    with pytest.raises(PlanConstraint):
        reconcile_timing(clips,[3,4,5],12,trim_holds=True)


def test_reappearing_prop_requires_same_holder_item_and_break_in_visibility():
    clip = dict(place='강당', characters=['a'], action='선생님이 꽃다발을 흔든다',
                start='', end='', essential_action='', required_props=['꽃다발 (빨간 장미, 선생님 왼손에 들림)'])
    mid = dict(clip, place='복도', required_props=[],action='학생들이 걷는다')
    final = dict(clip, place='정원',action='선생님이 꽃다발을 든다')
    item = dict(item='꽃다발 (빨간 장미)', outgoing=dict(quote=clip['action']),
                incoming=dict(quote=final['action']), outgoing_state='선생님 왼손에 들림',
                incoming_state='선생님 왼손에 들림')
    assert _returning_prop(item,[clip,mid,final],0,2)
    for changed in [dict(final, characters=['b']), dict(final, place=clip['place']),
                    dict(final, required_props=['꽃다발 (노란 장미, 선생님 왼손에 들림)'])]:
        assert not _returning_prop(item,[clip,mid,changed],0,2)
    assert not _returning_prop(item,[clip,dict(mid,end='꽃다발이 떨어진다'),final],0,2)
    item['incoming_state'] = '선생님 오른손에 들림'
    assert not _returning_prop(item,[clip,mid,final],0,2)


def test_one_correction_collects_multiple_errors_without_echoing_provider_text():
    _, raw = staged_garden()
    for clip in raw['scenes'][:2]:
        clip['audio_cue'] = '확인용 효과음'
        clip['staging']['cue_trigger'] = 'DO_NOT_ECHO'
    author = SimpleNamespace(response_received=True, last_candidate=raw, last_reservation='test',
                             last_usage={'prompt_tokens':1,'completion_tokens':1})
    feedback = plan_repair_feedback(author,PlanConstraint('계획 검토'))
    assert all(c['id'] in str(feedback['issues']) for c in raw['scenes'][:2])
    assert 'DO_NOT_ECHO' not in str(feedback)
