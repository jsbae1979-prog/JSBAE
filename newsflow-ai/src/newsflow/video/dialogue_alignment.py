"""Locate a selected Korean dialogue excerpt in the final clip's local audio."""
from difflib import SequenceMatcher
from array import array
import json
import math
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import unicodedata
import wave

from .tts import local_process_env


def letters(text):
    return ''.join(c for c in unicodedata.normalize('NFKC', text).casefold() if c.isalnum())


def locate(caption, regions):
    """Map a matching excerpt to detected speech intervals, including pauses between them."""
    target = letters(caption)
    timeline = []
    heard = ''
    for start, end, text in regions:
        line = letters(text)
        if not line or end <= start:
            continue
        heard += line
        step = (end - start) / len(line)
        timeline.extend((start + i*step, start + (i+1)*step) for i in range(len(line)))
    if not target or not heard:
        return None
    offset = heard.find(target)
    if offset >= 0:
        return timeline[offset][0], timeline[offset + len(target)-1][1]
    if len(target) < 4:
        return None
    # Look near matching blocks, so an extra spoken phrase does not shift the whole caption.
    best, match = .70, None
    for block in SequenceMatcher(None,target,heard,autojunk=False).get_matching_blocks():
        if block.size < 2:
            continue
        anchor = block.b - block.a
        for left in range(max(0,anchor-2),min(len(heard),max(0,anchor)+3)):
            for n in range(max(3,len(target)-2),min(len(heard)-left,len(target)+2)+1):
                score = SequenceMatcher(None,target,heard[left:left+n],autojunk=False).ratio()
                if score > best:
                    best, match = score, (timeline[left][0],timeline[left+n-1][1])
    return match


def _run(args, directory, timeout):
    return subprocess.run(args,cwd=directory,env=local_process_env(),capture_output=True,
                          check=True,timeout=timeout,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))


def _energy_regions(audio):
    # Loud transients are only candidates. Require matching speech before displaying text.
    with wave.open(str(audio),'rb') as wav:
        samples=array('h',wav.readframes(wav.getnframes()))
        rate=wav.getframerate()
    step=rate//50
    spans=[]
    for i in range(0,len(samples),step):
        block=samples[i:i+step]
        if sum(v*v for v in block) <= len(block)*700**2:
            continue
        start,end=i/rate,(i+len(block))/rate
        if spans and start-spans[-1][1] <= .23:
            spans[-1]=(spans[-1][0],end)
        else:
            spans.append((start,end))
    return [s for s in spans if .30 <= s[1]-s[0] <= 12]


def dialogue_cues(binary, scene, work, tools=None, *, normalize=True):
    tools = tools or (Path(binary).parent / 'caption-alignment')
    detector, recognizer = tools/'vad-speech-segments.exe', tools/'whisper-cli.exe'
    if not detector.is_file() or not recognizer.is_file() or scene.clip_format != 'mov':
        return None
    duration = scene.clip_duration
    if not duration or not math.isfinite(duration) or not .5 <= duration <= 60:
        return None
    try:
        with TemporaryDirectory(dir=work) as tmp:
            audio = Path(tmp)/'source.wav'
            _run([binary,'-nostdin','-v','error','-protocol_whitelist','file,pipe','-f','mov','-i',
                  scene.clip,'-t',str(duration+.16),'-vn',*(['-af','loudnorm=I=-17:LRA=11:TP=-1.5'] if normalize else []),
                  '-ac','1','-ar','16000','-c:a','pcm_s16le',audio],tmp,20)
            report = _run([detector,'-np','-vm',tools/'ggml-silero-v5.1.2.bin','-vt','0.32','-vsd','130',
                           '-f',audio],tmp,20)
            spans = []
            for a,b in re.findall(rb'Speech segment \d+: start = ([\d.]+), end = ([\d.]+)',report.stdout+report.stderr):
                start,end = max(0,float(a)/100),min(duration,float(b)/100)
                if end <= start:
                    continue
                if spans and start-spans[-1][1] <= .18:
                    spans[-1]=(spans[-1][0],end)
                else:
                    spans.append((start,end))
            if not spans:
                spans=_energy_regions(audio)
            if not spans or len(spans)>32:
                return None
            paths = []
            with wave.open(str(audio),'rb') as source:
                for i,(start,end) in enumerate(spans):
                    rate=source.getframerate()
                    padded=max(0,min(start-(.16 if normalize else .28),end-.80))
                    source.setpos(min(source.getnframes(),round(padded*rate)))
                    path=Path(tmp)/f'part-{i}.wav'
                    with wave.open(str(path),'wb') as part:
                        part.setparams(source.getparams())
                        part.writeframes(source.readframes(round((end+(.14 if normalize else .31)-padded)*rate)))
                    paths.append(path)
            regions=[]
            for path,(start,end) in zip(paths,spans,strict=True):
                _run([recognizer,'-ng','-m',tools/'ggml-base-q5_1.bin','-l','ko','-t','4','-oj',
                      '-f',path],tmp,30)
                parts=json.loads(Path(str(path)+'.json').read_bytes())['transcription']
                heard=re.sub(r'\[[^\]]*\]|\([^)]*\)', '', ' '.join(p['text'] for p in parts))
                if letters(heard):
                    regions.append((start,end,heard))
            text=scene.caption.strip().strip('"“”')
            clauses=[s.strip() for s in re.split(r'(?<=[.!?…。])\s+',text) if s.strip()]
            ratio=scene.seconds/duration
            factor=ratio if scene.full_clip_fit else max(.8,min(1.25,ratio))
            cues=[]
            previous_end=0
            for line in clauses:
                available=[r for r in regions if r[1]>previous_end]
                match=locate(line,available)
                if match is None:
                    # Korean ASR can differ by one consonant. Compare complete utterances,
                    # on a speech candidate only; never position a subtitle from noise alone.
                    target=unicodedata.normalize('NFD',letters(line))
                    scores=[(SequenceMatcher(None,target,unicodedata.normalize('NFD',letters(r[2])),autojunk=False).ratio(),r[:2]) for r in available]
                    score,match=max(scores,default=(0,None))
                    if score<.68 or len(letters(line))<3:
                        continue
                if match[0] < previous_end-.04:
                    continue
                previous_end=match[1]
                left=round(match[0]*factor*1000)
                right=min(round(scene.seconds*1000),round(match[1]*factor*1000)+180)
                if right-left < 450 and right == round(scene.seconds*1000):
                    left=max(0,left-min(150,450-(right-left)))
                if right-left>=180:
                    if cues:
                        cues[-1]['end_ms']=min(cues[-1]['end_ms'],left)
                    cues.append(dict(start_ms=left,end_ms=right,text=line))
            if not cues and normalize:
                return dialogue_cues(binary,scene,work,tools,normalize=False)
            return cues or None
    except (OSError,ValueError,KeyError,TypeError,wave.Error,EOFError,subprocess.SubprocessError):
        return None


def align(binary, scene, work, tools=None):
    cues=dialogue_cues(binary,scene,work,tools)
    if cues:
        return cues[0]['start_ms'], cues[-1]['end_ms'], 'local_speech_text_estimate'
