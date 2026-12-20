"""Read-only Studio v3 projection. No provider sync, credential decode or state mutation."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select
from sqlalchemy.orm import load_only

from newsflow.db.models import (
    ContentDraft,
    ImagePost,
    IntelligenceRun,
    ProductionSchedule,
    PublishDraft,
    PublishSchedule,
    RenderJob,
    VideoProject,
    WorkspaceRemoval,
)
from newsflow.studio.project_publications import visible_projects
from newsflow.studio.video_covers import card
from newsflow.publishing.service import PublishingError, PublishingService

router = APIRouter()
ACTIVE = {"running", "queued", "submitting", "waiting", "in_progress", "downloading", "composing"}
COMPLETE = {"success", "completed", "ready"}


def _iso(value):
    return value.isoformat() if isinstance(value, datetime) else str(value or "")


def _project(identifier, title, kind, status, at, href, *, thumb=None, media=None, review="review_required"):
    return {
        "id": identifier,
        "title": str(title)[:150],
        "kind": kind,
        "technicalStatus": status,
        "contentReviewStatus": review,
        "publishApprovalStatus": "separate_approval_required",
        "updatedAt": _iso(at),
        "href": href,
        "thumbnailUrl": thumb,
        "mediaUrl": media,
        "sourceLabel": "저장된 로컬 제작 자료",
    }


@router.get("/api/studio/publications/{receipt_id}/thumbnail")
def published_export_thumbnail(request: Request, receipt_id: str):
    import re
    from base64 import b64decode
    from fastapi.responses import Response
    from newsflow.db.models import AppSetting
    from newsflow.meta.models import MetaPublication
    from newsflow.meta.export_preview import preview_key
    from newsflow.meta.vault import local_owner
    if not re.fullmatch(r'[a-f0-9]{32}', receipt_id):
        raise HTTPException(404)
    with request.app.state.sessions() as db:
        row = db.get(MetaPublication, receipt_id)
        if (not row or row.owner != local_owner() or row.state != 'published'
                or row.media_kind != 'video' or not row.content_id.startswith('export:')):
            raise HTTPException(404)
        poster = db.get(AppSetting, preview_key(row.owner, row.media_sha256))
        if not poster:
            raise HTTPException(404)
        image = b64decode(poster.value, validate=True)
    return Response(image, media_type='image/png', headers={'Cache-Control': 'private, max-age=300'})


@router.get("/api/studio/active-production-ids")
def active_production_ids(request: Request):
    from newsflow.studio.activity import active_run_ids
    with request.app.state.sessions() as db:
        return active_run_ids(db)


@router.get("/api/studio/workspace")
def workspace(request: Request):
    return workspace_view(request, include_feed_images=True, include_exports=True)


def workspace_view(request: Request, *, include_library_hidden=False, project_ids=None, include_feed_images=False, include_exports=False, projects_only=False):
    """Active workspace by default; retained sources only for internal history projections."""
    import os

    state = request.app.state
    from newsflow.creation.image_content import content_drafts
    projects = []
    now = datetime.now(UTC)
    with state.sessions() as session:
        removed = set(session.scalars(select(WorkspaceRemoval.key)))
        renders = list(
            session.execute(
                select(RenderJob, VideoProject, ContentDraft)
                .options(load_only(VideoProject.id, VideoProject.title),
                         load_only(ContentDraft.id, ContentDraft.sources, ContentDraft.review_status))
                .join(VideoProject, RenderJob.project_id == VideoProject.id)
                .join(ContentDraft, VideoProject.draft_id == ContentDraft.id)
                .order_by(RenderJob.id.desc())
            )
        )
        images = list(
            session.scalars(
                content_drafts(select(IntelligenceRun)
                .options(load_only(IntelligenceRun.id, IntelligenceRun.status, IntelligenceRun.result, IntelligenceRun.created_at))
                .where(IntelligenceRun.kind == "image_draft"),state.config.data_dir)
                .order_by(IntelligenceRun.id.desc())
            )
        )
        for job, project, draft in renders:
            if f"video:{job.id}" in removed:
                continue
            status = job.status
            media = thumb = None
            if status == "success":
                try:
                    path = PublishingService(state.sessions, state.video.outputs).media_path(job)
                except (PublishingError, OSError, ValueError):
                    path = None
                if path is not None:
                    media = f"/video/jobs/{job.id}/file"
                    thumb = card(job, path, f"/video/jobs/{job.id}/thumbnail")
                else:
                    status = "missing"
            projects.append(
                _project(
                    f"news:{job.id}",
                    project.title,
                    "trend" if (draft.sources or {}).get('origin') == 'original_trend_story' else "news",
                    status,
                    job.finished_at or job.created_at,
                    f"/video?job_id={job.id}",
                    media=media,
                    thumb=thumb,
                    review=draft.review_status,
                )
            )
            projects[-1]["draftId"] = draft.id
        outputs = list(
            session.scalars(
                select(IntelligenceRun)
                .where(IntelligenceRun.kind == "feed_image")
                .options(load_only(IntelligenceRun.id, IntelligenceRun.options, IntelligenceRun.status,
                                   IntelligenceRun.created_at, IntelligenceRun.finished_at))
                .order_by(IntelligenceRun.id.desc())
            )
        )
        latest_outputs = {}
        for output in outputs:
            if output.options.get("style") == "studio" and type(output.options.get("draft_id")) is int:
                latest_outputs.setdefault(output.options["draft_id"], output)
        image_titles = {row.id: str((row.result or {}).get('prompt', '')).partition('\n')[0] for row in images}
        for image in images:
            output = latest_outputs.get(image.id)
            status = output.status if output else image.status
            url = None
            if output is not None and output.status == "success":
                try:
                    state.image_generation.path(output.id)
                    url = f"/image-studio/{image.id}/file"
                except (PublishingError, ValueError, OSError):
                    status = "missing"
            projects.append(
                _project(
                    f"image:{image.id}",
                    image.result.get("prompt", "이미지 초안"),
                    "image",
                    status,
                    (output.finished_at or output.created_at) if output else image.created_at,
                    f"/image-studio?draft_id={image.id}",
                    thumb=url,
                    media=url,
                )
            )
        from newsflow.creation.feed_visibility import hidden_items, feed_identity
        hidden_feeds = hidden_items(session) if not include_library_hidden else set()
        for post in session.scalars(select(ImagePost).order_by(ImagePost.id.desc()).limit(100)):
            if feed_identity(post) in hidden_feeds:continue
            media = None
            status = "success"
            try:
                state.image_posts.path(post.id)
                media = f"/image-posts/{post.id}/file"
            except (PublishingError, ValueError, OSError):
                status = "missing"
            projects.append(
                _project(
                    f"post:{post.id}",
                    post.title,
                    "image",
                    status,
                    post.created_at,
                    f"/image-posts?post_id={post.id}",
                    thumb=media,
                    media=media,
                )
            )
        from newsflow.studio.read_models import publication_records
        published = publication_records(session)
        if not projects_only:
            schedules = [
                {"title": x.name, "at": _iso(x.next_run_at), "href": "/schedules"}
                for x in session.scalars(
                    select(ProductionSchedule)
                    .where(ProductionSchedule.status == "active", ProductionSchedule.next_run_at >= now)
                    .order_by(ProductionSchedule.next_run_at)
                    .limit(5)
                )
            ]
            schedules += [
                {"title": "게시 예약 #" + str(x.id), "at": _iso(x.due_at), "href": "/publishing/calendar"}
                for x in session.scalars(
                    select(PublishSchedule)
                    .where(PublishSchedule.status == "active", PublishSchedule.due_at >= now)
                    .order_by(PublishSchedule.due_at)
                    .limit(5)
                )
            ]
            from newsflow.studio.read_models import available_drafts
            publish_count = session.scalar(select(func.count()).select_from(available_drafts().subquery())) or 0
            from newsflow.studio.activity import active_productions
            workflows = active_productions(session)
            published_total = len(published)
    if include_feed_images and getattr(state, 'top_three_feeds', None) is not None:
        from newsflow.studio.feed_library import images as feed_images
        for image in feed_images(state.top_three_feeds):
            entry = _project(image['id'], image['title'], 'image', image['technicalStatus'],
                image['updatedAt'], image['href'], thumb=image['thumbnailUrl'], media=image['mediaUrl'])
            entry['sourceLabel'] = image['sourceLabel']
            projects.append(entry)
    for job in state.character.listing():
        source_id = job.get('image_draft_id')
        if source_id is not None:
            if type(source_id) is not int or not job.get('direct_video'):
                continue
            identifier = job['id']
            clips = job.get('scenes', [])
            if job['state'] == 'completed':
                url = f'/character/{identifier}/file'
                name = 'final.mp4'
            elif len(clips) == 1 and clips[0]['state'] == 'downloaded' and job['state'] == 'clips_review':
                pos = clips[0]['position']
                url = f'/character/{identifier}/clips/{pos}'
                name = clips[0].get('file', '')
            else:
                continue
            from pathlib import Path
            if not name or Path(name).name != name:
                continue
            path = state.character.folder(identifier) / name
            if path.is_symlink() or not path.is_file():
                continue
            item = _project('character:'+identifier, image_titles.get(source_id) or job['topic'],
                'image_video', 'completed', job['created_at'],
                f'/studio/images?draft_id={source_id}&motion={identifier}',
                thumb=card(job, path, f'/api/studio/characters/{identifier}/reference'), media=url)
            item['sourceLabel'] = '이미지로 만든 영상'
            projects.append(item)
            continue
        status = job["state"]
        url = None
        if status == "completed":
            try:
                path = state.character.folder(job["id"]) / "final.mp4"
                if (
                    path.is_symlink()
                    or not path.is_file()
                    or sha256(path.read_bytes()).hexdigest() != job["output"]["sha256"]
                ):
                    status = "missing"
                else:
                    url = f"/character/{job['id']}/file"
            except (OSError, KeyError, ValueError):
                status = "missing"
        if not include_library_hidden and url is None:
            continue  # Drafts/clips stay in character work history, not finished content.
        projects.append(
            _project(
                "character:" + job["id"],
                job.get("topic", "캐릭터 쇼츠"),
                "character",
                status,
                job.get("created_at"),
                "/character?job_id=" + job["id"],
                thumb=card(job, path) if url else None,
                media=url,
            )
        )
    if include_feed_images and getattr(state, "character_studio", None) is not None:
        from newsflow.studio.character_library import completed_movies
        hidden = {k.removeprefix("library:") for k in removed if k.startswith("library:")}
        projects.extend(completed_movies(state.character_studio, getattr(state, "image_studio", None), hidden))
    if not include_library_hidden:
        projects = [item for item in projects if "library:" + item["id"] not in removed]
    if project_ids is not None:
        projects = [item for item in projects if item["id"] in project_ids]
    projects.sort(key=lambda x: x["updatedAt"], reverse=True)
    synthetic = getattr(state, "studio_synthetic", False)
    if synthetic:
        # Design illustration only; never used as a real production media fallback.
        for i, item in enumerate(projects):
            item["thumbnailUrl"] = "/studio/assets/design-art-" + str([2, 0, 3, 10][i % 4]) + ".webp"
            item["sourceLabel"] = "개발용 합성 프로젝트의 설계 일러스트"
    if projects_only:
        return {"projects": visible_projects(projects, published, removed, include_exports)[:100]}
    completed = sum(p["technicalStatus"] in COMPLETE for p in projects)
    children = {p['child'] for p in workflows if p['child']}
    entries = [p for p in projects if p['id'] not in children] + workflows
    running_items = [p for p in entries if p['technicalStatus'] in ACTIVE]
    running = len(running_items)
    kst = now + timedelta(hours=9)
    today = []
    for p in entries:
        try:
            at = datetime.fromisoformat(p["updatedAt"])
            at = at.replace(tzinfo=UTC) if at.tzinfo is None else at
            if (at.astimezone(UTC) + timedelta(hours=9)).date() == kst.date():
                today.append(p)
        except (ValueError, TypeError):
            pass
    daily = {k: 0 for k in ["done", "running", "waiting", "failed", "unknown"]}
    for p in today:
        status = p["technicalStatus"]
        key = (
            "done"
            if status in COMPLETE
            else "running"
            if status in ACTIVE
            else "failed"
            if status == "failed"
            else "unknown"
            if status == "unknown"
            else "waiting"
        )
        daily[key] += 1
    daily["total"] = len(today)
    daily["items"] = [{"id": p["id"], "title": p["title"], "kind": p["kind"],
                       "technicalStatus": p["technicalStatus"], "updatedAt": p["updatedAt"]}
                      for p in today]
    providers = [
        ("openai", "OpenAI", getattr(state, "ai_keys", None)),
        ("claude", "Claude", getattr(state, "api_keys", {}).get("claude_api")),
        ("elevenlabs", "ElevenLabs", None),
        ("higgsfield", "Higgsfield", getattr(getattr(state, "video_ai", None), "keys", None)),
    ]
    services = []
    for identifier, label, store in providers:
        configured = False
        if store is not None:
            configured = bool(store.status().get("configured"))  # metadata only; never key()
        if identifier == "elevenlabs":
            p = state.config.data_dir / "tts-elevenlabs-key.dpapi"
            configured = (p.is_file() and not p.is_symlink()) or bool(
                os.environ.get("NEWSFLOW_ELEVENLABS_KEY", "")
            )
        from newsflow.intelligence.provider_connections import SCOPES, connections
        checks = {scope: connections(state).status(identifier,scope) for scope in SCOPES[identifier]}
        verified = any(check['verified'] for check in checks.values())
        services.append(
            {
                "id": identifier,
                "label": label,
                "configured": configured,
                "verified": verified,
                "checks": checks,
                "href": "/settings",
            }
        )
    return {
        "schemaVersion": 1,
        "capabilities": {"legacyAvailable": True, "workspaceReadOnly": True},
        "dataOrigin": "development-fixtures" if synthetic else "local-workspace",
        "projects": visible_projects(projects, published, removed, include_exports)[:100],
        "activeProductions": sorted(p["id"].partition(":")[2] for p in workflows),
        "runningItems": [{k:p[k] for k in ("id","title","href","kind")} for p in running_items],
        "stats": {
            "running": running,
            "ready": completed,
            "publishDrafts": publish_count,
            "published": published_total,
            "total": len(projects),
        },
        "today": daily,
        "services": services,
        "upcoming": sorted(schedules, key=lambda x: x["at"])[:5],
        "upcomingStatus": "connected",
        "activity": [
            {
                "title": p["title"]
                + " · "
                + ("결과 불명" if p["technicalStatus"] == "unknown" else "작업 기록"),
                "at": p["updatedAt"],
                "href": p["href"],
            }
            for p in projects[:5]
        ],
    }


def mount_studio(app):
    """Optional static build in source development. Existing routes stay available."""
    from newsflow.studio.read_models import router as module_router

    app.include_router(router)
    app.include_router(module_router)
    from .video_cover_routes import router as covers_router
    app.include_router(covers_router)
    from newsflow.studio.resources import studio_dist_root

    dist = studio_dist_root()
    if not (dist / "index.html").is_file():
        return
    app.mount(
        "/studio/assets", StaticFiles(directory=dist / "assets", follow_symlink=False), name="studio-assets"
    )

    @app.get("/studio/", include_in_schema=False)
    @app.get("/studio/dashboard", include_in_schema=False)
    @app.get("/studio/create", include_in_schema=False)
    @app.get("/studio/news", include_in_schema=False)
    @app.get("/studio/shorts", include_in_schema=False)
    @app.get("/studio/characters", include_in_schema=False)
    @app.get("/studio/images", include_in_schema=False)
    @app.get("/studio/automation", include_in_schema=False)
    @app.get("/studio/library", include_in_schema=False)
    @app.get("/studio/publishing", include_in_schema=False)
    @app.get("/studio/analytics", include_in_schema=False)
    @app.get("/studio/settings", include_in_schema=False)
    @app.get("/studio/onboarding", include_in_schema=False)
    def studio_shell():
        return FileResponse(dist / "index.html", media_type="text/html")

    @app.get("/studio/{page_path:path}", include_in_schema=False)
    def studio_subpage(page_path: str):
        # All feature aliases use the same React router, never an HTML iframe.
        if page_path.split("/", 1)[0] not in {
            "news",
            "create",
            "shorts",
            "characters",
            "images",
            "automation",
            "library",
            "publishing",
            "analytics",
            "settings",
            "onboarding",
        }:
            raise HTTPException(404)
        return FileResponse(dist / "index.html", media_type="text/html")
