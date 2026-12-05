"""Create idempotent, unreviewed local drafts for a completed news video."""
from uuid import UUID, uuid5

from newsflow.db.models import RenderJob, VideoProject, ContentDraft, IntelligenceRun
from newsflow.publishing.metadata import suggest_metadata
from .content_workflow import WorkflowError

PLATFORMS = frozenset({'instagram', 'youtube', 'tiktok'})


def _trend_posting_copy(session, project):
    """Read copy only from the receipt-bound candidate used by this render."""
    from newsflow.trend.storage import verified_plan, selected_story_candidate
    from newsflow.db.models import AIVideoPlan
    from newsflow.video.ai.production import read_contract
    from newsflow.video.service import VideoError, composition_scenes
    from newsflow.publishing.service import PublishingService, PublishingError
    draft = session.get(ContentDraft, project.draft_id)
    plan = verified_plan(session, draft)
    if plan is None or not isinstance(project.snapshot, dict):
        return None
    content = plan.get('content', {})
    if project.title != content.get('title') or project.snapshot.get('title') != content.get('title'):
        return None
    run = session.get(IntelligenceRun, draft.run_id)
    try:
        if project.snapshot.get('scenes') != content.get('scenes'):
            # The composer may have added verified dialogue to a previously empty caption.
            ai = session.get(AIVideoPlan, project.ai_plan_id) if project.ai_plan_id else None
            if (not ai or ai.draft_id != draft.id or ai.draft_revision != project.snapshot.get('draft_revision')
                    or ai.draft_revision != draft.revision):
                return None
            contract = read_contract(session, ai.id) or {}
            expected = composition_scenes(draft, contract.get('image_first') or {})
            if project.snapshot.get('scenes') != expected:
                return None
        selected = selected_story_candidate(run.result['selection_evidence'], run.result['story'],
                                            narration_enabled=run.result.get('narration_enabled', True))
        if selected.posting_copy is None:
            return None
        copy = selected.posting_copy
        tags = ' '.join('#' + tag for tag in copy.hashtags)
        PublishingService.input('youtube', copy.title, copy.description, tags, 'unreviewed')
        return {'title': copy.title, 'description': copy.description, 'hashtags': tags}
    except (AttributeError, KeyError, TypeError, ValueError, VideoError, PublishingError):
        return None


def create_news_video_drafts(publishing, run_id, render_id, platforms):
    if (not isinstance(platforms, list) or not platforms or
            any(p not in PLATFORMS for p in platforms) or type(render_id) is not int or render_id < 1):
        raise WorkflowError('게시 초안 대상과 완성 영상을 확인하세요.')
    try:
        namespace = UUID(run_id)
    except (TypeError, ValueError, AttributeError):
        raise WorkflowError('예약 실행 기록을 확인하세요.') from None
    with publishing.sessions() as session:
        render = session.get(RenderJob, render_id)
        project = session.get(VideoProject, render.project_id) if render else None
        if not render or not project or render.status != 'success':
            raise WorkflowError('완성된 뉴스 영상을 확인하세요.')
        metadata = _trend_posting_copy(session, project) or suggest_metadata(project.title, project.snapshot, project.sources)
    if not metadata['title']:
        raise WorkflowError('영상의 제목과 대본을 확인하세요.')
    identifiers=[]
    for platform in sorted(set(platforms)):
        identifier = publishing.create(render_id, platform, metadata['title'], metadata['description'], metadata['hashtags'],
            content_reviewed=False, copyright_confirmed=False, sources_confirmed=False,
            ai_disclosure='unreviewed', autopilot_task_id=uuid5(namespace, 'draft:' + platform).hex)
        identifiers.append(identifier)
    return identifiers
