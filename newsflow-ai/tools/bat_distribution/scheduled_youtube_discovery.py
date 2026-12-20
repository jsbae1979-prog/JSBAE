"""Search public metadata with the account explicitly frozen in a schedule."""
from threading import current_thread
from uuid import UUID, uuid5

from newsflow.db.models import ProductionSchedule, ScheduledRun
from newsflow.scheduler.content_workflow import WorkflowError, validate_authorization
from newsflow.trend.youtube_metadata import YouTubeMetadata, public_metadata_transport
from bat_distribution.youtube_access import _REQUEST


class ScheduledYouTubeDiscovery:
    def __init__(self, app, run_id, owner, *, transport=public_metadata_transport):
        self.app, self.run_id, self.owner, self.transport = app, run_id, owner, transport

    def search(self, topic, *, limit, reference_video_id=None):
        scheduler = getattr(self.app.state, 'scheduler', None)
        if not scheduler or scheduler.thread is not current_thread() or scheduler.stop.is_set():
            raise WorkflowError('예약 실행기에서 유튜브 검색을 진행하세요.')
        with self.app.state.sessions() as session:
            run = session.get(ScheduledRun, self.run_id)
            schedule = session.get(ProductionSchedule, run.schedule_id) if run else None
            if not run or run.status != 'running':
                raise WorkflowError('예약 실행 기록을 확인하세요.')
            policy = validate_authorization(schedule, run)
            flow = run.options['content_workflow']
            if (policy['mode'] != 'trend_shorts' or topic != policy['topic'] or limit != 5
                    or reference_video_id != policy.get('reference_video_id')
                    or flow['state'] != 'inflight' or flow['stage'] != 0
                    or flow.get('request_id') != uuid5(UUID(self.run_id), 'discover').hex):
                raise WorkflowError('예약된 검색 주제와 계정을 확인하세요.')
            account_id = policy['youtube_account_id']
        token = _REQUEST.set(self.owner)
        try:
            bundle, _channel_id = self.app.state.youtube.access_for_upload(account_id, consent=True)
            client = YouTubeMetadata(self.transport, access_token=bundle.access_token.get_secret_value())
            if reference_video_id:
                return [client.reference_by_id(reference_video_id)]
            found = client.search(topic, limit=limit)
            return found[:1] if policy.get('reference_analysis_enabled') is True else found
        finally:
            _REQUEST.reset(token)
