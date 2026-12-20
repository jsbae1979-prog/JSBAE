"""Free regression checks for screenplay timing and literal transition evidence."""
from copy import deepcopy

import pytest

from newsflow.character.studio_citation_recovery import _prop_citations
from newsflow.character.studio_director import PlanConstraint, reconcile_timing
from newsflow.character.studio_story_direction import _story_readability


def cut():
    same = '주인이 두 손으로 전단지 묶음을 가슴에 안고 있고'
    prev = dict(end='주인이 두 손으로 전단지 묶음을 가슴에 안고 있다',
                required_end_relation=same+', 창문이 열리는 순간')
    nxt = dict(id='next',start=same+', 창문이 열리기 직전',
               action='선풍기 바람이 주인 정면으로 불어 전단지들이 두 손에서 벗어나 사무실 통로로 흩날린다')
    item = dict(item='광고 전단지 묶음', outgoing=dict(quote=prev['end']),
                incoming=dict(quote='선풍기 바람 때문에 주인 손에서 전단지들이 통로로 날아흩어진다'),
                outgoing_state='주인 두 손으로 가슴에 안은 전단지 묶음',
                incoming_state='전단지들이 주인 손을 벗어나 사무실 통로 공중에 흩어짐',
                change=dict(clip='next',quote='선풍기 바람이 전단지들을 날림'))
    return prev, nxt, item


def test_later_event_is_not_a_boundary_and_actual_action_is_preserved():
    prev,nxt,item = cut()
    before = deepcopy((prev,nxt))
    _prop_citations(item,prev,nxt)
    assert (prev,nxt) == before
    assert item['incoming']['quote'] == item['outgoing']['quote']
    assert item['incoming']['quote'] in nxt['start']
    assert item['outgoing']['quote'] in prev['required_end_relation']
    assert item['change']['quote'] == nxt['action']
    corrected = deepcopy(item)
    _prop_citations(item,prev,nxt)
    assert item == corrected


@pytest.mark.parametrize('problem',['negation','hand','missing','different','cast','cut','noaction'])
def test_uncorroborated_boundary_still_requires_review(problem):
    prev,nxt,item = cut()
    if problem=='negation':
        nxt['action']+='지 않는다'
    if problem=='hand':
        item['incoming_state']+=' 오른손'
    if problem=='missing':
        item['change']=None
    if problem=='different':
        nxt['start']=nxt['start'].replace('주인이','다른 사람이')
    if problem=='cast':
        prev['end']=prev['end'].replace('주인이','손님이')
    if problem=='cut':
        nxt['cut_type']='location_cut'
    if problem=='noaction':
        nxt['action']='책상 위를 바라본다'
    _prop_citations(item,prev,nxt)
    assert item['incoming_state'] != item['outgoing_state']


def test_timing_rebalances_when_either_sound_or_timed_shots_prevent_shortening():
    clips = [dict(seconds=5, shots=[],dialogue=[]) for _ in range(3)]
    clips[0]['acting']=dict(score_at=4.5)
    clips[1].update(shots=[dict(id='a',seconds=1),dict(id='b',seconds=1),dict(id='c',seconds=3)],
                    staging=dict(action_seconds=1,settle_seconds=2.5))
    reconcile_timing(clips,[4,5],14)
    assert [clip['seconds'] for clip in clips] == [5,5,4]
    with pytest.raises(PlanConstraint):
        reconcile_timing(clips,[4,5],13)


def test_script_notes_distinguish_an_audio_clue_and_a_series_repetition():
    evidence = dict(opening=dict(quote='경적 소리'))
    plan = dict(story_review=dict(script_evidence=evidence),
                scenes=[dict(start='텅 빈 도로',sound='경적 소리')])
    same = dict(intent='series',overlaps=[dict(title='지난 이야기',dimensions=['actions','ending'])])
    notes = _story_readability(plan,dict(dialogue_enabled=False),same)
    assert '소리' in notes[0] and '지난 이야기' in notes[1]
    same['intent']='remake'
    assert not _story_readability(plan,dict(dialogue_enabled=True),same)
    plan['scenes'][0]['shots']=[dict(action='고개를 든다',seconds=3),dict(action='새가 난다',seconds=2)]
    evidence['opening']['quote']='새가 난다'
    assert '2초' in _story_readability(plan,dict(dialogue_enabled=False),same)[0]


def test_minor_evidence_cannot_override_an_explicit_image_defect():
    from newsflow.character.studio_image_review import StillVerdict
    verdict = StillVerdict(still_status='pass',evidence='[경미] 털 색이 조금 밝음',correction='')
    assert verdict.still_status == 'pass'
    defect = StillVerdict(still_status='defect',evidence='[경미] 팔이 하나 더 있음',
                          correction='Remove the extra arm.')
    assert defect.still_status == 'defect'


def test_one_bounded_repair_reports_both_unproved_transfers_without_raw_quotes():
    from types import SimpleNamespace
    from newsflow.character.studio_director import plan_repair_feedback
    from test_character_studio_staging import staged_garden
    _,plan=staged_garden()
    links=plan['story_review']['script_evidence']['handoffs']
    links[0]['incoming']['quote']='SECRET_UNKNOWN'
    other=deepcopy(links[0])
    other['outgoing']['clip']='clip3'
    other['incoming']['clip']='clip4'
    links.append(other)
    author=SimpleNamespace(last_candidate=plan,last_usage=dict(prompt_tokens=1,completion_tokens=1),
                           response_received=True,last_reservation='synthetic')
    issue=plan_repair_feedback(author, PlanConstraint('인용 검토'))
    assert '2→3' in str(issue) and '3→4' in str(issue)
    assert 'SECRET_UNKNOWN' not in str(issue)
