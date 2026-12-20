from copy import deepcopy
import pytest
from newsflow.character.studio_citation_recovery import ground_movements


def sample():
    link=dict(item='노란 연필 1개',
        outgoing=dict(clip='desk',quote='지수가 연필을 꺼낸다'),
        incoming=dict(clip='desk',quote='지수 왼손이 경호 왼손에 연필을 놓음'),
        outgoing_state='노란 연필 1개, 지수 왼손에 쥐어짐',
        incoming_state='노란 연필 1개, 경호 왼손에 쥐어짐',
        change=dict(clip='desk',quote='지수가 경호 왼손에 노란 연필 1개를 건넨다'))
    first=dict(id='desk',characters=['a','b'],action='지수가 노란 연필 1개를 경호 왼손에 건넨다.',
        end='경호가 왼손에 노란 연필을 쥐고 웃는다.', shots=[dict(action=link['change']['quote'])],
        required_props=['노란 연필 1개 (지수 왼손 → 경호 왼손으로 전달)'])
    second=dict(id='close',characters=['b'],action='경호가 그림을 그린다.', shots=[],
        start='경호가 왼손에 노란 연필을 쥐고 있다.',required_props=['노란 연필 1개 (경호 왼손)'])
    return dict(scenes=[first,second],cast=[dict(id='a',name='지수'),dict(id='b',name='경호')],
                story_review=dict(script_evidence=dict(handoffs=[link])))


def test_internal_handover_keeps_shots_and_references_next_boundary():
    p=sample()
    before=deepcopy(p['scenes'])
    ground_movements(p)
    link,=p['story_review']['script_evidence']['handoffs']
    assert link['outgoing']==dict(clip='desk',quote=before[0]['end'])
    assert link['incoming']==dict(clip='close',quote=before[1]['start'])
    assert link['outgoing_state']==link['incoming_state']=='노란 연필 1개 (경호 왼손)'
    assert p['scenes']==before
    again=deepcopy(p)
    ground_movements(p)
    assert p==again


@pytest.mark.parametrize('key', ['side','owner','number','colour','negative','cast','absent','order','prop','transfer'])
def test_unproven_handover_does_not_change_evidence(key):
    p=sample()
    a,b=p['scenes']
    if key=='side': b['start']=b['start'].replace('왼손','오른손')
    if key=='owner': b['start']=b['start'].replace('경호','지수')
    if key=='number': b['required_props']=['노란 연필 2개 (경호 왼손)']
    if key=='colour': b['start']=b['start'].replace('노란','빨간')
    if key=='negative': a['end']='경호가 왼손에 노란 연필을 쥐고 있지 않다.'
    if key=='cast': b['characters']=[]
    if key=='absent': p['scenes'].pop()
    if key=='order': p['scenes'].reverse()
    if key=='prop': a['required_props']=[]
    if key=='transfer': a['shots']=[]
    original=deepcopy(p)
    ground_movements(p)
    assert p==original
