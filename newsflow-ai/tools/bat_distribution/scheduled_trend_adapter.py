"""Construct a trend schedule from the existing app services and a discovery client."""
from newsflow.intelligence.api_settings import APIBudgetService, _prices, read_api_settings
from newsflow.intelligence.api_providers import MAX_REQUEST_BYTES
from newsflow.scheduler.content_workflow import WorkflowError
from newsflow.scheduler.trend_video_workflow import TrendVideoStages
from newsflow.trend.adapter import TrendShortsAdapter
from newsflow.trend.storage import TrendStorage
from newsflow.trend.transcript import KoreanCaptionSource
from newsflow.video.ai.production import model_ready
from newsflow.video.ai.settings import list_models
from .scheduled_feed_authority import news_video_step
from .scheduled_trend_authority import ScopedTrendAuthor
from .scheduled_trend_audio import ScheduledAudioTranscript


def create_trend_adapter(app, video_access, run_id, policy, discovery):
    if discovery is None:
        raise WorkflowError('유튜브 검색 연결을 확인하세요.')
    model = next((item for item in list_models(app.state.sessions) if item.path == policy['video_model']), None)
    if not model or not model_ready(model):
        raise WorkflowError('예약된 영상 모델을 확인하세요.')
    def quote(provider, model_name, output_tokens=3000):
        setting = read_api_settings(app.state.sessions, provider)
        if not setting.approved or setting.model != model_name:
            raise WorkflowError('예약된 스토리 모델을 확인하세요.')
        bound = APIBudgetService._cost({'prompt_tokens': MAX_REQUEST_BYTES, 'completion_tokens': output_tokens,
                                         'search_calls': 0}, _prices(setting))
        if provider != 'claude_api' and bound > setting.request_limit_usd:
            raise WorkflowError('스토리 요청 한도를 확인하세요.')
        return str(bound)
    def start(plan):
        video_access.video.manual_scope_plan_id = plan
        video_access.original_wake()
    stage_class, extra = TrendVideoStages, {}
    if policy.get('image_first_enabled') is True:
        from newsflow.scheduler.image_first_trend_video import ImageFirstTrendVideoStages
        access = getattr(app.state, 'trend_image_video_access', None)
        if access is None:
            raise WorkflowError('장면 이미지 기반 영상 연결을 확인하세요.')
        stage_class, extra = ImageFirstTrendVideoStages, {'policy': policy, 'access': access}
    video = stage_class(app.state.video_ai, app.state.unified_publishing.local, run_id=run_id,
        durations=model.durations, model_path=policy['video_model'], voice=policy['voice'],
        quote_scope=lambda plan: news_video_step(video_access, run_id, plan, phase='quote'),
        submit_scope=lambda plan: news_video_step(video_access, run_id, plan, phase='submit'),
        start_worker=start, **extra)
    captions = KoreanCaptionSource(app.state.config.data_dir) if policy.get('reference_analysis_enabled') is True else None
    audio = ScheduledAudioTranscript(app, run_id) if policy.get('reference_audio_enabled') is True else None
    return TrendShortsAdapter(policy=policy, discovery=discovery, author=ScopedTrendAuthor(app, run_id),
                              author_quote=quote, storage=TrendStorage(app.state.sessions, policy['analysis_provider']),
                              video=video, transcripts=captions, audio=audio)
