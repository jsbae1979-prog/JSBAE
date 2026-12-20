from pathlib import Path
from threading import Event
from newsflow.video.elevenlabs_tts import ElevenLabsTTS
from newsflow.video.tts import SpeechSettings
from newsflow.video.engine import prepare_audio, RenderPlan, ScenePlan
import wave


def test_news_voice_applies_direction_only_to_directed_news(tmp_path):
    class Voice:
        calls = []
        synthesize_news_timed = ElevenLabsTTS.synthesize_news_timed
        def synthesize_timed(self,text,target,voice,seconds,speech,*,cancel,delivery=None):
            self.calls.append((delivery,speech.rate))
            with wave.open(str(target),'wb') as out:
                out.setparams((1,2,24000,0,'NONE','not compressed'))
                out.writeframes(bytes(48000))
            return [dict(start_ms=0,end_ms=1000,text=text)]
    voice = Voice()
    scenes = [ScenePlan(4,s,s) for s in ('결과는 어떨까요?', '발표가 나왔습니다.', '그런데 의견이 갈렸죠.', '결정 이유도 보세요.')]
    for flag in [True,False]:
        plan=RenderPlan('검증',scenes,[],voice='elevenlabs',speech=SpeechSettings(0,250),news_audio_timing=True,news_voice_direction=flag)
        prepare_audio(plan,tmp_path,voice,Event())
    assert voice.calls[:4]==[('curious',-2),('conversational',-1),('conversational',0),('reflective',-1)]
    assert voice.calls[4:]==[(None,0)]*4
