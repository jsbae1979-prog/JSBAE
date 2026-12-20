"""Production runs visible before the final render exists."""
from sqlalchemy import select
from newsflow.db.models import AIVideoPlan, ContentDraft, ProductionSchedule, ScheduledRun

ACTIVE_RUN = ('queued', 'dispatching', 'running')
STUDIOS = {
    'trend_shorts': ('trend', '/studio/create/trend'),
    'news_shorts': ('news', '/studio/create/news'),
    'news_images': ('image', '/studio/create/image'),
    'character_shorts': ('character', '/studio/create/character'),
}

def workflow(options):
    options = options or {}
    flow = options.get('content_workflow') or options.get('character_workflow') or {}
    return flow, flow.get('mode') or (options.get('character_authorization') or {}).get('mode')


def active_run_ids(session):
    modes = tuple(STUDIOS)
    options = ScheduledRun.options
    from sqlalchemy import func
    mode = func.coalesce(
        func.nullif(func.json_extract(options, '$.content_workflow.mode'), ''),
        func.nullif(func.json_extract(options, '$.character_workflow.mode'), ''),
        func.json_extract(options, '$.character_authorization.mode'),
    )
    return list(session.scalars(select(ScheduledRun.id)
        .join(ProductionSchedule, ProductionSchedule.id == ScheduledRun.schedule_id)
        .where(ScheduledRun.status.in_(ACTIVE_RUN), mode.in_(modes)).order_by(ScheduledRun.id)))


def active_productions(session):
    items = []
    for row, title in session.execute(select(ScheduledRun, ProductionSchedule.name)
            .join(ProductionSchedule, ProductionSchedule.id == ScheduledRun.schedule_id)
            .where(ScheduledRun.status.in_(ACTIVE_RUN)).order_by(ScheduledRun.created_at.desc())):
        flow, mode = workflow(row.options)
        if mode not in STUDIOS:
            continue
        kind, href = STUDIOS[mode]
        arts = flow.get('artifacts', {})
        draft_id = (arts.get('script') or {}).get('draft_id')
        draft = session.get(ContentDraft, draft_id) if type(draft_id) is int else None
        if draft:
            title = (draft.content or {}).get('title') or title
        plan_id = (arts.get('video') or {}).get('plan_id')
        plan = session.get(AIVideoPlan, plan_id) if type(plan_id) is int else None
        child = ('news:'+str(plan.render_job_id)) if plan and plan.render_job_id else None
        if mode == 'character_shorts' and (job := (arts.get('create') or {}).get('job_id')):
            child = 'character:'+job
        items.append(dict(id='production:'+row.id, title=title, kind=kind, technicalStatus='running',
                          updatedAt=row.updated_at.isoformat(), href=href, child=child))
    return items
