from types import SimpleNamespace

import pytest

from newsflow.character.compose import digest
from newsflow.character.studio_projects import StudioError
from newsflow.character.studio_runtime import StudioRuntime


def test_replaced_endpoint_triggers_match_review_without_new_video(tmp_path, monkeypatch):
    endpoint = tmp_path / "new-end.jpg"
    endpoint.write_bytes(b"replacement ending frame")
    clip = tmp_path / "paid-child.mp4"
    clip.write_bytes(b"saved child footage")
    changed = digest(endpoint)
    scenes = [
        {"id": "a", "transition": "cut"},
        {"id": "b", "transition": "cut", "cut_type": "match_cut", "characters": []},
        {"id": "c", "transition": "cut", "cut_type": "location_cut"},
    ]
    rows = [
        {"id": s["id"], "status": "approved", "attempt": 1, "seconds": 4}
        for s in scenes
    ]
    rows[1].update(clip=clip.name, sha256=digest(clip), review_parent_sha256="0" * 64)
    project = {"id": "test", "brief": {}, "config": {"model": "test", "director": "test"},
               "plan": {"scenes": scenes, "cast": [], "world": {"visual_style": "ink"}},
               "scenes": rows, "history": [], "ledger": {}}
    runtime = StudioRuntime.__new__(StudioRuntime)
    runtime.authoring = None
    monkeypatch.setattr(runtime, "images", lambda p: None)
    runtime.invalidate(project, "a")
    assert [r["status"] for r in rows] == ["planned", "awaiting_parent", "approved"]
    rows[0].update(status="approved", last_frame=endpoint.name, last_frame_sha256=changed)
    runtime.advance(tmp_path, project, None)
    assert rows[1]["status"] == "downloaded"
    assert rows[1]["clip"] == clip.name and rows[1]["attempt"] == 1
    # Substituted reference bytes must stop a recheck before any paid review.
    endpoint.write_bytes(b"different")
    with pytest.raises(StudioError, match="프레임"):
        runtime.advance(tmp_path, project, None)
    endpoint.write_bytes(b"replacement ending frame")
    quality = dict(issues=[], first_frame=clip, middle_frame=clip, last_frame=clip)
    runtime.film = SimpleNamespace(inspect=lambda *a, **kw: quality)
    monkeypatch.setattr(runtime, "_directed", lambda fn: fn())
    def review(_author, _plan, scene, frames, **kwargs):
        assert frames == [clip, clip, clip, endpoint]
        assert scene["match_reference"]
        return {"pass": True}
    monkeypatch.setattr("newsflow.character.studio_director.review_scene", review)
    monkeypatch.setattr("newsflow.character.studio_director.review_quote", lambda *a: {"estimated_max_usd":".01"})
    calls = []
    def paid(key, bound, dispatch):
        calls.append(key)
        return dispatch()
    runtime.advance(tmp_path, project, SimpleNamespace(paid=paid))
    assert calls == ["s2-t1:qc:" + changed[:16]]
    assert rows[1]["review_parent_sha256"] == changed
    assert "request_parent_sha256" not in rows[1]
    assert [r["status"] for r in rows] == ["approved"] * 3


@pytest.mark.parametrize("original_status", ["downloaded","review"])
def test_unapproved_child_keeps_its_paid_clip_for_boundary_review(original_status):
    runtime = StudioRuntime.__new__(StudioRuntime)
    plan = {"scenes": [{"id":"a","transition":"cut"},{"id":"b","transition":"continue"}]}
    rows = [{"id":"a","status":"approved","seconds":4,"attempt":1},
            {"id":"b","status":original_status,"seconds":4,"attempt":1,"clip":"paid.mp4",
             "request_parent_sha256":"old","receipt":{"request_id":"existing"}}]
    project = {"scenes":rows,"plan":plan,"history":[]}
    runtime.invalidate(project,"a")
    assert rows[1]["status"] == "downloaded" and rows[1]["recheck"]
    assert (rows[1]["attempt"],rows[1]["clip"],rows[1]["request_parent_sha256"]) == (1,"paid.mp4","old")
    assert rows[1]["receipt"] == {"request_id":"existing"}
