"""Explicit approval to start a different Studio work with an unchanged, unresolved Claude receipt."""
from contextvars import ContextVar
from decimal import Decimal
from hashlib import sha256
import json
import re

from sqlalchemy import select

from newsflow.db.models import APIRequestReservation
from newsflow.intelligence.api_settings import _unknown_fingerprint
from .studio_costs import amount


approved_prior = ContextVar("character_studio_prior_review", default=None)
DIRECTOR = re.compile(r"episode:([0-9a-f]{32}):script:([1-9]\d*)")
STAGE = re.compile(r"([0-9a-f]{32}):(s[1-9]\d*-t[1-9]\d*:(?:compress|qc(?::[0-9a-f]{16}|:visual2:[0-9a-f]{64})?)|speech-check:s[1-9]\d*-l[1-9]\d*:[0-9a-f]{16})")


def project_receipt(request_id):
    if match := DIRECTOR.fullmatch(request_id):
        return match[1], "director", int(match[2])
    if match := re.fullmatch(r"episode:([0-9a-f]{32}):script:format-v2",request_id):
        return match[1], "director:format-v2", None
    if match := STAGE.fullmatch(request_id):
        return match[1], match[2], None
    return None


def token(grant):
    return sha256(json.dumps(grant, sort_keys=True, separators=(",",":")).encode()).hexdigest()


def preview(projects, project, sessions):
    if sessions is None or not (model := project["config"].get("director")):
        return None
    with sessions() as session:
        rows = session.scalars(select(APIRequestReservation).where(
            APIRequestReservation.provider=="claude_api", APIRequestReservation.model==model,
            APIRequestReservation.status=="unknown", APIRequestReservation.finished_at.is_not(None)))
        evidence, repaired, total = {}, {}, Decimal(0)
        for row in rows:
            ref = project_receipt(row.request_id)
            if ref is None or ref[0] == project["id"]:
                continue
            retired_director_hash = None
            try:
                previous = projects.read(ref[0])
            except (ValueError, OSError):
                from .registry import safe_path
                from .studio_delete import RECEIPT
                try:
                    folder = projects.folder(ref[0])
                    previous = json.loads(safe_path(folder / RECEIPT, folder).read_bytes())
                    retired_director_hash = previous.get("director_ledger_hash")
                except (OSError, ValueError):
                    continue
            if previous.get("id") != ref[0] or previous.get("config",{}).get("director") != model:
                continue
            replacement = None
            if previous.get("status") == "complete" and ref[1] == "director":
                from .studio_schema_recovery import completed_replacement
                replacement = completed_replacement(session,previous,row,retired_director_hash=retired_director_hash)
                if not replacement:
                    continue
            elif previous.get("status") == "complete":
                # A reviewed local export does not settle the rejected video review.
                # Include it in the next work's explicit consent, never auto-grant it.
                from .studio_reviewed_output import held_video_reviews, reviewed_final
                if (not previous.get("ledger") or not held_video_reviews(previous)
                        or not reviewed_final(previous,projects.folder(ref[0]))):
                    continue
            elif previous.get("status") not in {"error","needs_confirmation","paused","needs_review"}:
                continue
            ledger = previous["ledger"]
            if ref[2] and ref[2] != 1 + sum(k.startswith("director:prior:") for k in ledger):
                continue
            entry = ledger.get(ref[1],{})
            held = amount(row.reserved_usd)
            if (entry.get("status") != "sending" or held is None or held <= 0
                    or held != amount(entry.get("bound_usd"))):
                continue
            measured = amount(row.estimated_usd) if row.estimated_usd is not None else Decimal(0)
            if measured is None:
                continue
            total += max(held,measured)
            evidence[row.id] = _unknown_fingerprint(row)
            if replacement:
                repaired[row.id] = replacement
    if evidence:
        return {"project":project["id"],"model":model,"receipts":evidence,"held_usd":str(total),
                **({"successful_replacements":repaired} if repaired else {})}
    return None


def matching_ids(project_id, model, request_id, rows):
    return grant_ids(approved_prior.get(), project_id, model, request_id, rows)


def grant_ids(grant, project_id, model, request_id, rows):
    target = project_receipt(request_id)
    # Only an outbound review of the current script. Do not extend the
    # eligibility of old unknown receipts or any other analysis request.
    if not target and re.fullmatch(r"[0-9a-f]{32}:continuity-audit(?::concise)?",request_id):
        from .request_scope import studio_authorization
        if studio_authorization.get() == (project_id,"claude_api",model,"analysis",request_id):
            target = (request_id.split(':')[0], "continuity-audit", None)
    # The studio also asks Claude to inspect portraits and individual storyboard
    # frames. Scope this to the current outbound stage, never to an old receipt.
    if not target and (still := re.fullmatch(
            r"([0-9a-f]{32}):(still:(?:fix:){0,2}(?:portrait:[A-Za-z][A-Za-z0-9_-]{0,63}(?::clean)?|s[1-9]\d*-t[1-9]\d*:(?:edit[1-9]\d*:start|start|end)(?::detail)?))(?::sheet2)?",
            request_id)):
        target = (still[1], still[2], None)
    if (not grant or not target or target[0] != project_id or grant.get("project") != project_id
            or grant.get("model") != model):
        return set()
    approved = dict(grant["receipts"])
    for old_id, replacement in grant.get("successful_replacements",{}).items():
        if not any(r.id == replacement["id"] and r.status == "success" and r.finished_at
                   and r.provider == "claude_api" and r.model == model
                   and (r.bounds or {}).get("replaced_schema_receipt") == old_id
                   and _unknown_fingerprint(r) == replacement["fingerprint"] for r in rows):
            approved.pop(old_id,None)
    return {r.id for r in rows if r.id in approved and r.provider=="claude_api" and r.model==model
            and r.status=="unknown" and r.finished_at and (prior:=project_receipt(r.request_id))
            and prior[0] != project_id and approved[r.id]==_unknown_fingerprint(r)}
