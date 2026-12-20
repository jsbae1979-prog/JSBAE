"""Plan, submit once and observe an existing AI news-video service."""
from contextlib import AbstractContextManager
from decimal import Decimal
from typing import Callable
from newsflow.db.models import AIVideoPlan, AIVideoScene, RenderJob
from newsflow.video.ai.production import read_contract
from sqlalchemy import select
from .content_workflow import WorkflowError, amount
from newsflow.shortform import allowed_duration
from .video_drafts import create_news_video_drafts


class NewsVideoStages:
    def __init__(self, video, publishing, *, model_path, voice, quote_scope: Callable[[int], AbstractContextManager],
                 submit_scope: Callable[[int], AbstractContextManager], start_worker: Callable[[int], None]):
        self.video, self.publishing, self.sessions = video, publishing, video.sessions
        self.model_path, self.voice = model_path, voice
        self.quote_scope, self.submit_scope, self.start_worker = quote_scope, submit_scope, start_worker

    def prepare(self, context):
        script = context.get('artifacts', {}).get('script') or {}
        draft, duration = script.get('draft_id'), script.get('duration')
        if type(draft) is not int or draft < 1 or not allowed_duration(duration, True):
            raise WorkflowError('대본과 영상 길이를 확인하세요.')
        plan_id = self.video.create_plan(draft, duration, mode='full', model_path=self.model_path,
                                         external_tts_consent=self.voice == 'elevenlabs')
        with self.sessions() as session:
            plan = session.get(AIVideoPlan, plan_id)
            contract = read_contract(session, plan_id)
            if (not plan or plan.draft_id != draft or plan.provider != 'higgsfield' or not contract
                    or (contract.get('model') or {}).get('path') != self.model_path
                    or (contract.get('production') or {}).get('voice') != self.voice):
                raise WorkflowError('영상 계획과 음성 설정을 확인하세요.')
            revision = plan.revision
        with self.quote_scope(plan_id):
            quote = self.video.estimate(plan_id)
        if quote.get('currency') != 'USD' or quote.get('can_submit') is not True:
            raise WorkflowError('영상 공급사의 견적과 설정을 확인하세요.')
        total = str(amount(quote.get('total')))
        if Decimal(total) <= 0:
            raise WorkflowError('영상 제작 예상 비용을 확인하세요.')
        return {'plan_id':plan_id, 'revision':revision, 'total':total, 'draft_id':draft}

    def quote(self, context):
        plan = context.get('artifacts', {}).get('prepare_video') or {}
        if type(plan.get('plan_id')) is not int or plan['plan_id'] < 1:
            raise WorkflowError('예약된 영상 계획을 확인하세요.')
        return str(amount(plan.get('total')))

    def submit(self, context):
        plan = context.get('artifacts', {}).get('prepare_video') or {}
        plan_id, revision = plan.get('plan_id'), plan.get('revision')
        if type(plan_id) is not int or type(revision) is not int:
            raise WorkflowError('예약된 영상 계획을 확인하세요.')
        with self.submit_scope(plan_id):
            self.video.confirm_automatic_preview(plan_id, revision, str(amount(plan.get('total'))), True)
            self.start_worker(plan_id)
        return {'plan_id':plan_id}

    def poll(self, context):
        plan_id = (context.get('artifacts', {}).get('video') or {}).get('plan_id')
        if type(plan_id) is not int or plan_id < 1:
            raise WorkflowError('영상 작업을 확인하세요.')
        with self.sessions() as session:
            plan = session.get(AIVideoPlan, plan_id)
            if not plan:
                raise WorkflowError('영상 계획을 찾지 못했습니다.')
            scenes = list(session.scalars(select(AIVideoScene).where(AIVideoScene.plan_id == plan_id)))
            render = session.get(RenderJob, plan.render_job_id) if plan.render_job_id else None
            if render and render.status == 'success':
                return {'status':'success','render_id':render.id}
            if (plan.status == 'compose_failed' or (render and render.status not in {'queued','running','success'})
                    or any(scene.status in {'failed','unknown','nsfw','canceled'} for scene in scenes)):
                return {'status':'failed'}
            if (not render and plan.confirmed_at is not None
                    and (self.video.thread is None or not self.video.thread.is_alive())):
                return {'status':'interrupted'}
            return {'status':'running'}

    def drafts(self, context, run_id):
        result = context.get('artifacts', {}).get('wait_video') or {}
        return {'draft_ids':create_news_video_drafts(self.publishing,run_id,result.get('render_id'),context['platforms'])}
