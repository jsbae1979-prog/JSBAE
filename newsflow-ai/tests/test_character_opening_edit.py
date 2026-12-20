"""Opening edits must never imply permission for motion generation."""
from types import SimpleNamespace

import pytest

from newsflow.character import studio_image_review as review
from newsflow.character.studio_projects import StudioError
from newsflow.character.studio_runtime import StudioRuntime


@pytest.mark.parametrize("status", ["pass", "defect"])
def test_opening_stops_before_motion(tmp_path, monkeypatch, status):
    key = "s1-t1:start"
    row = dict(id="A", attempt=1, status="review", inspection_asset="original.png")
    p = dict(id="a"*32, generation=1, status="needs_review", stage="storyboard",
             updated_at="now", current_scene_id="A", scenes=[row],
             brief=dict(review_mode="image", auto_image_repair=True),
             config=dict(image_review_version=1, director="claude"),
             operator_events=[dict(action="edit-start")],
             ledger={key:dict(status="received",draft_id=5,result="original.png"),
                "still:"+key:dict(status="received",result=dict(asset="original.png",
                    decision=dict(still_status="defect"),signature="original"))})
    data = dict(expected_updated_at="now",source_asset="original.png",still_note="Move the bag.")
    for bad in [dict(source_asset="other"),dict(expected_updated_at="old"),dict(step_token="unrelated")]:
        with pytest.raises(StudioError):
            review.queue_start_edit(p,{**data,**bad})
    review.queue_start_edit(p,data)
    assert review.editable_start(p) is None
    p["status"]="running"
    new = "s1-t1:edit1:start"
    assert review.start_edit_spec(p)[1] == ["original.png"]
    p["brief"]["render_style"]="Photorealistic live action"
    assert "Photorealistic live action" in review.start_edit_spec(p)[0]
    asset = tmp_path/"new.png"
    asset.write_bytes(b"mock")
    def fake_image(project,folder,journal,job,estimate,dispatch):
        assert job == new
        p["ledger"][job] = dict(status="received",draft_id=6,result=asset.name)
        p["ledger"]["still:"+job] = dict(status="received",result=dict(asset=asset.name,
            signature="sig",decision=dict(still_status=status,evidence="ok",
            correction="move bag" if status=="defect" else "")))
        return asset.name
    monkeypatch.setattr(review,"review_input",lambda *_:({},b"","sig","시작"))
    images = SimpleNamespace(images=SimpleNamespace(asset=lambda _:asset),_quote=lambda *_:dict(reserveUsd="1"))
    runtime = SimpleNamespace(_recover_images=lambda _:None,images=lambda _:images,_image=fake_image)
    assert StudioRuntime.advance(runtime,tmp_path,p,None) is False
    assert p["status"] == ("paused" if status=="pass" else "needs_review")
    assert p["ledger"][key]["result"]=="original.png" and row["attempt"]==1
    assert review.editable_start(p)==asset.name
    p["ledger"]["s1-t1:video"]=dict(status="sending")
    assert review.editable_start(p) is None


@pytest.mark.parametrize("corner", [(5,5),(92,6),(90,94),(5,91)])
def test_changed_region_is_not_fixed_to_center(corner):
    from PIL import Image
    x,y=corner
    old=Image.new("RGB",(100,100),"white")
    new=old.copy()
    new.paste("navy",(x-3,y-3,x+3,y+3))
    left,top,right,bottom=review._changed_area(new,old)
    assert 0 <= left <= x-3 < x+3 <= right <= 100
    assert 0 <= top <= y-3 < y+3 <= bottom <= 100


def test_confirm_without_charge_freezes_opening_before_film(monkeypatch,tmp_path):
    from copy import deepcopy
    f=tmp_path/"original.png"
    f.write_bytes(b"original")
    key="s1-t1:start"
    p=dict(id="a"*32, generation=1, current_scene_id="A", updated_at="time",
           status="needs_review", stage="storyboard", operator_events=[dict(action="confirm-start")],
           config=dict(image_review_version=1), brief=dict(review_mode="image"),
           scenes=[dict(id="A",attempt=1,status="review",inspection_asset=f.name)],
           ledger={key:dict(status="received",draft_id=1,result=f.name),
                   "still:"+key:dict(status="received",result=dict(signature="sig",asset=f.name,
                     sheet_version=2,decision=dict(still_status="defect",evidence="애매",correction="Check")))})
    images=SimpleNamespace(images=SimpleNamespace(asset=lambda _:f))
    data=dict(reviewed_board=review.held_board(p),expected_updated_at="time")
    saved=deepcopy(p["ledger"])
    monkeypatch.setattr(review,"review_input",lambda *_:({},b"","sig","시작"))
    for bad in (dict(expected_updated_at="stale"),dict(reviewed_board={}),dict(consent=True)):
        with pytest.raises(StudioError):
            review.confirm_start(deepcopy(p),{**data,**bad},images)
    review.confirm_start(p,data,images)
    assert p["status"]=="paused" and p["approval_step"]["kind"]=="image"
    assert p["ledger"]==saved and not p.get("approved_steps")
    assert p["operator_events"][-1]["action"]=="accept-board"
