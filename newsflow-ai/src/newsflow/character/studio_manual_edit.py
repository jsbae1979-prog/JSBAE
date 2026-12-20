"""Render an explicitly reviewed local cut from existing character-scene receipts."""
from __future__ import annotations

import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import wave

from newsflow.video.ai.clips import FORMAT_WHITELIST, probe_clip
from newsflow.video.engine import FFmpegAdapter
from .compose import digest, run
from .registry import safe_path
from .studio_speech_captions import measured_cues


def number(value):
    if type(value) not in (int,float) or not math.isfinite(value):
        raise ValueError('편집 시점 또는 자르기 좌표를 확인하세요.')
    return float(value)


def asset(folder, filename, expected, pattern):
    if not isinstance(filename,str) or not re.fullmatch(pattern,filename):
        raise ValueError('작품에 속한 원본 파일을 선택하세요.')
    path = safe_path(folder/filename,folder)
    if not isinstance(expected,str) or not re.fullmatch('[a-f0-9]{64}',expected) or digest(path)!=expected:
        raise ValueError('검토한 원본 파일과 편집할 파일이 다릅니다.')
    return path


def crop_filter(keys, start, end, width, height):
    if not isinstance(keys,list) or not 1 <= len(keys) <= 40:
        raise ValueError('장면의 자르기 지점을 확인하세요.')
    points = []
    for key in keys:
        t,x,y,w,h = (number(key[k]) for k in ('t','x','y','w','h'))
        if (not start<=t<=end or points and t-start<=points[-1][0] or not 0<w<=1 or not 0<h<=1
                or not 0<=x<=1-w+1e-8 or not 0<=y<=1-h+1e-8 or min(w*width,h*height)<48
                or abs((w*width)/(h*height)-9/16)>.015):
            raise ValueError('장면의 세로 자르기 범위와 시간 순서를 확인하세요.')
        points.append((t-start,x,y,w,h))
    # Build filter arithmetic exclusively from finite, validated numbers.
    def position(col):
        exp=f'{points[-1][col]:.8f}'
        for a,b in reversed(list(zip(points,points[1:]))):
            exp=(f'if(lt(on/30,{b[0]:.8f}),{a[col]:.8f}+({b[col]-a[col]:.8f})*'
                 f'max(0,on/30-{a[0]:.8f})/{b[0]-a[0]:.8f},{exp})')
        return exp
    return (f"zoompan=z='1/({position(3)})':x='iw*({position(1)})':y='ih*({position(2)})'"
            ':d=1:s=720x1280:fps=30')


def render_reviewed_cut(engine,plan,folder,work,recipe,voices):
    """The caller authenticates the selected source receipts and publishes a new version.

    Video times are local to each source. Crop keyframes use normalized x/y/w/h.
    Voice trims retain the original timeline onset of all syllables that survive.
    """
    folder,work = Path(folder).resolve(strict=True),Path(work).absolute()
    safe_path(work,work)
    work.mkdir(parents=True,exist_ok=True)
    if [s['id'] for s in recipe['scenes']] != [s['id'] for s in plan['scenes']]:
        raise ValueError('모든 장면의 편집 순서를 확인하세요.')
    plan = {**plan, "scenes": [dict(scene) for scene in plan["scenes"]]}
    base=[str(FFmpegAdapter.executable('ffmpeg',engine.ffmpeg)),'-nostdin','-v','error','-n']
    edits=recipe.get('voices',[])
    changes={v['file']:v for v in edits}
    if len(changes)!=len(edits):
        raise ValueError('같은 음성을 두 번 수정할 수 없습니다.')
    corrected=[]
    for v in voices:
        name=Path(v['path']).name
        path=asset(folder,name,v['sha256'],r'speech-[1-9]\d*-[1-9]\d*\.wav')
        item={**v,'path':path}
        edit=changes.pop(name,None)
        if edit is not None:
            if edit['sha256'] != v['sha256']:
                raise ValueError('검토한 음성 원본을 확인하세요.')
        if edit is not None and 'trim_start' in edit:
            trim=number(edit['trim_start'])
            with wave.open(str(path)) as wav:
                length=wav.getnframes()/wav.getframerate()
            text=edit['text']
            if (not 0<trim<length-.04 or not isinstance(text,str) or not text.strip()
                    or not v['text'].strip().endswith(text.strip())):
                raise ValueError('원본에서 제거할 음성과 남길 정확한 문구를 확인하세요.')
            new=safe_path(work/(Path(name).stem+'-trim.wav'),work)
            if new.exists():
                raise ValueError('새 편집 버전 폴더를 선택하세요.')
            run([*base,'-protocol_whitelist','file','-f','wav','-i',str(path),'-af',
                 f'atrim=start={trim:.8f},asetpts=PTS-STARTPTS,afade=t=in:st=0:d=0.006',
                 '-c:a','pcm_s16le',str(new)],work)
            with wave.open(str(new)) as wav:
                item.update(duration=wav.getnframes()/wav.getframerate())
            if 'speech_cues' in v:
                item['speech_cues'] = measured_cues(v['speech_cues'], v['scene_id'], offset=0,
                                                     trim=trim, duration=length, source='external')
            item.update(path=new,sha256=digest(new),text=text.strip(),start_seconds=number(v['start_seconds'])+trim)
        if edit is not None and 'start_seconds' in edit:
            item['start_seconds']=number(edit['start_seconds'])
        if edit is not None and 'trim_start' not in edit and 'text' in edit and edit['text']!=v['text']:
            raise ValueError('오디오를 자르지 않고 대사 자막을 변경할 수 없습니다.')
        corrected.append(item)
    if changes:
        raise ValueError('작품에서 사용한 음성만 수정할 수 있습니다.')
    for scene in plan['scenes']:
        until=0
        for voice in (v for v in corrected if v['scene_id']==scene['id']):
            start=number(voice.get('start_seconds',0))
            with wave.open(str(voice['path'])) as wav:
                duration=wav.getnframes()/wav.getframerate()
            if start < until-.001 or start+duration>scene['seconds']+.001:
                raise ValueError('대사가 겹치거나 장면이 끝난 뒤까지 이어집니다.')
            until=start+duration
    with TemporaryDirectory(dir=work) as scratch:
        scratch=Path(scratch)
        clips=[]
        for i,(scene,edit) in enumerate(zip(plan['scenes'],recipe['scenes'],strict=True),1):
            if "mute_native_audio" in edit:
                if type(edit["mute_native_audio"]) is not bool:
                    raise ValueError("장면 원본 소리 사용 여부를 확인하세요.")
                scene["mute_native_audio"] = edit["mute_native_audio"]
            segments=edit['segments']
            if not isinstance(segments,list) or not 1<=len(segments)<=12:
                raise ValueError('장면마다 사용할 원본 구간을 선택하세요.')
            inputs=[]; filters=[]; refs={}; total=0
            for j,s in enumerate(segments):
                path=asset(folder,s['file'],s['sha256'],rf's{i}-t[1-9]\d*\.mp4')
                refs[path.name]=path
                info=probe_clip(path,engine.ffprobe)
                start,end=number(s['start']),number(s['end'])
                if not 0<=start<end<=info['duration']+.04 or end-start<1/30:
                    raise ValueError('원본을 벗어나는 편집 구간입니다.')
                total += end-start
                inputs.extend(['-protocol_whitelist','file','-format_whitelist',FORMAT_WHITELIST,'-i',str(path)])
                render=(crop_filter(s['crop'],start,end,info['width'],info['height']) if s.get('crop')
                        else 'scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2')
                filters.append(f'[{j}:v]trim=start={start:.8f}:end={end:.8f},setpts=PTS-STARTPTS,fps=30,{render},setsar=1,format=yuv420p[v{j}]')
            if abs(total-scene['seconds'])>.04:
                raise ValueError('장면의 승인된 총 길이를 보존하세요.')
            audio=asset(folder,edit['audio_file'],edit['audio_sha256'],rf's{i}-t[1-9]\d*\.mp4')
            if (plan.get("audio_policy_version") == 2 and scene.get("speech_cues")
                    and not scene.get("mute_native_audio") and scene.get("audio_mode") != "external"
                    and scene.get("speech_source_sha256") != edit["audio_sha256"]):
                raise ValueError("변경한 원본 소리에 대해 실제 발화 시간을 다시 확인하세요.")
            if audio.name not in refs or probe_clip(audio,engine.ffprobe)['duration']+.04<total:
                raise ValueError('해당 장면에 포함된 원본 소리를 확인하세요.')
            s=segments[0]
            if (len(segments)==1 and not s.get('crop') and s['start']==0 and audio.name==s['file']
                    # Keep full-resolution intact takes. A trailing 24fps frame rounds to 42 ms.
                    and -.04 <= probe_clip(audio,engine.ffprobe)['duration']-total <= .043):
                clips.append(audio)
                continue
            inputs.extend(['-protocol_whitelist','file','-format_whitelist',FORMAT_WHITELIST,'-i',str(audio)])
            filters.append(''.join(f'[v{j}]' for j in range(len(segments)))+
                           f'concat=n={len(segments)}:v=1:a=0[out]')
            clip=scratch/f's{i}.mp4'
            run([*base,*inputs,'-filter_complex_threads','1','-filter_complex',';'.join(filters),'-map','[out]',
                 '-map',f'{len(segments)}:a:0?','-c:v','libx264','-threads','2','-crf','17','-preset','veryfast',
                 '-c:a','aac','-t',str(total),str(clip)],scratch)
            clips.append(clip)
        result=engine.compose(plan,clips,work,voices=corrected)
    result['reviewed_voices']=[{**v,'path':Path(v['path']).name} for v in corrected]
    return result
