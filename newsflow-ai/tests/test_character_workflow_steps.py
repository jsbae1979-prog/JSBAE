from types import SimpleNamespace
from contextlib import nullcontext
import json
from uuid import uuid4
import pytest

from newsflow.character.studio_steps import await_step, approve_step, audience, feedback
from newsflow.character.studio_projects import Brief, StudioProjects, save
from newsflow.character.studio_story_history import select_story_history
from newsflow.gui.creation_routes import synopsis_schema, synopsis_payload, synopsis_instruction, IdeaPair


@pytest.mark.parametrize("mode,approval,checkpoints", [
    ("auto",False,[]), ("script",True,[]), ("image",True,[("image",0)]),
    ("manual",True,[("image",0),("draft",0),("image",1),("editing",None)])])
def test_mode_restart(mode,approval,checkpoints):
    brief = Brief(synopsis="모두가 당황했다.",review_mode=mode).model_dump()
    assert brief["script_review_required"] is approval
    p=dict(brief=brief,scenes=[dict(id="one",attempt=1),dict(id="two",attempt=1)],id="a",generation=1,updated_at="1")
    for kind,i in [("image",0),("draft",0),("image",1),("editing",None)]:
        assert await_step(p,kind,i,identity="v1") is ((kind,i) in checkpoints)
        if (kind,i) in checkpoints:
            p=json.loads(json.dumps(p))
            expected=dict(step_token=p["approval_step"]["token"],expected_updated_at="1")
            assert not approve_step(p,{})
            assert not approve_step(p,{**expected,"expected_updated_at":"0"})
            assert approve_step(p,expected)
            assert not approve_step(p,expected)
            assert not await_step(p,kind,i,identity="v1")
    if checkpoints:
        assert await_step(p,"image",0,identity="v2")


def test_history_and_summary_cache(tmp_path,monkeypatch):
    studio=StudioProjects(tmp_path,SimpleNamespace(settings=lambda brief:{}))
    try:
        key=studio.create(dict(series_name="모험",synopsis="기차를 타고 떠났다."))["id"]
        p=studio.read(key)
        p.update(status="complete",stage="complete",plan=dict(title="첫 차",world=dict(setting="안개 낀 기차역"),
                 cast=[dict(id="s",role="기관사",name="우주",personality="친절")]),saved_cast={"s":"handle"})
        save(studio.folder(key),p)
        assert studio.listing()[0]["series_cast"]=={"handle":"기관사"}
        first=studio.listing()[0]
        first["series_cast"].clear()
        assert studio.listing()[0]["series_cast"]=={"handle":"기관사"}
        p.update(status="draft",title="제목 변경")
        save(studio.folder(key),p)
        assert studio.listing()[0]["title"]=="제목 변경"
        p.update(status="complete")
        save(studio.folder(key),p)
        brief=dict(synopsis="새벽 바람",series_name="모험")
        assert "기차역" in select_story_history(studio.root/"elsewhere",brief)[0]["series_continuity"]
        brief.update(reference_project=key,use_performance=True,dropoff_seconds=5)
        history=select_story_history(studio.root/"elsewhere",brief)
        assert "5초" in history[0]["editing_hint"]
        assert "handle" not in json.dumps(history) and key not in json.dumps(history)
    finally:
        studio.close()


def test_missing_windows_are_never_added():
    def row(day):
        return SimpleNamespace(job_id=1,period_start=day,period_end=day,period_basis="day",
                               platform="youtube",metric="views",value="8")
    out=audience(lambda:nullcontext(SimpleNamespace(scalars=lambda stmt:[row("today"),row("yesterday")])), "sha")
    assert out[0]["values"]=={"조회":"8"} and feedback({})==""
    assert feedback({"이탈(초)":float("nan")})==""


def test_choice_payload():
    payload=synopsis_payload(json.dumps(dict(studio="character",compare=True,genre="comedy",dialogue=False)),uuid4().hex)
    assert synopsis_schema(payload) is IdeaPair and "two different" in synopsis_instruction(payload)
    with pytest.raises(ValueError):
        synopsis_payload(json.dumps(dict(studio="image",compare=True)),uuid4().hex)
    with pytest.raises(ValueError):
        IdeaPair(candidates=[],recommended=1)
