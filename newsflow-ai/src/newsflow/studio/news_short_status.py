"""Read the most recently started video attempt for a selected news script."""
from sqlalchemy import select

from newsflow.db.models import AIVideoPlan, AIVideoScene, RenderJob, VideoProject, WorkspaceRemoval


def current_short(session, draft_id):
    plan = session.scalar(select(AIVideoPlan).where(AIVideoPlan.draft_id == draft_id)
                          .order_by(AIVideoPlan.id.desc()).limit(1))
    job = session.scalar(select(RenderJob).join(VideoProject, VideoProject.id == RenderJob.project_id)
                         .where(VideoProject.draft_id == draft_id, VideoProject.ai_plan_id.is_(None))
                         .order_by(RenderJob.created_at.desc(), RenderJob.id.desc()).limit(1))
    result = {"draftId": draft_id, "plan": None, "scenes": [], "render": None, "mediaUrl": None}
    if plan and (not job or plan.created_at >= job.created_at):
        # Only accept a render belonging to this same plan, even during the interval
        # between creating its project and recording render_job_id on the plan.
        query = (select(RenderJob).join(VideoProject, VideoProject.id == RenderJob.project_id)
                             .where(VideoProject.ai_plan_id == plan.id, VideoProject.draft_id == draft_id)
                             .order_by(RenderJob.id.desc()))
        if plan.render_job_id:
            query = query.where(RenderJob.id == plan.render_job_id)
        elif plan.approved_at:
            query = query.where(RenderJob.created_at >= plan.approved_at)
        job = session.scalar(query.limit(1)) if plan.render_job_id or plan.approved_at else None
        status = plan.status
        if job and status in ("composing", "composed", "compose_failed"):
            status = {"success": "composed", "failed": "compose_failed"}.get(job.status, status)
        result["plan"] = {"id": plan.id, "draft_id": draft_id, "revision": plan.revision, "status": status,
                          "render_job_id": job.id if job else None}
        columns = (AIVideoScene.id, AIVideoScene.position, AIVideoScene.source, AIVideoScene.model_path, AIVideoScene.status)
        result["scenes"] = [dict(row) for row in session.execute(select(*columns).where(
            AIVideoScene.plan_id == plan.id).order_by(AIVideoScene.position)).mappings()]
    if job:
        result["render"] = {"id": job.id, "status": job.status, "progress": job.progress}
        if (job.status == "success" and job.output_name
                and (not result["plan"] or result["plan"]["status"] == "composed")
                and not any(session.get(WorkspaceRemoval, key) for key in
                            (f"library:news:{job.id}", f"news:{job.id}"))):
            result["mediaUrl"] = f"/video/jobs/{job.id}/file"
    return result
