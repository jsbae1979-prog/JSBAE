from PIL import Image, ImageDraw
from newsflow.character.studio_lip_timing import FPS, _lag_estimate, _measure, screen_lip_timing
from newsflow.character.studio_director import StudioPlan
from newsflow.character.studio_film import FilmEngine
from newsflow.character.kling import K3
from test_character_studio_director_images import sample
from test_character_studio_film import Recorder, image, scene


def test_shifted_motion_against_voice_activity_is_advisory_only():
    mask = [0]*6+[1]*7+[0]*8+[1]*11+[0]*7+[1]*4+[0]*5
    aligned = _lag_estimate([v*.08 for v in mask], mask)
    assert aligned['status']=='observed' and aligned['observed_lag_seconds']==0
    shifted = _lag_estimate([0]*3+[v*.08 for v in mask[:-3]],mask)
    assert shifted['status']=='possible_timing_discrepancy'
    assert shifted['observed_lag_seconds']==3/FPS
    assert _lag_estimate([0]*48,mask)['status']=='unverified'
    assert _lag_estimate([v*.08 for v in mask],[1]*48)['status']=='unverified'


def test_uncertain_faces_or_low_motion_never_verify_sync():
    base = Image.new('L',(160,160),128)
    draw = ImageDraw.Draw(base)
    draw.line((55,95,105,95),fill=30,width=3)
    images = [base]*40
    faces = {f'face-{i}':[[30,20,100,100]] for i in range(1,41)}
    assert _measure(images,faces,0,[(0,1)])['status']=='unverified'
    faces['face-2'] *= 2
    assert _measure(images,faces,0,[(0,1)])['reason']=='ambiguous_face_count'
    reason = screen_lip_timing('none',{'status':'pass'},{'speaking_mouth_visibility':'multiple_or_obstructed'},ffmpeg=None)
    assert reason['status']=='unverified' and reason['phoneme_sync_verified'] is False


def test_offscreen_character_addressed_once_with_listener_silent(tmp_path):
    raw = sample()
    opening = raw['scenes'][0]
    opening['characters'] = ['builder']
    opening['dialogue'] = [dict(speaker='visitor',kind='offscreen_dialogue',text='건너가도 되나요?')]
    StudioPlan.model_validate(raw)
    body,_ = FilmEngine(lambda _: Recorder()).prepare(
        K3,scene(dialogue=opening['dialogue'],audio_mode='native'),image(tmp_path,'source.png','blue'))
    assert 'audible from offscreen; visible listener silent' in body['prompt'] and body['prompt'].count('건너가도 되나요?')==1
