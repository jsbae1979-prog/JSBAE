"""Speech-only readings and a bounded, offline intelligibility check for news narration."""
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from difflib import SequenceMatcher

from newsflow.intelligence.korean import split_sentences
from .speech_text import normalize_for_speech
from .tts import TTSError, local_process_env, wav_duration
from .news_voice_pickup import caption_word_times, pickup_request, splice_word

READINGS = {"챗GPT":"챗지피티", "ChatGPT":"챗지피티", "OpenAI":"오픈에이아이", "닷츠":"닷 츠"}


def article_names(articles):
    names = {}
    for article in articles:
        if not isinstance(article, dict):
            continue
        text = " ".join(str(article.get(key) or "")[:6000] for key in ("title","summary","body"))
        for korean, latin in re.findall(r"(?<![가-힣])([가-힣]{2,12})\s*\(([A-Za-z][A-Za-z0-9-]{1,20})\)", text):
            names.setdefault(latin, korean)
            names.setdefault(korean, korean)
    return names


# Preserve decimal digits (including trailing zeros) in speech-only financial units.
_DECIMAL_PERCENT = re.compile(r"(?<![\d.,A-Za-z])([0-9]{1,3})\.([0-9]+)\s*(%\s*(?:포인트|[pP](?![A-Za-z]))?|퍼센트\s*포인트|퍼센트)")
_DIGITS = "영일이삼사오육칠팔구"


def rate_reading(match):
    whole, fraction, unit = match.groups()
    value = int(whole)
    parts = []
    for divisor, name in ((100,"백"),(10,"십"),(1,"")):
        n,value = divmod(value,divisor)
        if n:
            parts.append(("" if n == 1 and divisor > 1 else _DIGITS[n]) + name)
    suffix = "퍼센트포인트" if unit.strip() not in ("%","퍼센트") else "퍼센트"
    return ("".join(parts) or "영")+" 점 "+" ".join(_DIGITS[int(n)] for n in fraction)+" "+suffix


def readings(text, aliases):
    words = {**aliases, **READINGS}
    for word in re.findall(r"(?<![A-Za-z])[A-Z]{2,5}(?![A-Za-z])", text):
        words.setdefault(word, normalize_for_speech(word))
    pattern = re.compile(r"(?<![A-Za-z])(?:"+"|".join(re.escape(k) for k in sorted(words,key=len,reverse=True))+r")(?![A-Za-z])")
    used = {}
    def substitute(m):
        name = m[0]
        used[name] = words[name]
        return words[name]
    spoken = pattern.sub(substitute,text)
    def decimal(m):
        value = rate_reading(m)
        used[m[0]] = value
        return value
    return _DECIMAL_PERCENT.sub(decimal,spoken), used


def display_cues(text, spoken, cues):
    if text == spoken:
        return cues
    original, actual = split_sentences(text), split_sentences(spoken)
    if len(original)!=len(cues) or actual != [c["text"] for c in cues]:
        raise ValueError("뉴스 발음 교정 후 자막 문장 대응을 확인하세요.")
    return [{**c,"text":s} for c,s in zip(cues,original,strict=True)]


def missing_names(transcript, names, expected=""):
    key=lambda s: "".join(c.casefold() for c in s if c.isalnum())
    heard=key(transcript)
    missing = []
    rates = [rate_reading(m) for m in _DECIMAL_PERCENT.finditer(transcript)]
    speech_only = key(_DECIMAL_PERCENT.sub(" ",transcript))
    for word,reading in names.items():
        expected_count = expected.count(reading)
        if _DECIMAL_PERCENT.fullmatch(word):
            token = re.escape(key(reading)) + (r"(?!포인트)" if reading.endswith("퍼센트") else "")
            heard_count = rates.count(reading) + len(re.findall(token,speech_only))
            expected_count = len(re.findall(token,key(expected)))
        else:
            heard_count = max(heard.count(key(word)),heard.count(key(reading)))
        if heard_count < max(1,expected_count):
            missing.append(word)
    return missing


def focus_window(names, missed, cues, alignment, length):
    # New ElevenLabs responses carry the provider's measured character times.
    if alignment:
        text, points = alignment
        windows = []
        if len(points)==len(text):
            for name in missed:
                for m in re.finditer(re.escape(names[name]),text):
                    windows.append((points[m.start()][0]/1000,points[m.end()-1][1]/1000))
        if windows:
            return max(0,min(a for a,b in windows)-.06),min(length,max(b for a,b in windows)+.06)
    affected = [c for c in cues if any(name in c["text"] for name in missed)]
    if affected:
        return max(0,affected[0]["start_ms"]/1000),min(length,affected[-1]["end_ms"]/1000)
    return 0,length


def check_audio(binary, audio, names, cues, cancel, alignment=None, pickup=None):
    """Keep the selected voice. Accept a clearer local mix only after a second recognition."""
    if not names:
        return cues, None
    cues = caption_word_times(cues, alignment, names)
    report={"names":list(names),"status":"unavailable"}
    if not binary or cancel.is_set():
        return cues,report
    binary=Path(binary)
    tools=binary.parent/"caption-alignment"
    runner=tools/"whisper-cli.exe"
    model=tools/"ggml-base-q5_1.bin"
    if not runner.is_file() or not model.is_file():
        return cues,report
    def execute(cmd,folder):
        subprocess.run(list(map(str,cmd)),cwd=folder,env=local_process_env(),capture_output=True,
                       timeout=35,check=True,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    def recognize(path,folder):
        pcm=folder/"asr.wav"
        execute([binary,"-nostdin","-v","error","-y","-i",path,"-ac","1","-ar","16000",pcm],folder)
        execute([runner,"-ng","-np","-m",model,"-l","ko","-t","4","-oj","-f",pcm],folder)
        return " ".join(v["text"] for v in json.loads(Path(str(pcm)+".json").read_bytes())["transcription"])
    try:
        with TemporaryDirectory(dir=audio.parent) as tmp:
            folder=Path(tmp)
            first=recognize(audio,folder)
            expected = alignment[0] if alignment else ""
            missed=missing_names(first,names,expected)
            if not missed:
                report["status"]="matched"
                return cues,report
            report.update(status="review",unconfirmed=missed)
            if cancel.is_set() or not cues or not first.strip():
                return cues,report
            candidate=folder/"clearer.wav"
            original=wav_duration(audio)
            request = pickup_request(alignment, names[missed[0]], missed[0]) if len(missed)==1 else None
            if request:
                a,b = request[3]/1000, request[4]/1000
                if not 0 <= a < b <= original or b-a < .08:
                    return cues,report
                # Stretch the difficult word, retaining timbre, and give consonants a small presence boost.
                segments=[]
                for start,end,filters in [(0,a,""),(a,b,",atempo=0.82,equalizer=f=2700:t=q:w=1.2:g=2"),(b,original,"")]:
                    if end>start:
                        segments.append(f"[0:a]atrim=start={start:.6f}:end={end:.6f},asetpts=PTS-STARTPTS{filters}[s{len(segments)}]")
                graph=";".join(segments)+";"+"".join(f"[s{i}]" for i in range(len(segments)))+f"concat=n={len(segments)}:v=0:a=1[out]"
                execute([binary,"-nostdin","-v","error","-i",audio,"-filter_complex",graph,"-map","[out]","-c:a","pcm_s16le",candidate],folder)
                second=recognize(candidate,folder)
                if not missing_names(second,names,expected) and SequenceMatcher(None,first,second).ratio()>=.62 and not cancel.is_set():
                    length=wav_duration(candidate)
                    delta=length-original
                    def remap(ms):
                        t=ms/1000
                        return min(round(length*1000),round(1000*(t+delta*min(1,max(0,(t-a)/(b-a))))))
                    adjusted=[{**c,"start_ms":remap(c["start_ms"]),"end_ms":remap(c["end_ms"]),
                               **({"word_starts_ms":[remap(t) for t in c["word_starts_ms"]]} if "word_starts_ms" in c else {})} for c in cues]
                    candidate.replace(audio)
                    return adjusted,{"names":list(names),"status":"repaired"}
            for name in missed:
                if not pickup or cancel.is_set():
                    break
                if name not in report["unconfirmed"]:
                    continue
                request = pickup_request(alignment,names[name],name)
                if not request or not 0 <= request[3] < request[4] <= round(original*1000):
                    continue
                take = folder / "pickup.wav"
                take_alignment = pickup(request[0],take)
                if not splice_word(binary, execute, folder, audio, take, request, take_alignment, candidate):
                    continue
                heard = recognize(candidate,folder)
                remaining = missing_names(heard,names,expected)
                if (name in remaining or not set(remaining) < set(report["unconfirmed"])
                        or SequenceMatcher(None,first,heard).ratio()<.62 or cancel.is_set()):
                    continue
                candidate.replace(audio)
                report.update(unconfirmed=remaining,method="word_pickup",start_ms=request[3],end_ms=request[4])
                if not remaining:
                    report["status"]="repaired"
                    break
    except (OSError,ValueError,KeyError,TTSError,subprocess.SubprocessError):
        pass
    return cues,report

