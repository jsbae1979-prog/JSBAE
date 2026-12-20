"""One replacement for a Studio director plan rejected by the legacy Claude schema compiler."""
from contextvars import ContextVar
from hashlib import sha256
import json

from sqlalchemy import select

from newsflow.db.models import APIRequestReservation
from newsflow.intelligence.api_settings import _unknown_fingerprint
from .studio_costs import amount

KEY = "director:format-v2"
WIRE = "prompt-json-v2"
active = ContextVar("studio_schema_replacement", default=None)


def request_id(project_id):
    return f"episode:{project_id}:script:format-v2"


def evidence(project, sessions):
    old = project["ledger"].get("director", {})
    if (old.get("status") != "sending"
            or old.get("outcome_diagnostic") != {"reason":"schema_complexity","http_status":400}
            or project.get("director_wire_version") is not None or sessions is None):
        return None
    from .authoring import STUDIO_DIRECTOR_WIRE_VERSION
    if STUDIO_DIRECTOR_WIRE_VERSION != WIRE:
        return None
    sequence = 1 + sum(k.startswith("director:prior:") for k in project["ledger"])
    source = f"episode:{project['id']}:script:{sequence}"
    with sessions() as db:
        row = db.scalar(select(APIRequestReservation).where(APIRequestReservation.request_id == source))
        proof = _source_proof(project,old,source,row)
    saved = project.get("schema_replacement")
    return proof if saved in (None,proof) else None


def _source_proof(project,old,source,row):
    if (row is None or row.status != "unknown" or row.kind != "script" or not row.finished_at
            or row.provider != "claude_api" or row.model != project["config"].get("director")
            or row.test_only or (row.bounds or {}).get("character_operation",{}).get("job_id") != project["id"]
            or amount(old.get("bound_usd")) != amount(row.reserved_usd)
            or not amount(row.reserved_usd)):
        return None
    return {"id":row.id,"fingerprint":_unknown_fingerprint(row),"project":project["id"],
             "source":source,"model":row.model,"wire":WIRE,
             "ledger_hash":sha256(json.dumps(old,sort_keys=True,separators=(",",":")).encode()).hexdigest()}


def completed_replacement(session, project, original, *, retired_director_hash=None):
    """Bind a foreign completed project's retained 400 to the successful replacement."""
    old = project["ledger"].get("director",{})
    final = project["ledger"].get(KEY,{})
    saved = project.get("schema_replacement")
    source_proof = _source_proof(project,old,original.request_id,original)
    if source_proof and retired_director_hash:
        source_proof["ledger_hash"] = retired_director_hash
    if (not saved or project.get("status") != "complete" or not project.get("plan")
            or old.get("outcome_diagnostic") != {"reason":"schema_complexity","http_status":400}
            or final.get("status") != "received" or not final.get("result")
            or project.get("director_wire_version") is not None
            or source_proof != saved):
        return None
    replacement = session.scalar(select(APIRequestReservation).where(
        APIRequestReservation.request_id == request_id(project["id"])))
    if (replacement is None or replacement.status != "success" or not replacement.finished_at
            or replacement.kind != "script" or replacement.test_only
            or replacement.provider != original.provider or replacement.model != original.model
            or (replacement.bounds or {}).get("replaced_schema_receipt") != original.id):
        return None
    return {"id":replacement.id, "fingerprint":_unknown_fingerprint(replacement)}


def retained_ids(project_id, model, rid, rows):
    proof = active.get()
    if not proof or (proof["project"],proof["model"],proof["wire"]) != (project_id,model,WIRE):
        return set()
    original = next((r for r in rows if r.id==proof["id"]),None)
    if (original is None or original.status!="unknown" or original.request_id!=proof["source"]
            or proof["fingerprint"]!=_unknown_fingerprint(original)):
        return set()
    replacement = request_id(project_id)
    if rid != replacement:
        from .studio_prior_review import STAGE
        stage = STAGE.fullmatch(rid)
        if not stage or stage[1] != project_id or not any(
            r.request_id==replacement and r.status=="success" and r.provider=="claude_api" and r.model==model
            and (r.bounds or {}).get("replaced_schema_receipt")==original.id for r in rows
        ):
            return set()
    return {original.id}
