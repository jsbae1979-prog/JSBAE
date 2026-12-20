from array import array
import math
import os
import shutil
import wave

import pytest

from newsflow.character.studio_voice_continuity import screen_voice_continuity


def review(speaker, confidence=.93):
    cue = dict(speaker=speaker, text='여기예요.', start=.1, end=.95)
    return dict(status='pass',cues=[cue], evidence={'segments':[dict(cue,confidence=confidence,speech_activity=True)]})


def tone(path, frequency):
    rate = 16000
    pcm = array('h', (int(5000*math.sin(2*math.pi*frequency*i/rate)) for i in range(rate)))
    with wave.open(str(path), 'wb') as stream:
        stream.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        stream.writeframes(pcm.tobytes())
    return path


def test_pitch_shift_only_across_scenes_with_same_planned_speaker(tmp_path):
    exe = os.environ.get('NEWSFLOW_FFMPEG') or shutil.which('ffmpeg')
    if not exe:
        pytest.skip('Requires the local FFmpeg decoder.')
    one = screen_voice_continuity(tone(tmp_path/'one.wav',150),review('cat'),[],scene_id='one',ffmpeg=exe)
    assert one['speakers']['cat']['status']=='baseline'
    two = tone(tmp_path/'two.wav',250)
    report = screen_voice_continuity(two,review('cat'),[one],scene_id='two',ffmpeg=exe)
    assert report['status']=='pitch_shift' and report['speakers']['cat']['difference_semitones'] > 7
    assert screen_voice_continuity(two,review('cat'),[one],scene_id='one',ffmpeg=exe)['speakers']['cat']['status']=='baseline'
    assert screen_voice_continuity(two,review('owl'),[one],scene_id='two',ffmpeg=exe)['speakers']['owl']['status']=='baseline'
    assert screen_voice_continuity(two,review('cat',.58),[one],scene_id='two',ffmpeg=exe)['status']=='insufficient'
    quiet = tone(tmp_path/'mute.wav',0)
    assert screen_voice_continuity(quiet,review('cat'),[one],scene_id='two',ffmpeg=exe)['status']=='insufficient'


def test_unverified_or_overlapping_turns_produce_no_comparison(tmp_path):
    one = review('cat')
    assert screen_voice_continuity(tmp_path,dict(one,status='uncertain'),[],scene_id='s',ffmpeg='never')['speakers']=={}
    one['cues'].append(dict(one['cues'][0],speaker='owl'))
    one['evidence']['segments'] *= 2
    assert not screen_voice_continuity(tmp_path,one,[],scene_id='s',ffmpeg='never')['speakers']
