from datetime import timedelta
import json
from types import SimpleNamespace
from uuid import uuid4

from newsflow.db.models import AppSetting, ProductionSchedule, ScheduledRun, utcnow
from newsflow.scheduler.content_workflow import stages_for
from newsflow.studio.read_models import trend_status


def test_restore_active_manual_unscheduled_and_count_received_clips(app):
    now = utcnow()
    run_id, schedule = uuid4().hex, uuid4().hex
    flow = {'mode':'trend_shorts','state':'ready','image_first_enabled':True,
            'artifacts':{'video':{'image_first_run_id':run_id},'scene_directions':{'plan_hash':'before'},
                         'narration_audio':{'plan_hash':'after'}}}
    flow['stage'] = stages_for(flow).index('wait_video')
    with app.state.sessions.begin() as session:
        for identifier, origin, date in ((run_id,'studio',now),(uuid4().hex,'reservation',now+timedelta(minutes=2))):
            parent = schedule if identifier == run_id else uuid4().hex
            session.add(ProductionSchedule(id=parent,name='쇼츠',kind='once',local_time='12:00',weekdays=[],options={}))
            session.flush()
            session.add(ScheduledRun(id=identifier,job_id=identifier,schedule_id=parent,
                scheduled_for=date,created_at=date,updated_at=date,status='interrupted',
                options={'execution_origin':origin,'content_workflow':flow},message='장면 검수'))
        session.add(AppSetting(key='trend.videos:'+run_id,value=json.dumps({'plan_hash':'after','scenes':[
            {'position':0,'state':'downloaded','sha256':'a'*64},{'position':1,'state':'pending'}]})))
    request = SimpleNamespace(app=app,state=SimpleNamespace(csrf='test'))
    for selected in ('',schedule):
        result = trend_status(request,selected)['collections']['runs']
        assert len(result)==1 and result[0]['id']==run_id
        progress=result[0]['progress']
        assert (progress['completedScenes'],progress['sceneCount'],progress['currentScene']) == (1,2,2)
        assert progress['sceneState']=='pending'
