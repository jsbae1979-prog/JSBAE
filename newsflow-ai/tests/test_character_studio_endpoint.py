from PIL import Image, ImageDraw
import json
from io import BytesIO
import base64
import pytest

from newsflow.character.studio_director import review_scene
from newsflow.character.studio_endpoint import handoff_evidence
from test_character_studio_director_images import build, sample


def test_camera_cut_route_origin_is_context_while_frame_and_motion_set_positions():
    from copy import deepcopy
    from newsflow.character.studio_film import _prompt,route_setting
    from newsflow.character.studio_images import StudioImages
    plan=sample()
    scene=plan['scenes'][1]
    scene.update(place='연습 트랙, 상단 출발 지점',transition='cut',cut_type='camera_cut',
                 start='두 사람이 마지막 표식을 지나 결승선을 향해 달린다.',end='결승선 앞에서 함께 멈춘다.',
                 positions='결승선 옆에 깃발이 서 있다.',camera_start='결승선 쪽에서 낮게 촬영.',
                 camera_end='깃발과 주자를 함께 담는다.',story_scene_id='arrival',required_end_relation='손이 깃발에 닿는다.')
    unmodified=deepcopy(scene)
    assets={m['id']:m['id'] for m in plan['cast']}
    for kind in ('start','end'):
        still,_=StudioImages._board(plan,scene,assets,'Watercolour',kind)
        assert 'Setting: 연습 트랙. Route origin: 상단 출발 지점' in still
        assert f'at the {kind} pose' in still and scene[kind] in still and scene['camera_'+kind] in still
        assert 'Location of this frame: 연습 트랙, 상단 출발 지점' not in still
    motion=_prompt(scene,False,None,True,seedance=True)
    assert 'Stage the cast and props from Start to End' in motion and 'Route origin:' in motion
    assert all(scene[k] in motion for k in ('start','end','positions','camera_start','camera_end','required_end_relation'))
    assert scene==unmodified
    assert route_setting({**scene,'place':'연습 트랙, 마지막 굽이'}) is None
    assert route_setting({**scene,'transition':'continue','cut_type':'continuous'}) is None
    assert route_setting({**scene,'camera_start':''}) is None
    assert 'Route origin:' not in _prompt(scene,False,None,True,seedance=False)


@pytest.mark.parametrize(('status','passed','contradiction'), [
    ('optional_difference',True,False), ('unclear',False,False), ('contradicted',False,True),
])
def test_story_context_and_explicit_empty_contact_obey_review_scope(tmp_path,status,passed,contradiction):
    from newsflow.character.studio_endpoint import required_end_relation
    plan = sample()
    scene = plan['scenes'][0]
    scene.update(story_scene_id='arrival', end='She holds the cup and looks toward the far pot.',
                 required_props=['cup'], required_end_relation='')
    assert required_end_relation(scene) == ''
    assert required_end_relation({k:v for k,v in scene.items() if k!='required_end_relation'}) == scene['end']
    plan['story'] = {'scenes':[{'id':'arrival','event':'She arrives with water.','purpose':'Set up the drought.',
                                 'visual_cue':'Parched ground.'},{'id':'choice','event':'She chooses a pot.'}],
                     'requirements':[{'source':'bring water','story_scene_id':'arrival'}]}
    frame=tmp_path/'still.png'
    Image.new('RGB',(216,320),'silver').save(frame)
    defect = status != 'optional_difference'
    scene['action_times'] = [i/2 for i in range(1,9)]
    raw = {'pass':False, 'material_contradiction':defect, 'evidence_frames':[7,8] if defect else [],
           'issues':['Eyeline differs.'], 'correction':'Show the target.',
           'story_beat_observation':{'status':status,'observation':'Observed position of the actor and the cup.'}}
    author, adapter, _ = build('claude_api',raw)
    result=review_scene(author,plan,scene,[frame]*11,model='claude-sonnet-4-6',request_id='qc:scope',consent=True)
    payload=json.loads(adapter.bodies[0]['messages'][0]['content'][0]['text'])
    assert payload['linked_story_beat']['required_story_events']==['bring water']
    assert payload['linked_story_beat']['next_event']=='She chooses a pot.'
    assert 'story_review' not in payload and 'required_end_relation' not in payload
    assert result['pass'] is passed and result['material_contradiction'] is contradiction
    assert bool(result['evidence_frames']) is contradiction
    if passed:
        assert not result['issues'] and 'Eyeline differs.' in result['warnings']


@pytest.mark.parametrize('status',[None,'unclear','confirmed'])
def test_continuous_shot_needs_comparison_of_actual_boundary_and_movement(tmp_path,status):
    plan=sample()
    scene=plan['scenes'][1]
    scene['compare_incoming_boundary']=True
    frame=tmp_path/'still.png'
    Image.new('RGB',(216,320),'silver').save(frame)
    raw={'pass':True,'issues':[],'correction':''}
    if status:
        raw['boundary_observation']={'status':status,'previous_position':'Near bank.',
            'opening_position':'Near bank.','action_and_direction':'Crosses left to right towards the far bank.'}
    author, adapter, _ = build('claude_api',raw)
    result=review_scene(author,plan,scene,[frame]*4,model='claude-sonnet-4-6',request_id='qc:join',consent=True)
    payload=json.loads(adapter.bodies[0]['messages'][0]['content'][0]['text'])
    assert payload['compare_incoming_boundary'] and payload['reference_roles'][0]['identity']=='previous clip endpoint'
    assert result['pass'] is (status=='confirmed')


def test_flat_end_cannot_approve_reference_or_trigger_paid_reshoot_on_pixel_metric(tmp_path):
    plan = sample()
    plan['scenes'][1]['start'] = 'The visitor holds the plank facing the lake.'
    image = Image.new('RGB',(180,320),'white')
    endpoint = tmp_path/'end.png'
    image.save(endpoint)
    ImageDraw.Draw(image).rectangle((40,40,140,280),fill='navy')
    visible = tmp_path/'visible.png'
    image.save(visible)
    frames = [visible,visible,endpoint]
    author, adapter, _ = build('claude_api',{'pass':True,'issues':[],'correction':''})
    review = review_scene(author,plan,plan['scenes'][0],frames,model='claude-sonnet-4-6',
                          consent=True,request_id='qc:endpoint')
    assert not review['pass'] and not review['material_contradiction'] and not review['evidence_frames']
    assert review['continuation_handoff']['flat_endpoint_after_visible_detail']
    assert plan['scenes'][1]['start'] in adapter.bodies[0]['messages'][0]['content'][0]['text']
    assert not handoff_evidence(plan,0,[visible]*3)['flat_endpoint_after_visible_detail']
    plan['scenes'][1]['transition'] = 'cut'
    assert handoff_evidence(plan,0,frames) is None


@pytest.mark.parametrize(('states','expected'),[([],False),(['confirmed','unclear'],False),
                                                (['confirmed','confirmed'],True)])
def test_contact_outcome_needs_two_observations_even_when_reviewer_says_pass(tmp_path,states,expected):
    plan=sample()
    scene=plan['scenes'][1]
    scene['end']='The courier holds the parcel against her chest.'
    scene['required_props']=['parcel']
    frame=tmp_path/'frame.png'
    Image.new('RGB',(640,960),'silver').save(frame)
    scene.update(near_end_frame=frame,near_end_seconds=3.3)
    verdict={'pass':True,'issues':[],'correction':'','warnings':['소품 접촉을 확인하세요.'],
             'closing_observations':[{'frame':key,'relation':s,'observation':'관찰한 손과 물체의 위치'}
                                     for key,s in zip(('near_end','last'),states)]}
    author,adapter,_=build('claude_api',verdict)
    result=review_scene(author,plan,scene,[frame]*3,model='claude-sonnet-4-6',request_id='qc:ending',consent=True)
    content=adapter.bodies[0]['messages'][0]['content']
    payload=json.loads(content[0]['text'])
    assert payload['required_end_relation']==scene['end'] and payload['near_end_seconds']==3.3
    with Image.open(BytesIO(base64.b64decode(content[1]['source']['data']))) as sheet:
        assert sheet.width>=1000 and sheet.height>=900
    assert result['pass'] is expected and result['closing_evidence']['confirmed'] is expected
    assert not result['material_contradiction'] and not result['evidence_frames']
