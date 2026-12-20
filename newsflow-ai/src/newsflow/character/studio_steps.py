"""Durable, version-bound checkpoints. No dispatch or retry logic lives here."""
import hashlib
import json


def await_step(project, kind, index, *, identity, asset=None):
    mode = project.get("brief",{}).get("review_mode")
    if mode != "manual" and not (mode == "image" and index == 0 and kind == "image"):
        return False
    row = project["scenes"][index] if index is not None else {}
    stamp = [project["id"], project["generation"], kind, row.get("id"), row.get("attempt"), asset, identity]
    token = hashlib.sha256(json.dumps(stamp, sort_keys=True).encode()).hexdigest()
    if token in project.get("approved_steps", []):
        return False
    message = {"image":"촬영할 시작 화면을 확인해 주세요. 영상 요청 전입니다.",
               "draft":"시안을 확인해 주세요. 본편 확정 전입니다.",
               "editing":"모든 촬영분을 확인한 뒤 합성하세요."}[kind]
    project.update(status="paused", message=message, approval_step={
        "kind":kind,"token":token,"scene_id":row.get("id"),
        "preview_url":"/image-studio/assets/"+asset if asset else None})
    return True


def approve_step(project, data):
    step = project.get("approval_step")
    if (not step or project["status"] != "paused" or data.get("step_token") != step["token"]
            or data.get("expected_updated_at") != project.get("updated_at")):
        return False
    project.setdefault("approved_steps", []).append(step["token"])
    del project["approval_step"]
    return True


def workflow_view(p, sessions, detail):
    brief = p["brief"]
    cast = {}
    for person in (p.get("plan") or {}).get("cast", []):
        key = person.get("library_id") or p.get("saved_cast",{}).get(person.get("id"))
        if key:
            cast[key] = (person.get("role") or "")[:100]
    return dict(audience=audience(sessions,p.get("output_sha256")) if detail and p.get("status")=="complete" else [],
                review_mode=brief.get("review_mode"), approval_step=p.get("approval_step"),
                series_name=brief.get("series_name",""), series_cast=cast, visual_style=brief.get("style"),
                run_started_at=(p.get("approval") or {}).get("at"),
                audio_timing=(p.get("edit") or {}).get("audio_timing") if detail else None)

def audience(sessions, sha):
    """Show the latest provider window per post. Never add overlapping windows or demo numbers."""
    if not sessions or not sha:
        return []
    from sqlalchemy import select
    from sqlalchemy.exc import SQLAlchemyError
    from newsflow.db.models import PublishJob, PublishDraft, SocialMetric as M
    query = (select(M).join(PublishJob, M.job_id == PublishJob.id)
             .join(PublishDraft, PublishDraft.id == PublishJob.draft_id)
             .where(PublishDraft.media_sha256 == sha, M.synthetic.is_(False))
             .order_by(M.fetched_at.desc(), M.id.desc()).limit(250))
    windows = {}
    try:
        with sessions() as db:
            for m in db.scalars(query):
                window = (m.period_start,m.period_end,m.period_basis)
                post = windows.setdefault(m.job_id,dict(platform=m.platform,window=window,values={}))
                if post["window"] == window and m.metric in METRICS:
                    post["values"].setdefault(METRICS[m.metric], m.value)
        return [w for w in windows.values() if w["values"]]
    except (SQLAlchemyError, AttributeError, TypeError):
        return []


METRICS = {"views":"조회","view_count":"조회","total_video_views":"조회","likes":"좋아요",
           "like_count":"좋아요","shares":"공유","share_count":"공유","subscribersGained":"구독 증가",
           "averageViewDuration":"평균 시청(초)","averageViewPercentage":"평균 시청률(%)",
           "dropoff_seconds":"이탈(초)"}


def feedback(values):
    """Send editorial hints only. Keep raw counts, window and platform local."""
    import math
    def val(name):
        try:
            n = float(values.get(name))
            return n if math.isfinite(n) and n >= 0 else None
        except (TypeError,ValueError,OverflowError):
            return None
    hints = []
    drop = val("이탈(초)")
    if drop is not None:
        hints.append(f"전편 {drop:g}초 부근 이탈 참고. 해당 시점 전후 사건의 원인과 결과를 선명하게.")
    retention = val("평균 시청률(%)")
    if retention is not None and retention < 50:
        hints.append("전편 초반에 비해 시청 분량이 짧음. 도입 설명을 줄이고 사건을 앞당길 것.")
    elif val("평균 시청(초)") is not None:
        hints.append(f"전편 평균 시청 {val('평균 시청(초)'):g}초 참고. 핵심 갈등을 그 전에 보여 줄 것.")
    if val("조회") and (val("공유") or val("좋아요") or val("구독 증가")):
        hints.append("이전 시청자 반응 참고. 공유하고 싶은 반전과 기억할 만한 인물 행동을 새롭게 설계.")
    return " ".join(hints)
