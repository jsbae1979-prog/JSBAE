"""Re-review a previously rejected clip once with the improved visual evidence; no reshoot."""
import re

from .compose import digest
from .registry import safe_path


def key(project, index):
    row = project["scenes"][index]
    checksum = row.get("sha256","")
    prefix = f"s{index+1}-t{row['attempt']}"
    previous = project["ledger"].get(prefix+":qc",{})
    old = previous.get("result") or {}
    if (not re.fullmatch(r"[a-f0-9]{64}",checksum) or row.get("clip") != prefix+".mp4"
            or previous.get("status") != "received" or old.get("pass") is not False
            or old.get("visual_evidence_version") or row.get("recheck")
            or row.get("review") != old or row.get("audio_mode") != "native"
            or (row.get("speech_review") or {}).get("status") != "pass"
            or row.get("speech_checked_sha256") != checksum):
        return None
    return f"{prefix}:qc:visual2:{checksum}"


def candidate(project):
    if project.get("status") != "needs_review":
        return None
    for i,row in enumerate(project["scenes"]):
        if row["status"] != "review" or row.get("visual_recheck"):
            continue
        rid = key(project,i)
        if rid and rid not in project["ledger"]:
            return i,rid
    return None


def wordless_candidate(project, *, listening=False):
    from .studio_speech_review import _planned, reclassify_ambient, recover_unvoiced_echoes
    if project.get('status') != 'needs_review':
        return None
    scenes = {scene['id']: scene for scene in (project.get('plan') or {}).get('scenes', [])}
    for index, row in enumerate(project['scenes']):
        # Dialogue can alternate with reaction-only scenes within a single film.
        dialogue = scenes.get(row['id'], {}).get('dialogue')
        if not isinstance(dialogue, list):
            continue
        if (row.get('status') != 'review' or row.get('audio_mode') != 'native' or row.get('recheck')
                or row.get('visual_recheck') or row.get('ambient_reassessment') or row.get('native_speech_review')):
            continue
        prefix = f"s{index+1}-t{row['attempt']}"
        sha = row.get('sha256', '')
        original = row.get('speech_review') or {}
        receipt = project['ledger'].get(prefix+':qc', {})
        saved = receipt.get('result') or {}
        if (row.get('clip') != prefix+'.mp4' or not re.fullmatch(r'[0-9a-f]{64}', sha)
                or row.get('speech_checked_sha256') != sha or row.get('quality_message') != original.get('reason')
                or receipt.get('status') != 'received' or saved.get('pass') is not True
                or row.get('review') != saved):
            continue
        if (original.get('evidence') or {}).get('planned') != _planned(dialogue):
            continue
        updated = recover_unvoiced_echoes(original) if dialogue else reclassify_ambient(original)
        evidence = original.get('evidence') or {}
        if (listening and not updated and dialogue == [] and project.get('brief',{}).get('dialogue_enabled') is False
                and project['brief'].get('subtitles_enabled') is False and original.get('status') == 'uncertain'
                and evidence.get('wordless') is True and evidence.get('audible_signal') is True
                and evidence.get('engine') == 'whisper.cpp' and original.get('cues') == []
                and evidence.get('semantic_review_eligible') is False and evidence.get('segments')
                and not any(v.get('status')=='sending' for v in project['ledger'].values())):
            return index,dict(scene_id=row['id'],number=index+1,sha256=sha,clip=row['clip'])
        if updated and not listening:
            return index, updated
    return None


def matches_clip(folder, row):
    path = safe_path(folder/row["clip"],folder)
    return path.is_file() and digest(path) == row["sha256"]
