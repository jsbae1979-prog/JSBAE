from array import array
import math
from threading import Event
import wave

from newsflow.intelligence.schema import Scene, ScriptAnalysis
from newsflow.publishing.article_copy import article_copy
from newsflow.publishing.metadata import suggest_metadata
from newsflow.video.engine import RenderPlan, ScenePlan, prepare_audio


def test_narration_directions_are_exact_and_do_not_change_caption_times(tmp_path):
    line = "신청하면 접수가 끝나는 게 아니에요."
    scene = Scene(seconds=4, narration=line, caption="접수 여부 확인", material="민원 창구",
                  voice_link="신청하면", voice_focus="끝나는 게 아니에요")
    assert "voice_focus" not in Scene(**{**scene.model_dump(), "voice_focus":"추가 문장"}).model_dump()
    pcm = array("h", (round(9000*math.sin(i*.13)) for i in range(24000)))
    class Voice:
        def synthesize_news_timed(self, text, dest, *_args, **_kwargs):
            self.news_character_times = (text, [(i*50,(i+1)*50) for i in range(len(text))])
            with wave.open(str(dest), "wb") as output:
                output.setparams((1,2,24000,0,"NONE","not compressed"))
                output.writeframes(pcm.tobytes())
            return [{"text":text, "start_ms":0, "end_ms":1000}]
        synthesize_timed = synthesize_news_timed
    plan = RenderPlan("민원 접수", [ScenePlan(4,line,scene.caption,voice_focus=scene.voice_focus,
                      voice_link=scene.voice_link)], [], news_voice_direction=True, news_audio_timing=True)
    _,meta=prepare_audio(plan,tmp_path,Voice(),Event())
    record=meta[0]
    assert record["audio_seconds"]==1 and record["sentence_cues"]==[{"text":line,"start_ms":0,"end_ms":1000}]
    phrases=record["voice_delivery"]["phrases"]
    assert [p["phrase"] for p in phrases]==["신청하면","끝나는 게 아니에요"]
    with wave.open(str(tmp_path/"scene-000.wav"),"rb") as f:
        rendered=array("h",f.readframes(f.getnframes()))
    assert len(rendered)==len(pcm)
    for p in phrases:
        a,b=p["start_ms"]*24,p["end_ms"]*24
        assert rendered[a:b]!=pcm[a:b]
    assert rendered[phrases[0]["end_ms"]*24:phrases[1]["start_ms"]*24]==pcm[phrases[0]["end_ms"]*24:phrases[1]["start_ms"]*24]


def test_posting_terms_follow_selected_article_and_ignore_unrelated_suggestions():
    story={"summary":"연준 회의에서 실제 금리 결정을 확인할 수 있어요.",
           "analysis":ScriptAnalysis(topic_terms=["연준","금리 결정","연준","닷츠"]).model_dump()}
    sources={"articles":[{"title":"연준 금리 결정 앞두고 시장 주목", "summary":story["summary"],
                          "sources":[{"url":"https://example.org/report"}]}]}
    copy=article_copy("금리를 결정하는 날",story,sources)
    scheduled=suggest_metadata(copy["title"],story,sources)
    assert copy["hashtags"][:2]==["#연준","#금리결정"] and "#닷츠" not in copy["hashtags"]
    assert scheduled["description"].startswith(story["summary"]) and scheduled["hashtags"].split()==copy["hashtags"]
    assert "https://example.org/report" in scheduled["source_block"]
    assert not article_copy("원작",story,dict(sources,origin="original_trend_story"))
