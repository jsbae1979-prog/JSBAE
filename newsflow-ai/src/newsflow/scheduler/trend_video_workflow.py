"""Use the existing video and local-draft stages for verified trend stories."""
from decimal import Decimal
from newsflow.db.models import AIVideoPlan
from newsflow.shortform import allowed_duration
from newsflow.video.ai.production import read_contract
from newsflow.scheduler.content_workflow import WorkflowError, amount
from newsflow.scheduler.news_video_workflow import NewsVideoStages


class TrendVideoStages(NewsVideoStages):
    def __init__(self, *args, run_id, durations, **kwargs):
        super().__init__(*args, **kwargs)
        self.run_id = run_id
        self._durations = tuple(durations)

    def durations(self):
        return self._durations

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
                    or contract.get('origin') != 'original_trend_story'
                    or (contract.get('model') or {}).get('path') != self.model_path
                    or (contract.get('production') or {}).get('voice') != self.voice
                    or tuple((contract.get('model') or {}).get('durations') or ()) != self._durations):
                raise WorkflowError('트렌드 영상 계획과 음성·모델 설정을 확인하세요.')
            revision = plan.revision
        with self.quote_scope(plan_id):
            quote = self.video.estimate(plan_id)
        if quote.get('currency') != 'USD' or quote.get('can_submit') is not True:
            raise WorkflowError('영상 공급사의 견적과 설정을 확인하세요.')
        total = str(amount(quote.get('total')))
        if Decimal(total) <= 0:
            raise WorkflowError('영상 제작 예상 비용을 확인하세요.')
        return {'plan_id': plan_id, 'revision': revision, 'total': total, 'draft_id': draft}

    def drafts(self, context):
        return super().drafts(context, self.run_id)
