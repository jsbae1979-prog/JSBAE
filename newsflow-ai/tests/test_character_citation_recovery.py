from copy import deepcopy

import pytest
from newsflow.character.studio_citation_recovery import propose
from newsflow.character.studio_director import PlanConstraint
from test_character_studio_staging import staged_garden, execute


def test_two_literal_traits_in_a_shared_brief():
    from newsflow.character.studio_citation_recovery import paired_excerpts
    text = '등산객. 수진의 초록 모자와 준호의 작은 배낭이 보인다.'
    cast = [dict(name='수진',description_excerpt='등산객. 수진의 초록 모자가 보인다.'),
            dict(name='준호',description_excerpt='등산객. 준호의 작은 배낭이 보인다.')]
    for invalid in (text.replace('초록','파란'),text.replace('준호','지수'),text+' 옷은 그대로.'):
        sample = deepcopy(cast)
        paired_excerpts(invalid,sample)
        assert sample == cast
    paired_excerpts(text,cast)
    assert [m['description_excerpt'] for m in cast] == ['수진의 초록 모자','준호의 작은 배낭']


def test_stationary_background_needs_same_pose_and_continuation():
    from newsflow.character.studio_citation_recovery import _prop_citations
    end = '자전거는 나무 옆에 기댄 채 정지'
    start = '둘이 정면을 봄(a 끝과 동일)'
    prev = dict(id='a',end=end,required_end_relation=end)
    nxt = dict(start=start,action='활짝 웃음',end='서로 마주 봄')
    h = dict(item='자전거',outgoing=dict(quote=end),incoming=dict(quote=start),
             outgoing_state='자전거가 나무 옆에 기댄 채 정지, 친구 손에서 분리됨',
             incoming_state='자전거는 나무 옆에 기댄 채 배경에 정지')
    for bad in (dict(incoming_state=h['incoming_state'].replace('나무','벤치')),dict(change=dict(clip='b'))):
        copy = dict(deepcopy(h),**bad)
        _prop_citations(copy,prev,nxt)
        assert copy['incoming_state'] != copy['outgoing_state']
    _prop_citations(h,prev,nxt)
    assert h['incoming_state'] == h['outgoing_state'] == end


def test_solo_does_not_require_a_second_actor_on_first_validation():
    brief,raw = staged_garden()
    s = raw['scenes'][2]
    s['staging']['together'] = list(s['characters'])
    assert len(s['characters']) == 1
    execute(brief,raw)
    s['staging']['together'] = ['absent']
    with pytest.raises(PlanConstraint):
        execute(brief,raw)


def test_only_unique_verbatim_references_move_to_the_right_actor():
    from newsflow.character.studio_citation_recovery import align_clips
    choice = dict(clip='a',quote='약속한 편지를 조심스럽게 펼친다')
    result = dict(clip='b',quote='꽃잎이 떨어진다')
    plan = dict(story_review=dict(script_evidence=dict(choice=choice,result=result,focal_character='lee')),
                scenes=[dict(id='a',characters=['lee'],action=result['quote']),
                        dict(id='b',characters=['kim'],action=choice['quote'],end=result['quote'])])
    align_clips(plan)
    assert choice['clip'] == 'a'
    plan['scenes'][1]['characters'].append('lee')
    align_clips(plan)
    assert choice['clip'] == 'b' and result['clip'] == 'b'


def test_normalize_only_exact_solo_and_cue():
    brief,raw = staged_garden()
    scene = raw['scenes'][2]
    scene['staging'].update(together=scene['characters'],cue_trigger='소녀가 잔을 살짝 기울임')
    scene['action'] += ' 정원사가 잔을 살짝 기울임.'
    original=deepcopy(raw)
    result=propose(raw)
    assert raw==original
    assert result['scenes'][2]['staging']['together']==[]
    assert result['scenes'][2]['staging']['cue_trigger'] in scene['action']
    execute(brief,result)


@pytest.mark.parametrize('fields',[{'together':['stranger']},{'cue_trigger':'갑자기 창문을 두드림'}])
def test_unmatched_evidence_still_rejected(fields):
    brief,raw=staged_garden()
    raw['scenes'][2]['staging'].update(fields)
    with pytest.raises(PlanConstraint):
        execute(brief,propose(raw))
