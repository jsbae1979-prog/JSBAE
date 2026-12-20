from copy import deepcopy

import pytest
from newsflow.character.higgsfield_client import MODEL
from newsflow.character.studio_projects import (
    StudioError, cast_reference_resolution, enable_cast_references, storyboard_rejection,
)


def story():
    return dict(status="error", config=dict(model=MODEL, image_review_version=1),
                scenes=[dict(status="planned", attempt=1)],
                plan=dict(scenes=[dict(characters=["bird"])]),
                cast_assets=dict(bird="bird.png"),
                ledger={"portrait:bird":dict(status="received",result="bird.png"),
                        "still:portrait:bird":dict(status="received",result=dict(
                            asset="bird.png", decision=dict(still_status="pass"))),
                        "s1-t1:start":dict(status="invalid_response",draft_id=5,bound_usd="1.09")})


@pytest.mark.parametrize("resolution",["480p","720p"])
def test_opt_in_preserves_ledger_and_validates_review(resolution):
    p = story()
    before = deepcopy(p)
    assert storyboard_rejection(p)[3] == 5
    assert cast_reference_resolution(p) is None
    enable_cast_references(p,resolution)
    assert cast_reference_resolution(p) == resolution
    assert storyboard_rejection(p) is None
    assert p["ledger"] == before["ledger"] and p["plan"] == before["plan"]
    p["cast_assets"]["bird"] = "changed.png"
    with pytest.raises(StudioError):
        cast_reference_resolution(p)


@pytest.mark.parametrize("problem",["pending","shot","missing","defect","model","resolution"])
def test_ineligible_projects_unchanged(problem):
    p = story()
    if problem == "pending":
        p["ledger"]["s1-t1:start"]["status"] = "sending"
    if problem == "shot":
        p["ledger"]["s1-t1:video"] = dict(status="received")
    if problem == "missing":
        p["plan"]["scenes"][0]["characters"] = []
    if problem == "defect":
        p["ledger"]["still:portrait:bird"]["result"]["decision"]["still_status"] = "defect"
    if problem == "model":
        p["config"]["model"] = "different"
    before = deepcopy(p)
    with pytest.raises(StudioError):
        enable_cast_references(p,"1080p" if problem == "resolution" else "480p")
    assert p == before
