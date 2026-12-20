from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace

import pytest

from newsflow.character.studio_costs import project_costs
from newsflow.character.studio_projects import StudioError, retake_settings
from newsflow.character.studio_runtime import StudioRuntime


def refused():
    ref = dict(request_id="receipt-123", status_url="https://api.higgsfield.ai/requests/receipt-123/status")
    row = dict(id="s",status="failed",attempt=1,target="s1-t1.mp4",receipt=ref,
               quality_message="공급사 작업 종료 · nsfw")
    return dict(config=dict(model="m"),scenes=[row],ledger={
        "s1-t1:video":dict(status="received",bound_usd="8.865",actual_usd=None,result=deepcopy(ref)),
        "other":dict(status="sending",bound_usd="0.2")})


def test_terminal_receipt_excludes_only_declined_take_without_changing_input(tmp_path):
    p=refused()
    original=deepcopy(p)
    assert project_costs(p)["exposure"]==Decimal("0.2")
    assert p==original
    with pytest.raises(StudioError,match="연출"):
        retake_settings(p,tmp_path,dict(scene_id="s"))
    row=p["scenes"][0]
    row.update(status="submitted",quality_message="")
    runtime=SimpleNamespace(film=SimpleNamespace(poll=lambda *_:"nsfw"))
    assert StudioRuntime._poll(runtime,tmp_path,p,row)
    assert p["status"]=="needs_review" and "자동 재전송하지 않습니다" in p["message"]
    assert project_costs(p)["exposure"]==Decimal("0.2")
    row["retake_direction"]="두 사람은 웃는다."
    with pytest.raises(StudioError,match="연출"):
        retake_settings(p,tmp_path,dict(scene_id="s",retake_direction="두 사람은   웃는다!"))
    assert retake_settings(p,tmp_path,dict(scene_id="s",retake_direction="둘이 나란히 걷는다"))[0]==0
    p["history"]=[row]
    p["scenes"]=[dict(id="s",attempt=2,status="planned")]
    assert project_costs(p)["exposure"]==Decimal("0.2")


@pytest.mark.parametrize("change",[
    dict(status="submitted"),dict(provider_status="unknown"),dict(receipt={}),
    dict(target="s1-t2.mp4"),dict(clip="one.mp4"),dict(quality_message="nsfw")])
def test_doubt_retains_original_quote(change):
    p=refused()
    p["scenes"][0].update(change)
    assert project_costs(p)["exposure"]==Decimal("9.065")


def test_malformed_or_billed_receipt_retains_quote():
    p=refused()
    entry=p["ledger"]["s1-t1:video"]
    entry["actual_usd"]="8.865"
    assert project_costs(p)["exposure"]==Decimal("9.065")
    entry["actual_usd"]=None
    entry["result"]["status_url"]="invalid"
    p["scenes"][0]["receipt"]=entry["result"]
    assert project_costs(p)["exposure"]==Decimal("9.065")


def test_stale_approval_returns_to_still_review_before_upload_or_generation(monkeypatch):
    from newsflow.character import studio_image_review as checks
    key="s1-t1:start"
    decision=dict(still_status="defect",evidence="좌우 확인",correction="Check hand")
    r=dict(asset="board",signature="sig",decision=decision)
    row=dict(id="s",status="planned",attempt=1,accepted_stills={key:dict(
        scene_id="s",number=1,asset="board",signature="sig",source=key)})
    p=dict(config=dict(director="claude",image_review_version=1),brief=dict(auto_image_repair=True),
           current_scene_id="s",scenes=[row],ledger={key:dict(status="received",result="board",draft_id=9),
           "still:"+key:dict(status="received",result=r)})
    monkeypatch.setattr(checks,"review_input",lambda *_:({},b"","sig","시작"))
    with pytest.raises(checks.StillBlocked,match="재사용"):
        checks.checked_asset(None,None,p,None,None,key,row=row)
    assert row["inspection_asset"]=="board" and len(p["ledger"])==2
