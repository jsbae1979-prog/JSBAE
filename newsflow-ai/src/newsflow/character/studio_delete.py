"""Remove one local Studio project while retaining the evidence for billed requests."""
from datetime import UTC, datetime
from hashlib import sha256
import json
import shutil

from filelock import FileLock, Timeout

from .registry import atomic_json, safe_path
from .studio_projects import StudioError

RECEIPT = ".deletion.json"
BUSY = "작품을 처리하고 있습니다. 작업이 멈춘 뒤 삭제하세요."


def billing_receipt(project):
    """Keep accounting identifiers, never scripts, signed URLs or generated media."""
    receipt = {"id":project["id"], "updated_at":project["updated_at"],
               "deleted_at":datetime.now(UTC).isoformat()}
    scene_receipts = [r["receipt"]["request_id"] for r in
                      [*project.get("scenes", []), *project.get("history", [])]
                      if isinstance(r.get("receipt"), dict) and r["receipt"].get("request_id")]
    if not project["ledger"] and not scene_receipts:
        return receipt
    ledger = {}
    for key, entry in project["ledger"].items():
        ledger[key] = {k: entry[k] for k in (
            "status", "bound_usd", "actual_usd", "started_at", "finished_at", "draft_id",
            "outcome_diagnostic") if k in entry}
        result = entry.get("result")
        if isinstance(result, dict) and result.get("request_id"):
            ledger[key]["request_id"] = result["request_id"]
        if key == "director:format-v2" and result:
            ledger[key]["result"] = True
    if project.get("schema_replacement") and "director" in project["ledger"]:
        raw = json.dumps(project["ledger"]["director"],sort_keys=True,separators=(",",":"))
        receipt["director_ledger_hash"] = sha256(raw.encode()).hexdigest()
    return {**receipt,"ledger": ledger,
            "config": {k: project["config"][k] for k in ("director", "video_model", "image")
                       if k in project["config"]}, "plan": bool(project.get("plan")),
            "status": project["status"] if project["status"] == "complete" else "paused",
            "schema_replacement": project.get("schema_replacement"),
            "director_wire_version": project.get("director_wire_version"),
            "scene_receipts": scene_receipts}


def remove_project(store, identifier, data):
    version = data.get("expected_updated_at")
    if data.get("confirm") is not True or not isinstance(version, str) or not version:
        raise StudioError("삭제할 작품을 다시 선택하고 완전 삭제를 확인하세요.")
    folder = store.folder(identifier)
    if not folder.is_dir():
        raise StudioError("작품을 찾을 수 없습니다.")
    manifest = safe_path(folder / "project.json", folder)
    receipt = safe_path(folder / RECEIPT, folder)
    lock = safe_path(folder / "worker.lock", folder)
    try:
        with FileLock(lock, timeout=0):
            if receipt.is_file():
                record = json.loads(receipt.read_bytes())
            else:
                record = store.read(identifier)
            if record["id"] != identifier or record["updated_at"] != version:
                raise StudioError("작품 상태가 변경됐습니다. 목록을 새로 확인하고 삭제하세요.")
            if not receipt.exists():
                atomic_json(receipt, billing_receipt(record), folder)
            # A crash or open media handle can interrupt cleanup. Keep the manifest
            # until the last file is gone; the marker blocks playback and generation.
            for child in folder.iterdir():
                if child in (manifest, receipt, lock):
                    continue
                if child.is_symlink():
                    child.unlink()
                elif child.is_junction():
                    child.rmdir()
                elif child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()
            manifest.unlink(missing_ok=True)
    except Timeout:
        raise StudioError(BUSY) from None
    except OSError:
        raise StudioError("열려 있는 파일을 닫고 완전 삭제를 다시 누르세요.") from None
    return {"deleted": identifier}
