import json
from types import SimpleNamespace

import pytest

from newsflow.character.studio_projects import ClaudeOutcomeUnknown, Journal, NotDispatched, ResponseRejected, StudioError, StudioProjects, save
from newsflow.character.studio_runtime import StudioRuntime


@pytest.mark.parametrize("reason,http,expected", [
    ("timeout", {}, "응답 대기 시간"),
    ("request_rejected", {"http_status":400,"request_issue":"schema_invalid","error_message":"private"}, "HTTP 400"),
    ("private", {"http_status":"private","error_message":"private"}, "처리 결과"),
])
def test_unknown_diagnosis_survives_restart_without_resubmission_or_raw_text(tmp_path,reason,http,expected):
    runtime = StudioRuntime.__new__(StudioRuntime)
    runtime.settings = lambda brief: {}
    runtime.authoring = SimpleNamespace(last_candidate=None)
    project = StudioProjects(tmp_path,runtime)
    try:
        key = project.create({"synopsis":"새 이야기"})["id"]
        p = project.read(key)
        p.update(status="error",approval={"max_cost_usd":"1"})
        journal = Journal(project.folder(key),p)
        def operation():
            runtime.authoring.last_reservation = object()
            runtime.authoring.last_failure = {"response_received":False,"reason":reason,"http":http}
            raise ValueError("private")
        with pytest.raises(ClaudeOutcomeUnknown):
            journal.paid("director",".1",lambda:runtime._directed(operation))
        view=project.view(key)
        assert view["status"]=="needs_confirmation" and view["available_actions"]==[]
        assert "스토리·장면 기획" in view["message"] and expected in view["message"]
        assert p["ledger"]["director"]["status"]=="sending"
        assert p["ledger"]["director"]["actual_usd"] is None and "private" not in json.dumps(project.read(key))
        with pytest.raises(StudioError,match="접수"):
            journal.paid("director",".1",lambda:pytest.fail("duplicate submission"))
        del p["ledger"]["director"]["outcome_diagnostic"]
        save(project.folder(key),p)
        assert "스토리·장면 기획" in project.view(key)["message"] and expected not in project.view(key)["message"]
    finally:
        project.close()


@pytest.mark.parametrize("failure,ex",[({"dispatched":False},NotDispatched),({"response_received":True},ResponseRejected)])
def test_confirmed_outcomes_keep_their_classification(failure,ex):
    runtime = StudioRuntime.__new__(StudioRuntime)
    runtime.authoring = SimpleNamespace(last_candidate=None)
    def operation():
        runtime.authoring.last_reservation = object()
        runtime.authoring.last_failure = failure
        raise ValueError("private")
    with pytest.raises(ex):
        runtime._directed(operation)
