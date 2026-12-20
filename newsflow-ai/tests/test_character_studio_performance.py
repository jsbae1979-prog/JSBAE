import json
import os
from pathlib import Path
import subprocess

import pytest

from newsflow.character.studio_endpoint import shooting_scene
from newsflow.character.studio_performance import bind_beats, edit_beats, take_notes
from test_character_studio_staging import staged_garden, execute, StudioImages, FilmEngine, Recorder, image, SEEDANCE


def test_gesture_survives_image_motion_and_legacy_schema(tmp_path):
    brief, raw = staged_garden()
    old, request = execute(brief,raw)
    assert 'ActingBeat' not in request['system'] and 'acting' not in old['scenes'][2]
    raw['scenes'][2]['acting'] = dict(actor='gardener',response='She exhales.',locked=True,
                                      contact='Right thumb on handle',score_at=2)
    plan, request = execute(dict(brief,performance_version=1),raw)
    assert 'ActingBeat' in json.loads(request['system'].splitlines()[-1])['$defs']
    assert 'silently' in request['system']
    s = shooting_scene(plan,plan['scenes'][2],{},None)
    board,_ = StudioImages._board(plan,s,{'gardener':'ref'},'3D','start')
    s['action'] *= 50
    req,_ = FilmEngine(lambda _:Recorder()).prepare(SEEDANCE,s,image(tmp_path,'a.png','green'),
                                                    compress=lambda _: 'Pour and settle.')
    assert all('Locked view' in t and 'Right thumb on handle' in t for t in (board,req['prompt']))
    assert 'She exhales.' in req['prompt'] and 'She exhales.' not in board
    updated = shooting_scene(plan,s,dict(retake_direction='Pan left'),None)
    assert 'Locked view' not in ' '.join(take_notes(updated)) and s['acting']['locked']


def test_era_is_per_actor_persists_offscreen_and_can_reset():
    rows = [dict(id='a',characters=['plant','bird'],cut_type='time_transition',
                 acting=dict(actor='plant',responder='bird',response='Tilts head',light='warm',
                             looks=[dict(actor='plant',change='taller stem')])),
            dict(id='b',characters=['bird']),dict(id='c',characters=['plant']),
            dict(id='d',characters=['plant'],acting=dict(looks=[dict(actor='plant',change='')]))]
    bind_beats(rows,ValueError)
    assert 'After plant acts, bird: Tilts head' in list(take_notes(rows[0]))
    assert 'acting' not in rows[1] and 'acting' not in rows[3]
    assert rows[2]['acting']==dict(looks=[dict(actor='plant',change='taller stem')])


@pytest.mark.parametrize('beat',[dict(actor='x'),dict(responder='bird'),dict(looks=[dict(actor='x',change='red')])])
def test_no_invented_reaction(beat):
    with pytest.raises(ValueError):
        bind_beats([dict(id='a',characters=['bird'],acting=beat)],ValueError)


def test_trimmed_accent_no_fade_over_unfinished_action():
    scenes = [dict(seconds=3,acting=dict(score_at=1.6)),dict(seconds=3,acting=dict(light='warm'))]
    rows = [dict(start=0,seconds=3,trim_start=.2,info=dict(duration=3),cut_type='camera_cut'),
            dict(start=3,seconds=3,cut_type='time_transition')]
    assert edit_beats(scenes,rows,True) == [1.5]
    assert rows[1]['transition_light']=='cut' and 'fade_in' not in rows[1]
    assert edit_beats(scenes,rows,False) == []


def test_real_transition_and_music_mix(tmp_path):
    import shutil
    ff = os.getenv('NEWSFLOW_FFMPEG') or shutil.which('ffmpeg')
    probe = os.getenv('NEWSFLOW_FFPROBE') or shutil.which('ffprobe')
    if not ff or not probe:
        pytest.skip('FFmpeg required')
    clip = tmp_path/'fixture.mp4'
    subprocess.run([ff,'-v','error','-f','lavfi','-i','color=c=green:s=180x320:r=30',
                    '-f','lavfi','-i','sine=f=810','-t','1','-c:v','libx264','-c:a','aac',str(clip)],check=True)
    a = dict(id='a',transition='cut',seconds=1,audio_mode='native',dialogue=[],music='gentle',
             staging=dict(settle_seconds=.5),acting=dict(score_at=.4))
    b = dict(a,id='b',cut_type='time_transition',acting=dict(light='warm'))
    plan = dict(dialogue_enabled=False,audio_policy_version=2,music_enabled=True,scenes=[a,b])
    folder = tmp_path/'edit'
    result = FilmEngine(None,Path(ff),Path(probe)).compose(plan,[clip,clip],folder)
    assert result['music']['gesture_seconds']==[.4] and not result['sidecars']
    assert sum(row['seconds'] for row in result['timeline']) == 2
    assert all(row['use_native_audio'] for row in result['timeline'])
    def pixel(t):
        return subprocess.check_output([ff,'-v','error','-ss',str(t),'-i',str(folder/result['file']),
                 '-frames:v','1','-vf','scale=1:1','-pix_fmt','rgb24','-f','rawvideo','pipe:1'])
    r,g,b = pixel(1)
    assert r>200 and g>180 and 120<b<230
    assert pixel(.5)[0]<40 and pixel(1.5)[0]<40
