"""Restart the scheduler over saved SQLite rows without contacting a provider."""
import hashlib
import json
from datetime import timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from newsflow.db.models import AppSetting, Base, ScheduledRun, utcnow
from newsflow.scheduler.content_workflow import stages_for
from newsflow.scheduler.service import Scheduler
from newsflow.studio.read_models import scheduled_run_progress


@pytest.mark.parametrize(('status', 'next_state', 'tampered', 'expected'), [
    ('interrupted', 'submitted', False, True),
    ('running', 'pending', False, True),
    ('running', 'submitting', False, False),
    ('running', 'submitted', True, False),
    ('cancelled', 'submitted', False, False),
])
def test_restart_from_exact_clip_and_request(tmp_path, monkeypatch, status, next_state, tampered, expected):
    engine = create_engine('sqlite:///' + str(tmp_path / 'app.db'))
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine)
    run = uuid4().hex
    folder = tmp_path / 'trend-scene-videos' / run
    folder.mkdir(parents=True)
    filename = f'trend-{run}-scene-000.mp4'
    data = b'saved clip'
    (folder / filename).write_bytes(b'changed' if tampered else data)
    scenes = [{'position':0, 'state':'downloaded', 'filename':filename, 'sha256':hashlib.sha256(data).hexdigest()},
              {'position':1, 'state':next_state}, {'position':2, 'state':'pending'}]
    if next_state == 'submitted':
        scenes[1]['provider_request_id'] = 'accepted-request-2'
    flow = {'mode':'trend_shorts', 'state':'ready', 'image_first_enabled':True, 'artifacts':{
        'scene_directions':{'plan_hash':'a'*64}, 'video':{'image_first_run_id':run}}}
    flow['stage'] = stages_for(flow).index('wait_video')
    with sessions.begin() as session:
        session.add(ScheduledRun(id=run, schedule_id=uuid4().hex, job_id=run, scheduled_for=utcnow(),
            updated_at=utcnow()-timedelta(days=1), status=status, options={'content_workflow':flow},
            message='영상·음성 합성 단계: 요청 결과를 확인해 주세요. 자동 재요청하지 않습니다.'))
        for prefix in ('videos','keyframes'):
            session.add(AppSetting(key=f'trend.{prefix}:{run}', value=json.dumps({'plan_hash':'a'*64,'scenes':scenes})))
    scheduler = Scheduler(sessions, tmp_path, None, content_factory=Mock())
    monkeypatch.setattr('newsflow.scheduler.content_workflow.validate_authorization', lambda *_: {})
    dispatch = Mock()
    monkeypatch.setattr(scheduler, '_dispatch_content', dispatch)
    scheduler.tick()
    with sessions() as session:
        row = session.get(ScheduledRun, run)
        if expected:
            dispatch.assert_called_once_with(run)
            assert row.options['scene_restart']['restored'] == 1
            progress = scheduled_run_progress(row, None, session)
            assert '1개 복구' in progress['label'] and '2/3번 장면' in progress['detail']
            assert ('접수 완료' in progress['detail']) == (next_state == 'submitted')
            assert json.loads(session.get(AppSetting,'trend.videos:'+run).value)['scenes'] == scenes
        else:
            dispatch.assert_not_called()
            assert row.status in {'cancelled','interrupted'}
    engine.dispose()


@pytest.mark.parametrize('partial', [True, False])
def test_interrupted_download_compares_existing_bytes(tmp_path, partial):
    from types import SimpleNamespace
    from bat_distribution.scheduled_trend_video_authority import _ScopedVideo
    from newsflow.scheduler.content_workflow import WorkflowError
    from newsflow.video.ai.contracts import FetchResult
    run = uuid4().hex
    folder = tmp_path/'trend-scene-videos'/run
    folder.mkdir(parents=True)
    target = folder/f'trend-{run}-scene-001.mp4'
    target.write_bytes(b'clip' if partial else b'other')
    status = SimpleNamespace(state='completed')
    owner = SimpleNamespace(profile=tmp_path, active=lambda:{'status':status, 'run_id':run,'position':1})
    client = Mock(model='kling')
    def fetch(_, path, cancel):
        path.write_bytes(b'clip contents')
        return FetchResult(path,13,hashlib.sha256(path.read_bytes()).hexdigest(),'fixture')
    client.fetch.side_effect = fetch
    scoped = _ScopedVideo(owner, client)
    if partial:
        assert scoped.fetch(status,target).path == target
        assert target.read_bytes() == b'clip contents'
    else:
        with pytest.raises(WorkflowError):
            scoped.fetch(status,target)
        assert target.read_bytes() == b'other'
    client.fetch.assert_called_once()
    client.submit_scene.assert_not_called()
