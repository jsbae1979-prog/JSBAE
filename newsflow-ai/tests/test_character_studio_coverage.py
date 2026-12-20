from copy import deepcopy

import pytest

from newsflow.character.studio_direction_style import cover_action
from newsflow.character.studio_single_video import schedule
from newsflow.character.studio_script_audit import apply
from newsflow.character.studio_projects import StudioError
from test_studio_script_audit import case


def chase():
    return dict(resolved_directing_style='dynamic',scenes=[dict(
        id='lake', transition='cut',cut_type='camera_cut',seconds=14,shots=[],
        camera='호수 전경 → 부두 끝에서 투샷',staging=dict(settle_seconds=2),
        action='토끼가 뛰어간다. 로봇이 달려온다. 상자가 떨어진다. 토끼가 뛰어넘는다. 로봇이 멈춘다. 둘이 마주 본다.')])


def test_chase_idempotent_and_all_beats_preserved():
    plan = chase()
    cover_action(plan)
    snapshot = deepcopy(plan)
    cover_action(plan)
    assert plan == snapshot
    shots = schedule(plan['scenes'])[0]
    assert len(shots)==6 and shots[0]['start']==0 and shots[-1]['end']==14
    assert ' '.join(x['action'] for x in shots)==plan['scenes'][0]['action']
    assert '트래킹' in shots[1]['camera'] and '근접' in shots[2]['camera']
    assert shots[-1]['camera']=='부두 끝에서 투샷'


@pytest.mark.parametrize('change',[{'dialogue':[{}]},{'transition':'continuous'},
    {'camera':'롱 테이크'},{'shots':[{'id':'custom'}]}, {'vocal_reactions':[{}]}])
def test_protect_user_coverage(change):
    plan=chase()
    plan['scenes'][0].update(change)
    original=deepcopy(plan)
    cover_action(plan)
    assert plan==original


def test_quiet_or_explicit_unbroken():
    plan=chase()
    cover_action(plan,{'synopsis':'끝까지 원테이크로 보여준다.'})
    plan['resolved_directing_style']='gentle'
    cover_action(plan)
    assert not plan['scenes'][0]['shots']


def test_audited_cue_reaches_timeline_without_replacing_action():
    p,answer=case()
    p['plan']['resolved_directing_style']='dynamic'
    part=p['plan']['scenes'][0]
    part.update(cut_type='multi_shot',shots=[dict(id='seed',action=part['action'],camera='와이드'),
                                          dict(id='reaction',action=part['end'],camera='근접')])
    cue='물방울이 닿자 잎이 잠깐 반짝인다.'
    answer['edits']=[dict(clip=part['id'],field='shot_direction',shot_id='seed',before='',after=cue)]
    updated=apply(p,answer)
    assert updated['scenes'][0]['shots'][0]['action']==part['action']
    assert updated['scenes'][0]['shots'][0]['direction']==cue
    assert 'direction' not in part['shots'][0]
    answer['edits'][0]['shot_id']='missing'
    with pytest.raises(StudioError):
        apply(p,answer)
