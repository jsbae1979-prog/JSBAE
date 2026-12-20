"""Paid actions are recorded locally, never dispatched."""
from types import SimpleNamespace

import pytest

from newsflow.character import studio_image_review as checks
from newsflow.character.compose import digest
from newsflow.character.studio_endpoint import shared_setup
from newsflow.character.studio_projects import Brief, StudioError
from newsflow.character.studio_images import StudioImages
from test_character_studio_retake_reference import setup_retake


def cut(tmp_path):
    runtime,p,client,files=setup_retake(tmp_path)
    row=p["scenes"][1]
    row.clear()
    row.update(id="s2",status="planned",attempt=1,seconds=5,voices=[])
    p["history"]=[]
    p["config"]["shot_preflight_version"]=1
    p["plan"]["scenes"][1].update(cut_type="camera_cut")
    p["ledger"]["s2-t1:start"]=dict(status="received",result="stored",draft_id=17)
    return runtime,p,client,files


@pytest.mark.parametrize("kind,place,actor,expected",[
    ("camera_cut"," studio ","pilot",True),("match_cut","Studio","pilot",True),
    ("camera_cut","Studio","other",False),("camera_cut","Cafe","pilot",False),
    ("time_transition","Studio","pilot",False),("fantasy_transition","Studio","pilot",False),
    ("location_cut","Studio","pilot",False)])
def test_dependency(tmp_path,kind,place,actor,expected):
    _,p,_,_=cut(tmp_path)
    p["plan"]["scenes"][1].update(cut_type=kind,place=place,characters=[actor])
    assert shared_setup(p["plan"],1) is expected


def test_defaults_and_legacy_consent(tmp_path):
    brief=Brief(synopsis="A bell rings").model_dump()
    assert brief["auto_reshoots"]==0
    assert checks.repair_limit(dict(brief=brief,config=dict(shot_preflight_version=1)))==2
    assert checks.repair_limit(dict(brief=brief,config={}))==1
    assert not checks.repair_limit(dict(brief=dict(auto_reshoots=0),config={}))
    assert not checks.repair_limit(dict(brief=dict(auto_image_repair=False,auto_reshoots=1),config={}))


def test_first_camera_cut_waits_and_submits_actual_frame_once(tmp_path):
    runtime,p,client,files=cut(tmp_path)
    a,b=p["scenes"]
    a.update(status="submitted",target="s1.mp4",receipt={"request_id":"test-receipt",
             "status_url":"https://api.higgsfield.ai/requests/test-receipt/status"})
    assert runtime.advance(tmp_path,p,None)
    assert not client.uploads
    a.update(status="approved")
    def record(key,quote,send):
        assert key=="s2-t1:video"
        result=send()[0]
        p["ledger"][key]=dict(status="received",result=result)
        return result
    runtime.advance(tmp_path,p,SimpleNamespace(paid=record))
    assert b["status"]=="submitted" and b["auto_reference"]
    assert b["request"]["continuity_input"]["sha256"]==digest(files[0])
    assert b["request"]["inputs"]["image_urls"]==[digest(f) for f in files]
    assert b["request"]["transition"]=="camera_cut"
    b.update(status="planned")
    b.pop("receipt")
    runtime.advance(tmp_path,p,None)
    assert b["status"]=="submitted" and len(client.submissions)==1


def test_comparison_uses_real_previous_frame_and_checks_hash(tmp_path):
    folder=tmp_path/"character-studio"/("a"*32)
    folder.mkdir(parents=True)
    runtime,p,client,files=cut(folder)
    p["scenes"][1]["compare_previous"]=True
    p["config"]["image_review_version"]=1
    p["plan"]["shot_preflight_version"]=1
    p["plan"]["world"].update(time="noon",lighting="diffuse")
    p["plan"]["cast"]=[dict(id="pilot",name="Mo",appearance="red coat",role="lead")]
    images=StudioImages.__new__(StudioImages)
    images.images=runtime.state.image_studio
    images.registry=SimpleNamespace(root=tmp_path/"character-profiles")
    payload,photo,_,_=checks.review_input(p,images,"s2-t1:start")
    assert payload["panels"]==["PREVIOUS","CAST 1"] and photo
    assert "The bead rolls left" in payload["requested_still"]
    files[0].write_bytes(b"wrong")
    with pytest.raises(StudioError):
        checks.review_input(p,images,"s2-t1:start")
    assert not client.uploads


@pytest.mark.parametrize("verdict",["pass","defect"])
def test_two_repairs_max_and_reuse(monkeypatch,verdict):
    key="s1-t1:start"
    p=dict(id="a"*32,config=dict(shot_preflight_version=1,director="test"),
           brief=dict(auto_image_repair=True),ledger={})
    for i in range(3):
        k="fix:"*i+key
        asset=str(i)+".png"
        status=verdict if i==2 else "defect"
        p["ledger"][k]=dict(status="received",result=asset,draft_id=i+1)
        decision=dict(still_status=status,evidence="확인",correction="Change pose" if status=="defect" else "")
        p["ledger"]["still:"+k]=dict(status="received",result=dict(asset=asset,signature=k,decision=decision))
    monkeypatch.setattr(checks,"review_input",lambda p,images,k:({},b"",k,"테스트"))
    def run():
        return checks.checked_asset(None,None,p,None,None,key,row={})
    if verdict=="pass":
        assert run()==run()=="2.png"
    else:
        with pytest.raises(checks.StillBlocked):
            run()
    assert len(p["ledger"])==6
