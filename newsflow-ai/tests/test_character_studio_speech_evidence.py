from copy import deepcopy

from newsflow.character.studio_projects import save
from newsflow.character.studio_speech_evidence import speech_segments


def segment(start, end, text, confidence, active=True):
    return dict(start=start,end=end,text=text,confidence=confidence,speech_activity=active)


def test_uncertain_scene_exposes_only_observed_words_and_planned_speaker(app, client):
    store = app.state.character_studio
    identifier = store.create({"synopsis":"두 친구의 이야기","duration_seconds":5})["id"]
    p = store.read(identifier)
    lines = [dict(speaker="a",text="도장이 어디 있지?"),dict(speaker="b",text="여기 있잖아!")]
    observed = [segment(.55,1.85,"도장이 어디 있지?",.85),segment(2.43,3.45,"여기 있잖아!",.941),
                segment(4.26,4.64,"어?",.427)]
    report = dict(status="uncertain",cues=[],private_transport="secret-marker",
                  evidence=dict(language="ko",planned=lines,segments=observed,raw_audio="secret-marker"))
    p.update(status="needs_review",stage="quality",
             plan={"scenes":[dict(id="scene",seconds=5)],"cast":[dict(id="a",name="토토"),dict(id="b",name="루루")]},
             scenes=[dict(id="scene",seconds=5,attempt=1,status="review",speech_review=report)])
    save(store.folder(identifier),p)
    scene = client.get(f"/api/character-studio/projects/{identifier}").json()["scenes"][0]
    assert scene["speech_status"] == "uncertain"
    assert scene["speech_segments"] == [
        dict(start=.55,end=1.85,text="도장이 어디 있지?",matched=True,planned_speaker="토토"),
        dict(start=2.43,end=3.45,text="여기 있잖아!",matched=True,planned_speaker="루루"),
        dict(start=4.26,end=4.64,text="어?",matched=False)]
    assert "secret-marker" not in str(scene)
    assert store.read(identifier)["scenes"][0]["speech_review"] == report


def test_unlocated_low_confidence_and_foreign_speech_never_get_a_planned_speaker():
    line = {"speaker":"a","text":"좋아요"}
    report = {"status":"uncertain","evidence":{"planned":[line],"language":"ko","segments":[
        segment(0,1,"좋아요",.9,False),segment(1,2,"좋아요",.3),segment(2,3,"좋아요",.92)]}}
    assert [r["matched"] for r in speech_segments(report,[])] == [False,False,True]
    foreign = deepcopy(report)
    foreign["evidence"]["language"]="en"
    assert not any(r["matched"] for r in speech_segments(foreign,[]))
    assert speech_segments(None,[]) == []


def test_existing_approved_semantic_alignment_displays_accepted_wording():
    report = {"status":"pass","cues":[dict(start=1,end=2,text="일어났어요!",speaker="a")],
              "evidence":{"language":"ko","planned":[dict(speaker="a",text="일어났습니다.")],
                          "segments":[segment(1,2,"일어났어요!",.92)]}}
    assert speech_segments(report,[dict(id="a",name="보리")]) == [
        dict(start=1,end=2,text="일어났어요!",matched=True,planned_speaker="보리")]
