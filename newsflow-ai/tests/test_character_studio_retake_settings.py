from hashlib import sha256

import pytest

from newsflow.character.studio_projects import StudioError, can_reference_previous, retake_settings


def test_targeted_retake_binds_note_and_actual_previous_end_frame(tmp_path):
    frame = tmp_path / "end.png"
    frame.write_bytes(b"checked endpoint")
    digest = sha256(frame.read_bytes()).hexdigest()
    project = {"config": {"model": "bytedance/seedance-2.0/reference-to-video"},
               "scenes": [{"id":"S01", "status":"approved", "last_frame":frame.name, "last_frame_sha256":digest},
                          {"id":"S02", "status":"approved"}]}
    data = {"scene_id":"S02", "reference_previous":True, "retake_direction":"줄 끝을 쥡니다.\n발과 함께 움직입니다."}
    index, settings = retake_settings(project, tmp_path, data)
    assert index == 1 and settings["reference_previous_sha256"] == digest
    assert settings["correction"] == settings["retake_direction"] == "줄 끝을 쥡니다. 발과 함께 움직입니다."
    assert not can_reference_previous(project, 0, tmp_path)
    with pytest.raises(StudioError):
        retake_settings(project, tmp_path, {**data, "scene_id":"S01"})
    frame.write_bytes(b"different")
    with pytest.raises(StudioError):
        retake_settings(project, tmp_path, data)
    project["config"]["model"] = "other"
    assert not can_reference_previous(project, 1, tmp_path)
    with pytest.raises(StudioError):
        retake_settings(project, tmp_path, data)
    assert retake_settings(project, tmp_path, {"scene_id":"S02"}) == (1, {})
