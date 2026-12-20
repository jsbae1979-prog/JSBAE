"""Frozen full-video choices, stored alongside existing plans without a migration."""
import json
from copy import deepcopy

from newsflow.autopilot.production_options import freeze_options
from newsflow.db.models import AppSetting, AutopilotJob, IntelligenceRun
from newsflow.easy_setup import preview_preferences, speech_preferences
from newsflow.video.elevenlabs_tts import settings as elevenlabs_settings

from .model_contracts import check_model_contract
from .policy import OPENING_HEADLINE, check_prompt

DEFAULT_MODEL = "pixverse/v6/text-to-video"
COMMON_STYLE = "News B-roll: natural live-action style for concrete scenes or restrained graphics for abstract ideas. Stable objects and subtle motion; no text, logos, identifiable faces or transformations."


def read_contract(session, plan_id):
    row = session.get(AppSetting, f"ai_plan_contract:{plan_id}")
    return json.loads(row.value) if row else None


def write_contract(session, plan_id, value):
    session.add(AppSetting(key=f"ai_plan_contract:{plan_id}", value=json.dumps(value, ensure_ascii=False)))


def model_ready(model):
    return model is not None and model.confirmed and check_model_contract(
        model.path, model.durations, model.resolution)[0] == "PASS"


def draft_choices(sessions, draft, *, external_consent=False):
    """Prefer the original job snapshot; never silently adopt another voice/model."""
    with sessions() as session:
        run = session.get(IntelligenceRun, draft.run_id)
        ctx = run.options.get("production_context", {}) if run else {}
        job_id = run.options.get("autopilot_job_id") if run else None
        job = session.get(AutopilotJob, job_id) if job_id else None
        choices = (job.stage_results or {}).get("request", {}).get("production_options") if job else None
        choices = choices or ctx.get("production_options")
    if choices:
        snapshot = deepcopy(choices)
        snapshot["video_provider"] = "higgsfield"  # This new plan explicitly chooses full AI video.
        return freeze_options(snapshot, choices.get("voice"))
    voice = ctx.get("initial_voice") if ctx.get("production_options_version") == 1 else None
    voice = voice or preview_preferences(sessions)[0]
    options = {"version": 1, "script_review": ctx.get("script_review", True),
               "video_provider": "higgsfield", "external_tts_consent": external_consent}
    if voice == "elevenlabs":
        from ..news_narrator import for_news_draft
        options["elevenlabs"] = for_news_draft(elevenlabs_settings(sessions), draft.sources)
        if ctx.get("trend_voice_id"):
            options["elevenlabs"]["voice_id"] = ctx["trend_voice_id"]
    return freeze_options(options, voice)


def speech_snapshot(sessions):
    speech = speech_preferences(sessions)
    return {"rate": speech.rate, "pause_ms": speech.pause_ms}


def opening_headline_prompt(topic, detail, visual):
    from ..news_headline import make_brief
    return make_brief(topic, detail, visual)


def scene_prompt(title, caption, index, *, material="", narration=""):
    """Build an editable scene brief from the script without a provider call."""
    from .policy import PromptPolicyError

    def safe(value, limit):
        text = " ".join(str(value or "").split())[:limit]
        if not text:
            return ""
        try:
            return check_prompt(text)
        except PromptPolicyError:
            return ""

    visual, detail = safe(material, 150), safe(caption, 60)
    spoken, topic = safe(narration, 130), safe(title, 90)
    if any(term in visual.casefold() for term in ('스마트폰', '휴대폰', 'phone', '앱 화면', 'screen', '모니터', 'monitor')):
        # Keep the subject when a screen-based idea cannot be used: a generic
        # blank composition can otherwise lose the article entirely.
        context = ' '.join((topic, detail, spoken)).casefold()
        if any(term in context for term in ('축구', '월드컵', 'football', 'soccer')):
            visual = 'A football on grass with a generic stadium in the background, no visible screens'
        else:
            visual = ''
    if index == 0:
        return opening_headline_prompt(topic, detail or spoken, visual)
    framing = ("A wide establishing view", "A focused medium view", "A close detail view",
               "A steady wider view", "A calm closing view")[index % 5]
    parts = [COMMON_STYLE, "One continuous shot, with one simple natural movement."]
    if not visual:
        parts.append(framing + ".")
    if visual:
        parts.append(f"Scene visual idea: {visual}.")
    if detail:
        parts.append(f"Scene context: {detail}.")
    if spoken and not visual:
        parts.append(f"Narration context: {spoken}.")
    if topic and not visual:
        parts.append(f"Topic: {topic}.")
    parts.append("Use a generic illustrative setting; do not invent specific facts or depict an actual event.")
    return check_prompt(" ".join(parts)[:600])


def completed_render(session, draft_id, choices, duration):
    """Read-only bridge back to Autopilot; no synthesis, provider calls or approval changes."""
    from sqlalchemy import select

    from newsflow.db.models import AIVideoPlan, ContentDraft, RenderJob, VideoProject
    draft = session.get(ContentDraft, draft_id) if draft_id else None
    if not draft:
        return None
    plans = session.scalars(select(AIVideoPlan).where(
        AIVideoPlan.draft_id == draft.id, AIVideoPlan.draft_revision == draft.revision,
        AIVideoPlan.duration == duration, AIVideoPlan.status == "composed").order_by(AIVideoPlan.id.desc()))
    for plan in plans:
        contract = read_contract(session, plan.id)
        render = session.get(RenderJob, plan.render_job_id) if plan.render_job_id else None
        project = session.get(VideoProject, render.project_id) if render else None
        if (contract and contract["production"] == choices and project and project.preview_only
                and render.status == "success" and render.metadata_json.get("playable")):
            return render
    return None
