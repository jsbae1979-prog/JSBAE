"""Scoped scheduled news-short steps, composed from existing news/video services."""
from dataclasses import asdict, replace
from newsflow.db.models import IntelligenceRun, ContentDraft
from newsflow.intelligence.api_settings import read_api_settings, APIBudgetService, _prices
from newsflow.intelligence.api_providers import MAX_REQUEST_BYTES
from newsflow.intelligence.provider import Options
from newsflow.shortform import read as read_shortform
from newsflow.scheduler.content_workflow import WorkflowError
from newsflow.scheduler.news_video_workflow import NewsVideoStages
from .scheduled_feed_authority import script_step, news_video_step
from .scheduled_news_image_adapter import NewsImageAdapter


class NewsShortsAdapter(NewsImageAdapter):
    def __init__(self, app, analysis_access, video_access, run_id, policy):
        super().__init__(app,analysis_access,None,run_id,policy)
        self.video_access=video_access
        def start(plan):
            video_access.video.manual_scope_plan_id=plan
            video_access.original_wake()
        self.video_steps=NewsVideoStages(app.state.video_ai,app.state.unified_publishing.local,
            model_path=policy['video_model'],voice=policy['voice'],
            quote_scope=lambda plan:news_video_step(video_access,run_id,plan,phase='quote'),
            submit_scope=lambda plan:news_video_step(video_access,run_id,plan,phase='submit'),
            start_worker=start)

    def quote(self, stage, context):
        if stage == 'analyze': return super().quote(stage,context)
        if stage == 'script':
            setting=read_api_settings(self.app.state.sessions,self.policy['analysis_provider'])
            if setting.model != self.policy['analysis_model'] or not setting.approved:
                raise WorkflowError('예약된 대본 공급사 설정을 확인하세요.')
            upper=APIBudgetService._cost({'prompt_tokens':MAX_REQUEST_BYTES,'completion_tokens':2200,'search_calls':0},_prices(setting))
            if upper > setting.request_limit_usd:
                raise WorkflowError('대본 요청 한도를 확인하세요.')
            from newsflow.intelligence.provider import Options, prompt_version, prompt_options
            tokens = prompt_options(Options(setting.model, max_tokens=2200), 'script', prompt_version()).max_tokens
            writer = APIBudgetService._cost({'prompt_tokens':MAX_REQUEST_BYTES,'completion_tokens':tokens,'search_calls':0},_prices(setting))
            review = APIBudgetService._cost({'prompt_tokens':MAX_REQUEST_BYTES,'completion_tokens':1800,'search_calls':0},_prices(setting))
            if max(writer,review) > setting.request_limit_usd:
                raise WorkflowError('대본 작성·원문 검사 비용 한도를 확인하세요.')
            return str(writer + review)
        if stage == 'video': return self.video_steps.quote(context)
        raise WorkflowError('예약 제작 단계를 확인하세요.')

    def execute(self, stage, context, request_id):
        if stage in {'collect','analyze'}: return super().execute(stage,context,request_id)
        if stage == 'script':
            analysis_id=(context['artifacts'].get('analyze') or {}).get('analysis_id')
            with self.app.state.sessions() as session:
                analysis=session.get(IntelligenceRun,analysis_id)
                if not analysis or analysis.kind!='analysis' or analysis.status!='success':
                    raise WorkflowError('TOP 3 분석 결과를 확인하세요.')
                item=next((x for x in analysis.result.get('ranking',[]) if x.get('rank')==1),None)
                if not item or not item.get('article_ids'):
                    raise WorkflowError('선정한 뉴스를 확인하세요.')
                if analysis.provider!=self.policy['analysis_provider'] or analysis.options.get('model')!=self.policy['analysis_model']:
                    raise WorkflowError('뉴스 분석과 대본 모델이 다릅니다.')
                from newsflow.intelligence.news_running_time import coverage
                ids=list(item['article_ids'])
                duration=coverage(item, analysis.evidence.get('articles', []))['seconds']
            profile=asdict(replace(read_shortform(self.app.state.sessions),enabled=True,target_seconds=duration)) if duration <= 35 else None
            provider,model=self.policy['analysis_provider'],self.policy['analysis_model']
            with script_step(self.analysis_access,self.run_id,provider,model,analysis_id):
                service=self.analysis_access.service(None,provider)
                draft_id=service.generate(analysis_id,duration,provider,True,Options(model,timeout=60,max_tokens=2200),
                                          article_ids=ids,shortform_profile=profile)
                from newsflow.intelligence.news_source_review import verify_saved
                verify_saved(service,draft_id)
            with self.app.state.sessions() as session:
                draft=session.get(ContentDraft,draft_id)
                if not draft or draft.duration!=duration:
                    raise WorkflowError('완성된 뉴스 대본을 확인하세요.')
            return {'draft_id':draft_id,'duration':duration}
        if stage == 'prepare_video': return self.video_steps.prepare(context)
        if stage == 'video': return self.video_steps.submit(context)
        if stage == 'drafts': return self.video_steps.drafts(context,self.run_id)
        raise WorkflowError('예약 제작 단계를 확인하세요.')

    def poll_video(self, context):
        return self.video_steps.poll(context)
