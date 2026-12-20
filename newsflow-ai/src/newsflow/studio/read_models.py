"""Allowlisted, read-only view models. Commands retain original FastAPI form contracts."""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy import select

from newsflow.db import models as m
from newsflow.publishing.service import PublishingError

router = APIRouter()
Module = Literal[
    "news",
    "shorts",
    "characters",
    "images",
    "automation",
    "library",
    "publishing",
    "analytics",
    "settings",
    "onboarding",
]
# Explicit column lists: never serialize ORM __dict__, credential references or provider payloads.
SPECS = {
    "news": [
        ("articles", "NewsArticle", "id title url publisher summary category published_at collected_at"),
        ("sources", "NewsSource", "id name url enabled"),
        ("analyses", "IntelligenceRun", "id kind provider status created_at"),
    ],
    "shorts": [
        (
            "drafts",
            "ContentDraft",
            "id run_id duration content sources revision review_status review_notes updated_at",
        ),
        (
            "plans",
            "AIVideoPlan",
            "id draft_id duration status revision currency confirmed_at reviewed_at approved_at render_job_id message",
        ),
        (
            "scenes",
            "AIVideoScene",
            "id plan_id position start_ms end_ms narration caption source material prompt model_path clip_seconds estimated_cost status error_code",
        ),
        ("renders", "RenderJob", "id project_id status progress message created_at"),
    ],
    "images": [
        ("drafts", "IntelligenceRun", "id kind provider status created_at"),
        ("posts", "ImagePost", "id article_id title caption sources ai_disclosure created_at"),
        ("articles", "NewsArticle", "id title publisher category"),
        ("deliveries", "ImagePostDelivery", "id post_id account_id status created_at"),
    ],
    "automation": [
        (
            "schedules",
            "ProductionSchedule",
            "id name kind local_time weekdays once_date status revision next_run_at",
        ),
        ("runs", "ScheduledRun", "id schedule_id status revision message created_at"),
        ("jobs", "AutopilotJob", "id status revision message created_at"),
    ],
    "publishing": [
        (
            "drafts",
            "PublishDraft",
            "id render_job_id platform title description hashtags account_id sources content_reviewed copyright_confirmed sources_confirmed ai_disclosure revision state",
        ),
        ("accounts", "PlatformAccount", "id platform label status account_type api_ready"),
        ("jobs", "PublishJob", "id draft_id status message platform created_at"),
        ("calendar", "PublishSchedule", "id due_at status revision"),
    ],
    "analytics": [
        ("metrics", "SocialMetric", "id job_id account_id platform metric value unit period_start period_end synthetic fetched_at"),
        (
            "usage",
            "AIUsage",
            "id provider model kind status prompt_tokens completion_tokens total_tokens elapsed_ms created_at",
        ),
        (
            "requests",
            "APIRequestReservation",
            "id provider kind model status reserved_usd estimated_usd created_at",
        ),
    ],
    "library": [("removed", "WorkspaceRemoval", "key created_at")],
    "settings": [
        (
            "models",
            "VideoAIModel",
            "id provider path label price_per_second durations resolution confirmed_at",
        ),
        ("sources", "NewsSource", "id name url enabled"),
    ],
    "onboarding": [],
    "characters": [],
}
SETTINGS = {
    "creation_image_defaults",
    "creation_character_defaults",
    "creation_news_video_model",
    "easy_setup",
    "production_selection",
    "production_preferences",
    "ai_provider",
    "ai_model",
    "tts_provider",
    "tts_voice_id",
    "tts_model",
    "voice",
    "duration",
    "require_script_review",
}


def value(v):
    if isinstance(v, datetime):
        return v.isoformat()
    return v


def rows(session, model_name, columns, *, limit=100, reservations_only=False):
    model = getattr(m, model_name)
    names = columns.split()
    query = select(*(getattr(model, key) for key in names))
    if reservations_only and model_name in {"ProductionSchedule", "ScheduledRun"}:
        from newsflow.scheduler.service import user_reservation
        if model_name == "ScheduledRun":
            query = query.join(m.ProductionSchedule, model.schedule_id == m.ProductionSchedule.id)
        else:
            query = query.where(model.status != "removed")
        query = query.where(user_reservation())
    if model_name == "IntelligenceRun":
        query = query.where(
            model.kind.in_(["analysis", "curation"] if columns.startswith("id kind") else ["image_draft"])
        )
    if model_name == "NewsArticle":
        query = query.outerjoin(m.NewsListState, m.NewsListState.article_id == model.id).where(
            m.NewsListState.hidden.is_not(True)
        )
    if model_name == "WorkspaceRemoval":
        query = query.where(~model.key.startswith("library:"))
        query = query.where(model.detail["state"].as_string().is_(None) | (model.detail["state"].as_string()!="purged"))
    if model_name == "ScheduledRun":
        query = query.where(model.options['history_hidden'].as_boolean().is_not(True))
    order = getattr(model, "created_at", getattr(model, "id", getattr(model, "key", None)))
    if order is not None:
        query = query.order_by(order.desc())
        if hasattr(model, "id"): query = query.order_by(model.id.desc())
    if limit is not None: query = query.limit(limit)
    result = [dict(zip(names, map(value, row))) for row in session.execute(query)]
    if model_name == "PlatformAccount":
        from newsflow.oauth.youtube import youtube_grant_expired
        channel_fields = ("channel", "channel_title", "channel_handle")
        keys = [f"youtube.{field}.{row['id']}" for row in result if "label" in row and row.get("platform") == "youtube"
                for field in channel_fields]
        settings = dict(session.execute(select(m.AppSetting.key,m.AppSetting.value).where(
            m.AppSetting.key.in_(keys))).all()) if keys else {}
        for account in result:
            if account.get("platform") == "youtube" and "label" in account:
                for field in channel_fields:
                    account["channel_id" if field == "channel" else field] = settings.get(f"youtube.{field}.{account['id']}")
            if account.get("platform") == "youtube" and account.get("api_ready") and youtube_grant_expired(
                session, session.get(m.OAuthConnection, account["id"])
            ):
                account.update(status="not_connected", api_ready=False)
    return result


def published_content(session):
    """Stored successful publication plus its remote receipt; never query providers."""
    projects, jobs = {}, {}
    for job, draft in session.execute(select(m.PublishJob, m.PublishDraft).join(
            m.PublishDraft, m.PublishDraft.id == m.PublishJob.draft_id).where(
            m.PublishJob.status.in_({'uploaded', 'ig_published', 'ig_published_no_link'}))):
        youtube = job.platform == 'youtube' and job.status == 'uploaded'
        instagram = job.platform == 'instagram' and job.status in {'ig_published', 'ig_published_no_link'}
        if not youtube and not instagram:
            continue
        kind = 'youtube_upload_result' if youtube else 'instagram_state'
        receipt = next((row.payload for row in session.scalars(select(m.PublishEvidence).where(
            m.PublishEvidence.draft_id == draft.id, m.PublishEvidence.kind == kind)
            .order_by(m.PublishEvidence.id.desc()))
            if isinstance(row.payload, dict) and row.payload.get('job_id') == job.id), {})
        remote = receipt.get('video_id' if youtube else 'media_id')
        account_id = receipt.get('account_id')
        account = session.get(m.PlatformAccount, account_id) if type(account_id) is int and 0 < account_id <= 9223372036854775807 else None
        if (receipt.get('synthetic') is True or receipt.get('status') != job.status
                or account is None or account.platform != job.platform
                or not isinstance(remote, str)
                or not re.fullmatch(r'[A-Za-z0-9_-]{11}' if youtube else r'[1-9][0-9]{0,39}', remote)):
            continue
        publication = {'platform': job.platform, 'accountId': account_id,
                       'jobId': job.id, 'status': job.status}
        projects.setdefault(f'news:{draft.render_job_id}', []).append(publication)
        jobs[job.id] = {**publication, 'remoteId': remote}
    for delivery in session.scalars(select(m.ImagePostDelivery).where(
            m.ImagePostDelivery.status.in_({'published', 'published_no_link'}))):
        detail = delivery.detail if isinstance(delivery.detail, dict) else {}
        remote = detail.get('media_id')
        account = session.get(m.PlatformAccount, delivery.account_id)
        if (detail.get('synthetic') is True or not account or account.platform != 'instagram'
                or not isinstance(remote, str) or not re.fullmatch(r'[1-9][0-9]{0,39}', remote)):
            continue
        projects.setdefault(f'post:{delivery.post_id}', []).append({
            'platform': 'instagram', 'accountId': delivery.account_id,
            'deliveryId': delivery.id, 'status': delivery.status})
    return projects, jobs


def available_drafts():
    from sqlalchemy import String, cast, exists, literal
    job = cast(m.PublishDraft.render_job_id, String)
    hidden = exists(select(m.WorkspaceRemoval.key).where(
        m.WorkspaceRemoval.key.in_([literal('library:news:') + job, literal('video:') + job])))
    return select(m.PublishDraft).join(m.RenderJob, m.PublishDraft.render_job_id == m.RenderJob.id).where(
        m.RenderJob.status == 'success', ~hidden)


def publication_records(session):
    """The dashboard count and its drill-down use the same confirmed receipts."""
    import sys
    from newsflow.meta.models import MetaPublication
    from newsflow.meta.permalinks import receipt_links
    from newsflow.meta.vault import local_owner
    records = []
    if sys.platform == 'win32':
        published = session.scalars(select(MetaPublication).where(
            MetaPublication.owner == local_owner(), MetaPublication.state == 'published')).all()
        links = receipt_links(session, [row.id for row in published if row.platform == 'instagram'])
        from newsflow.meta.export_preview import preview_key
        keys = {preview_key(row.owner, row.media_sha256) for row in published
                if row.content_id.startswith('export:') and row.media_kind == 'video'}
        posters = set(session.scalars(select(m.AppSetting.key).where(m.AppSetting.key.in_(keys)))) if keys else set()
        for row in published:
            records.append({'projectId':row.content_id, 'platform':row.platform, 'remoteId':row.remote_id,
                            'mediaKind':row.media_kind,
                            **({'thumbnailUrl':f'/api/studio/publications/{row.id}/thumbnail'}
                               if preview_key(row.owner, row.media_sha256) in posters else {}),
                            'permalink':links.get(row.id),
                            'title':(row.caption or '').strip().split('\n')[0] or row.content_id,
                            'at':value(row.published_at or row.updated_at), 'account':row.target_id})
    for job in session.scalars(select(m.IntelligenceRun).where(m.IntelligenceRun.kind=="image_video_publish",
            m.IntelligenceRun.provider=="youtube",m.IntelligenceRun.status=="published")):
        receipt=job.result or {}
        if receipt.get("remoteId"):
            records.append({"projectId":job.options["project"],"platform":"youtube","remoteId":receipt["remoteId"],
                            "title":job.options["copy"]["title"],"at":value(job.finished_at),"account":job.options["identity"]})
    for job in session.scalars(select(m.IntelligenceRun).where(m.IntelligenceRun.kind=="tiktok_direct_post",
            m.IntelligenceRun.status=="published")):
        records.append({"projectId":job.options["project"],"platform":"tiktok","remoteId":job.result.get("remoteId"),
                        "title":job.options["caption"].splitlines()[0],"at":value(job.finished_at),
                        "account":job.result.get("username"),"permalink":job.result.get("url")})
    projects, uploads = published_content(session)
    for project_id, entries in projects.items():
        for entry in entries:
            if 'jobId' in entry:
                job = session.get(m.PublishJob,entry['jobId'])
                draft = session.get(m.PublishDraft,job.draft_id)
                remote, title, at = uploads[job.id]['remoteId'], draft.title, job.finished_at or job.created_at
            else:
                delivery = session.get(m.ImagePostDelivery,entry['deliveryId'])
                post = session.get(m.ImagePost,delivery.post_id)
                remote, title, at = delivery.detail['media_id'], post.title if post else project_id, delivery.created_at
            if any(r['platform'] == entry['platform'] and r['remoteId'] == remote for r in records):
                continue
            account = session.get(m.PlatformAccount,entry['accountId'])
            records.append({'projectId':project_id,'platform':entry['platform'],'remoteId':remote,
                            'title':title,'at':value(at),'account':account.label})
    return sorted(records,key=lambda row:row['at'],reverse=True)


def image_rows(state, session):
    from sqlalchemy import String
    from newsflow.creation.image_content import content_drafts
    outputs = {}
    for row in session.scalars(
        select(m.IntelligenceRun)
        .where(m.IntelligenceRun.kind == "feed_image")
        .order_by(m.IntelligenceRun.id.desc())
    ):
        if row.options.get("style") == "studio" and type(row.options.get("draft_id")) is int:
            outputs.setdefault(row.options["draft_id"], row)
    result = []
    for row in session.scalars(
        content_drafts(select(m.IntelligenceRun)
        .where(m.IntelligenceRun.kind == "image_draft"),state.config.data_dir)
        .where(~select(m.WorkspaceRemoval.key).where(
            m.WorkspaceRemoval.key == 'library:image:' + m.IntelligenceRun.id.cast(String)
        ).exists())
        .order_by(m.IntelligenceRun.id.desc())
        .limit(100)
    ):
        output = outputs.get(row.id)
        item = {
            "id": row.id,
            "title": row.result.get("prompt", "이미지 초안"),
            "prompt": row.result.get("prompt", ""),
            "selection": {
                k: v
                for k, v in row.options.get("selection", {}).items()
                if k in {"provider", "model", "size", "quality"}
            },
            "reference": bool(row.options.get("reference")),
            "status": output.status if output else row.status,
            "outputId": output.id if output else None,
            "mediaUrl": None,
        }
        if output is not None and output.status == "success":
            try:
                state.image_generation.path(output.id)
                item["mediaUrl"] = f"/image-studio/{row.id}/file"
            except (OSError, ValueError, PublishingError):
                item["status"] = "missing"
        result.append(item)
    return result


def character_rows(state, jobs=None):
    from newsflow.character.visibility import read_visibility
    from newsflow.character.service import quote_settings_editable
    visibility = read_visibility(state.character.sessions)
    with state.character.sessions() as session:
        library_hidden = {key.removeprefix('library:character:') for key in session.scalars(
            select(m.WorkspaceRemoval.key).where(m.WorkspaceRemoval.key.startswith('library:character:')))}
    result = []
    sources = [row for row in (state.character.listing() if jobs is None else jobs) if row['id'] not in library_hidden
               and row.get('image_draft_id') is None]
    for job in sources[:100]:
        item = {
            k: job[k]
            for k in (
                "id",
                "topic",
                "state",
                "created_at",
                "automation_version",
                "direct_video",
                "direct_extension",
                "character_id",
                "script_hash",
                "script",
                "selection",
                "studio_selection",
                "duration",
                "model",
                "claude_model",
                "quote_total_usd",
                "quote_hash",
                "retry_hash",
                "regeneration_hash",
                "reported_billed_usd",
                "reused_story",
                "submit_diagnostics",
                "episode_limit",
                "day_limit",
                "message",
            )
            if k in job
        }
        from newsflow.character.story_response import public_failure
        item['scriptFailure']=public_failure(job.get('script_failure'),job.get('response_received'))
        item['scriptRetryAllowed']=(job.get('state')=='script_failed' and job.get('response_received') is True
                                    and 0<job.get('script_attempts',0)<3)
        item['scriptResponseSaved']=bool(job.get('script_responses'))
        item['quoteSettingsEditable']=quote_settings_editable(job)
        from newsflow.character.quote_review import quote_review
        from newsflow.db.models import utcnow
        item.update(quote_review(job, utcnow()))
        item['composeRecoveryAvailable']=(job.get('state') in {'compose_failed','composing'}
                                          and state.character.composition_retry_available(job['id']))
        if job.get('prompt_validation_error'):
            item['message'] = '대본 저장됨 · 영상 지시문 길이를 줄여주세요'
        item.update(visibility.get(job['id'], {'trashed': False, 'recentHidden': False}))
        # Reference and clips use existing validated file routes; do not expose local paths.
        item["scenes"] = [
            {
                k: scene[k]
                for k in ("position", "state", "prompt", "narration", "caption", "seconds", "cost", "message")
                if k in scene
            }
            for scene in job.get("scenes", [])
        ]
        item["reviewWarnings"] = [job["character"]["style_warn"]] if job.get("character",{}).get("style_warn") else []
        item["story"] = job.get("script")
        if job.get("automation_version") == 1:
            item["characterProfile"] = None if job.get("character_reference_mode")=="image_topic" else job.get("character", {})
            item["referenceMode"] = job.get("character_reference_mode", "registered")
        if job.get("regeneration"):
            item["regeneration"] = {k: job["regeneration"][k] for k in
                ("position", "affected", "quote_total_usd", "exposure_usd", "total_after_usd", "at") if k in job["regeneration"]}
        item['directVideo']=job.get('direct_video') is True
        if job.get('direct_video'):
            item['story']=None  # Historical technical plans are not authored stories.
            from newsflow.character.direct_video import DirectVideoPlan,timeline
            item['editTimeline']=timeline(DirectVideoPlan.model_validate(job['script']))
            item['playback_seconds']=job['duration'];item['sfx_keys']=[]
        if job.get('automation_version') == 1 and job.get('script') and not job.get('direct_video'):
            from newsflow.character.episode_story import EpisodeScript
            from newsflow.character.editing import total_playback_seconds, load_edit_presets, load_sfx_map, edit_timeline
            parsed = EpisodeScript.model_validate(job['script'])
            item['playback_seconds'] = total_playback_seconds(parsed, load_edit_presets())
            item['editTimeline'] = edit_timeline(parsed, job['duration'], precise=bool(job.get('precision')))
            item['precisionWorkId'] = job.get('precision', {}).get('work_id')
            item['precisionConnected'] = job.get('continuity_policy') in {'precision-continuity-v2','precision-causal-v3'}
            from newsflow.character.precision_causal import pending_review
            item['pendingClipReview'] = pending_review(job)
            from newsflow.character.precision_causal import POLICY, reviewed
            item['reviewedNextReady'] = job.get('continuity_policy')==POLICY and job.get('state')=='scene_review' and any(r['state'] in {'waiting_dependency','waiting_review'} and i>0 and reviewed(job['scenes'][i-1]) for i,r in enumerate(job.get('scenes',[])))
            item['sfx_keys'] = list(load_sfx_map())
            item['characterProfile'] = None if job.get('character_reference_mode')=='image_topic' else job.get('character', {})
            item['referenceMode'] = job.get('character_reference_mode', 'registered')
        # Pinned handoff images, never the work's subsequently selected version.
        import re
        item["precisionImages"] = [
            {"position": image["no"], "imageUrl": f"/image-studio/assets/{image['asset']}"}
            for image in job.get("precision", {}).get("images", [])
            if isinstance(image.get("no"), int) and image["no"] > 0
            and isinstance(image.get("asset"), str)
            and re.fullmatch(r"studio-[a-f0-9]{64}\.png", image["asset"])
        ]
        item["quote"] = job.get("quote_total_usd")
        item["referenceUrl"] = (
            f"/api/studio/characters/{job['id']}/reference" if job.get("reference_sha256") else None
        )
        story = job.get("script")
        story_scenes = story.get("scenes") if isinstance(story, dict) else None
        if not isinstance(story_scenes, list):
            story_scenes = []
        if job.get("state") == "retry_quoted" and job.get("retry"):
            item["retryQuote"] = {
                k: job["retry"][k] for k in ("position", "quote_usd", "at") if k in job["retry"]
            }
        for scene in item["scenes"]:
            position = scene["position"]
            if isinstance(position, int) and 1 <= position <= len(story_scenes):
                planned = story_scenes[position - 1]
                for field in ("caption", "action", "seconds"):
                    if isinstance(planned, dict) and field not in scene and field in planned:
                        scene[field] = planned[field]
            original = next((x for x in job.get("scenes", []) if x["position"] == scene["position"]), {})
            if "cost" not in scene and "quote_usd" in original:
                scene["cost"] = original["quote_usd"]
            from newsflow.character.status_diagnostics import public_diagnostic, private_inputs, dependency_stop_reason
            scene['dependencyStopReason'] = dependency_stop_reason(job, original)
            details = public_diagnostic(original.get('status_diagnostics'), private_inputs(job))
            if details is not None:
                scene['status_diagnostics'] = details
            import re
            filename = original.get("file", f"scene-{scene['position']}.mp4")
            if not isinstance(filename,str) or not re.fullmatch(rf"scene-{scene['position']}(?:-t[0-9]+)?\.mp4",filename):
                filename = "blocked-missing-clip.mp4"
            clip = state.character.folder(job["id"]) / filename
            scene["mediaUrl"] = (
                f"/character/{job['id']}/clips/{scene['position']}"
                if scene.get("state") == "downloaded"
                and not clip.is_symlink()
                and clip.is_file()
                and sha256(clip.read_bytes()).hexdigest() == original.get("sha256")
                else None
            )
            media = original.get("media")
            if scene["mediaUrl"] and isinstance(media, dict):
                projected = {}
                duration = media.get("duration")
                if type(duration) in (int, float) and 0 < duration <= 86400:
                    projected["duration"] = duration
                for dimension in ("width", "height"):
                    value = media.get(dimension)
                    if type(value) is int and 0 < value <= 32768:
                        projected[dimension] = value
                if type(media.get("has_audio")) is bool:
                    projected["has_audio"] = media["has_audio"]
                if projected:
                    scene["media"] = projected
        item["mediaUrl"] = None
        if job.get("state") == "completed":
            path = state.character.folder(job["id"]) / "final.mp4"
            if (
                not path.is_symlink()
                and path.is_file()
                and sha256(path.read_bytes()).hexdigest() == job.get("output", {}).get("sha256")
            ):
                item["mediaUrl"] = f"/character/{job['id']}/file"
        if job.get('automation_version')==1 and job.get('script',{}):
            from newsflow.character.episode_policy import total_playback_seconds
            try:item['plannedDurationSeconds']=round(total_playback_seconds(job['script']),2)
            except (ValueError,TypeError,KeyError):pass
        result.append(item)
    return result


def scheduler_status(scheduler):
    thread = getattr(scheduler, "thread", None)
    return {
        "running": bool(thread and thread.is_alive() and not scheduler.stop.is_set()),
        "error": bool(getattr(scheduler, "last_error", "")),
    }


def trend_progress_steps(content, status):
    """Summarize saved workflow stages without inferring individual API progress."""
    from newsflow.scheduler.content_workflow import stages_for
    stages = stages_for(content)
    index = content.get('stage')
    if type(index) is not int or not 0 <= index <= len(stages):
        return []
    groups = [
        ('참고 영상 확인', {'discover'}),
        ('참고 자료 분석', {'reference_audio', 'reference_analysis'}),
        ('대본·장면 기획', {'creative_ideas', 'candidate_drafts', 'candidate_review', 'script', 'scene_directions'}),
        ('영상·음성 제작', {'prepare_video', 'narration_audio', 'timed_review', 'video', 'wait_video'}),
        ('완성·초안 저장', {'drafts'}),
    ]
    result = []
    for label, keys in groups:
        positions = [i for i, name in enumerate(stages) if name in keys]
        if not positions:
            continue
        if status == 'completed' or max(positions) < index:
            state = 'done'
        elif min(positions) > index:
            state = 'pending'
        elif status in {'running', 'dispatching'}:
            state = 'active'
        else:
            state = 'stopped'
        result.append({'label': label, 'state': state})
    return result


def trend_image_usage(session, run_id):
    """Summarize available per-image token estimates without claiming an invoice."""
    import json
    try:
        row = session.get(m.AppSetting, 'trend.keyframes:' + str(run_id))
        scenes = json.loads(row.value).get('scenes', []) if row else []
        if not isinstance(scenes, list): return None
        observed, missing, total = Decimal(0), 0, 0
        entries = [entry for scene in scenes if isinstance(scene, dict) for entry in (scene.get('original'), scene)]
        for scene in entries:
            if not isinstance(scene, dict) or scene.get('state') != 'success': continue
            draft_id = scene.get('draft_id')
            draft = session.get(m.IntelligenceRun, draft_id) if type(draft_id) is int else None
            budget = (draft.options or {}).get('image_budget', {}) if draft else {}
            total += 1
            raw = budget.get('observedUsd') if isinstance(budget, dict) else None
            if not isinstance(raw, str):
                missing += 1
                continue
            amount = Decimal(raw)
            if not amount.is_finite() or amount < 0:
                missing += 1
                continue
            observed += amount
        if not total: return None
        return {'calculated': str(observed.quantize(Decimal('0.000001'))),
                'confirmed_count': total - missing, 'unavailable_count': missing}
    except (ValueError, TypeError, AttributeError, InvalidOperation):
        return None


def scheduled_run_progress(run, characters, session=None):
    progress = _run_progress(run, characters, session)
    flow = (run.options or {}).get('content_workflow') or {}
    if not progress or flow.get('mode') != 'trend_shorts':
        return progress
    from newsflow.scheduler.content_workflow import stages_for
    total = len(stages_for(flow))
    completed = total if run.status == 'completed' else flow.get('stage')
    if total and type(completed) is int and 0 <= completed <= total:
        label = progress['label'].removesuffix(' · 단계 기준')
        progress.update(label=f'{completed}/{total}단계 완료 · {label}',
                        completed=completed, total=total, percent=completed * 100 // total)
    if session is None:
        return progress
    artifacts = flow.get('artifacts') or {}
    import json
    video = artifacts.get('video') or {}
    if video.get('image_first_run_id') == run.id:
        journal = session.get(m.AppSetting,'trend.videos:' + str(run.id))
        try:
            record = json.loads(journal.value) if journal else {}
            rows = record.get('scenes',[])
            expected = next((artifacts[k]['plan_hash'] for k in ('timed_review','narration_audio','scene_directions')
                             if (artifacts.get(k) or {}).get('plan_hash')),None)
            if (expected and record.get('plan_hash') == expected and isinstance(rows,list) and rows
                    and all(isinstance(r,dict) and r.get('position') == i for i,r in enumerate(rows))):
                done = [r.get('state') == 'downloaded' and bool(r.get('sha256')) for r in rows]
                next_index = next((i for i,ok in enumerate(done) if not ok),None)
                progress.update(sceneCount=len(rows),completedScenes=sum(done),
                                currentScene=next_index+1 if next_index is not None else None,
                                sceneState=rows[next_index].get('state') if next_index is not None else 'downloaded')
        except (ValueError,TypeError,AttributeError):
            pass
    script = artifacts.get('script') or {}
    draft_id = script.get('draft_id')
    if type(draft_id) is not int:
        return progress
    scenes = None
    for stage in ('narration_audio', 'scene_directions'):
        receipt = artifacts.get(stage) or {}
        if receipt.get('draft_id') != draft_id or not isinstance(receipt.get('request_id'), str):
            continue
        row = session.get(m.AppSetting, 'trend.keyplan:' + receipt['request_id'])
        try:
            record = json.loads(row.value) if row else {}
            if record.get('draft_id') == draft_id:
                scenes = record['plan']['scenes']
                break
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    if scenes is None:
        draft = session.get(m.ContentDraft, draft_id)
        scenes = (draft.content or {}).get('scenes') if draft else None
    if isinstance(scenes, list) and scenes and all(isinstance(s, dict) and type(s.get('seconds')) is int
                                                     and s['seconds'] > 0 for s in scenes):
        progress.update(sceneCount=len(scenes), estimatedSeconds=sum(s['seconds'] for s in scenes))
    return progress


def _run_progress(run, characters, session=None):
    """Report observed scene progress; never guess provider or render progress."""
    options=run.options or {}
    flow=options.get('character_workflow')
    if not isinstance(flow,dict):
        content=options.get('content_workflow') or {}
        if content.get('mode')=='trend_shorts':
            from newsflow.scheduler.content_workflow import stages_for
            titles={'discover':'참고 영상 검색', 'reference_audio':'참고 영상 음성 전사',
                    'reference_analysis':'참고 영상 대본 분석', 'creative_ideas':'새 주제 기획',
                    'candidate_drafts':'대본 후보 생성', 'candidate_review':'대본 API 검사 · 수정', 'script':'최종 대본 저장',
                    'scene_directions':'장면 구성', 'prepare_video':'영상 제작 준비',
                    'narration_audio':'내레이션 생성', 'timed_review':'실측 음성·장면 연출 API 검사', 'video':'영상 생성 준비',
                    'wait_video':'장면 생성·최종 합성', 'drafts':'게시 초안 보관'}
            labels=[titles.get(key, '제작 진행') for key in stages_for(content)]
            visual_only = (content.get('artifacts', {}).get('reference_audio') or {}).get('evidence_source') == 'visual_only'
            if visual_only:
                labels = ['참고 영상 화면 6장 분석' if title == '참고 영상 대본 분석' else title for title in labels]
            stage=content.get('stage')
            steps=trend_progress_steps(content, run.status)
            inspections = (content.get('artifacts', {}).get('prepare_video') or {}).get('scene_inspection_version')
            if inspections == 1 and (run.message or '').startswith('장면 검수 · '):
                return {'label':'장면 검수', 'steps':steps, 'detail':run.message.split(' · ',1)[1]}
            if (content.get('pending_repair') and run.status == 'running'
                    and type(stage) is int and 0 <= stage < len(labels)):
                return {'label': labels[stage] + ' · AI 자동 교정', 'steps': steps,
                        'detail': '이전 단계는 저장됐습니다. AI가 오류를 확인하고 이 단계를 교정합니다.'}
            if (run.status == 'interrupted' and type(stage) is int and 0 <= stage < len(labels)
                    and stages_for(content)[stage] == 'reference_audio' and content.get('state') == 'unknown'):
                reason = (content.get('failure') or {}).get('failure_reason')
                if reason == 'visual_unavailable':
                    return {'label': '참고 영상 분석 자료 없음', 'steps': steps,
                            'detail': '음성 전사와 원본 화면 표본을 모두 확보하지 못했습니다. 다른 참고 영상을 선택하세요.'}
                if reason in {None, 'unknown'}:
                    return {'label': '참고 영상 전사에서 중단', 'steps': steps,
                            'detail': '대본과 영상 제작 전입니다. 같은 영상으로 새 쇼츠를 만들면 이전 전사를 다시 요청하지 않고 원본 화면 6장으로 분석을 시도합니다.'}
                explanations = {
                    'authentication': 'OpenAI 인증 또는 모델 사용 권한을 확인하세요.',
                    'rate_limit': 'OpenAI 사용량 또는 요청 제한을 확인하세요.',
                    'request': 'OpenAI가 전사 요청을 거절했습니다. 모델과 음성 파일 설정을 확인하세요.',
                    'service': 'OpenAI 서비스에서 오류가 발생했습니다.',
                    'connection': 'OpenAI 연결이 끊어져 요청 결과를 확인하지 못했습니다.',
                    'response': 'OpenAI 응답을 정상적인 전사 결과로 읽지 못했습니다.',
                }
                explanation = explanations.get(reason, 'OpenAI 음성 전사 결과를 확인하지 못했습니다.')
                return {'label':'음성 전사 결과 확인 필요', 'steps':steps,
                        'detail': f'참고 영상 선택은 완료됐습니다. {explanation} '
                                  '대본과 영상 제작은 시작되지 않았습니다. OpenAI 사용량에서 요청 시각의 전사 사용 여부를 확인하세요.'}
            if run.status == 'interrupted' and session is not None and content.get('image_first_enabled') is True:
                import json
                row=session.get(m.AppSetting, 'trend.keyframes:' + str(run.id))
                try:
                    frames=json.loads(row.value).get('scenes',[]) if row else []
                    unknown=next((x for x in frames if isinstance(x,dict) and x.get('state')=='unknown'),None)
                    if unknown is not None and type(unknown.get('position')) is int:
                        return {'label':'제작 중단', 'steps':steps, 'detail':f"{unknown['position']+1}번 장면 이미지 요청의 결과를 확인하지 못했습니다. 영상 생성과 합성은 아직 완료되지 않았습니다."}
                except (ValueError,TypeError,AttributeError):
                    pass
            if run.status == 'failed' and content.get('state') == 'script_review_failed':
                review = (content.get('artifacts', {}).get('candidate_review') or {}).get('review') or {}
                entries = review.get('reviews') if isinstance(review, dict) else []
                details = [{'id':str(item.get('id')), 'reason':str(item.get('rationale') or '')[:250],
                            'similarity':item.get('reference_similarity'),
                            'unsupported':item.get('unsupported_factual_claims') is True}
                           for item in entries if isinstance(item, dict) and item.get('id') in {'A','B'}][:2] if isinstance(entries,list) else []
                return {'label':'대본 후보 평가에서 중단', 'steps':steps, 'reviews':details}
            if run.status=='completed':
                result={'label':'제작 완료','completed':len(labels),'total':len(labels),'percent':100,'steps':steps}
                restart = options.get('scene_restart') or {}
                if type(restart.get('restored')) is int and type(restart.get('total')) is int:
                    result['label'] += f" · 재시작 시 {restart['restored']}/{restart['total']}개 장면 복구"
                if session is not None:
                    render_id=(content.get('artifacts', {}).get('wait_video') or {}).get('render_id')
                    render=session.get(m.RenderJob,render_id) if type(render_id) is int else None
                    quality=(render.metadata_json or {}).get('automatic_quality') if render else None
                    if render and not isinstance(quality,dict):
                        from newsflow.video.quality_summary import summarize
                        quality=summarize(render.metadata_json or {})
                    if isinstance(quality, dict) and quality.get('status') == 'check':
                        issues=quality.get('issues')
                        if isinstance(issues,list):
                            result['detail']='완성 영상 확인: ' + ' '.join(str(x) for x in issues[:3])
                    # The independent check only reports approximate text
                    # similarity; it is not proof of correct speech or timing.
                    review_row=session.get(m.AppSetting,'trend.scene-review:' + str(run.id))
                    if review_row:
                        import json
                        try:
                            review=json.loads(review_row.value)
                            checks=review.get('scenes',[])
                            mismatched=[str(x['position']+1) for x in checks if isinstance(x,dict)
                                        and type(x.get('position')) is int and x.get('status')=='likely_mismatch']
                            unverified=[str(x['position']+1) for x in checks if isinstance(x,dict)
                                        and type(x.get('position')) is int and x.get('status')=='unverified']
                            if mismatched:
                                result['detail']=(result.get('detail','')+' 대사·자막 차이 가능: '+', '.join(mismatched)+'번.').strip()
                            if unverified:
                                result['detail']=(result.get('detail','')+' 대사 확인 미완료: '+', '.join(unverified)+'번.').strip()
                        except (TypeError, ValueError, AttributeError, KeyError):
                            pass
                    reference = (content.get('artifacts', {}).get('reference_analysis') or {})
                    cast_row=session.get(m.AppSetting,'trend.cast-reference:' + str(run.id))
                    if cast_row:
                        import json
                        try:
                            cast=json.loads(cast_row.value).get('characters',[])
                            missing=[str(index+1) for index,item in enumerate(cast)
                                     if isinstance(item,dict) and item.get('state')!='success']
                            if missing:
                                result['detail']=(result.get('detail','')+' 일부 인물 기준 이미지를 확보하지 못해 '
                                                  '해당 인물은 기준 이미지 없이 제작됐을 수 있습니다.').strip()
                        except (TypeError,ValueError,AttributeError):
                            pass
                    visual_review_row=session.get(m.AppSetting,'trend.visual-review:' + str(run.id))
                    if visual_review_row:
                        import json
                        try:
                            visual_review=json.loads(visual_review_row.value)
                            if visual_review.get('status') == 'reviewed':
                                issues=(visual_review.get('review') or {}).get('issues') or []
                                notes=[f"{item['scene']}번: {str(item['detail'])[:120]}"
                                       for item in issues if isinstance(item,dict) and type(item.get('scene')) is int
                                       and isinstance(item.get('detail'),str)][:2]
                                if notes:
                                    result['detail']=(result.get('detail','')+' 화면 표본에서 확인할 부분: '+' / '.join(notes)).strip()
                            elif visual_review.get('status') == 'unverified':
                                reason = {
                                    'scene_receipt': '장면 파일과 저장 기록을 확인하지 못했습니다.',
                                    'frame_sampling': '영상에서 검수할 화면을 추출하지 못했습니다.',
                                    'review_input': '장면 순서와 연출 정보를 확인하지 못했습니다.',
                                    'review_budget': '사용 승인 또는 비용 확인 단계에서 화면 검수가 중단됐습니다.',
                                    'review_request': '화면 검수 요청 결과를 확인하지 못했습니다.',
                                    'review_output_limit': '검수 응답이 출력 한도에서 끊겼습니다.',
                                    'review_format': '검수 응답의 형식을 확인할 수 없습니다.',
                                    'review_response': '화면 검수 응답에서 유효한 결과를 읽지 못했습니다.',
                                    'no_reserved_budget': '이번 제작에는 화면 검수 비용이 배정되지 않았습니다.',
                                }.get(visual_review.get('reason'), '장면 화면 검수는 완료되지 않았습니다.')
                                result['detail'] = (result.get('detail', '') + ' ' + reason).strip()
                        except (TypeError,ValueError,AttributeError,KeyError):
                            pass
                    if isinstance(reference, dict) and type(reference.get('visual_sampled')) is bool:
                        summary = (content.get('artifacts', {}).get('reference_audio') or {}).get('visual_summary') or {}
                        count = summary.get('sample_count')
                        samples = f'선택한 참고 영상 1편의 화면 {count}장' if type(count) is int else '선택한 참고 영상의 화면 표본'
                        visual_note = (f'{samples}을 분석했습니다. 음성 전사 자료가 없습니다.'
                                       if reference.get('transcript_source') == 'visual_only' else
                                       f'{samples}과 음성 전사를 분석했습니다.'
                                       if reference.get('visual_understood') is True else
                                       '참고 화면의 색 변화 표본을 기획에 반영했습니다. 화면 내용은 미분석.'
                                       if reference['visual_sampled'] else
                                       '참고 화면 표본을 확보하지 못해 음성 전사로 분석했습니다.')
                        result['detail'] = (result.get('detail','') + ' ' + visual_note).strip()
                    usage = trend_image_usage(session, run.id)
                    if usage:
                        suffix = (f"장면 이미지 사용량 산정 US${usage['calculated']} "
                                  f"({usage['confirmed_count']}건 · 청구액 미확정)")
                        if usage['unavailable_count']:
                            suffix += f" · {usage['unavailable_count']}건 사용량 미확인"
                        result['detail'] = (result.get('detail', '') + ' ' + suffix).strip()
                review = (content.get('artifacts', {}).get('candidate_review') or {}).get('review') or {}
                timed = content.get('artifacts', {}).get('timed_review') or {}
                if timed:
                    fixes = ', '.join(map(str, timed['corrections']))
                    outcome = f'{fixes}번 연출 수정' if fixes else '원안 사용'
                    result['detail'] = (f"실측 음성·연출 API 검사 {len(timed['checked_scenes'])}장면 · {outcome}. " + result.get('detail','')).strip()
                if (content.get('artifacts', {}).get('candidate_review') or {}).get('selection_method') == 'candidate_self_scores':
                    result['detail'] = ('대본 API 검사 미적용 · 점수로 선택한 원안 사용. ' + result.get('detail','')).strip()
                check = review.get('final_check')
                if check:
                    numbers = ', '.join(str(row['scene_number']) for row in check['corrections'])
                    outcome = f'{numbers}번 장면 수정' if numbers else '원안 사용'
                    note = f"대본 API 검사 {len(check['checked_scenes'])}장면 · {outcome}."
                    result['detail'] = (note + ' ' + result.get('detail', '')).strip()
                return result
            if run.status in {'running','dispatching'} and type(stage) is int and 0<=stage<len(labels):
                if (session is not None and content.get('image_first_enabled') is True
                        and stages_for(content)[stage] == 'wait_video'):
                    import json
                    cast_row=session.get(m.AppSetting,'trend.cast-reference:' + str(run.id))
                    try:
                        cast=json.loads(cast_row.value).get('characters',[]) if cast_row else []
                        if (isinstance(cast,list) and cast and all(isinstance(x,dict) for x in cast)
                                and not any(x.get('state') in {'unknown','failed'} for x in cast)):
                            done=sum(x.get('state')=='success' for x in cast);total=len(cast)
                            if done<total:
                                return {'label':f'기준 인물 이미지 {done}/{total}개 완료',
                                        'completed':done,'total':total,'percent':int(done*100/total),
                                        'steps':steps,'detail':'등장인물의 외형을 유지할 기준 이미지를 만들고 있습니다.'}
                    except (ValueError,TypeError,AttributeError):
                        pass
                    row = session.get(m.AppSetting, 'trend.videos:' + str(run.id))
                    try:
                        scenes = json.loads(row.value).get('scenes', []) if row else []
                        if isinstance(scenes, list) and 1 <= len(scenes) <= 60 and all(isinstance(s, dict) for s in scenes):
                            total = len(scenes)
                            done = sum(s.get('state') == 'downloaded' for s in scenes)
                            label = f'영상 장면 {done}/{total}개 완료'
                            restart = options.get('scene_restart') or {}
                            if restart.get('total') == total and type(restart.get('restored')) is int:
                                label += f" · 재시작 시 {restart['restored']}개 복구"
                            current = next((i for i, s in enumerate(scenes) if s['state'] != 'downloaded'), total)
                            if current == total:
                                detail = '모든 장면이 준비되어 최종 합성·저장 상태를 확인하고 있습니다.'
                            else:
                                state = scenes[current]['state']
                                action = {'submitted':'공급사 접수 완료 · 결과 확인 중',
                                          'submitting':'공급사 접수 확인 중', 'pending':'제작 준비 중',
                                          'quoted':'견적 확인 완료 · 생성 준비 중'}.get(state, '요청 결과 확인 필요')
                                detail = f'{current + 1}/{total}번 장면 · {action}'
                            return {'label':label, 'completed':done, 'total':total,
                                    'percent':int(done*100/total), 'steps':steps, 'detail':detail}
                    except (ValueError, TypeError, AttributeError):
                        pass
                return {'label':f'{labels[stage]} · 단계 기준', 'completed':stage,
                        'total':len(labels),'percent':int(stage*100/len(labels)), 'steps':steps}
            if type(stage) is int and 0 <= stage < len(labels):
                return {'label':f'{labels[stage]} · 중단', 'steps':steps}
        return None
    if run.status == 'completed':
        return {'label':'제작 완료','completed':1,'total':1,'percent':100}
    if run.status not in {'running','dispatching'}:
        return None
    stage=flow.get('stage')
    labels=['캐릭터 준비 중','대본 생성 중','영상 견적 확인 중','영상 요청 중',
            '장면 생성 중','영상 합성 중','게시 초안 저장 중']
    if flow.get('version') == 2: labels.insert(0,'이야기 길이 계획 중')
    if flow.get('version') == 3: labels = ['캐릭터와 이야기 구상 중','캐릭터 이미지 생성 중','캐릭터 준비 중',*labels]
    result={'label':labels[stage] if type(stage) is int and 0<=stage<len(labels) else '제작 진행 중','percent':None}
    scene_stage=7 if flow.get('version')==3 else 5 if flow.get('version')==2 else 4
    if stage != scene_stage or characters is None:
        return result
    try:
        identifier=(flow.get('artifacts',{}).get('create') or {}).get('job_id')
        if not isinstance(identifier,str) or not re.fullmatch(r'[a-f0-9]{32}',identifier): return result
        job=characters.read(identifier);scenes=job.get('scenes')
        if not isinstance(scenes,list) or not 1<=len(scenes)<=60: return result
        total=len(scenes);done=sum(isinstance(scene,dict) and scene.get('state')=='downloaded' for scene in scenes)
        result.update(completed=done,total=total,percent=int(done*100/total))
    except (ValueError,TypeError,KeyError,OSError):
        pass
    return result


def scheduled_results(run, state, session):
    """Link each completed reservation only to its own existing output."""
    if run.status != 'completed': return []
    options = run.options or {}
    character = options.get('character_workflow')
    try:
        if isinstance(character,dict):
            identifier=(character.get('artifacts',{}).get('create') or {}).get('job_id')
            if not isinstance(identifier,str) or not re.fullmatch(r'[a-f0-9]{32}',identifier): return []
            job=state.character.read(identifier)
            path=state.character.folder(identifier)/'final.mp4'
            if job.get('state')!='completed' or not (job.get('output') or {}).get('sha256') or not path.is_file() or path.is_symlink(): return []
            return [{'title':str((job.get('script') or {}).get('title') or '캐릭터 쇼츠'),
                     'url':f'/character/{identifier}/file','kind':'video'}]
        flow=options.get('content_workflow') or {}
        artifacts=flow.get('artifacts') or {}
        if flow.get('mode')=='news_images':
            batch_id=(artifacts.get('prepare_images') or {}).get('batch_id')
            if type(batch_id) is not int or batch_id<1: return []
            batch=state.top_three_feeds.get(batch_id)
            output=[]
            for item in batch.result.get('items',[]):
                rank=item.get('rank')
                if rank in (1,2,3) and item.get('status')=='success':
                    state.top_three_feeds.path(batch_id,rank)
                    output.append({'title':f'TOP {rank} 이미지','url':f'/api/feed-batches/{batch_id}/items/{rank}/file','kind':'image'})
            return output
        if flow.get('mode') in {'news_shorts','trend_shorts'}:
            render_id=(artifacts.get('wait_video') or {}).get('render_id')
            if type(render_id) is not int or render_id<1: return []
            render=session.get(m.RenderJob,render_id)
            if render and render.status=='success':
                return [{'title':'트렌드 쇼츠' if flow.get('mode')=='trend_shorts' else '뉴스 쇼츠',
                         'url':f'/video/jobs/{render_id}/file','kind':'video'}]
    except (KeyError,TypeError,ValueError,OSError,AttributeError,PublishingError):
        return []
    return []


def scheduled_feed_drafts(session, feeds):
    """Return only intact, unpublished local drafts; never promote them to reviewed posts."""
    if feeds is None:
        return []
    result = []
    records = session.scalars(select(m.IntelligenceRun).where(
        m.IntelligenceRun.kind == 'sched_feed_draft', m.IntelligenceRun.status == 'review_required'
    ).order_by(m.IntelligenceRun.id.desc()).limit(100))
    for row in records:
        try:
            evidence, options, outcome = row.evidence, row.options, row.result
            if options.get('simulation') is not False or outcome.get('published') is not False:
                continue
            batch, rank = evidence['batch_id'], evidence['rank']
            if type(batch) is not int or batch < 1 or type(rank) is not int or rank not in (1, 2, 3):
                continue
            if options['platform'] not in {'instagram', 'youtube', 'tiktok'}:
                continue
            parent = feeds.get(batch)
            item = next(i for i in parent.result['items'] if i['rank'] == rank)
            source = next(i for i in parent.evidence['sources'] if i['rank'] == rank)
            if (parent.options.get('simulation') or parent.evidence['analysis_id'] != evidence['analysis_id']
                    or item['status'] != 'success' or item['generation_id'] != evidence['generation_id']
                    or item['sha256'] != evidence['sha256'] or item['content'] != evidence['content']
                    or source != evidence['source']):
                continue
            path = feeds.path(batch, rank)
            if sha256(path.read_bytes()).hexdigest() != evidence['sha256']:
                continue
            result.append({'id': row.id, 'batchId': batch, 'rank': rank, 'platform': options['platform'],
                           'title': str(evidence['content']['title'])[:140], 'createdAt': value(row.created_at),
                           'mediaUrl': f'/api/feed-batches/{batch}/items/{rank}/file'})
        except (KeyError, TypeError, ValueError, StopIteration, OSError, PublishingError):
            continue
    return result


def scheduled_character_drafts(session, characters):
    """Show only intact, unpublished character drafts with their original video."""
    if characters is None:
        return []
    from newsflow.character.schema import CharacterError
    from newsflow.character.service import digest
    result = []
    records = session.scalars(select(m.IntelligenceRun).where(
        m.IntelligenceRun.kind == 'sched_char_draft', m.IntelligenceRun.status == 'draft'
    ).order_by(m.IntelligenceRun.id.desc()).limit(100))
    for row in records:
        try:
            evidence, options, outcome = row.evidence, row.options, row.result
            identifier = evidence['character_job_id']
            if (not re.fullmatch(r'[a-f0-9]{32}', identifier)
                    or options['platform'] not in {'instagram', 'youtube', 'tiktok'}
                    or outcome.get('published') is not False
                    or outcome.get('human_reviewed') is not False):
                continue
            job = characters.read(identifier)
            path = characters.folder(identifier) / 'final.mp4'
            if (job.get('state') != 'completed' or (job.get('output') or {}).get('sha256') != evidence['sha256']
                    or (job.get('script') or {}).get('title') != evidence['title']
                    or not path.is_file() or path.is_symlink() or digest(path) != evidence['sha256']):
                continue
            result.append({'id': row.id, 'projectId': 'character:' + identifier,
                           'platform': options['platform'], 'title': evidence['title'],
                           'createdAt': value(row.created_at), 'mediaUrl': f'/character/{identifier}/file'})
        except (KeyError, TypeError, ValueError, OSError, CharacterError):
            continue
    return result


def publishing_summary(request: Request, analytics: bool = False):
    with request.app.state.sessions() as session:
        collections = {'accounts': rows(session, 'PlatformAccount', 'id platform label status account_type api_ready')}
        if analytics:
            collections['jobs'] = rows(session, 'PublishJob', 'id draft_id')
            collections['drafts'] = rows(session, 'PublishDraft', 'id render_job_id')
    return {'collections': collections}


def trend_status(request: Request, schedule: str = ''):
    state = request.app.state
    items, schedules = [], []
    with state.sessions() as session:
        model = m.ScheduledRun
        query = select(model).where(model.options['content_workflow']['mode'].as_string() == 'trend_shorts',
                                    model.options['history_hidden'].as_boolean().is_not(True))
        if schedule:
            query = query.where(model.schedule_id == schedule).limit(1)
        else:
            from sqlalchemy import case
            manual = model.options['execution_origin'].as_string() == 'studio'
            resumable = model.status.in_(('queued','pending','dispatching','running','waiting_review','interrupted','blocked','failed'))
            query = query.where((manual & resumable) | (model.status == 'completed'))
            query = query.order_by(case((manual,0),else_=1))
        query = query.order_by(model.created_at.desc(),model.id.desc())
        for run in session.scalars(query.execution_options(yield_per=1)):
            results = scheduled_results(run, state, session)
            if not schedule and run.status == 'completed' and not results:
                continue
            flow = (run.options or {}).get('content_workflow', {})
            from newsflow.scheduler.content_workflow import stages_for
            stages = stages_for(flow)
            step = flow.get('stage')
            retry_draft = (run.status == 'failed' and flow.get('state') == 'authoring_failed'
                           and type(step) is int and 0 <= step < len(stages) and stages[step] == 'candidate_drafts')
            items.append({'id':run.id, 'schedule_id':run.schedule_id, 'status':run.status,
                          'draftRetryRevision':run.revision if retry_draft else None,
                          'message':run.message, 'progress':scheduled_run_progress(run, None, session),
                          'results':results})
            schedules.append({'id':run.schedule_id,'automationMode':'trend_shorts'})
            break
    return {'csrfToken':getattr(request.state,'csrf',''), 'schedulerStatus':scheduler_status(getattr(state,'scheduler',None)),
            'collections':{'runs':items,'schedules':schedules}}


def add_eleven_voices(state, result):
    from newsflow.video.elevenlabs_tts import ElevenLabsKeys
    from newsflow.video.elevenlabs_voices import ElevenLabsVoices
    from newsflow.video.tts import TTSError

    catalog = ElevenLabsVoices(state.config.data_dir, ElevenLabsKeys(state.config.data_dir))
    result["catalog"]["elevenVoices"] = []
    result["collections"]["audioSamples"] = []
    cached_voices = catalog.cached()
    result["catalog"]["elevenVoiceCatalog"] = {"hasMore": cached_voices["has_more"],
        "scope": cached_voices.get("voice_type", "saved"), "fetchedAt": cached_voices["fetched_at"],
        "keyConfigured": catalog.keys.status()["configured"]}
    for voice in cached_voices["voices"]:
        result["catalog"]["elevenVoices"].append({"id": voice["voice_id"], "label": voice["name"], "hasSample": bool(voice.get('preview_url')), "sampleLabel": voice.get("sample_label", "공식 샘플")})
        try:
            sample = catalog.cached_sample_path(voice)
            if sample.is_file() and not sample.is_symlink():
                result["collections"]["audioSamples"].append(
                    {
                        "id": voice["voice_id"],
                        "title": voice["name"],
                        "provider": "elevenlabs",
                        "mediaUrl": f"/video/tts/voices/{voice['voice_id']}/sample",
                    }
                )
        except TTSError:
            pass


def trend_voice(request: Request):
    from newsflow.video.elevenlabs_tts import settings
    state = request.app.state
    result = {'schemaVersion':1, 'module':'trend-voice', 'csrfToken':getattr(request.state,'csrf',''),
              'collections':{}, 'catalog':{'newsVideo':{'ttsVoiceId':settings(state.sessions)['voice_id']}}}
    add_eleven_voices(state, result)
    return result


@router.get("/api/studio/modules/{module}")
def module_view(request: Request, module: Module, section: str = '', schedule: str = ''):
    if module == 'publishing' and section in ('drafts', 'published'):
        with request.app.state.sessions() as session:
            if section == 'published':
                records = publication_records(session)
            else:
                records = [{'id':row.id,'projectId':f'news:{row.render_job_id}','title':row.title,
                            'platform':row.platform,'at':value(row.updated_at),'state':row.state}
                           for row in session.scalars(available_drafts().order_by(m.PublishDraft.updated_at.desc(),m.PublishDraft.id.desc()))]
        return {'section':section,'items':records}
    if module == 'characters' and section == 'reference-options':
        return {'referenceAssets': request.app.state.image_studio.assets()}
    if module == 'automation' and section == 'trend-status':
        return trend_status(request, schedule)
    if module == 'publishing' and section in ('accounts', 'analytics'):
        return publishing_summary(request, analytics=section == 'analytics')
    if module == 'shorts' and section == 'trend-voice':
        return trend_voice(request)
    from newsflow.creation.catalog import (
        API_MODELS,
        IMAGE_MODELS,
        IMAGE_QUALITIES,
        IMAGE_SIZES,
        read_defaults,
    )
    from newsflow.gui.studio_v3 import workspace_view

    state = request.app.state
    result = {
        "schemaVersion": 1,
        "module": module,
        "dataOrigin": "development-fixtures"
        if getattr(state, "studio_synthetic", False)
        else "local-workspace",
        "csrfToken": getattr(request.state, "csrf", ""),
        "commandsAvailable": True,
        "collections": {},
    }
    library_items = module == "library" and section == "items"
    publication_sources = {}
    if module == "automation":
        scheduler = getattr(state, "scheduler", None)
        result["schedulerStatus"] = scheduler_status(scheduler)
    with state.sessions() as session:
        for key, name, columns in SPECS[module]:
            result["collections"][key] = rows(session, name, columns, reservations_only=module == "automation",
                limit=None if module == "analytics" or (module == "news" and key == "articles") else 100)
        if module == 'analytics':
            from .usage_projection import combined_usage
            from datetime import datetime as usage_datetime, timezone as usage_timezone, timedelta
            usage = combined_usage(session, result['collections']['usage'])
            days = {}
            kst = usage_timezone(timedelta(hours=9))
            for item in usage:
                timestamp = usage_datetime.fromisoformat(item['created_at'])
                day = timestamp.replace(tzinfo=timestamp.tzinfo or usage_timezone.utc).astimezone(kst).date().isoformat()
                summary = days.setdefault(day, {'day': day, 'count': 0, 'known': 0, 'tokens': 0})
                summary['count'] += 1
                if isinstance(item.get('total_tokens'), int):
                    summary['tokens'] += item['total_tokens']
                    summary['known'] += 1
            result['collections']['usageDays'] = [days[key] for key in sorted(days)]
            result['collections']['usage'] = usage[:100]
            publication_sources, confirmed_jobs = published_content(session)
            metrics = []
            for item in result['collections']['metrics']:
                row = session.get(m.SocialMetric, item['id'])
                receipt = confirmed_jobs.get(row.job_id)
                if (receipt and not row.synthetic and row.remote_id == receipt['remoteId']
                        and row.platform == receipt['platform'] and row.account_id == receipt['accountId']):
                    metrics.append(item)
            result['collections']['metrics'] = metrics
        if module == "automation":
            # Explicit non-secret saved options, so editing never resets them.
            for item in result["collections"]["schedules"]:
                schedule = session.get(m.ProductionSchedule, item["id"])
                item.update({key: schedule.options[key] for key in ("source", "duration", "platform", "voice") if key in schedule.options})
                item['automationMode'] = (schedule.options.get('content_authorization') or schedule.options.get('character_authorization') or {}).get('mode', '')
                auth = schedule.options.get('content_authorization') or schedule.options.get('character_authorization') or {}
                item['platforms'] = auth.get('platforms') or ([item['platform']] if item.get('platform') else [])
            for item in result['collections']['runs']:
                run=session.get(m.ScheduledRun,item['id'])
                schedule=session.get(m.ProductionSchedule,run.schedule_id)
                item['scheduleName']=schedule.name if schedule else ''
                item['progress']=_run_progress(run,getattr(state,'character',None),session)
                item['results']=scheduled_results(run,state,session)
        if module == "publishing":
            result['collections']['scheduledFeedDrafts'] = scheduled_feed_drafts(
                session, getattr(state, 'top_three_feeds', None))
            result['collections']['scheduledCharacterDrafts'] = scheduled_character_drafts(
                session, getattr(state, 'character', None))
        if module == "images":
            result["collections"]["drafts"] = image_rows(state, session)
            result["collections"]["selections"] = []
            candidates = session.scalars(
                select(m.IntelligenceRun)
                .where(
                    m.IntelligenceRun.kind == "analysis",
                    m.IntelligenceRun.status == "success",
                    m.IntelligenceRun.evidence["curation_contract"]["top_k"].as_integer() == 3,
                )
                .order_by(m.IntelligenceRun.id.desc())
                .limit(20)
            )
            for row in candidates:
                try:
                    group = state.image_posts.selection(row.id)
                    items = [
                        {
                            k: item[k]
                            for k in (
                                "rank",
                                "score",
                                "title",
                                "body",
                                "article_id",
                                "article_ids",
                                "references",
                                "selection",
                                "origin",
                            )
                        }
                        for item in group["items"]
                    ]
                    result["collections"]["selections"].append(
                        {
                            "id": row.id,
                            "title": f"화제성 평가 #{row.id}",
                            "status": row.status,
                            "ranking": items,
                        }
                    )
                except PublishingError:
                    result["collections"]["selections"].append(
                        {
                            "id": row.id,
                            "title": f"화제성 평가 #{row.id} · 출처 연결 확인 필요",
                            "status": "blocked",
                            "ranking": [],
                        }
                    )
            result["collections"]["cards"] = []
            result["collections"]["generations"] = []
            for run in session.scalars(
                select(m.IntelligenceRun)
                .where(m.IntelligenceRun.kind.in_(["feed_card", "feed_image"]))
                .order_by(m.IntelligenceRun.id.desc())
                .limit(100)
            ):
                if run.kind == "feed_image" and run.options.get("style") == "studio":
                    continue
                source_plan = (
                    run.result.get("plan", {})
                    if run.kind == "feed_card"
                    else run.evidence.get("source", {}).get("plan", {})
                )
                plan = {
                    key: source_plan[key]
                    for key in (
                        "title",
                        "body",
                        "hashtags",
                        "image_prompt",
                        "negative_prompt",
                        "composition",
                        "source_article_ids",
                    )
                    if key in source_plan
                }
                item = {
                    "id": run.id,
                    "title": plan.get("title", "뉴스 이미지 작업 #" + str(run.id)),
                    "status": run.status,
                    "plan": plan,
                    "options": {
                        key: run.options[key]
                        for key in (
                            "article_id",
                            "analysis_id",
                            "rank",
                            "draft_id",
                            "card_id",
                            "purpose",
                            "style",
                        )
                        if key in run.options
                    },
                    "mediaUrl": None,
                }
                if run.kind == "feed_image" and run.status == "success":
                    try:
                        state.image_generation.path(run.id)
                        item["mediaUrl"] = f"/image-posts/backgrounds/{run.id}/file"
                    except (PublishingError, ValueError, OSError):
                        item["status"] = "missing"
                result["collections"]["cards" if run.kind == "feed_card" else "generations"].append(item)
            for post in result["collections"]["posts"]:
                try:
                    state.image_posts.path(post["id"])
                    post["mediaUrl"] = f"/image-posts/{post['id']}/file"
                    post["status"] = "success"
                except (OSError, ValueError, PublishingError, AttributeError):
                    post["mediaUrl"] = None
                    post["status"] = "missing"
        if module in {"shorts", "images", "publishing"}:
            result["collections"]["analyses"] = rows(
                session, "IntelligenceRun", "id kind provider status created_at"
            )
            result["collections"]["articles"] = rows(session, "NewsArticle", "id title publisher category")
            result["collections"]["models"] = rows(
                session,
                "VideoAIModel",
                "id provider path label price_per_second durations resolution confirmed_at",
            )
        if module == "publishing":
            result["collections"]["renders"] = rows(session, "RenderJob", "id status project_id")
            result["collections"]["deliveries"] = rows(
                session, "ImagePostDelivery", "id post_id account_id status created_at"
            )
        if module == "publishing":
            result["collections"]["cohorts"] = []
            for row in session.scalars(
                select(m.PublishEvidence)
                .where(m.PublishEvidence.kind == "unified_review")
                .order_by(m.PublishEvidence.id.desc())
                .limit(50)
            ):
                try:
                    cohort = state.unified_publishing.get(row.id)
                except PublishingError:
                    continue
                result["collections"]["cohorts"].append(
                    {
                        "id": row.id,
                        "title": "게시 검토 #" + str(row.id),
                        "approval_token": cohort["approval_token"],
                        "render_job_id": cohort["render_job_id"],
                        "metadata": row.payload.get("metadata", {}),
                        "can_execute": cohort["can_execute"],
                        "reviewed": cohort["reviewed"],
                        "locked": cohort["locked"],
                        "targets": [
                            {
                                k: target[k]
                                for k in ("platform", "status", "draft_id", "can_continue", "account_id", "account_label")
                                if k in target
                            }
                            for target in cohort["targets"]
                        ],
                    }
                )
        if module == "shorts":
            for clip in result["collections"]["scenes"]:
                clip["mediaUrl"] = None
                if (
                    clip["source"] == "generated"
                    and hasattr(state, "video_ai")
                    and hasattr(state.video_ai, "clip_path")
                ):
                    from newsflow.video.ai.service import AIVideoError

                    try:
                        state.video_ai.clip_path(clip["id"])
                        clip["mediaUrl"] = f"/video/ai/scenes/{clip['id']}/clip"
                    except (AIVideoError, OSError):
                        pass
            for draft in result["collections"]["drafts"]:
                try:
                    draft["imageLinks"] = (
                        state.video.news_images.choose(
                            session, draft["sources"], len(draft["content"].get("scenes", []))
                        )[1]
                        if hasattr(state.video, "news_images")
                        else []
                    )
                except (AttributeError, TypeError, ValueError, OSError):
                    draft["imageLinks"] = []
                    draft["imageError"] = "장면 이미지 연결을 확인하세요."
        if module == "news":
            # Only source-supplied metadata earns an image request. Reading the
            # model never fetches an image or substitutes generated artwork.
            article_ids = [article["id"] for article in result["collections"]["articles"]]
            with_previews = set(session.scalars(select(m.ArticleThumbnail.article_id).where(
                m.ArticleThumbnail.article_id.in_(article_ids))))
            used = set(session.scalars(select(m.NewsListState.article_id).where(
                m.NewsListState.article_id.in_(article_ids), m.NewsListState.used.is_(True))))
            for article in result["collections"]["articles"]:
                article["thumbnailUrl"] = (f"/news/{article['id']}/thumbnail"
                                           if article["id"] in with_previews else None)
                article["used"] = article["id"] in used
        if module in {"settings", "onboarding"}:
            result["settings"] = {
                row.key: row.value
                for row in session.scalars(select(m.AppSetting).where(m.AppSetting.key.in_(SETTINGS)))
            }
    if module == "characters":
        character_jobs = state.character.listing()
        result["collections"]["jobs"] = character_rows(state, character_jobs)
    if module in {"library", "shorts", "publishing", "settings"}:
        work = workspace_view(request, include_library_hidden=module in {'shorts', 'settings'}, include_exports=module == 'library', projects_only=library_items)
        result["projects"] = work["projects"]
        if not library_items:
            result["services"] = work["services"]
        if module == 'publishing':
            result['projects'] = [item for item in result['projects']
                if item.get('mediaUrl') and item['technicalStatus'] in {'success', 'completed'}]
        if module in {"library", "publishing"}:
            from newsflow.studio.feed_library import images as feed_images
            from newsflow.studio.character_library import completed_movies
            studio = getattr(state,'character_studio',None)
            if module == "publishing":
                result['characterStudioPending'] = bool(studio and studio.has_active_work())
            with state.sessions() as session:
                hidden_studio = {k.removeprefix('library:') for k in session.scalars(select(m.WorkspaceRemoval.key)
                    .where(m.WorkspaceRemoval.key.startswith('library:character-studio:')))}
            result['projects'].extend(completed_movies(studio,state.image_studio,
                hidden_studio | {p['id'] for p in result['projects']}))
            if getattr(state, "top_three_feeds", None) is not None:
                result["projects"].extend(feed_images(state.top_three_feeds, publishable_only=module == "publishing"))
            if module == "publishing":
                result["projects"].sort(key=lambda p:p.get("updatedAt") or "",reverse=True)
        if module == "library":
            from newsflow.samples.catalog import Samples
            from newsflow.studio.library_visibility import LibraryVisibility
            result["collections"]["ownedReferences"] = Samples(
                state.sessions,state.config.data_dir,state.image_studio).owned_references()
            removed = LibraryVisibility(state.sessions, state.character).listing()
            hidden = {item["id"] for item in removed}
            result["projects"] = [item for item in result["projects"] if item["id"] not in hidden]
            result["collections"]["ownedReferences"] = [
                item for item in result["collections"]["ownedReferences"] if item["id"] not in hidden]
            result["collections"]["libraryRemoved"] = removed
            result["libraryRemovalAvailable"] = True
            result["libraryPurgeAvailable"] = True
            if library_items:
                return result
    if module == 'analytics':
        work = workspace_view(request, include_library_hidden=True, project_ids=set(publication_sources))
        result['publishedProjects'] = [{**item, 'publications': publication_sources[item['id']]}
                                      for item in work['projects']]
    result["catalog"] = {
        "apiModels": API_MODELS,
        "imageModels": list(IMAGE_MODELS),
        "sizes": IMAGE_SIZES,
        "qualities": IMAGE_QUALITIES,
        "accountVerified": False,
    }
    if module == "characters":
        from newsflow.character.kling import catalog as character_catalog
        result["catalog"]["characterStudio"] = character_catalog()
        result["catalog"]["characterStudio"]["manualExecutionEnabled"] = bool(
            getattr(state.character, "_manual_character_execution_enabled",
                    not getattr(state.character, "_operating_quote_only", False)))
        live_trial = getattr(state.character, "_approved_character_trial", None)
        if live_trial is not None and not getattr(state.character, "_operating_quote_only", False):
            result["catalog"]["characterStudio"]["liveTrial"] = {
                "enabled": True, "duration": 15, "totalLimitUsd": live_trial.policy["total_limit_usd"],
                "sound": live_trial.policy["sound"],
                "reuseStory": bool(live_trial.policy.get("reuse_source_job_id")),
                "expiresAt": live_trial.policy["expires_at"],
            }
        from newsflow.character.kling import DEFAULTS, as_generation, validate as validate_character
        from newsflow.video_models.catalog import reconcile
        for completed in character_jobs:
            if completed['state']=='completed' and completed.get('studio_selection'):
                try:
                    saved={k:completed['studio_selection'][k] for k in DEFAULTS}
                    adjusted,notes=reconcile(as_generation(saved))
                    saved.update(video_model=adjusted.model_id,aspect_ratio=adjusted.aspect_ratio,
                        native_resolution=adjusted.resolution,clip_seconds=adjusted.duration,
                        sound='on' if adjusted.audio else 'off',style=DEFAULTS['style'])
                    saved['aspect_ratio']=DEFAULTS['aspect_ratio']
                    if completed.get('automation_version') != 1:
                        saved['duration']=saved['clip_seconds']*min(5,60//saved['clip_seconds'])
                    result["catalog"]["characterStudio"]["defaults"] = validate_character(saved)
                    result["catalog"]["characterStudio"]["restoredNotes"] = notes
                except (ValueError,KeyError,TypeError):
                    result["catalog"]["characterStudio"]["restoredNotes"] = {'model':'마지막 성공 설정을 재사용할 수 없어 카탈로그 기본값을 표시합니다. 저장 작업은 변경하지 않습니다.'}
                break
    for mode in ("image", "character"):
        try:
            result["catalog"][mode + "Defaults"] = read_defaults(state.sessions, mode)
        except ValueError as exc:
            result["catalog"][mode + "Error"] = str(exc)
    from newsflow.gui.production_picker import NEWS_METHODS

    result["catalog"]["newsMethods"] = NEWS_METHODS
    from newsflow.intelligence.settings import PROVIDERS, STUDIO_PROVIDERS
    from newsflow.video.elevenlabs_tts import MODELS as TTS_MODELS

    result["catalog"]["legacyProviders"] = PROVIDERS
    result["catalog"]["analysisProviders"] = STUDIO_PROVIDERS
    result["catalog"]["ttsModels"] = list(TTS_MODELS)
    result["catalog"]["myCharacters"] = (
        state.image_studio.characters() if module == "characters" and hasattr(state, "image_studio") else []
    )
    if module in {"characters", "automation"}:
        from newsflow.character.registry import CharacterRegistry
        result['catalog']['characterProfiles'] = CharacterRegistry(state.config.data_dir, state.image_studio).list()
    if module == "characters":
        result['catalog']['characterAIProviders'] = []
        for provider, label in (('claude_api', 'Claude API'), ('openai', 'OpenAI API')):
            store = getattr(state, 'api_keys', {}).get(provider)
            configured = bool(store is not None and store.status().get('configured'))
            result['catalog']['characterAIProviders'].append({'id': provider, 'label': label,
                'models': list(API_MODELS.get(provider, ())), 'configured': configured})
    result["catalog"]["assets"] = state.video.assets_list() if hasattr(state.video, "assets_list") else []
    result["catalog"]["voices"] = [{"id": "offline-silence", "label": "무음 검토영상"}]
    with state.sessions() as session:
        voice = session.get(m.AppSetting, "video_default_voice")
        if voice and voice.value != "offline-silence":
            result["catalog"]["voices"].append({"id": voice.value, "label": "저장된 선택 · " + voice.value})
    if module in {"shorts", "settings"}:
        from newsflow.easy_setup import (
            LISTENING_ITEMS,
            LISTENING_VALUES,
            LISTENING_VERDICTS,
            preview_evidence,
        )
        add_eleven_voices(state, result)
        folder = state.config.data_dir / "voice-preview"
        if folder.is_dir() and not folder.is_symlink():
            for sample in sorted(folder.glob("preview-*.wav"))[-50:]:
                proof = preview_evidence(state.config.data_dir, sample.name)
                if proof:
                    result["collections"]["audioSamples"].append(
                        {
                            "id": sample.name,
                            "title": proof["voice"],
                            "provider": "windows",
                            "voice": proof["voice"],
                            "rate": proof["rate"],
                            "pause_ms": proof["pause_ms"],
                            "mediaUrl": f"/voices/preview/{sample.name}",
                        }
                    )
        from newsflow.easy_setup import listening_summary

        result["listeningSummary"] = listening_summary(state.sessions)
        result["catalog"]["listening"] = {
            "items": LISTENING_ITEMS,
            "values": LISTENING_VALUES,
            "verdicts": LISTENING_VERDICTS,
        }
    if module == "settings":
        import platform
        result["catalog"]["storage"] = {"dataDirectory": str(state.config.data_dir), "python": platform.python_version(), "relocationAvailable": callable(getattr(state,"data_location_request",None))}
        from newsflow.operations import evidence

        result["operationsReview"] = evidence.read(state.sessions)
        result["catalog"]["operationsItems"] = evidence.ITEMS
    # Read current non-secret defaults through existing helpers. Never replace a
    # saved configuration with the original Form() defaults merely by opening it.
    from newsflow.easy_setup import preview_preferences, speech_preferences
    from newsflow.intelligence.settings import read_settings as ai_settings
    from newsflow.video.ai.settings import read_settings as video_settings
    from newsflow.video.elevenlabs_tts import settings as tts_settings

    result["formDefaults"] = {}
    from newsflow.intelligence.settings import read_studio_settings

    studio = read_studio_settings(state.sessions)
    result["catalog"]["studioModels"] = studio["models"]
    if module == "news":
        from newsflow.news.ranking import CATEGORIES
        result["catalog"]["newsCategories"] = list(CATEGORIES)
        from newsflow.news.curator import Curator
        coordinator = getattr(state,'coordinator',None)
        context = Curator(coordinator).context() if getattr(coordinator,'service',None) is not None else {'ready':False,'run_id':None,'articles':[]}
        result["catalog"]["categoryCollection"] = context.get("collection", {}).get("category_counts", [])
        collection = context.get("collection", {})
        if collection.get("recent_filter"):
            info = collection["recent_filter"]
            unique = len(set(collection.get("article_ids", [])))
            result["catalog"]["newsCollectionSummary"] = {
                "kept": unique, "hours": info.get("hours"),
                "overlap": max(0, sum(row["kept"] for row in collection.get("category_counts", [])) - unique),
                "unknownTime": info.get("unknown_published_at", 0),
                "olderIncluded": info.get("filled_old", 0),
            }
        store = getattr(state, 'api_keys', {}).get(studio['provider'])
        from newsflow.news.analysis_candidates import shortlist
        _, candidate_selection = shortlist(context['articles'])
        result['catalog']['newsAnalysis'] = {**candidate_selection, 'provider': studio['provider'], 'model': studio['model'],
            'keyConfigured': bool(store and store.status().get('configured')),
            'collectionReady': bool(context['ready'] and studio['provider'] in {'claude_api','openai'}),
            'collectionContextId': context['run_id']}
    for action in ("intelligence_analyze", "intelligence_generate", "intelligence_studio_preferences"):
        result["formDefaults"][action] = {"provider": studio["provider"], "model": studio["model"]}

    ai = ai_settings(state.sessions)
    result["formDefaults"]["ai_settings_save_ai_settings"] = {
        key: getattr(ai, key) for key in ("provider", "model", "approved", "request_token_limit", "timeout")
    }
    from newsflow.intelligence.api_settings import read_api_settings
    from newsflow.news.serpapi import SerpApiKeys
    from newsflow.news.serpapi_settings import context as serpapi_context
    # Status only: never load/decrypt a key or contact SerpApi while rendering.
    serpapi = serpapi_context(state.sessions, getattr(state, "serpapi_keys", None) or SerpApiKeys(state.config.data_dir))
    result["catalog"]["serpapi"] = {"keyConfigured": serpapi["key"]["configured"],
        "approved": bool(serpapi["approved_at"]), "canRequest": serpapi["can_request"],
        "collectionPlan": serpapi["collection_plan"], "last": serpapi["last"],
        "registrationAvailable": getattr(state, "serpapi_registration_available", False)}
    result["formDefaults"]["serpapi_collect"] = {"request_token": serpapi["request_token"],
        "collection_policy": serpapi["collection_plan"]["policy"],
        "maximum_requests": serpapi["collection_plan"]["maximum_requests"], "consent": False}
    result["formDefaults"]["serpapi_settings"] = {"api_key": "", "approved": bool(serpapi["approved_at"])}
    result["catalog"]["apiSettingsDefaults"] = {}
    for provider in ("openai", "claude_api"):
        current = read_api_settings(state.sessions, provider)
        result["catalog"]["apiSettingsDefaults"][provider] = {
            "provider": provider, "model": current.model, "approved": current.approved,
            "search_enabled": current.search_enabled, "search_approved": current.search_approved,
            "request_limit_usd": str(current.request_limit_usd),
            "input_price_per_1m": str(current.input_price_per_1m or ""),
            "output_price_per_1m": str(current.output_price_per_1m or ""),
            "search_price_per_1k": str(current.search_price_per_1k or ""),
            "request_token_limit": ai.request_token_limit, "timeout": ai.timeout}
    tts = tts_settings(state.sessions)
    result["formDefaults"]["video_save_tts"] = {
        key: tts[key] for key in ("enabled", "voice_id", "model", "job_limit", "commercial")
    }
    video = video_settings(state.sessions)
    if module == 'shorts':
        from newsflow.video.ai.production import model_ready
        from newsflow.video.ai.model_contracts import news_model_presets
        from newsflow.video.ai.settings import list_models
        from newsflow.creation.catalog import news_video_default
        result['catalog']['newsVideoPresets'] = news_model_presets()
        result['catalog']['newsVideoRegisteredPaths'] = [m.path for m in list_models(state.sessions)]
        result['catalog']['newsVideoModels'] = [
            {'path': model.path, 'label': model.label, 'resolution': model.resolution,
             'durations': list(model.durations), 'priceKnown': model.price_per_second is not None}
            for model in list_models(state.sessions) if model_ready(model)]
        result['catalog']['newsVideoDefault'] = news_video_default(state.sessions)
        selected_voice = next((v for v in result['catalog'].get('elevenVoices',[]) if v['id']==tts['voice_id']),None)
        result['catalog']['newsVideo'] = {'provider': video.provider, 'approved': video.approved,
            'ttsVoiceId': tts['voice_id'], 'ttsModel': tts['model'],
            'ttsVoiceLabel': selected_voice['label'] if selected_voice else '저장한 목소리',
            'ttsSampleAvailable': bool(selected_voice and selected_voice['hasSample'])}
        if not any(v["id"] == "elevenlabs" for v in result["catalog"]["voices"]):
            result["catalog"]["voices"].append({"id":"elevenlabs","label":"ElevenLabs · API 목소리"})
    result["formDefaults"]["video_ai_save_settings"] = {
        key: value(getattr(video, key))
        if key != "job_limit"
        else str(getattr(video, key))
        for key in (
            "provider",
            "host",
            "approved",
            "job_limit",
            "currency",
            "max_active",
            "timeout_minutes",
            "poll_seconds",
        )
    }
    try:
        voice, size, position = preview_preferences(state.sessions)
        speech = speech_preferences(state.sessions)
        result["formDefaults"]["voice_save"] = {
            "voice": voice,
            "rate": str(speech.rate),
            "pause_ms": str(speech.pause_ms),
        }
        result["formDefaults"]["voice_preview"] = dict(result["formDefaults"]["voice_save"])
        result["formDefaults"]["video_render"] = {"voice": voice, "font_size": size, "subtitle_y": position}
    except ValueError:
        pass
    result["policy"] = {
        "automaticRetry": False,
        "providerFallback": False,
        "paidReferenceEdit": False,
        "price": "견적·사용량·청구액은 별도입니다. 확인된 견적이 없으면 금액 미확정입니다.",
    }
    return result


@router.get("/api/studio/characters/{identifier}/reference")
def character_reference(request: Request, identifier: str):
    from newsflow.character.schema import CharacterError

    try:
        service = request.app.state.character
        job = service.read(identifier)
        path = service.folder(identifier) / "reference.png"
        if (
            path.is_symlink()
            or not path.is_file()
            or sha256(path.read_bytes()).hexdigest() != job.get("reference_sha256")
        ):
            raise ValueError
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})
    except (OSError, ValueError, CharacterError):
        raise HTTPException(404, "검증된 참조 PNG를 찾지 못했습니다.") from None


@router.get("/api/studio/local-voices")
def local_voices(request: Request):
    # Explicit user action only, same SAPI catalog as the existing voice page.
    from newsflow.easy_setup import voice_choice_catalog
    from newsflow.gui.voice_routes import _voices

    _all, korean, status, _report = _voices()
    return {
        "status": status,
        "voices": [
            {"id": row["name"], "label": row["label"], "available": row["available"]}
            for row in voice_choice_catalog(korean)
        ],
    }


@router.get("/api/studio/system-startup")
def system_startup(request: Request):
    from newsflow.gui.operations_routes import status

    record = status(request)
    return {key: record[key] for key in ("status", "revision", "prepared", "message") if key in record}



@router.get("/api/studio/production-context")
def core_production_context(request: Request, shorts_draft_id: int | None = None):
    """Reuse saved TOP3/analysis/script associations; never invoke a provider."""
    from .core_context import production_context
    with request.app.state.sessions() as session:
        if shorts_draft_id is not None:
            from fastapi.responses import JSONResponse
            from .news_short_status import current_short
            if not 0 < shorts_draft_id <= 2**63 - 1:
                raise HTTPException(422, "대본 번호를 확인하세요.")
            return JSONResponse(current_short(session, shorts_draft_id), headers={"Cache-Control": "no-store"})
        return production_context(session)
