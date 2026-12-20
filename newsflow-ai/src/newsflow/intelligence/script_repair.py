"""Local editorial recovery of a received news script, with the original usage record intact."""
import hashlib
import json
from copy import deepcopy

from sqlalchemy import select
from newsflow.db.models import AppSetting, ContentDraft, IntelligenceRun
from .curation import validate_script as validate_curated
from .news_usage import validate_api_news_script
from .service import IntelligenceError


def eligible(run):
    return (run and run.kind == "script" and run.status == "failed" and
            run.evidence.get("original_source_version") and run.evidence.get("curation_contract") and
            ("editable_response" in run.result or run.message == "숏폼 훅·장면·분량을 검토하세요."))


def claim_for(session, run):
    opt = run.options
    analysis = session.get(IntelligenceRun, opt["analysis_run_id"])
    for item in analysis.result.get("ranking", []) if analysis else []:
        if item["article_ids"] != opt["selected_article_ids"]:
            continue
        identity = ["script", analysis.id, item["rank"], opt["duration"], run.provider, opt["model"]]
        key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:36]
        row = session.get(AppSetting, "curation_once:" + key)
        if row and json.loads(row.value).get("run_id") == run.id:
            return row
    raise ValueError("현재 기사 선택에 연결된 실패 작업이 아닙니다.")


def save_repair(service, run_id, payload):
    with service.sessions.begin() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        run = session.get(IntelligenceRun, run_id)
        if not eligible(run):
            raise ValueError("복구할 대본 응답이 없습니다.")
        claim = claim_for(session, run)
        record = json.loads(claim.value)
        if record.get("status") == "success" and record.get("draft_id"):
            return record["draft_id"]
        if record.get("status") != "failed":
            raise ValueError("작업 상태가 변경되었습니다. 제작실을 다시 확인하세요.")
        if not isinstance(payload, dict):
            raise ValueError("대본을 JSON 객체로 입력하세요.")
        service._check_stored_secret(payload)
        evidence = deepcopy(run.evidence)
        duration = run.options["duration"]
        content = service.validate(payload, duration)
        validate_api_news_script(payload, evidence)
        service.check_news_usage(content, evidence)
        validate_curated(content, evidence)
        service.check_copy(content, evidence)
        evidence["editorial_recovery"] = {"failed_run_id": run.id, "response_preserved": "editable_response" in run.result}
        draft = ContentDraft(run_id=run.id, duration=duration, content=content, sources=evidence,
                             revision=1, review_status="review_required",
                             review_notes=service._review_notes(content, evidence, duration))
        session.add(draft)
        session.flush()
        claim.value = json.dumps({**record, "status":"success", "draft_id": draft.id, "editorial_recovery":True})
        return draft.id

