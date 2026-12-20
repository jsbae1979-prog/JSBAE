import json
from types import SimpleNamespace

import pytest

from newsflow.character.kling import K3, trend_multishot_candidate
from newsflow.trend.keyframe_plan import compile_keyframes_with_safe_cuts
from newsflow.trend.timed_direction_review import apply_review, TimedReview


def plan(link='same_moment', new_angle=False):
    setting = '유리 테이블'
    previous = '검은 말이 왼쪽 주황 칸에 놓여 있다.'
    attempt = '카이가 같은 말을 오른손으로 밀어 보지만 그 칸에서 막혀 손을 거둔다.'
    scenes = [dict(duration_seconds=8, visual='유이와 카이가 판을 본다.', movement='검은 말을 놓는다.',
                   narration='', caption='', setting=setting),
              dict(duration_seconds=8, visual='주황 칸 클로즈업', movement='유이가 게임판을 바라본다.',
                   narration='', caption='', setting=setting, location_link=link)]
    story = dict(title='마지막 수', concept='바뀐 규칙', visual_style='3D', duration_seconds=16, scenes=scenes)
    directions = [dict(position=0,connection='cut',set_id=setting,environment='파란 조명',
                       start_state='말을 든다',end_state=previous),
                  dict(position=1,connection='cut',set_id=setting,environment='파란 조명',
                       start_state='오른손과 말',end_state='말은 그 자리에 있다',follow_through=attempt,
                       cut_reason='클로즈업',requires_new_view=new_angle)]
    return compile_keyframes_with_safe_cuts(story, dict(scenes=directions), continuation_supported=True)


@pytest.mark.parametrize('new_angle', [False, True])
def test_same_piece_reaches_still_and_motion(new_angle):
    compiled = plan(new_angle=new_angle)
    first, second = compiled['scenes']
    data = json.loads(second['motion_prompt'].splitlines()[-1])
    assert data['prior_result'] == first['end_state']
    assert '같은 말을 오른손으로 밀어' in data['follow_through']
    assert second['image_role'] == ('start' if new_angle else 'previous_frame')
    if new_angle:
        assert json.loads(second['image_prompt'].splitlines()[-1])['prior_result'] == first['end_state']
        prompt = second['motion_prompt']
        request = trend_multishot_candidate(dict(prompt=prompt,duration=8),prompt,model=K3,connection='cut')
        assert data['prior_result'] in request['multi_prompt'][0]['prompt']
        assert data['follow_through'] in request['multi_prompt'][1]['prompt']


@pytest.mark.parametrize('link', ['new_place','time_jump'])
def test_deliberate_transition_discards_unrelated_prop(link):
    second = plan(link)['scenes'][1]
    assert 'prior_result' not in second and second['image_role'] == 'start'
    assert 'follow_through' not in json.loads(second['motion_prompt'].splitlines()[-1])


def test_predecessor_review_reaches_actual_provider_with_recovered_dialogue(monkeypatch):
    from tools.bat_distribution import scheduled_trend_video_authority as authority
    compiled = plan(new_angle=True)
    edit = dict(scene_number=1,framing='판 위',action='카이가 표시된 칸으로 말을 옮긴다.',
                start_seconds=1,end_seconds=4)
    review = TimedReview(checked_scenes=[1,2],corrections=[edit])
    revised = apply_review(compiled,dict(scenes=[dict(screen_seconds=8)]*2),review)
    second = revised['scenes'][1]
    assert json.loads(second['image_prompt'].splitlines()[-1])['prior_action'] == edit['action']
    ctx = dict(position=1,plan=revised,reference='image',run_id='example',
               images={'scenes':[{},{}]})
    owner = SimpleNamespace(active=lambda:ctx,app=SimpleNamespace(state=SimpleNamespace(sessions=None)))
    fake = SimpleNamespace(model=K3, payload=lambda p,s,r:dict(prompt=p,duration=s))
    for recovered in [None, {'movement':'카이가 “왜지?” 하고 묻는다.'}]:
        state = dict(recovered_movement=recovered)
        monkeypatch.setattr(authority,'SceneVideoJournal',lambda _:SimpleNamespace(read_scene=lambda *a,**kw:state))
        request = authority._ScopedVideo(owner,fake).payload(second['motion_prompt'],8,'image')
        fields = json.loads(request['prompt'].splitlines()[-1])
        assert fields['prior_action'] == edit['action'] and fields['prior_result'] == compiled['scenes'][0]['end_state']
        assert '막혀 손을 거둔다' in fields['follow_through']
        if recovered:
            assert fields['movement'] == recovered['movement']
    assert compiled['scenes'][1] != second
