"""Scheduled RSS -> TOP-3 images -> local drafts via existing app services.

This is an internal adapter: the caller must run it inside the scheduler lock
with a durably authorized schedule and bind the two provider scopes.
"""
from newsflow.db.models import IntelligenceRun
from newsflow.intelligence.api_settings import read_api_settings
from newsflow.intelligence.provider import Options
from newsflow.intelligence.curation import CURATION_TIMEOUT_SECONDS, WORKSPACE_TOP_K, curation_output_tokens
from newsflow.news.analysis_candidates import shortlist
from newsflow.news.curator import Curator
from newsflow.scheduler.feed_workflow import FeedStages, stored_quote_bound
from newsflow.scheduler.feed_drafts import create_feed_drafts
from newsflow.scheduler.content_workflow import WorkflowError
from .scheduled_feed_authority import analysis_step, feed_step


class NewsImageAdapter:
    def __init__(self, app, analysis_access, image_access, run_id, policy):
        self.app, self.analysis_access, self.image_access = app, analysis_access, image_access
        self.run_id, self.policy = run_id, dict(policy)
        feeds = app.state.top_three_feeds
        self.feeds = feeds
        self.bridge = (FeedStages(feeds, self.policy['image_selection'],
            quote_max=lambda row, rank: stored_quote_bound(feeds, row, rank), run_step=self._image_step)
            if self.policy.get('mode') == 'news_images' else None)

    def _image_step(self, batch_id, request_id):
        stage = self._state()['stage']
        rank = stage - 2
        with feed_step(self.image_access, self.run_id, batch_id, rank):
            self.feeds.step(batch_id, consent=True, reviewed=True)

    def _state(self):
        from newsflow.db.models import ScheduledRun
        with self.app.state.sessions() as s:
            run = s.get(ScheduledRun, self.run_id)
            if not run: raise WorkflowError('예약 실행 기록을 확인하세요.')
            return dict(run.options['content_workflow'])

    def quote(self, stage, context):
        if stage == 'analyze':
            from newsflow.intelligence.api_settings import APIBudgetService, _prices
            from newsflow.intelligence.api_providers import MAX_CURATION_REQUEST_BYTES, MAX_REQUEST_BYTES
            setting = read_api_settings(self.app.state.sessions, self.policy['analysis_provider'])
            if setting.model != self.policy['analysis_model'] or not setting.approved:
                raise WorkflowError('예약된 뉴스 분석 설정을 확인하세요.')
            bound = MAX_CURATION_REQUEST_BYTES if self.policy['analysis_provider'] == 'claude_api' else MAX_REQUEST_BYTES
            upper = APIBudgetService._cost({'prompt_tokens':bound,
                'completion_tokens':curation_output_tokens(self.policy['analysis_provider'], setting.model),
                'search_calls':0}, _prices(setting))
            if upper > setting.request_limit_usd:
                raise WorkflowError('뉴스 분석 요청 한도를 확인하세요.')
            return str(upper)
        return self.bridge.quote(stage, context)

    def execute(self, stage, context, request_id):
        if stage == 'collect':
            from newsflow.news.ranking import CATEGORIES
            curator = Curator(self.app.state.coordinator)
            # Category RSS reuses the curator's public collector directly. The
            # installed registered-feed filter intentionally excludes the
            # disabled generic Google News source used by the legacy path.
            identifier = curator.refresh(permission=True, categories=list(CATEGORIES))
            current = curator.context()
            if not current['ready'] or current['run_id'] != identifier:
                raise WorkflowError('새 뉴스 수집 결과를 확인하세요.')
            return {'collection_id':identifier}
        if stage == 'analyze':
            current = Curator(self.app.state.coordinator).context()
            if not current['ready'] or current['run_id'] != context['artifacts']['collect']['collection_id']:
                raise WorkflowError('수집된 뉴스가 변경됐습니다.')
            candidates, _ = shortlist(current['articles'])
            ids = sorted(a.id for a in candidates)
            provider, model = self.policy['analysis_provider'], self.policy['analysis_model']
            with analysis_step(self.analysis_access, self.run_id, provider, model):
                service = self.analysis_access.service(None, provider)
                result = service.analyze(ids, provider, True,
                    Options(model, timeout=CURATION_TIMEOUT_SECONDS, max_tokens=curation_output_tokens(provider, model)),
                    curate=True, trend_snapshot={**current['snapshot'], 'collection_context_id':current['run_id']},
                    curation_top_k=WORKSPACE_TOP_K)
            with self.app.state.sessions() as s:
                row = s.get(IntelligenceRun, result)
                if not row or row.status != 'success' or row.kind != 'analysis':
                    raise WorkflowError('TOP 3 분석 결과를 확인하세요.')
            return {'analysis_id':result}
        if stage == 'prepare_images':
            result = self.bridge.prepare(context)
            row = self.feeds.get(result['batch_id'])
            self.feeds.cost_review(row.id, row.result['revision'])
            return result
        if stage.startswith('image_'):
            return self.bridge.generate(stage, context, request_id)
        if stage == 'drafts':
            return {'draft_ids':create_feed_drafts(self.feeds, context['artifacts']['prepare_images']['batch_id'],
                                                   context['platforms'])}
        raise WorkflowError('예약 제작 단계를 확인하세요.')
