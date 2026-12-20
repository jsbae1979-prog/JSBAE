from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from bat_distribution import scheduled_scene_inspection as checks
from newsflow.db.models import AppSetting, Base
from newsflow.trend import keyframe_journal, scene_video_journal
from newsflow.trend.keyframe_plan import compile_keyframes
from newsflow.trend.scene_inspection import InspectionRequired, request_key
from newsflow.trend.scene_sequence import SceneSequence
from newsflow.trend.scene_video_journal import SceneVideoJournal
from test_trend_keyframe_plan import STORY, DIRECTIONS


@pytest.fixture
def setup(tmp_path, monkeypatch):
    sessions = sessionmaker(create_engine('sqlite:///'+str(tmp_path/'work.db')))
    Base.metadata.create_all(sessions.kw['bind'])
    run = uuid4().hex
    plan = compile_keyframes(STORY,DIRECTIONS,continuation_supported=True)
    raw = b'approved opening'
    digest = sha256(raw).hexdigest()
    path = tmp_path/'still.png'
    path.write_bytes(raw)
    author = Mock()
    author.generate.return_value = dict(result='pass',observation='출구가 보입니다.',correction='')
    app = SimpleNamespace(state=SimpleNamespace(sessions=sessions, character_authoring=author,
        character=SimpleNamespace(_character_authoring_connection=object()),
        image_studio=SimpleNamespace(asset=lambda name:path), video=SimpleNamespace(engine=SimpleNamespace(ffmpeg=None))))
    ctx={'run_id':run,'plan':plan,'prepared':{'scene_inspection_unit_usd':'.2','visual_review_reserve_usd':'1.2',
        'scene_repair_image_usd':'.50','visual_review_output_tokens':2400},
        'policy':{'analysis_provider':'claude_api','analysis_model':'claude-sonnet-4-6'}}
    images=keyframe_journal.KeyframeJournal(sessions).create(run,plan,selection={'id':'test'},reserves=['.5','0'],
                                                           limit='1',authorized=True)
    images['scenes'][0].update(state='success',sha256=digest,asset='studio-'+digest+'.png')
    with sessions.begin() as session:
        session.get(AppSetting,keyframe_journal._key(run)).value = json.dumps(images)
    video=SceneVideoJournal(sessions)
    video.create(run,plan,model='kling',remaining_limit='2',authorized=True)
    ctx['images']=images
    access=SimpleNamespace(app=app,active=lambda:ctx)
    monkeypatch.setattr('newsflow.scheduler.content_runner._set_status',lambda *args:None)
    monkeypatch.setattr(checks,'evidence', lambda **kw:b'sampled actual frames')
    monkeypatch.setattr(checks,'trend_identity_reference',lambda *args,**kw:[])
    return SimpleNamespace(ctx=ctx,sessions=sessions,author=author,access=access,folder=tmp_path,
        check=lambda:checks.inspector(access,ctx,tmp_path),frame={'path':path,'sha256':digest},video=video)


def test_confirmed_opening_reused_and_unknown_never_resent(setup):
    s=setup
    s.check()('opening',0,s.frame,None)
    s.check()('opening',0,s.frame,None)
    assert s.author.generate.call_count==1
    with pytest.raises(InspectionRequired):
        s.check()('opening',0,dict(s.frame,sha256='0'*64),None)
    s.author.generate.side_effect=TimeoutError()
    for _ in range(2):
        with pytest.raises(InspectionRequired):
            s.check()('result',0,s.frame,None)
    assert s.author.generate.call_count==2


@pytest.mark.parametrize('phase',['opening','result'])
def test_only_bad_scene_reopens_and_its_quote_survives(setup,phase):
    s=setup
    run,plan=s.ctx['run_id'],s.ctx['plan']
    clip=b'original clip'
    digest=sha256(clip).hexdigest()
    file=s.folder/f'trend-{run}-scene-001.mp4'
    file.write_bytes(clip)
    frame=dict(path=file,sha256=digest)
    prior=dict(position=0,path=s.frame['path'],sha256=s.frame['sha256'])
    with s.sessions.begin() as session:
        row=session.get(AppSetting,scene_video_journal._key(run))
        videos=json.loads(row.value)
        videos['scenes'][0].update(state='downloaded',sha256=prior['sha256'],quote_usd='.2')
        if phase=='result':
            videos['scenes'][1].update(state='downloaded',sha256=digest,filename=file.name,quote_usd='.6',
                                        provider_request_id='completed-request')
        row.value=json.dumps(videos)
    first=deepcopy(videos['scenes'][0])
    if phase=='result':
        s.check()('opening',1,s.frame,prior)
        import newsflow.trend.scene_inspection as helpers
        from unittest.mock import patch
        with patch.object(helpers,'last_image',return_value=s.frame['path'].read_bytes()):
            s.author.generate.return_value=dict(result='repair',observation='발이 벽을 관통합니다.',correction='틈의 왼쪽을 돌아 걷는다.')
            with pytest.raises(checks.RepairQueued):
                s.check()('result',1,frame,prior)
    else:
        s.author.generate.return_value=dict(result='insufficient',observation='출구가 보이지 않습니다.',correction='벽 왼쪽 틈을 보여준다.')
        with pytest.raises(checks.RepairQueued):
            s.check()('opening',1,frame,prior)
    images=keyframe_journal.KeyframeJournal(s.sessions).verify_plan(run,plan,{'id':'test'})
    assert images['scenes'][0]==s.ctx['images']['scenes'][0]
    changed=images['scenes'][1]
    assert changed['image_role']=='start' and 'LAST reference' in changed['repair_prompt']
    assert changed['original']['image_role']=='previous_frame'
    assert s.video.read_scene(run,plan,0,model='kling')==first
    current=s.video.read_scene(run,plan,1,model='kling')
    if phase=='result':
        assert current['attempts'][0]['provider_request_id']=='completed-request'
        checks.archive_rejected(s.folder,run,1,current)
        checks.archive_rejected(s.folder,run,1,current)
        assert (s.folder/f'rejected-001-{digest}.mp4').read_bytes()==clip
        with pytest.raises(ValueError,match='한도'):
            s.video.quote(run,plan,1,model='kling',payload={'prompt':'retake'},quote_usd='1.3')
    s.ctx['images']=images
    with pytest.raises(InspectionRequired,match='2번'):
        s.check()('opening',1,frame,prior)
    assert request_key(run,'opening',1,0)!=request_key(run,'opening',1,1)


def test_result_review_precedes_next_submission_and_final_composition(monkeypatch,setup):
    s=setup
    plan=s.ctx['plan']
    import newsflow.trend.scene_sequence as worker
    worker_journal=Mock()
    worker_journal.read_scene.return_value={'state':'downloaded'}
    monkeypatch.setattr(worker,'observe_scene',lambda journal, run, plan, pos, **kw:dict(position=pos))
    verify=Mock()
    seq=SceneSequence(images=Mock(),image_journal=Mock(),video_journal=worker_journal,studio=Mock(),
        model={'id':'kling'},video_client=Mock(),upload_scoped=Mock(),quote_scoped=Mock(),submit_scoped=Mock(),
        check_scoped=Mock(),fetch_scoped=Mock(),output_dir=s.folder,inspect_scene=verify)
    seq.image_journal.verify_plan.return_value=s.ctx['images']
    verify.side_effect=InspectionRequired('1번')
    with pytest.raises(InspectionRequired):
        seq.advance(s.ctx['run_id'],plan,image_selection={},authorized=True)
    assert worker_journal.read_scene.call_count==1
    seq.submit.assert_not_called()
    verify.side_effect=[None,InspectionRequired('2번')]
    with pytest.raises(InspectionRequired):
        seq.advance(s.ctx['run_id'],plan,image_selection={},authorized=True)
    verify.side_effect=None
    assert seq.advance(s.ctx['run_id'],plan,image_selection={},authorized=True)['state']=='scenes_complete'


def test_second_scene_correction_spends_only_remaining_confirmed_allowance():
    prepared = {'scene_inspection_unit_usd':'.2','scene_repair_image_usd':'.5',
                'video_reserve_usd':'3','image_reserve_usd':'1','visual_review_reserve_usd':'1.2'}
    video = dict(video_reserve_usd='3',image_reserve_usd='1')
    images = dict(limit='1')
    videos = dict(limit='3',scenes=[dict(quote_usd='.5',attempts=[dict(quote_usd='.5')]),
                                   dict(quote_usd='.5')])
    plan = {'scenes':[{'seconds':5},{'seconds':5}]}
    from decimal import Decimal as D
    before = sum(D(prepared[k]) for k in ('video_reserve_usd','image_reserve_usd','visual_review_reserve_usd'))
    checks.fund_next_correction(prepared,video,images,videos,plan,1)
    assert videos['limit']==video['video_reserve_usd']=='2.1' and images['limit']=='1.5'
    assert sum(D(prepared[k]) for k in ('video_reserve_usd','image_reserve_usd','visual_review_reserve_usd'))==before
    snapshot=deepcopy((prepared,video,images,videos))
    with pytest.raises(InspectionRequired):
        checks.fund_next_correction(prepared,video,images,videos,plan,1)
    assert (prepared,video,images,videos)==snapshot


def test_opening_is_checked_before_upload_or_quote(setup):
    s=setup
    from newsflow.trend.scene_video import prepare_scene
    from newsflow.character.kling import K3
    from newsflow.video_models.catalog import CATALOG
    upload=Mock()
    inspect=Mock(side_effect=InspectionRequired('시작 이미지에서 통로가 보이지 않습니다.'))
    with pytest.raises(InspectionRequired):
        prepare_scene(s.ctx['plan'],0,model=CATALOG.model(K3),client=SimpleNamespace(model=K3),
            studio=s.access.app.state.image_studio,upload_scoped=upload,
            image_receipt=s.ctx['images']['scenes'][0],inspect_opening=inspect)
    upload.assert_not_called()
    assert inspect.call_args.args[0]['sha256']==s.frame['sha256']


@pytest.mark.parametrize('broken',[None,'prior','file','plan','verdict','old_version'])
def test_composer_checks_every_receipt_including_previous_cut(setup,broken):
    s=setup
    run=s.ctx['run_id']
    plan_hash=s.ctx['plan']['sha256']
    first,second='1'*64,'2'*64
    with s.sessions.begin() as session:
        row=session.get(AppSetting,scene_video_journal._key(run))
        data=json.loads(row.value)
        for i,digest in enumerate([first,second]):
            data['scenes'][i].update(state='downloaded',sha256=digest,frame_receipt={'sha256':s.frame['sha256']})
            for phase in ['opening','result']:
                entry={'plan':plan_hash,'prior':first if i else None,
                       'file':digest if phase=='result' else s.frame['sha256'],'verdict':{'result':'pass'}}
                attempt=0
                if i==1 and phase=='result' and broken:
                    if broken=='old_version':
                        attempt=1
                    else:
                        entry[broken]={'result':'repair'} if broken=='verdict' else 'wrong'
                session.add(AppSetting(key='trend.check:'+request_key(run,phase,i,attempt),value=json.dumps(entry)))
        row.value=json.dumps(data)
    with s.sessions() as session:
        flow={'artifacts':{'scene_directions':{'plan_hash':plan_hash}}}
        if broken:
            with pytest.raises(InspectionRequired,match='2번'):
                checks.require_reviewed_clips(session,run,flow)
        else:
            checks.require_reviewed_clips(session,run,flow)


def test_confirmed_predispatch_failure_can_resume_after_settings_change(setup):
    s=setup
    s.author.generate.side_effect=ValueError('no request was sent')
    s.author.last_failure={'stage':'budget','dispatched':False}
    with pytest.raises(InspectionRequired,match='검사 요청 전'):
        s.check()('opening',0,s.frame,None)
    s.author.generate.side_effect=None
    s.check()('opening',0,s.frame,None)
    s.check()('opening',0,s.frame,None)
    assert s.author.generate.call_count==2


def add_inspection_usage(s, phase, *, status='success', spent=30, position=0, attempt=0):
    from newsflow.db.models import APIRequestReservation, utcnow
    with s.sessions.begin() as session:
        session.add(APIRequestReservation(id=uuid4().hex,request_id=request_key(s.ctx['run_id'],phase,position,attempt),
            kind='script',provider='claude_api',model='claude-sonnet-4-6',status=status,finished_at=utcnow(),
            reserved_usd='.2',estimated_usd=str(spent/1000),test_only=False,
            bounds={'prompt_tokens':200,'completion_tokens':0,'search_calls':0},
            usage={'prompt_tokens':spent,'completion_tokens':0,'search_calls':0},
            prices={'input':'1000','output':'1000','search':'0'}))


@pytest.mark.parametrize('second',['pass','repair','insufficient','timeout'])
@pytest.mark.parametrize('primary', ['insufficient','repair'])
def test_inconclusive_clip_rechecked_without_resubmitting_video(setup,second,primary):
    s=setup
    s.ctx['prepared']['motion_detail_enabled']=True
    s.check()('opening',0,s.frame,None)
    add_inspection_usage(s,'opening')
    add_inspection_usage(s,'result')
    rowkey=scene_video_journal._key(s.ctx['run_id'])
    with s.sessions.begin() as session:
        row=session.get(AppSetting,rowkey)
        ledger=json.loads(row.value)
        ledger['scenes'][0].update(state='downloaded',sha256=s.frame['sha256'],quote_usd='.4')
        row.value=json.dumps(ledger)
    initial=dict(result=primary,observation='물줄기가 확인되지 않는다.',correction='컵 아래 동작 확인')
    answer=dict(result=second,observation='다른 시점의 발 위치를 확인했습니다.',correction='틈을 보여준다.')
    s.author.generate.side_effect=[initial,TimeoutError() if second=='timeout' else answer]
    if second=='pass':
        s.check()('result',0,s.frame,None)
        s.check()('result',0,s.frame,None)
    else:
        with pytest.raises(checks.RepairQueued if second=='repair' else InspectionRequired):
            s.check()('result',0,s.frame,None)
        if second!='repair':
            with pytest.raises(InspectionRequired):
                s.check()('result',0,s.frame,None)
    assert s.author.generate.call_count==3
    last=s.author.generate.call_args
    assert last.args[1]['phase']=='detail' and last.args[1]['first_review_uncertainty']==initial['observation']
    assert last.kwargs['request_id']==request_key(s.ctx['run_id'],'detail',0,0)
    row=s.video.read_scene(s.ctx['run_id'],s.ctx['plan'],0,model='kling')
    assert row['state']==('pending' if second=='repair' else 'downloaded')


@pytest.mark.parametrize('status,spent',[('unknown',30),('success',150)])
def test_detail_needs_verified_room_within_original_inspections(setup,status,spent):
    s=setup
    s.ctx['prepared']['motion_detail_enabled']=True
    s.check()('opening',0,s.frame,None)
    add_inspection_usage(s,'opening',spent=spent)
    add_inspection_usage(s,'result',status=status,spent=spent)
    s.author.generate.return_value=dict(result='insufficient',observation='발의 위치 확인 필요',correction='')
    with pytest.raises(InspectionRequired,match='검사 비용'):
        s.check()('result',0,s.frame,None)
    assert s.author.generate.call_count==2


@pytest.mark.parametrize('detail_state',['pass','insufficient','other_clip'])
def test_composition_requires_matching_confirmed_detail(setup,detail_state):
    s=setup
    run=s.ctx['run_id']
    plan_hash=s.ctx['plan']['sha256']
    with s.sessions.begin() as session:
        vr=session.get(AppSetting,scene_video_journal._key(run))
        ledger=json.loads(vr.value)
        previous=None
        for i,row in enumerate(ledger['scenes']):
            digest=str(i+1)*64
            row.update(state='downloaded',sha256=digest,frame_receipt={'sha256':s.frame['sha256']})
            for phase in ('opening','result','detail'):
                file=s.frame['sha256'] if phase=='opening' else digest
                decision='insufficient' if phase=='result' else 'pass'
                if i==1 and phase=='detail':
                    if detail_state=='other_clip':
                        file='f'*64
                    else:
                        decision=detail_state
                record=dict(plan=plan_hash,file=file,prior=previous,verdict={'result':decision})
                session.add(AppSetting(key='trend.check:'+request_key(run,phase,i,0),value=json.dumps(record)))
            previous=digest
        vr.value=json.dumps(ledger)
    flow={'artifacts':{'scene_directions':{'plan_hash':plan_hash},'prepare_video':{'motion_detail_enabled':True}}}
    with s.sessions() as session:
        if detail_state=='pass':
            checks.require_reviewed_clips(session,run,flow)
        else:
            with pytest.raises(InspectionRequired):
                checks.require_reviewed_clips(session,run,flow)


def test_flash_between_fixed_quarters_is_sampled_and_detail_uses_other_frames():
    from newsflow.trend.scene_inspection import motion_scores,sample_indices
    from PIL import Image,ImageDraw
    still=Image.new('L',(64,96),64)
    moving=still.copy()
    ImageDraw.Draw(moving).rectangle((18,22,26,29),fill=240)
    frames=[(moving if i==17 else still).tobytes() for i in range(60)]
    scores=motion_scores(b''.join(frames))
    primary=sample_indices(scores,{'start_seconds':1,'end_seconds':2})
    detail=sample_indices(scores,{'start_seconds':1,'end_seconds':2},True)
    assert 17 in primary and 0 in primary and 59 in primary
    assert set(primary).isdisjoint(detail) and detail==sorted(detail)
    assert 16 in detail or 18 in detail


def test_sampled_video_labels_match_actual_single_frame_flash(tmp_path):
    import os
    import shutil
    import subprocess
    from newsflow.trend.scene_inspection import sampled_motion
    ffmpeg = os.environ.get('NEWSFLOW_FFMPEG') or shutil.which('ffmpeg')
    if not ffmpeg:
        pytest.skip('local FFmpeg unavailable')
    clip = tmp_path/'contact.mp4'
    subprocess.run([ffmpeg,'-nostdin','-v','error','-f','lavfi','-i','color=black:s=128x192:r=12:d=5',
                    '-vf',"drawbox=x=48:y=80:w=28:h=28:color=white:t=fill:enable='eq(n,17)'",
                    '-c:v','libx264','-pix_fmt','yuv420p',str(clip)],check=True,timeout=30)
    frames = sampled_motion(ffmpeg,clip,5,{'start_seconds':1,'end_seconds':2},False)
    bright = [label for label,image in frames if image.convert('L').getextrema()[1]>150]
    assert bright == ['1.42s']
    extra = sampled_motion(ffmpeg,clip,5,{'start_seconds':1,'end_seconds':2},True)
    assert {label for label,_ in frames}.isdisjoint(label for label,_ in extra)


def opening_assessment(**changes):
    review = {name: dict(status='ready',evidence='친구가 우산 손잡이를 쥐고 있다.')
              for name in ('subject_and_props','physical_start','action_and_timing','ending_and_handoff')}
    return dict(review,correction='') | changes


def test_small_action_uses_readable_detail_frames_on_actual_wire(tmp_path):
    import base64
    from io import BytesIO
    import shutil
    import subprocess
    from PIL import Image
    from newsflow.character.authoring import request_body
    from newsflow.intelligence.provider import Options
    from newsflow.trend.scene_inspection import detail_focus, evidence, Verdict, INSTRUCTION
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        pytest.skip('FFmpeg unavailable')
    clip = tmp_path/'small.mp4'
    subprocess.run([ffmpeg,'-nostdin','-v','error','-f','lavfi','-i','color=s=256x440:c=black:d=3',
                    '-vf','drawbox=x=128:y=284:w=4:h=24:color=white:t=fill','-c:v','libx264',str(clip)],check=True)
    reason = '1.10s~2.80s에 작은 구멍이 확인되지 않는다.'
    assert detail_focus(reason)=='work' and detail_focus('전체 인원수가 다르다.') is None
    raw = evidence(phase='detail',receipt={'path':clip,'sha256':sha256(clip.read_bytes()).hexdigest()},
                   prior=None,references=[],seconds=3,beat={},ffmpeg=ffmpeg,folder=tmp_path,detail_reason=reason)
    body = request_body(INSTRUCTION,{'phase':'detail','first_review_uncertainty':reason},Verdict,
                        Options(model='claude-sonnet-4-6'),'claude_api',raw)
    wire = base64.b64decode(body['messages'][0]['content'][1]['source']['data'])
    img = Image.open(BytesIO(wire))
    assert len(wire) <= 40000 and img.size == (784,856)
    # The tiny white feature survives the actual compression in all three crops.
    for left,top in [(392,0),(0,428),(392,428)]:
        crop = img.crop((left+4,top+22,left+388,top+418)).convert('L')
        assert sum(n for lum,n in enumerate(crop.histogram()) if lum>170)>70


def test_paid_call_limit_counts_images_reviews_and_unknown_submissions(setup):
    from newsflow.trend.scene_inspection import check_corrective_call_limit
    s = setup
    run = s.ctx['run_id']
    with s.sessions.begin() as session:
        frames = session.get(AppSetting,keyframe_journal._key(run))
        images = json.loads(frames.value)
        images['scenes'][0].update(repair_prompt='컵에 초점', state='success', request_id='image-correction')
        frames.value = json.dumps(images)
        for n in (0,1):
            session.add(AppSetting(key='trend.check:'+request_key(run,'opening',0,n),value='{}'))
        session.flush()
        check_corrective_call_limit(session,run,0,'opening')  # image + one additional inspection
        session.add(AppSetting(key='trend.check:'+request_key(run,'opening',0,4),value='{}'))
    # Simulate restart and no response after dispatch. The third call stays counted.
    with s.sessions.begin() as session:
        for op in ('opening','detail','video','image'):
            with pytest.raises(InspectionRequired,match='3회'):
                check_corrective_call_limit(session,run,0,op)
        check_corrective_call_limit(session,run,0,'result')  # first review of original footage
        check_corrective_call_limit(session,run,1,'image')
        session.add(AppSetting(key='trend.check:'+request_key(run,'result',0,4),value='{}'))
        session.flush()
        with pytest.raises(InspectionRequired,match='3회'):
            check_corrective_call_limit(session,run,0,'result')


def test_spatial_preflight_repairs_only_directions_before_sending_video(setup):
    s = setup
    s.ctx['prepared'].update(shooting_preflight=True, spatial_preflight=True)
    s.ctx['preview_settings'] = {'model':'kling','body':{'prompt':'문턱을 넘는다'}}
    route = {'status':'ready','evidence':'열린 문과 말이 설 공간이 보인다.'}
    correction = '소년과 말이 문턱을 함께 넘고 마지막까지 헛간 안쪽 기둥 앞에 남는다.'
    s.author.generate.return_value = opening_assessment(
        route=route,final_frame={'status':'revise','evidence':'말이 도착하는 쪽과 소년의 위치가 불분명하다.'},
        correction=correction)
    with pytest.raises(checks.RepairQueued):
        s.check()('opening',0,s.frame,None)
    first = s.ctx['images']['scenes'][0]
    s.ctx['images'] = keyframe_journal.KeyframeJournal(s.sessions).verify_plan(
        s.ctx['run_id'],s.ctx['plan'],{'id':'test'})
    assert s.ctx['images']['scenes'][0] == {**first,'staging_correction':correction}
    assert 'inspected_frame' not in s.ctx
    assert s.video.read_scene(s.ctx['run_id'],s.ctx['plan'],0,model='kling')['state']=='pending'
    s.ctx['preview_settings']['body']['prompt'] = correction
    s.author.generate.return_value = opening_assessment(
        route=route,final_frame={'status':'ready','evidence':'소년과 말이 헛간 안쪽에 함께 남는다.'})
    s.check()('opening',0,s.frame,None)
    s.check()('opening',0,s.frame,None)
    assert s.ctx['inspected_frame']==s.frame['sha256'] and s.author.generate.call_count==2


def test_spatial_preflight_cannot_approve_missing_destination(setup):
    s = setup
    s.ctx['prepared'].update(shooting_preflight=True,spatial_preflight=True)
    s.ctx['preview_settings'] = {'model':'kling','body':{'prompt':'문턱을 넘는다'}}
    s.author.generate.return_value = opening_assessment()
    for _ in range(2):
        with pytest.raises(InspectionRequired):
            s.check()('opening',0,s.frame,None)
    assert s.author.generate.call_count==1 and 'inspected_frame' not in s.ctx


def test_preflight_reuses_only_exact_shoot_and_exposes_next_start(setup):
    s = setup
    s.ctx['prepared']['shooting_preflight'] = True
    s.ctx['preview_settings'] = {'model':'example','body':{'prompt':'손잡이를 건넨다','duration':10}}
    s.author.generate.return_value = opening_assessment()
    s.check()('opening',0,s.frame,None)
    data = s.author.generate.call_args.args[1]
    assert data['next_scene']['start'] == DIRECTIONS['scenes'][1]['start_state']
    assert data['shooting_settings'] == s.ctx['preview_settings']
    s.ctx.pop('inspected_frame')
    s.check()('opening',0,s.frame,None)
    assert s.ctx['inspected_frame'] == s.frame['sha256']
    s.ctx['preview_settings']['body']['duration'] = 7
    with pytest.raises(InspectionRequired):
        s.check()('opening',0,s.frame,None)
    assert s.author.generate.call_count == 1


def test_motion_repair_reuses_approved_opening_without_image_or_video_request(setup):
    s = setup
    s.ctx['prepared']['shooting_preflight'] = True
    s.ctx['preview_settings'] = {'model':'kling','body':{'prompt':'손잡이를 건넨다'}}
    correction = '같은 손잡이를 앞으로 밀어 친구에게 건넨다.'
    s.author.generate.return_value = opening_assessment(
        action_and_timing={'status':'revise','evidence':'손잡이가 뒤로 튄다.'},correction=correction)
    with pytest.raises(checks.RepairQueued):
        s.check()('opening',0,s.frame,None)
    images = keyframe_journal.KeyframeJournal(s.sessions).verify_plan(s.ctx['run_id'],s.ctx['plan'],{'id':'test'})
    assert images['scenes'][0] == dict(s.ctx['images']['scenes'][0],staging_correction=correction)
    assert s.video.read_scene(s.ctx['run_id'],s.ctx['plan'],0,model='kling')['state'] == 'pending'
    s.ctx['images'] = images
    s.ctx['preview_settings']['body']['prompt'] = correction
    s.author.generate.return_value = opening_assessment()
    s.check()('opening',0,s.frame,None)
    assert [c.kwargs['request_id'] for c in s.author.generate.call_args_list] == [
        request_key(s.ctx['run_id'],'opening',0,attempt) for attempt in (0,1)]


@pytest.mark.parametrize('case', ['repair','same_note','uncertain_charge','insufficient_credit','failed_recheck',
                                  'third_pass','third_fail'])
def test_second_director_note_reuses_frame_and_stays_within_settled_allowance(setup, case):
    s = setup
    run, plan = s.ctx['run_id'], s.ctx['plan']
    position = 1
    s.ctx['prepared']['shooting_preflight'] = True
    s.ctx['preview_settings'] = {'model':'kling','body':{'prompt':'우산을 건넨다.'}}
    first = '손잡이를 앞으로 밀어 건넨다.'
    revised = '손잡이를 보여주고 상대가 받아 쥘 때까지 기다린다.'
    def note(text):
        return opening_assessment(action_and_timing={'status':'revise','evidence':'상대 손이 닿는 순간이 빠졌다.'},
                                  correction=text)
    def reload_frames():
        s.ctx['images'] = keyframe_journal.KeyframeJournal(s.sessions).verify_plan(run,plan,{'id':'test'})
    s.author.generate.return_value = note(first)
    with pytest.raises(checks.RepairQueued):
        s.check()('opening',position,s.frame,None)
    reload_frames()
    add_inspection_usage(s,'opening',position=position,attempt=0,spent=120 if case=='insufficient_credit' else 15)
    add_inspection_usage(s,'opening',position=position,attempt=1,spent=105,
                         status='unknown' if case=='uncertain_charge' else 'success')
    s.ctx['preview_settings']['body']['prompt'] = first
    s.author.generate.return_value = note(first if case=='same_note' else revised)
    queued = case in {'repair','failed_recheck','third_pass','third_fail'}
    with pytest.raises(checks.RepairQueued if queued else InspectionRequired):
        s.check()('opening',position,s.frame,None)
    before = s.ctx['images']['scenes'][position].copy()
    reload_frames()
    if not queued:
        assert s.ctx['images']['scenes'][position] == before
        assert s.author.generate.call_count == 2
        return
    image = s.ctx['images']['scenes'][position]
    assert image['staging_correction'] == revised and image['direction_refinement']['previous'] == first
    assert {k:v for k,v in image.items() if k not in ('staging_correction','direction_refinement')} == {
        k:v for k,v in before.items() if k != 'staging_correction'}
    assert s.video.read_scene(run,plan,position,model='kling')['state'] == 'pending'
    s.ctx['preview_settings']['body']['prompt'] = revised
    if case in {'third_pass','third_fail'}:
        add_inspection_usage(s,'opening',position=position,attempt=4,spent=15)
        final_note = '카메라를 손잡이에 유지하고 상대 손이 완전히 쥐면 컷한다.'
        s.author.generate.return_value = note(final_note)
        with pytest.raises(checks.RepairQueued):
            s.check()('opening',position,s.frame,None)
        reload_frames()
        assert checks.inspection_attempt(s.ctx['images']['scenes'][position]) == 5
        s.ctx['preview_settings']['body']['prompt'] = final_note
        s.author.generate.return_value = opening_assessment() if case == 'third_pass' else note('다시 손잡이를 옮긴다.')
        for _ in range(2):
            if case == 'third_fail':
                with pytest.raises(InspectionRequired,match='3회'):
                    s.check()('opening',position,s.frame,None)
            else:
                s.check()('opening',position,s.frame,None)
        assert s.author.generate.call_args.args[1]['direction_revision']['current_note'] == final_note
        assert [call.kwargs['request_id'] for call in s.author.generate.call_args_list] == [
            request_key(run,'opening',position,num) for num in (0,1,4,5)]
        return
    if case == 'failed_recheck':
        s.author.generate.return_value = note('손잡이를 화면 중앙에서 건넨다.')
        for _ in range(2):
            with pytest.raises(InspectionRequired):
                s.check()('opening',position,s.frame,None)
    else:
        s.author.generate.return_value = opening_assessment()
        for _ in range(2):
            s.check()('opening',position,s.frame,None)
        assert s.ctx['inspected_frame'] == s.frame['sha256']
    assert [call.kwargs['request_id'] for call in s.author.generate.call_args_list] == [
        request_key(run,'opening',position,attempt) for attempt in (0,1,4)]


@pytest.mark.parametrize('model_key',['K3','O3'])
def test_remaining_shots_try_actual_adapter_without_external_request(model_key):
    from newsflow.character import kling
    from newsflow.video_models.catalog import CATALOG
    from bat_distribution.scheduled_trend_video_authority import preview_remaining_shots,render_shot,shot_settings
    model = CATALOG.model(getattr(kling,model_key))
    settings = {**kling.DEFAULTS,'video_model':model['id'],'native_resolution':model['default_resolution'],
                'clip_seconds':10,'duration':20,'sound':'off'}
    client = kling.KlingClient(lambda:pytest.fail('credentials'),settings,precise=True,
                              requester=lambda *a:pytest.fail('network'))
    plan = compile_keyframes(STORY,DIRECTIONS,continuation_supported=True)
    images = [{},{'staging_correction':'앞으로 건넨다.'}]
    videos = [{},{}]
    reference = 'https://example.com/actual.png'
    for pos in (0,1):
        packet = render_shot(client,plan,pos,videos[pos],images[pos].get('staging_correction'),reference)
        preview = preview_remaining_shots(client,model,plan,images,videos,pos)
        assert preview == shot_settings(packet,model,reference)
        assert 'https://' not in json.dumps(preview)
    plan['scenes'][1]['seconds'] = 999
    with pytest.raises(InspectionRequired,match='2번'):
        preview_remaining_shots(client,model,plan,images,videos,0)


def test_continuity_samples_travel_in_chronological_order(tmp_path):
    import os,shutil,subprocess
    from newsflow.trend.scene_inspection import preceding_motion
    ffmpeg = os.environ.get('NEWSFLOW_FFMPEG') or shutil.which('ffmpeg')
    if not ffmpeg:
        pytest.skip('ffmpeg unavailable')
    path=tmp_path/'handoff.mp4'
    subprocess.run([ffmpeg,'-nostdin','-v','error','-f','lavfi','-i','color=red:s=96x128:r=12:d=1.5',
                    '-f','lavfi','-i','color=blue:s=96x128:r=12:d=0.5','-filter_complex',
                    '[0:v][1:v]concat=n=2:v=1:a=0','-c:v','libx264',str(path)],check=True)
    early,late=preceding_motion(ffmpeg,path)
    r,g,b=early[1].getpixel((106,160))
    assert r>b+80
    r,g,b=late[1].getpixel((106,160))
    assert b>r+80


def test_nearby_prop_detail_is_checked_on_enlarged_corrected_still(setup):
    from PIL import Image
    from io import BytesIO
    from newsflow.trend.scene_inspection import OpeningReview, small_opening_detail, focused_opening_sheet
    s = setup
    path = s.folder/'detail.png'
    Image.new('RGB',(800,1400),'#334455').save(path)
    with Image.open(BytesIO(focused_opening_sheet(path,'work'))) as board:
        assert board.size == (784,856)
    verdict = opening_assessment(subject_and_props={'status':'revise','evidence':'손에 든 컵의 구멍이 식별되지 않음.'},
                                 correction='구멍이 보이도록 확대 구도를 사용한다.')
    assert small_opening_detail(OpeningReview.model_validate(verdict))
    verdict['physical_start']={'status':'revise','evidence':'사람이 벽을 관통한다.'}
    assert not small_opening_detail(OpeningReview.model_validate(verdict))
    verdict['physical_start']={'status':'ready','evidence':'현재 자세가 맞다.'}
    verdict['subject_and_props']={'status':'revise','evidence':'필수 캐릭터가 다른 동물로 바뀌었다.'}
    assert not small_opening_detail(OpeningReview.model_validate(verdict))


def test_verdict_formatting_preserves_descriptive_review_without_changing_its_decision():
    from pydantic import ValidationError
    from newsflow.trend.scene_inspection import Verdict
    note='동일한 담수 구간을 두 시점에서 비교했습니다. '*18
    review=Verdict.model_validate({'result':' REPAIR ','observation':note,'correction':' 꾸준한 유량을 보여주세요. '})
    assert review.result=='repair' and review.observation==note.strip()
    with pytest.raises(ValidationError):
        Verdict.model_validate({'result':'probably fine','observation':note,'correction':''})
