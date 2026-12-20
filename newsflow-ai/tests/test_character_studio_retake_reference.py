from copy import deepcopy
from types import SimpleNamespace

import pytest

from newsflow.character.compose import digest
from newsflow.character.higgsfield_client import MODEL as SEEDANCE
from newsflow.character.studio_film import FilmEngine
from newsflow.character.studio_projects import StudioError
from newsflow.character.studio_runtime import StudioRuntime
from test_character_studio_film import Recorder, image, scene


def setup_retake(tmp_path):
    files = [image(tmp_path,name,color) for name,color in
             [("end.png","yellow"),("board.png","pink"),("cast.png","blue")]]
    endpoint,board,cast = files
    runtime = StudioRuntime.__new__(StudioRuntime)
    client = Recorder()
    runtime.film = FilmEngine(lambda _:client)
    runtime.state = SimpleNamespace(image_studio=SimpleNamespace(asset={"stored":board,"pilot-img":cast}.__getitem__))
    runtime.images = lambda _:None
    planned = [scene("s1"),scene("s2",seconds=5)]
    rows = [dict(id="s1",attempt=1,status="approved",seconds=3,last_frame=endpoint.name,last_frame_sha256=digest(endpoint)),
            dict(id="s2",attempt=1,status="approved",seconds=5,preview_asset="stored",voices=[])]
    p = dict(id="a"*32,brief={},scenes=rows,plan={"scenes":planned,"cast":[],"world":{"visual_style":"warm"}},
             ledger={},history=[],cast_assets={"pilot":"pilot-img"},config={"model":SEEDANCE})
    runtime.invalidate(p,"s2")
    row = rows[1]
    row.update(reference_previous=True, reference_previous_sha256=rows[0]["last_frame_sha256"],
               retake_direction="앞발에 닿는 줄 전체를 유지합니다.",correction="앞발에 닿는 줄 전체를 유지합니다.")
    return runtime,p,client,files


def test_retake_cut_quotes_and_sends_verified_previous_frame_before_camera_guide(tmp_path):
    runtime,p,client,files = setup_retake(tmp_path)
    calls = []
    def paid(key, quote, operation):
        calls.append((key,quote))
        assert p["scenes"][1]["request_parent_sha256"] == digest(files[0])
        assert p["scenes"][1]["request_parent_id"] == "s1"
        return operation()[0]
    row = p["scenes"][1]
    runtime.advance(tmp_path,p,SimpleNamespace(paid=paid))
    assert calls == [("s2-t2:video","0.25")]
    assert client.uploads == [digest(f) for f in files]
    submitted = client.submissions[0][0]
    assert submitted["prompt"].count(row["retake_direction"]) == 1
    assert submitted["generate_audio"] and len(submitted["image_urls"]) == 3
    assert row["request"]["transition"] == "camera_cut"
    assert row["request"]["continuity_input"] == {"sha256":digest(files[0]),"parameter":"image_urls","role":"reference_image"}
    assert row["request"]["inputs"]["image_urls"] == client.uploads
    assert row["status"] == "submitted" and "signature=" not in str(row["request"])


def test_retake_detects_frame_drift_before_any_paid_operation(tmp_path):
    runtime,p,client,files = setup_retake(tmp_path)
    files[0].write_bytes(b"tampered")
    with pytest.raises(StudioError,match="검수 프레임"):
        runtime.advance(tmp_path,p,None)
    assert not client.uploads
    p["scenes"][0]["last_frame_sha256"] = digest(files[0])
    with pytest.raises(StudioError,match="재촬영에 지정"):
        runtime.advance(tmp_path,p,None)
    assert not client.uploads


def test_missing_optional_board_does_not_require_another_image(tmp_path):
    runtime,p,client,files = setup_retake(tmp_path)
    def asset(name):
        if name == "stored":
            raise FileNotFoundError
        return files[2]
    runtime.state.image_studio.asset = asset
    runtime.advance(tmp_path,p,SimpleNamespace(paid=lambda key,quote,call:call()[0]))
    row = p["scenes"][1]
    assert row["composition_reference_status"] == "unavailable"
    assert client.uploads == [digest(files[0]),digest(files[2])]
    assert "Image 2 is only" not in row["request"]["prompt"]


def test_rejected_picture_does_not_reset_the_new_endpoint_to_bad_composition(tmp_path):
    runtime, p, client, files = setup_retake(tmp_path)
    p["history"][-1]["review"] = {"pass":False, "issues":["잘못된 공간"]}
    runtime.advance(tmp_path, p, SimpleNamespace(paid=lambda key,quote,call:call()[0]))
    assert client.uploads == [digest(files[0]), digest(files[2])]
    assert p["scenes"][1]["composition_reference_status"] == "excluded_rejected_picture"


def test_retake_crash_reuses_receipt_and_preserves_correction_on_next_retry(tmp_path):
    runtime,p,client,files = setup_retake(tmp_path)
    row = p["scenes"][1]
    receipt = {"request_id":"accepted-once"}
    p["ledger"]["s2-t2:video"] = {"status":"received","result":receipt}
    runtime.advance(tmp_path,p,None)
    assert row["receipt"] == receipt and not client.uploads
    row.update(status="review",correction="검토에서 지정한 후속 지시")
    runtime.invalidate(p,"s2")
    assert row["attempt"] == 3 and row["reference_previous"]
    assert row["retake_direction"] != row["correction"]
    assert row["reference_previous_sha256"] == digest(files[0])
    row.update(status="approved",clip="paid.mp4")
    original = deepcopy(row)
    runtime.invalidate(p,"s1")
    assert row == {**original,"status":"awaiting_parent"}
