from math import nan
from pathlib import Path
import os
import subprocess
import wave
from array import array
import math
import shutil

import pytest
from newsflow.character.compose import digest
from newsflow.character.studio_film import FilmEngine
from newsflow.character.studio_manual_edit import crop_filter,render_reviewed_cut


def test_crop_is_bounded_and_uses_source_time():
    key=dict(t=1,x=.2,y=.2,w=.6,h=.6)
    assert 'zoompan' in crop_filter([key,{**key,'x':.21,'t':2}],1,3,720,1280)
    for keys in ([{**key,'x':nan}],[{**key,'y':.6}],[{**key,'w':.01}],[key,key],[{**key,'t':.9}]):
        with pytest.raises(ValueError):
            crop_filter(keys,1,3,720,1280)


def test_reviewed_cut_encodes_distinct_takes_and_one_trimmed_voice(tmp_path):
    ffmpeg=os.environ.get('NEWSFLOW_FFMPEG') or shutil.which('ffmpeg')
    ffprobe=os.environ.get('NEWSFLOW_FFPROBE') or shutil.which('ffprobe')
    if not ffmpeg or not ffprobe: pytest.skip('FFmpeg required')
    takes=[tmp_path/f's1-t{i}.mp4' for i in (1,2)]
    for take,pattern in zip(takes,('testsrc2','testsrc'),strict=True):
        subprocess.run([ffmpeg,'-v','error','-f','lavfi','-i',pattern+'=s=180x320:r=12',
                        '-t','2','-c:v','libx264','-pix_fmt','yuv420p',str(take)],check=True)
    audio=tmp_path/'speech-1-1.wav'
    with wave.open(str(audio),'wb') as stream:
        stream.setparams((1,2,16000,0,'NONE','not compressed'))
        stream.writeframes(array('h',(int(8000*math.sin(i*.4)) for i in range(16000))).tobytes())
    engine=FilmEngine(None,Path(ffmpeg),Path(ffprobe))
    segs=[dict(file=p.name,sha256=digest(p),start=i,end=i+1) for i,p in enumerate(takes)]
    segs[1]['crop']=[dict(t=1,x=.1,y=.1,w=.8,h=.8),dict(t=2,x=.2,y=.2,w=.8,h=.8)]
    recipe={'scenes':[dict(id='a',segments=segs,audio_file=takes[0].name,audio_sha256=segs[0]['sha256'])],
            'voices':[dict(file=audio.name,sha256=digest(audio),trim_start=.25,text='괜찮아.')]}
    voice=dict(scene_id='a',speaker='cast',path=audio,start_seconds=.2,text='(속으로) 괜찮아.',sha256=digest(audio))
    result=render_reviewed_cut(engine,{'scenes':[dict(id='a',seconds=2,transition='cut')]},
            tmp_path,tmp_path/'review',recipe,[voice])
    assert result['voice_added'] and result['captions_added']
    assert result['caption_cues']==[(.45,1.2,'괜찮아.')]
    assert result['reviewed_voices'][0]['path']=='speech-1-1-trim.wav'
    assert abs(result['media']['duration']-2)<.1
    assert digest(audio)==voice['sha256'] and all(digest(t)==s['sha256'] for t,s in zip(takes,segs,strict=True))
    delayed={**recipe,'voices':[dict(file=audio.name,sha256=digest(audio),start_seconds=.92)]}
    delayed_result=render_reviewed_cut(engine,{'scenes':[dict(id='a',seconds=2,transition='cut')]},
            tmp_path,tmp_path/'delayed',delayed,[voice])
    assert delayed_result['caption_cues']==[(.92,1.92,voice['text'])]
    assert delayed_result['reviewed_voices'][0]['sha256']==digest(audio)
    delayed['voices'][0]['start_seconds']=1.1
    with pytest.raises(ValueError,match='장면이 끝난 뒤'):
        render_reviewed_cut(engine,{'scenes':[dict(id='a',seconds=2,transition='cut')]},
                tmp_path,tmp_path/'out-of-range',delayed,[voice])
