from copy import deepcopy
from types import SimpleNamespace

import pytest

from newsflow.character.studio_projects import StudioError, editable_scenes, revise_storyboard, storyboard_rejection
from newsflow.character.studio_runtime import StudioRuntime


def broken():
    scenes = [dict(id=f"S{i}",seconds=8,characters=["a"],place="footbridge",transition="cut",start="Starts walking.",
                   action="Waves.",end="Returns.",positions="",camera="Wide.") for i in range(1,5)]
    return dict(plan={"scenes":scenes}, scenes=[dict(id=s["id"],status="planned",attempt=1) for s in scenes],
                ledger={"s2-t1:start":{"status":"invalid_response","draft_id":760,"bound_usd":"1.08"}})


def test_only_verified_rejected_draft_gets_new_visual_plan_and_preserves_source():
    p=broken()
    p["plan"]["scenes"][1]["cast_identity"]={"a":"library-42"}
    p["scenes"][0]["status"]="submitted"
    original=deepcopy(p)
    assert [s["id"] for s in editable_scenes(p,1)]==["S2","S3","S4"]
    changes=[{"id":"S2","start":"She waves from the east bench."},{"id":"S3","start":"Seated at the same bench."}]
    for rejected,patch in [(759,changes),(760,[{"id":"S1","start":"No."}]),(760,[{"id":"S2","action":"Different."}]),
                           (760,[{"id":"S2","start":"Starts walking."}])]:
        with pytest.raises(StudioError):
            revise_storyboard(p,patch,rejected)
        assert p==original
    revise_storyboard(p,changes,760)
    assert p["plan"]["scenes"][1]["cast_identity"]=={"a":"library-42"}
    assert not storyboard_rejection(p) and p["ledger"]==original["ledger"]
    assert p["scene_revisions"][0]["changes"][0]["before"]==original["plan"]["scenes"][1]
    assert p["plan"]["scenes"][0]==original["plan"]["scenes"][0] and p["plan"]["scenes"][3]==original["plan"]["scenes"][3]
    p["ledger"]["s2-t1:start"]["draft_id"]=770
    assert storyboard_rejection(p)[3]==770


def test_failed_board_drains_already_submitted_media_without_other_work(tmp_path):
    p=broken()
    row=p["scenes"][0]
    row["status"]="submitted"
    p["ledger"]["s1-t1:video"]={"status":"received"}
    runtime=StudioRuntime.__new__(StudioRuntime)
    runtime.state=SimpleNamespace(image_studio=SimpleNamespace(output=lambda i: SimpleNamespace(result={"http_status":400})))
    runtime._poll=lambda folder,project,scene:False
    assert runtime.advance(tmp_path,p,None) is True
    def done(folder,project,scene):
        scene["status"]="downloaded"
        return True
    runtime._poll=done
    assert runtime.advance(tmp_path,p,None) is False
    with pytest.raises(StudioError,match="HTTP 400"):
        runtime.advance(tmp_path,p,None)
    assert row["status"]=="downloaded"
