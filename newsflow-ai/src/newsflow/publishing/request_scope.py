"""A new posting-copy operation must not replay or rewrite old character requests."""
import re
import json
from uuid import UUID, uuid5
from newsflow.db.models import AppSetting, IntelligenceRun
from newsflow.intelligence.api_settings import APISettingsError
from newsflow.character.request_scope import EPISODE, previously_reviewed_ids, validate_operation
from newsflow.character.schema import CharacterError


def reviewed_character_unknowns(session, settings, rows):
    """Reuse an exact prior user review, never infer consent from provider settings.

    In-flight, unreviewed, changed, unclassifiable and posting-copy unknowns remain
    blockers. Historical reservation amounts/statuses are never changed.
    """
    reviewed = previously_reviewed_ids(session, settings, rows)
    result = set()
    for row in rows:
        if (row.provider != settings.provider or row.status != "unknown"
                or row.finished_at is None or row.id not in reviewed
                or row.request_id.startswith("posting-review:")):
            continue
        operation = (row.bounds or {}).get("character_operation")
        if operation is not None:
            try:
                validate_operation(operation, row.kind, row.request_id)
            except CharacterError:
                continue
            result.add(row.id)
        elif row.kind == "script" and EPISODE.fullmatch(row.request_id):
            result.add(row.id)
    return result


def reviewed_posting_unknowns(session, settings, rows):
    from newsflow.db.models import ScheduledRun
    from newsflow.intelligence.api_settings import _unknown_fingerprint
    from newsflow.scheduler.content_workflow import authoring_request_id

    accepted = reviewed_character_unknowns(session, settings, rows)
    for row in rows:
        if (row.id in accepted or row.provider != settings.provider or row.model != settings.model
                or row.kind != "script" or row.status != "unknown" or not row.finished_at
                or row.test_only or not re.fullmatch(r"[0-9a-f]{32}", row.request_id)):
            continue
        retry = uuid5(UUID(row.request_id), "user-approved-timed-review-1").hex
        saved = session.get(AppSetting, "trend.review-once:" + retry)
        if not saved:
            continue
        try:
            grant = json.loads(saved.value)
            if not isinstance(grant, dict) or grant.get("fingerprint") != _unknown_fingerprint(row):
                continue
            run = session.get(ScheduledRun, grant["run_id"])
            if not run or run.status != "completed" or authoring_request_id(run.id, "timed_review") != row.request_id:
                continue
            flow = run.options.get("content_workflow") or {}
            if (flow.get("mode") == "trend_shorts" and flow.get("state") == "completed"
                    and (flow.get("approved_timed_retry") or {}).get("original") == row.request_id):
                accepted.add(row.id)
        except (TypeError, ValueError, KeyError):
            continue
    return accepted


def posting_review_history(session, settings, rows, projects=None):
    accepted = reviewed_posting_unknowns(session, settings, rows)
    if not projects or settings.provider != "claude_api":
        return accepted
    from newsflow.character.studio_prior_review import DIRECTOR, STAGE, grant_ids

    def eligible(row):
        # Only a finished studio script or scene QC can be cleared for the
        # posting-copy scope by a later consumed grant. Never clear a generic
        # analysis, a posting operation or a mismatched request kind.
        if row.kind == "script":
            return DIRECTOR.fullmatch(row.request_id)
        stage = STAGE.fullmatch(row.request_id)
        return row.kind == "analysis" and stage and ":qc" in stage[2]

    pending = {r.id for r in rows if r.status == "unknown" and r.finished_at and not r.test_only
               and r.provider == settings.provider and r.model == settings.model and eligible(r)} - accepted
    for receipt in rows:
        if not pending:
            break
        if (receipt.status != "success" or receipt.kind != "script" or not receipt.finished_at or receipt.test_only
                or receipt.provider != settings.provider or receipt.model != settings.model):
            continue
        retained = (receipt.bounds or {}).get("retained_prior_character_requests", [])
        director = DIRECTOR.fullmatch(receipt.request_id)
        if (not director or not isinstance(retained, list)
                or not all(isinstance(item, str) for item in retained) or not pending.intersection(retained)):
            continue
        try:
            project = projects.read(director[1])
            grant = project.get("prior_claude_grant") if project.get("id") == director[1] else None
            proven = grant_ids(grant, director[1], settings.model, receipt.request_id, rows)
        except (ValueError, OSError, KeyError, AttributeError, TypeError):
            continue
        matches = pending.intersection(retained, proven)
        accepted.update(matches)
        pending.difference_update(matches)
    return accepted


def validate_posting_request(session, settings, request_id, kind, search_calls):
    """Scope is server-created, bound to the durable explicitly approved request."""
    if not re.fullmatch(r"posting-review:[a-f0-9]{32}", request_id) or kind != "script" or search_calls != 0:
        raise APISettingsError("게시 문구 검토 요청 범위를 확인하세요.")
    claim = session.get(AppSetting, request_id)
    try:
        run = session.get(IntelligenceRun, int(claim.value)) if claim else None
    except (ValueError, TypeError):
        run = None
    if (not run or run.kind != "posting_copy_review" or run.status != "running"
            or run.provider != settings.provider or not isinstance(run.options, dict)
            or run.options.get("model") != settings.model
            or not re.fullmatch(r"(?:news|image|post):[1-9][0-9]*|character(?:-studio)?:[a-f0-9]{32}|feed:[1-9][0-9]*:[1-3]", str(run.options.get("project_id", "")))
            or not re.fullmatch(r"[a-f0-9]{64}", str(run.options.get("fingerprint", "")))):
        raise APISettingsError("현재 게시 문구 검토 요청이 아닙니다.")
