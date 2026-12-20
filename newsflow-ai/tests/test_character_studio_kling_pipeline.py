"""Full per-scene loop with fake Claude and provider, real receipt seals and budget journal."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from newsflow.character import studio_director, studio_film
from newsflow.character.studio_runtime import StudioRuntime
from newsflow.character.studio_projects import Journal, StudioError, QuoteOverLimit
from newsflow.character.studio_kling45 import K45
from newsflow.character.studio_reviewed_output import reviewable
from test_character_studio_film import scene, image, Recorder


@pytest.fixture
def setup(tmp_path,monkeypatch):
    start = image(tmp_path,"pilot.png","blue")
    result = {"pass":True}
    state = SimpleNamespace(image_studio=SimpleNamespace(asset=lambda _:start))
    runtime = StudioRuntime.__new__(StudioRuntime)
    runtime.state,runtime.authoring = state,object()
    runtime.images=lambda _:None
    runtime._directed=lambda action:(action(),"0.02")
    monkeypatch.setattr(studio_director,"review_quote",lambda *args:{"estimated_max_usd":"0.05"})
    monkeypatch.setattr(studio_director,"review_scene",lambda *a,**kw:dict(result))
    monkeypatch.setattr(studio_film,"probe_clip",lambda *args:None)
    class Video(Recorder):
        def submit_scene(self,payload,key):
            self.submissions.append((payload,key))
            rid=str(uuid4())
            return dict(request_id=rid,status_url=f"https://api.higgsfield.ai/requests/{rid}/status")
        def estimate_final(self,rid,seconds):
            assert seconds==5
            return "0.985"
        def check(self,receipt):
            return SimpleNamespace(state="completed",data=receipt["request_id"].encode())
        def fetch(self,status,target,cancel):
            target.write_bytes(status.data)
    client=Video()
    runtime.film=studio_film.FilmEngine(lambda _:client)
    def inspect(clip,*args,**kw):
        return dict(media={"width":480 if "-draft" in clip.name else 1080,"height":1920},
                    first_frame=start,middle_frame=start,last_frame=start,issues=[])
    runtime.film.inspect=inspect
    row=dict(id="s1",attempt=1,seconds=5,status="planned",voices=[])
    plan=dict(cast=[],world={"visual_style":"warm"},scenes=[scene(seconds=5)])
    p=dict(id="a"*32,brief={},plan=plan,config=dict(model=K45,kling_mode="draft",director="test"),
           current_scene_id="s1",approval=dict(max_cost_usd="8"),scenes=[row],cast_assets=dict(pilot="pilot"),
           ledger={"s1-t1:start":dict(status="received",bound_usd="0.1",result="asset")},status="running")
    return p,row,client,result,lambda:runtime.advance(tmp_path,p,Journal(tmp_path,p))


def test_approved_uuid_only_then_final_review_and_resume(setup):
    p,row,client,result,tick=setup
    tick()
    assert client.submissions[0][0]["resolution"]=="480p"
    tick()
    assert not reviewable(p) and row["clip"]=="s1-t1-draft.mp4"
    tick()
    assert row["status"]=="draft_passed" and len(client.submissions)==1
    old=deepcopy(row)
    tick()
    assert client.submissions[1]==({"draft_id":old["receipt"]["request_id"]},p["id"]+"-s1-t1-final")
    row.clear()
    row.update(old)
    tick()  # crash after success was journalled but before phase update
    assert len(client.submissions)==2 and row["video_phase"]=="final"
    tick()
    assert row["clip"]=="s1-t1.mp4" and row["sha256"]!=old["sha256"]
    tick()
    assert row["status"]=="approved" and reviewable(p)
    assert {"s1-t1:draft:qc","s1-t1:qc","s1-t1:draft:video","s1-t1:video"}<=p["ledger"].keys()


def test_direct_no_draft_or_finalize(setup):
    p,row,client,_,tick=setup
    p["config"]["kling_mode"]="direct"
    tick()
    tick()
    tick()
    payload=client.submissions[0][0]
    assert len(client.submissions)==1 and payload["draft"] is False and payload["resolution"]=="1080p"
    assert row["status"]=="approved" and not any(":draft:" in k for k in p["ledger"])


def test_claude_rejection_never_finalizes(setup):
    p,row,client,result,tick=setup
    result.update({"pass":False,"issues":["소품 누락"]})
    tick()
    tick()
    tick()
    assert p["status"]=="needs_review" and not reviewable(p)
    assert len(client.submissions)==1 and "s1-t1:video" not in p["ledger"]


@pytest.mark.parametrize("reason",["cost","receipt","bytes","review","unknown"])
def test_no_final_when_stopped(setup,tmp_path,reason):
    p,row,client,_,tick=setup
    tick()
    tick()
    tick()
    if reason=="cost":
        p["approval"]["max_cost_usd"]="1"
    elif reason=="receipt":
        row["receipt"]={}
    elif reason=="bytes":
        (tmp_path/row["clip"]).write_bytes(b"tampered")
    elif reason=="review":
        p["ledger"]["s1-t1:draft:qc"]["result"]={"pass":False}
    else:
        p["ledger"]["s1-t1:video"]={"status":"sending","bound_usd":"0.985"}
    with pytest.raises((StudioError,QuoteOverLimit)):
        tick()
    assert len(client.submissions)==1
