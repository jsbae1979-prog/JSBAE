"""Only a completed, Claude-approved Kling preview may fund its own finalization."""
import json

from .compose import digest
from .registry import safe_path
from .studio_kling45 import FINALIZE, K45, valid_draft_id
from .studio_projects import NotDispatched, StudioError, save


def reviewed_id(folder, project, index):
    """Rebuild the authorization from the paid receipts and downloaded bytes."""
    row = project["scenes"][index]
    stem = f"s{index+1}-t{row['attempt']}"
    ledger = project["ledger"]
    sent = ledger.get(stem+":draft:video", {})
    receipt = sent.get("result") or {}
    # The Higgsfield finalize-draft schema defines draft_id as the draft request UUID.
    identifier = receipt.get("request_id")
    params = row.get("request", {}).get("params", {})
    review_key = stem+":draft:qc"
    if row.get("recheck"):
        parent = project["scenes"][index-1] if index else {}
        boundary = parent.get("last_frame_sha256")
        if (not boundary or parent.get("status") != "approved"
                or boundary != row.get("recheck_parent_sha256")):
            raise StudioError("앞 장면이 변경되었습니다. 시안의 연결부를 다시 확인하세요.")
        review_key += ":"+boundary[:16]
    closing = (row.get("review", {}).get("closing_evidence") or {}).get("receipt")
    if closing == review_key+":closing:"+row["sha256"]:
        review_key = closing
    review = ledger.get(review_key, {})
    proof = row.get("approved_draft") or {}
    if (project["config"].get("model") != K45 or project["config"].get("kling_mode") != "draft"
            or project.get("current_scene_id") != row["id"] or row.get("video_phase") != "draft"
            or row["status"] != "draft_passed" or sent.get("status") != "received"
            or not valid_draft_id(identifier) or row.get("receipt") != receipt
            or row.get("clip") != stem+"-draft.mp4" or params.get("draft") is not True
            or params.get("resolution") != "480p" or params.get("duration") != row["seconds"]
            or review.get("status") != "received" or (review.get("result") or {}).get("pass") is not True
            or row.get("review", {}).get("pass") is not True
            or proof != dict(receipt=receipt,clip=row["clip"],sha256=row["sha256"],review_key=review_key)):
        raise StudioError("Claude 검수 통과 기록과 480p 시안 접수 기록이 일치하지 않아 1080p 제작을 중단했습니다.")
    clip = safe_path(folder/row["clip"], folder)
    seal = safe_path(clip.with_suffix(".receipt.json"), folder)
    if (not seal.is_file() or not clip.is_file() or digest(clip) != row["sha256"]
            or json.loads(seal.read_bytes()) != dict(model=K45, request_id=identifier, sha256=row["sha256"])):
        raise StudioError("검수한 시안 원본 또는 수신 기록이 달라졌습니다. 1080p 요청을 보내지 않았습니다.")
    return identifier


def finalize(film, folder, project, journal, index):
    from newsflow.video.ai.higgsfield import _NotSent
    row = project["scenes"][index]
    prefix = f"s{index+1}-t{row['attempt']}"
    key = prefix+":video"
    known = project["ledger"].get(key, {})
    if known.get("status") == "received":
        receipt = known["result"]
    else:
        if known and known["status"] != "not_sent":
            raise StudioError("1080p 접수 여부를 확인 중입니다. 같은 시안을 다시 요청하지 않습니다.")
        identifier = reviewed_id(folder,project,index)
        body = {"draft_id":identifier}
        project.update(stage="video",message=f"{index+1}번 시안 검수 통과 · 1080p 제작을 준비합니다.")
        row["final_request"] = dict(endpoint=FINALIZE,params=body)
        save(folder,project)
        quote = film.client_for_model(K45).estimate_final(identifier,row["seconds"])

        def dispatch():
            try:
                return film.submit(K45,body,project["id"]+"-"+prefix+"-final"), None
            except _NotSent as exc:
                raise NotDispatched("1080p 전환 요청 전 중단됐습니다. 검수한 시안으로 재개하세요.") from exc
        receipt = journal.paid(key,quote,dispatch)
    for field in ("clip","sha256","speech_checked_sha256","speech_review","native_speech_review",
                  "review","quality_verdict","quality_message","metrics","action_times","boundary_frames",
                  "recheck","recheck_parent_sha256"):
        row.pop(field,None)
    row.update(status="submitted",receipt=receipt,target=prefix+".mp4",video_phase="final")
    project.update(stage="video",message=f"{index+1}번 장면 · 검수한 시안을 1080p로 완성하고 있습니다.")
