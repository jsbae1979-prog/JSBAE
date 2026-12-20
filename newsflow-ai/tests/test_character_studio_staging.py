"""Exercise the same shooting instructions through planning, image, video and quality review."""
from copy import deepcopy
import json

import pytest

from newsflow.character.compose import digest
from newsflow.character.studio_director import PlanConstraint, reconcile_timing, review_scene
from newsflow.character.studio_endpoint import shooting_scene
from newsflow.character.studio_film import FilmEngine, _check_request, _shot_durations
from newsflow.character.studio_images import StudioImages
from test_character_studio_director_images import build, sample
from test_character_studio_film import K3, O3, SEEDANCE, Recorder, image, scene
from test_character_studio_narrative import editorial_garden, execute


def staged_garden():
    brief, raw = editorial_garden()
    brief['staging_version'] = 1
    for clip in raw['scenes']:
        clip.update(staging=dict(action_seconds=3, settle_seconds=.5, together=[], cue_trigger=''),
                    audio_cue='', sound='Light wind.')
    raw['scenes'][2].update(required_props=['one small cobalt cup with a brass handle'],
                            audio_cue='Water patters onto dry soil.')
    raw['scenes'][2]['staging']['cue_trigger'] = 'tips the cup'
    return brief, raw


def test_cast_personality_preserves_library_length_without_truncation():
    from newsflow.character.studio_director import CastMember
    data=dict(id='traveler',name='여행자',role='방문자',appearance='Traveler in a grey hat')
    for n in (204,800):
        assert CastMember(**data,personality='가'*n).personality=='가'*n
    with pytest.raises(ValueError):
        CastMember(**data,personality='가'*801)


def test_sound_trigger_recovers_exact_annotated_action_only_when_unambiguous():
    from newsflow.character.studio_director import check_staging
    _,raw=staged_garden()
    clip=raw['scenes'][2]
    action='색이 초록(봄)→갈색빛 노을(가을빛)으로 바뀐다'
    trigger='색이 초록→갈색빛 노을로 바뀐다'
    clip.update(action=action,essential_action='',shots=[])
    clip['staging']['cue_trigger']=trigger
    check_staging(clip)
    assert clip['staging']['cue_trigger']==action
    for other in ['색이 초록→파랑으로 바뀐다',action.replace('가을빛','실제로는 바뀌지 않음')]:
        clip.update(action=other)
        clip['staging']['cue_trigger']=trigger
        with pytest.raises(PlanConstraint,match='효과음'):
            check_staging(clip)
    clip.update(action=action,essential_action=action.replace('가을빛','여름빛'))
    with pytest.raises(PlanConstraint,match='효과음'):
        check_staging(clip)


def test_optional_contact_and_nominalized_effect_use_literal_direction():
    from newsflow.character.studio_director import ActingBeat, check_staging
    assert ActingBeat.model_validate(dict(contact=None, response=None)).contact == ""
    with pytest.raises(ValueError):
        ActingBeat.model_validate(dict(contact=["invalid"]))
    _, raw = staged_garden()
    clip = raw['scenes'][2]
    clip.update(action='정원사가 한쪽 눈을 찡그린다.', essential_action='', shots=[])
    clip['staging']['cue_trigger'] = '정원사가 눈을 찡그림'
    check_staging(clip)
    assert clip['staging']['cue_trigger'] == '정원사가 한쪽 눈을 찡그린다'


@pytest.mark.parametrize("text",[
    "조수가 문을 두드린다.", "정원사가 문을 두드리지 않는다.", "정원사가 문을 두드리는 척한다.",
    "정원사가 문을 열고 조수가 문을 두드린다.", "정원사가 문을 두드린다. 정원사가 먼저 문을 두드린다.",
])
def test_sound_evidence_needs_an_unambiguous_positive_action(text):
    from newsflow.character.studio_director import check_staging
    _, raw = staged_garden()
    clip = raw['scenes'][2]
    clip.update(action=text, essential_action='', shots=[])
    clip['staging']['cue_trigger'] = '정원사가 문을 두드림'
    with pytest.raises(PlanConstraint,match="효과음"):
        check_staging(clip)


@pytest.mark.parametrize('model',[K3,O3,SEEDANCE])
def test_prop_and_sound_survive_storyboard_and_motion_compression(tmp_path, model):
    brief, raw = staged_garden()
    plan, body = execute(brief, raw)
    schema = json.loads(body['system'].splitlines()[-1])
    assert 'staging' in schema['$defs']['Scene']['required']
    clip = shooting_scene(plan, plan['scenes'][2], {}, None)
    start, _ = StudioImages._board(plan,clip,{'gardener':'ref'},'pastel','start')
    end, _ = StudioImages._board(plan,clip,{'gardener':'ref'},'pastel','end')
    state = 'gardener holding water over her pot'
    assert state in start and state not in end
    clip['action'] *= 31
    payload, _ = FilmEngine(lambda _:Recorder()).prepare(model,clip,image(tmp_path,'in.png','blue'),
        compress=lambda source:'She pours the water. Hold the final reaction.')
    assert state in payload['prompt']
    assert all(clip['required_props'][0] in text for text in (start, end, payload['prompt']))
    assert 'Sync effect only to: tips the cup' in payload['prompt']
    assert 'No intelligible words' in payload['prompt']


@pytest.mark.parametrize('change,match',[
    (dict(cue_trigger='breaks the pot'),'효과음'),
    (dict(together=['gardener','ghost']),'출연진'),
    (dict(action_seconds=10,settle_seconds=.5),'대사와 행동'),
])
def test_unfilmable_directions_caught_before_media(change,match):
    brief, raw = staged_garden()
    raw['scenes'][2]['staging'].update(change)
    with pytest.raises(PlanConstraint,match=match):
        execute(brief,raw)


def test_distinct_action_and_reaction_can_borrow_a_second_from_another_clip():
    clips = [dict(seconds=5,dialogue=[],shots=[],staging=dict(action_seconds=4.5,settle_seconds=1)),
             dict(seconds=5,dialogue=[],shots=[],staging=dict(action_seconds=2,settle_seconds=.5))]
    reconcile_timing(clips,[4,5,6],10)
    assert [item['seconds'] for item in clips] == [6,4]
    assert _shot_durations(dict(seconds=5,shots=[dict(id='a'),dict(id='b')],
                               staging=dict(settle_seconds=3))) == [2,3]


def test_verified_endpoint_replaces_only_a_continuous_opening(tmp_path):
    plan = sample()
    clip = plan['scenes'][1]
    clip.update(positions='old positions',camera_start='old angle',required_props=['plank'])
    original = deepcopy(clip)
    frame = image(tmp_path,'last.png','gold')
    observed = 'Plank out of frame on right. Both actors look right.'
    author, adapter, _ = build('claude_api',dict({'pass':True},issues=[],correction='',next_opening=observed))
    result = review_scene(author,plan,plan['scenes'][0],[frame]*3,
                          model='claude-sonnet-4-6',request_id='qc:observed',consent=True)
    message = json.loads(adapter.bodies[0]['messages'][0]['content'][0]['text'])
    assert message['continuation_handoff']['next_shot']['required_props']==['plank']
    parent = dict(status='approved',review=result,last_frame_sha256=digest(frame))
    current = shooting_scene(plan,clip,{},parent)
    assert current['start']==observed and not current['positions'] and not current['camera_start']
    assert current['action']==clip['action'] and current['end']==clip['end'] and clip==original
    for kind in ('time_transition','location_cut','fantasy_transition','match_cut','camera_cut'):
        cut = dict(clip,transition='cut',cut_type=kind)
        assert shooting_scene(plan,cut,{},parent)['start']==clip['start']
    parent['last_frame_sha256']='changed'
    assert shooting_scene(plan,clip,{},parent)['start']==clip['start']


def test_retake_replaces_failed_motion_but_keeps_dialogue_and_original_plan(tmp_path):
    replacement = dict(start='Robot on the pier.',action='Both lift the case.',camera='Shared wide.',end='Case aboard.')
    lines = [dict(speaker='pilot',text='준비됐어?'),dict(speaker='robot',text='응!')]
    clip = scene(transition='cut',characters=['pilot','robot'],dialogue=lines,native_dialogue=lines,
                 camera_start='Rejected closeup',positions='Rejected blocking',required_props=['one blue case'],
                 staging=dict(together=['pilot','robot'],action_seconds=2,settle_seconds=.5,cue_trigger=''))
    row = dict(retake_motion=replacement,correction='Rejected framing and timing.')
    shot = shooting_scene({},clip,row,None)
    payload, _ = FilmEngine(lambda _:Recorder()).prepare(SEEDANCE,dict(shot,seconds=5),
                                                       image(tmp_path,'robot.png','grey'))
    prompt = payload['prompt']
    assert 'Rejected' not in prompt and 'bead' not in prompt and 'bead' in clip['start']
    assert 'Frame together during the key action: pilot, robot' in prompt
    assert 'one blue case' in prompt and prompt.index('준비됐어?') < prompt.index('응!')
    with pytest.raises(ValueError,match='대사'):
        _check_request(shot,dict(prompt=prompt.replace('응!','')))
    manual = shooting_scene({},clip,dict(row,retake_direction='Follow the pilot.'),None)
    assert manual['correction']=='Follow the pilot.' and manual['camera']==clip['camera']
