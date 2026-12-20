"""Compute project exposure from immutable request quotes and matching provider receipts."""
from decimal import Decimal, InvalidOperation
import re

from sqlalchemy import select

from newsflow.creation import image_pricing as rates
from newsflow.db.models import APIRequestReservation, IntelligenceRun
from newsflow.intelligence.api_settings import APIBudgetService


def amount(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and result >= 0 else None
    except (InvalidOperation, ValueError):
        return None


def image_amount(draft, output, entry, selection):
    if not draft or not output:
        return None
    opts = draft.options or {}
    budget = opts.get("image_budget") or {}
    result = output.result or {}
    usage = result.get("usage") or {}
    if (draft.kind != "image_draft" or opts.get("purpose") not in {"character_reference","character_scene"}
            or output.kind != "feed_image" or output.status != "success"
            or output.options.get("draft_id") != draft.id or output.options.get("execution") != opts.get("selection")
            or any((opts.get("selection") or {}).get(k)!=selection.get(k) for k in ("provider","model","size","quality"))
            or selection.get("provider") != "openai"
            or selection.get("model") not in rates.IMAGE_MODELS
            or budget.get("pricingVersion") != rates.VERSION or budget.get("billingStatus") != "usage_calculated"
            or budget.get("generationId") != output.id or budget.get("usage") != usage
            or amount(budget.get("reserveUsd")) != amount(entry["bound_usd"])
            or not isinstance(usage,dict) or not isinstance(usage.get("input_tokens_details"),dict)
            or not isinstance(usage.get("output_tokens_details"),dict)
            or not usage.get("output_tokens") or not usage.get("input_tokens")):
        return None
    value = amount(rates.usage_cost(usage,reference=bool(opts.get("references"))))
    if value is None or value != amount(budget.get("observedUsd")):
        return None
    return value


def claude_amount(receipt, project, entry, *, request_id=None):
    if not receipt:
        return None
    failed_director = (entry.get("status") == "invalid_response" and receipt.status == "failed"
                       and isinstance(request_id,str) and request_id == receipt.request_id
                       and re.fullmatch(r"episode:"+re.escape(project["id"])+r":script:[1-9]\d*",request_id)
                       and receipt.kind == "script")
    operation = (receipt.bounds or {}).get("character_operation") or {}
    failed_audit = (entry.get('status')=='invalid_response' and receipt.status=='failed'
                    and request_id==receipt.request_id==project['id']+':continuity-audit'
                    and receipt.kind=='analysis' and operation.get('version')==1
                    and operation.get('action')=='analysis' and operation.get('job_id')==''
                    and isinstance(operation.get('key'),str) and re.fullmatch(r'[a-f0-9]{64}',operation['key']))
    matching_job = failed_audit or (failed_director and operation.get("version") == 1 and operation.get("action") == "story"
                    and operation.get("job_id") == project["id"] and isinstance(operation.get("key"),str)
                    and re.fullmatch(r"[a-f0-9]{64}",operation["key"]))
    if ((receipt.status != "success" and not failed_director and not failed_audit) or not receipt.finished_at
            or receipt.provider != "claude_api" or receipt.model != project["config"]["director"]
            or ((receipt.bounds or {}).get("studio_standard_input") != project["id"] and not matching_job)
            or receipt.kind not in {"script","analysis"} or receipt.usage.get("search_calls") != 0):
        return None
    if any(type(receipt.usage.get(k)) is not int or receipt.usage[k] <= 0 for k in ("prompt_tokens","completion_tokens")):
        return None
    if any(not amount(receipt.prices.get(k)) for k in ("input","output","search")):
        return None
    value = APIBudgetService._cost(receipt.usage,receipt.prices)
    if value != amount(receipt.estimated_usd) or amount(receipt.reserved_usd) != amount(entry["bound_usd"]):
        return None
    return value


def terminal_message(state, *, auto=False):
    if state == "nsfw":
        return ("Higgsfield 안전 검수에서 영상이 거절됐습니다(NSFW). 문제 장면은 공개되지 않았습니다. "
                "자동 재전송하지 않습니다." + ("" if auto else " 대본과 참조 이미지를 검토하고 연출을 수정한 뒤 다시 승인하세요."))
    return "공급사 작업 종료 · "+state


def moderated(row):
    return (row.get("status")=="failed" and
            (row.get("provider_status")=="nsfw" or
             ("provider_status" not in row and row.get("quality_message")=="공급사 작업 종료 · nsfw")))


def uncharged_videos(project):
    """Higgsfield billing-and-retention: NSFW is terminal and uncharged.

    Require an unambiguous match to the exact take. Preserve the original quote,
    submission receipt, history and any positive charge. Never release unknowns.
    """
    from .higgsfield_client import request_url
    from newsflow.video.ai.contracts import ProviderAmbiguousSubmit
    numbers = {r["id"]:i for i,r in enumerate(project.get("scenes",()),1) if "id" in r}
    for row in [*project.get("history",()),*project.get("scenes",())]:
        if not moderated(row) or row.get("clip") or row.get("id") not in numbers:
            continue
        draft = row.get("video_phase")=="draft"
        stem = f"s{numbers[row['id']]}-t{row.get('attempt')}"
        key = stem+(":draft:video" if draft else ":video")
        entry = project["ledger"].get(key,{})
        receipt = row.get("receipt")
        if (entry.get("status")!="received" or not isinstance(receipt,dict)
                or entry.get("result")!=receipt or not isinstance(receipt.get("request_id"),str)
                or row.get("target")!=stem+("-draft.mp4" if draft else ".mp4")
                or (entry.get("actual_usd") is not None and amount(entry["actual_usd"])!=0)):
            continue
        try:
            request_url(receipt.get("status_url"),receipt["request_id"])
        except ProviderAmbiguousSubmit:
            continue
        yield key


def project_costs(project,sessions=None):
    ledger = project["ledger"]
    charge = {}
    for key, item in ledger.items():
        bound = amount(item["bound_usd"])
        if bound is None:
            raise ValueError("저장된 요청 한도를 확인하세요.")
        charge[key] = (Decimal(0) if item["status"]=="not_sent" else
                       max(bound,amount(item.get("actual_usd")) or Decimal(0)))
    settled = {}
    if sessions and ledger:
        drafts, calls = {}, {}
        for key, item in ledger.items():
            if key == 'continuity-audit' and item["status"] == "invalid_response":
                calls[project["id"]+":"+key] = key
                continue
            if item["status"] == "invalid_response" and (key == "director" or re.fullmatch(r"director:prior:[1-9]\d*",key)):
                n = (1 + sum(k.startswith("director:prior:") for k in ledger) if key == "director"
                     else int(key.rsplit(":",1)[1]))
                calls[f"episode:{project['id']}:script:{n}"] = key
                continue
            if item["status"] != "received":
                continue
            original = key.removeprefix("fix:").removeprefix("fix:")
            if type(item.get("draft_id")) is int and (original.startswith("portrait:") or re.fullmatch(r"s\d+-t\d+:(?:edit[1-9]\d*:start|start|end)",original)):
                drafts[item["draft_id"]] = key
            elif key == "director:format-v2":
                from .studio_schema_recovery import request_id
                calls[request_id(project["id"])] = key
            elif key == "director":
                n = 1 + sum(k.startswith("director:prior:") for k in ledger)
                calls[f"episode:{project['id']}:script:{n}"] = key
            elif key in ("continuity-audit","continuity-audit:concise") or key.startswith("still:") or re.fullmatch(r"s\d+-t\d+:((?:draft:)?qc(:[a-f0-9]{16}|:(?:visual2|closing):[a-f0-9]{64})?|compress)|speech-check:s\d+-l\d+:[a-f0-9]{16}",key):
                rid = project["id"]+":"+key
                if key.startswith("still:") and (item.get("result") or {}).get("review_id")==rid+":sheet2":
                    rid += ":sheet2"
                calls[rid] = key
        with sessions() as session:
            draft_rows = list(session.scalars(select(IntelligenceRun).where(IntelligenceRun.id.in_(drafts)))) if drafts else []
            output_ids = [(r.options.get("image_budget") or {}).get("generationId") for r in draft_rows]
            outputs = ({r.id:r for r in session.scalars(select(IntelligenceRun).where(IntelligenceRun.id.in_(output_ids)))}
                       if output_ids else {})
            for row, output_id in zip(draft_rows,output_ids):
                key = drafts[row.id]
                value = image_amount(row,outputs.get(output_id),ledger[key],project["config"]["image"])
                if value is not None:
                    settled[key] = value
            if calls:
                for row in session.scalars(select(APIRequestReservation).where(APIRequestReservation.request_id.in_(calls))):
                    key = calls[row.request_id]
                    value = claude_amount(row,project,ledger[key],request_id=row.request_id)
                    if value is not None:
                        settled[key] = value
    for key,value in settled.items():
        charge[key] = max(value,amount(ledger[key].get("actual_usd")) or Decimal(0))
    uncharged = set(uncharged_videos(project))
    for key in uncharged:
        charge[key] = Decimal(0)
    categories = {}
    retake_exposure = Decimal(0)
    for key,value in charge.items():
        stem = key.split(":prior:",1)[0]
        source = stem.removeprefix("still:")
        take = re.match(r"s\d+-t(\d+):",source)
        if source.startswith("fix:") or ":edit" in source or take and int(take[1]) > 1:
            retake_exposure += value
        category = ("director" if stem.startswith("still:") else "video" if stem.endswith(":video") else "image" if source.removeprefix("fix:").removeprefix("fix:").startswith("portrait:")
                    or stem.endswith((":start",":end")) else "voice" if stem.startswith("voice:") else "director")
        bucket = categories.setdefault(category, {"requests":0,"exposure":Decimal(0),"usage":Decimal(0),"unresolved":0})
        bucket["requests"] += int(ledger[key]["status"]!="not_sent")
        bucket["exposure"] += value
        bucket["usage"] += settled.get(key,Decimal(0))
        bucket["unresolved"] += int(ledger[key]["status"]=="sending")
    return {"exposure":sum(charge.values(),Decimal(0)),"settled_count":len(settled),
            "uncharged_videos":uncharged,
            "categories":categories,"retake_exposure":retake_exposure,
            "usage_usd":sum((charge[k] for k in settled),Decimal(0))}
