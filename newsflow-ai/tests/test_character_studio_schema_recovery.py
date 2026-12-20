from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace

import pytest

from newsflow.character import studio_schema_recovery as recovery
from newsflow.character.request_scope import operation_for
from newsflow.character.studio_costs import project_costs
from newsflow.character.studio_projects import Journal, StudioError, StudioProjects, save
from newsflow.character.studio_prior_review import preview
from newsflow.db.models import APIRequestReservation
from newsflow.intelligence.api_settings import APISettingsError, FakeAPIBudgetService, _unknown_fingerprint
from test_api_settings import configured, sessions, store
from test_character_studio_prior_review import scoped


def test_new_wire_preserves_own_rejection_and_foreign_unknown_and_has_one_receipt(tmp_path,sessions,store):
    configured(sessions)
    budget = FakeAPIBudgetService(sessions)
    model = "claude-sonnet-4-6"
    runtime = SimpleNamespace(settings=lambda b:{"director":model},state=SimpleNamespace(sessions=sessions),
                              recoverable=lambda p:False)
    projects = StudioProjects(tmp_path,runtime)
    def issue(rid, kind="script"):
        op = operation_for(instruction="test",payload={},kind=kind,model=model,request_id=rid)
        return budget.reserve_character(operation=op,provider="claude_api",request_id=rid,kind=kind,
                                        model=model,max_output_tokens=1200,key_store=store)

    def rejected(project_id,sequence,diagnostic,grant=None):
        rid = f"episode:{project_id}:script:{sequence}"
        with scoped(project_id,rid,grant):
            row = issue(rid)
        budget.finish(row.id,status="unknown")
        with sessions.begin() as db:
            row = db.get(APIRequestReservation,row.id)
            row.test_only = False  # shape of a production receipt, in a temporary fixture DB
            upper = str(row.reserved_usd)
        p = projects.read(project_id)
        p.update(status="error",ledger={"director":{"status":"sending","bound_usd":upper,"actual_usd":None}})
        for n in range(1,sequence):
            p["ledger"][f"director:prior:{n}"]={"status":"not_sent","bound_usd":upper,"actual_usd":"0"}
        if diagnostic:
            p["ledger"]["director"]["outcome_diagnostic"]=diagnostic
        save(projects.folder(project_id),p)
        return p,row.id

    try:
        previous = projects.create({"synopsis":"이전 이야기"})["id"]
        p1,prior_id = rejected(previous,1,None)
        assert recovery.evidence(p1,sessions) is None
        current = projects.create({"synopsis":"새 이야기"})["id"]
        grant = preview(projects,projects.read(current),sessions)
        project,original_id = rejected(current,2,{"reason":"schema_complexity","http_status":400},grant)
        project["ledger"]["director"]["provider_note"] = "request snapshot omitted from deletion receipt"
        save(projects.folder(current),project)
        with sessions() as db:
            fingerprints = {i:_unknown_fingerprint(db.get(APIRequestReservation,i)) for i in (prior_id,original_id)}
        original_ledger = deepcopy(project["ledger"])
        proof = recovery.evidence(project,sessions)
        assert proof["id"] == original_id and "resume" in projects.view(current)["available_actions"]
        assert "resume" not in projects.view(previous)["available_actions"]
        for reason,status in (("schema_complexity",503),("response_unavailable",400),("timeout",None)):
            changed = deepcopy(project)
            changed["ledger"]["director"]["outcome_diagnostic"]={"reason":reason,"http_status":status}
            assert recovery.evidence(changed,sessions) is None
        assert not recovery.evidence({**project,"director_wire_version":recovery.WIRE},sessions)
        rid=recovery.request_id(current)
        qc=f"{current}:s1-t1:qc"
        # Either proof alone leaves the other unknown blocking the new request.
        with scoped(current,rid,grant), pytest.raises(APISettingsError):
            issue(rid)
        active=recovery.active.set(proof)
        try:
            with scoped(current,rid,None), pytest.raises(APISettingsError):
                issue(rid)
            reused=f"episode:{current}:script:3"
            with scoped(current,reused,grant), pytest.raises(APISettingsError):
                issue(reused)
            project["approval"]={"max_cost_usd":original_ledger["director"]["bound_usd"]}
            j=Journal(projects.folder(current),project,sessions)
            with pytest.raises(StudioError,match=r"남은 한도는 US\$0\.0000"):
                j.paid(recovery.KEY,original_ledger["director"]["bound_usd"],lambda: pytest.fail("dispatch"))
            project["approval"]["max_cost_usd"]="4"
            def dispatch():
                with scoped(current,rid,grant):
                    res=issue(rid)
                with scoped(current,qc,grant,"analysis"),pytest.raises(APISettingsError):
                    issue(qc,"analysis")
                budget.finish(res.id,status="success",usage={"prompt_tokens":100,"completion_tokens":40,"search_calls":0})
                return {"title":"test"},None
            project["schema_replacement"]=proof
            j.paid(recovery.KEY,original_ledger["director"]["bound_usd"],dispatch)
            with scoped(current,rid,grant), pytest.raises(APISettingsError,match="이미 기록"):
                issue(rid)
            with scoped(current,qc,grant,"analysis"):
                result=issue(qc,"analysis")
                with sessions() as db:
                    receipt = db.get(APIRequestReservation,result.id)
                    assert receipt.bounds["retained_prior_character_requests"]==[prior_id]
                    assert receipt.bounds["replaced_schema_receipt"]==original_id
            assert project_costs(project,sessions)["exposure"] >= Decimal(original_ledger["director"]["bound_usd"])
        finally:
            recovery.active.reset(active)
        assert all(project["ledger"][k]==v for k,v in original_ledger.items())
        with sessions() as db:
            assert all(_unknown_fingerprint(db.get(APIRequestReservation,i))==v for i,v in fingerprints.items())
        # A different Studio project must still be able to review both retained amounts
        # after the old project completes. A success for another request cannot qualify.
        budget.finish(result.id,status="success",usage={"prompt_tokens":50,"completion_tokens":20,"search_calls":0})
        next_id = projects.create({"synopsis":"또 다른 이야기"})["id"]
        next_rid = f"episode:{next_id}:script:1"
        project.update(status="complete",plan={"title":"test"})
        save(projects.folder(current),project)
        next_project = projects.read(next_id)
        # Fake budgets tag their own rows; production releases require an actual provider receipt.
        assert original_id not in preview(projects,next_project,sessions)["receipts"]
        from sqlalchemy import select
        with sessions.begin() as db:
            replacement = db.scalar(select(APIRequestReservation).where(APIRequestReservation.request_id==rid))
            replacement.test_only = False
            replacement_id = replacement.id
        next_grant = preview(projects,next_project,sessions)
        assert set(next_grant["receipts"])=={original_id,prior_id}
        assert next_grant["successful_replacements"][original_id]["id"]==replacement_id
        projects.command(current,"delete",{"confirm":True,"expected_updated_at":project["updated_at"]})
        assert preview(projects,next_project,sessions) == next_grant
        assert Decimal(next_grant["held_usd"])==2*Decimal(original_ledger["director"]["bound_usd"])
        with scoped(next_id,next_rid,None), pytest.raises(APISettingsError):
            issue(next_rid)
        with sessions.begin() as db:
            db.get(APIRequestReservation,replacement_id).status="unknown"
        assert original_id not in preview(projects,next_project,sessions)["receipts"]
        with scoped(next_id,next_rid,next_grant), pytest.raises(APISettingsError):
            issue(next_rid)
        with sessions.begin() as db:
            db.get(APIRequestReservation,replacement_id).status="success"
        with sessions.begin() as db:
            changed = db.get(APIRequestReservation,replacement_id)
            original_usage = dict(changed.usage)
            changed.usage = {**original_usage,"prompt_tokens":original_usage["prompt_tokens"]+1}
        with scoped(next_id,next_rid,next_grant), pytest.raises(APISettingsError):
            issue(next_rid)
        with sessions.begin() as db:
            db.get(APIRequestReservation,replacement_id).usage=original_usage
        with scoped(next_id,next_rid,next_grant):
            next_receipt = issue(next_rid)
        with sessions() as db:
            assert set(db.get(APIRequestReservation,next_receipt.id).bounds["retained_prior_character_requests"])=={original_id,prior_id}
            assert all(_unknown_fingerprint(db.get(APIRequestReservation,i))==v for i,v in fingerprints.items())
    finally:
        projects.close()
