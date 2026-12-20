from newsflow.video.news_opening_regions import find_regions
from newsflow.video.news_pronunciation import article_names, readings, display_cues, missing_names
from newsflow.video.quality_summary import summarize


def test_background_ocr_distinguishes_damaged_title_from_caption_and_header():
    line={"text":"캦GTT와세획 볼가?", "x":87,"right":540,"y":648,"bottom":703}
    captions={**line,"text":"새해엔 운동","y":875,"bottom":920}
    observed=[line,captions,{**line,"y":117,"bottom":176}]
    args=(["새해 운동 계획,","챗GPT와 세워 볼까?"],"새해엔 운동 좀 해야지.")
    boxes, uncertain=find_regions([observed,observed],*args)
    assert len(boxes)==1 and 940<boxes[0][1]<1000 and not uncertain
    assert find_regions([observed],*args)==([],True)
    assert find_regions([[captions],[captions]],*args)==([],False)


def test_spoken_readings_preserve_original_subtitles_and_support_future_articles():
    aliases=article_names([{"summary":"서비스 루미(Lumi)를 선보였다."}])
    assert readings("Lumi와 닷츠",aliases)==("루미와 닷 츠",{"Lumi":"루미","닷츠":"닷 츠"})
    text="챗GPT로 닷츠를 만나요."
    spoken,names=readings(text,aliases)
    cue={"start_ms":30,"end_ms":1700,"text":spoken}
    assert display_cues(text,spoken,[cue])==[{**cue,"text":text}]
    assert missing_names("챗지피티로 다치를 만나요",names)==["닷츠"]
    assert missing_names("챗지피티로 닷 츠를 만나요",names)==[]
    assert readings("운동을 시작해요.",{})==("운동을 시작해요.",{})


def test_unconfirmed_name_surfaces_in_final_review():
    result=summarize({"playable":True,"audio":"voice","scene_timings":[{"name_review":{"names":["닷츠"],"status":"review"}}]})
    assert result["status"]=="check" and "닷츠" in result["issues"][0]


def test_provider_character_times_focus_on_the_name_and_keep_original_caption():
    from newsflow.video.news_pronunciation import focus_window
    times = [[i*90,(i+1)*90] for i in range(9)]
    s,e=focus_window({"닷츠":"닷 츠"},["닷츠"],[],("여긴 닷 츠예요.",times),1)
    assert abs(s-.21)<.001 and abs(e-.60)<.001


def test_clearer_local_mix_is_used_only_after_recognition(tmp_path,monkeypatch):
    import json, wave
    from pathlib import Path
    from shutil import copyfile
    from threading import Event
    from newsflow.video import news_pronunciation as mod
    tools=tmp_path/"caption-alignment"
    tools.mkdir()
    for n in ("whisper-cli.exe","ggml-base-q5_1.bin"):
        (tools/n).touch()
    audio=tmp_path/"voice.wav"
    def wav(path,n):
        with wave.open(str(path),"wb") as f:
            f.setparams((1,2,16000,0,"NONE","not compressed"))
            f.writeframes(bytes(n*2))
    cues=[{"text":"닷츠와 함께해요.","start_ms":0,"end_ms":990}]
    for second,expected in [("다치와 함께해요","review"),("닷츠와 함께해요","repaired")]:
        answers=iter(["다치와 함께해요",second])
        wav(audio,16000)
        def run(args,**kwargs):
            if args[0].endswith("whisper-cli.exe"):
                Path(args[-1]+".json").write_text(json.dumps({"transcription":[{"text":next(answers)}]}),encoding="utf8")
            elif "-filter_complex" in args:
                assert "atempo=" in args[args.index("-filter_complex")+1]
                wav(args[-1],18000)
            else:
                copyfile(args[args.index("-i")+1],args[-1])
        monkeypatch.setattr(mod.subprocess,"run",run)
        line="닷 츠와 함께해요."
        timing=(line,[[i*88,(i+1)*88] for i in range(len(line))])
        new,report=mod.check_audio(tmp_path/"ffmpeg.exe",audio,{"닷츠":"닷 츠"},cues,Event(),timing)
        assert report["status"]==expected and new[0]["text"]==cues[0]["text"]
        with wave.open(str(audio)) as f:
            assert f.getnframes()==(18000 if expected=="repaired" else 16000)
        assert (new[0]["end_ms"]>990)==(expected=="repaired")


def test_card_boundary_uses_measured_next_word_and_original_spelling():
    from pathlib import Path
    from newsflow.video.news_voice_pickup import caption_word_times
    from newsflow.video.shortform_visuals import caption_chunks
    cue={"text":"여기선 닷츠에게 새해 목표를 말하고, 실천할 계획을 함께 짜 볼 수 있어요.","start_ms":0,"end_ms":5500}
    spoken=cue["text"].replace("닷츠","닷 츠")
    cues=caption_word_times([cue],(spoken,[[i*100,i*100+90] for i in range(len(spoken))]),{"닷츠":"닷 츠"})
    cards=caption_chunks(cues,Path("C:/Windows/Fonts/malgun.ttf"),60)
    assert len(cards)==2
    assert cards[0]["end_ms"]==cards[1]["start_ms"]==100*spoken.index(cards[1]["lines"][0].split()[0])
    assert "닷츠에게" in " ".join(cards[0]["lines"])


def test_retake_splices_only_name_even_when_verb_pitch_changes(tmp_path,monkeypatch):
    import json, os, shutil, subprocess, wave
    from array import array
    from pathlib import Path
    from threading import Event
    from newsflow.video import news_pronunciation as mod
    import pytest
    binary=shutil.which("ffmpeg") or "C:/NewsFlowAI/tools/ffmpeg.exe"
    if not Path(binary).is_file():
        pytest.skip("fixture requires FFmpeg")
    fake=tmp_path/Path(binary).name
    tools=tmp_path/"caption-alignment"
    tools.mkdir()
    (tools/"whisper-cli.exe").touch()
    (tools/"ggml-base-q5_1.bin").touch()
    audio=tmp_path/"original.wav"
    def emit(path,value):
        with wave.open(str(path),"wb") as f:
            f.setparams((1,2,16000,0,"NONE","not compressed"))
            f.writeframes(array("h",[value]*32000).tobytes())
    def samples(path):
        with wave.open(str(path),"rb") as f:
            return f.readframes(f.getnframes())
    cue={"text":"여기선 닷츠에게 말해요.","start_ms":0,"end_ms":1500}
    text=cue["text"].replace("닷츠","닷 츠")
    def align(t):return t,[[i*80,(i+1)*80] for i in range(len(t))]
    run=subprocess.run
    for final in ("여기선 닷츠에게 말해요.","여기선 다치에게 말해요."):
        answers=iter(["여기선 다치에게 말해요."]*2+[final])
        requests=[]
        def execute(cmd,**kw):
            if str(cmd[0]).endswith("whisper-cli.exe"):
                Path(str(cmd[-1])+".json").write_text(json.dumps({"transcription":[{"text":next(answers)}]}),encoding="utf8")
            else:
                return run([binary,*cmd[1:]],**kw)
        def pickup(prompt,target):
            requests.append(prompt)
            emit(target,1750)
            return align(prompt)
        emit(audio,650)
        before=samples(audio)
        monkeypatch.setattr(mod.subprocess,"run",execute)
        cues,review=mod.check_audio(fake,audio,{"닷츠":"닷 츠"},[cue],Event(),align(text),pickup)
        assert requests==["닷츠에게. 여기선 닷츠에게 말해요."]
        after=samples(audio)
        assert cues[0]["text"]==cue["text"] and cues[0]["end_ms"]==1500
        if "닷츠" in final:
            a,b=review["start_ms"]*32,review["end_ms"]*32
            assert before[:a]==after[:a] and before[b:]==after[b:] and before[a:b]!=after[a:b]
            assert review["status"]=="repaired" and len(before)==len(after)
        else:
            assert review["status"]=="review" and before==after
