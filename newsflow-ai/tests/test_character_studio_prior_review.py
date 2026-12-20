from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from newsflow.character.request_scope import operation_for, studio_authorization
from newsflow.character.studio_prior_review import approved_prior, preview, token
from newsflow.character.studio_projects import StudioError, StudioProjects, save
from newsflow.db.models import APIRequestReservation
from newsflow.intelligence.api_settings import APISettingsError, FakeAPIBudgetService, _unknown_fingerprint
from test_api_settings import configured, sessions, store


@contextmanager
def scoped(project, request_id, grant, kind="script"):
    scope = studio_authorization.set((project,"claude_api","claude-sonnet-4-6",kind,request_id))
    approved = approved_prior.set(grant)
    try:
        yield
    finally:
        approved_prior.reset(approved)
        studio_authorization.reset(scope)


@pytest.mark.parametrize("delete_old", [False, True],ids=["original","deleted-project"])
def test_exact_prior_works_only_in_approved_new_project_and_later_stages(tmp_path,sessions,store,delete_old):
    model = "claude-sonnet-4-6"
    configured(sessions)
    budget=FakeAPIBudgetService(sessions)
    def call(rid,kind="script"):
        op=operation_for(instruction="test",payload={},kind=kind,model=model,request_id=rid)
        return budget.reserve_character(operation=op,provider="claude_api",request_id=rid,kind=kind,
                                         model=model,max_output_tokens=1200,key_store=store)
    def advance(folder,project,journal):
        project["status"]="complete"
        return False
    runtime = SimpleNamespace(settings=lambda b:{"director":model},state=SimpleNamespace(sessions=sessions),
                              recoverable=lambda p:False,advance=advance)
    projects=StudioProjects(tmp_path,runtime)
    try:
        old_id=projects.create({"synopsis":"기존 이야기"})["id"]
        old_rid=f"episode:{old_id}:script:1"
        old=call(old_rid)
        budget.finish(old.id,status="unknown")
        p=projects.read(old_id)
        p.update(status="error",ledger={"director":{"status":"sending","bound_usd":str(old.reserved_usd),"actual_usd":None}})
        save(projects.folder(old_id),p)
        with sessions() as db:
            original=_unknown_fingerprint(db.get(APIRequestReservation,old.id))
        new_id=projects.create({"synopsis":"새로운 이야기"})["id"]
        rid=f"episode:{new_id}:script:1"
        options={"consent":True,"external_references":True,"max_cost_usd":"2"}
        public=projects.view(new_id)["prior_claude_review"]
        assert public["count"]==1 and public["held_usd"]==str(old.reserved_usd)
        assert not projects.view(old_id)["prior_claude_review"]
        if delete_old:
            projects.command(old_id,"delete",{"confirm":True,"expected_updated_at":p["updated_at"]})
            assert projects.view(new_id)["prior_claude_review"] == public
        with pytest.raises(StudioError,match="변경"):
            projects.command(new_id,"start",{**options,"prior_claude_review_token":"wrong"})
        grant=preview(projects,projects.read(new_id),sessions)
        assert public["token"]==token(grant)
        with scoped(new_id,rid,None),pytest.raises(APISettingsError,match="차단"):
            call(rid)
        with scoped(old_id,f"episode:{old_id}:script:2",grant),pytest.raises(APISettingsError,match="차단"):
            call(f"episode:{old_id}:script:2")
        initial=projects.read(new_id)
        initial["status"]="error"
        save(projects.folder(new_id),initial)
        projects.command(new_id,"resume",{**options,"prior_claude_review_token":public["token"]})
        projects._futures[new_id].result(10)
        saved=projects.read(new_id)
        assert saved["approval"]["max_cost_usd"]=="2" and saved["prior_claude_grant"]==grant
        with scoped(new_id,rid,grant):
            director=call(rid)
        qc=new_id+":s1-t1:qc"
        with scoped(new_id,qc,grant,"analysis"),pytest.raises(APISettingsError,match="차단"):
            call(qc,"analysis")
        budget.finish(director.id,status="success",usage={"prompt_tokens":100,"completion_tokens":30,"search_calls":0})
        audit = new_id+":continuity-audit"
        for invalid in (old_id+":continuity-audit",audit+":other",audit+":concise:2",old_id+":continuity-audit:concise"):
            with scoped(new_id,invalid,grant,"analysis"),pytest.raises(APISettingsError):
                call(invalid,"analysis")
        with scoped(new_id,audit,grant,"analysis"):
            reviewed = call(audit,"analysis")
        budget.finish(reviewed.id,status="success",usage={"prompt_tokens":100,"completion_tokens":30,"search_calls":0})
        compact = audit+":concise"
        with scoped(new_id,compact,grant,"analysis"):
            reviewed_again=call(compact,"analysis")
        budget.finish(reviewed_again.id,status="success",usage={"prompt_tokens":100,"completion_tokens":30,"search_calls":0})
        for key in ("still:portrait:lead_2","still:portrait:lead_2:sheet2","still:fix:portrait:lead_2","still:s1-t1:start","still:s1-t1:edit1:start:detail","still:fix:s1-t1:end:detail","still:fix:s1-t1:end"):
            check=new_id+":"+key
            with scoped(new_id,check,grant,"analysis"):
                image_review=call(check,"analysis")
            budget.finish(image_review.id,status="success",usage={"prompt_tokens":100,"completion_tokens":30,"search_calls":0})
        for check in (old_id+":still:portrait:lead_2", new_id+":still:portrait:bad:key",new_id+":still:s1-t1:video",new_id+":still:s1-t1:start:detail:detail"):
            with scoped(new_id,check,grant,"analysis"),pytest.raises(APISettingsError):
                call(check,"analysis")
        with scoped(new_id,qc,grant,"analysis"):
            later=call(qc,"analysis")
        budget.finish(later.id,status="unknown")
        still=new_id+":still:s2-t1:start"
        with scoped(new_id,still,grant,"analysis"),pytest.raises(APISettingsError,match="차단"):
            call(still,"analysis")
        next_qc=new_id+":s2-t1:qc"
        with scoped(new_id,next_qc,grant,"analysis"),pytest.raises(APISettingsError,match="차단"):
            call(next_qc,"analysis")
        with sessions.begin() as db:
            assert db.get(APIRequestReservation,director.id).bounds["retained_prior_character_requests"]==[old.id]
            assert _unknown_fingerprint(db.get(APIRequestReservation,old.id))==original
            db.get(APIRequestReservation,later.id).status="success"
            db.get(APIRequestReservation,old.id).reserved_usd="0.999"
        with scoped(new_id,next_qc,grant,"analysis"),pytest.raises(APISettingsError,match="차단"):
            call(next_qc,"analysis")
    finally:
        projects.close()
