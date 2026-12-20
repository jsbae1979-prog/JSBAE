import json
import os
import subprocess
from hashlib import sha256
from unittest.mock import Mock

import pytest

from bat_distribution import scheduled_scene_inspection as checks
from newsflow.db.models import AppSetting
from newsflow.trend import scene_video_journal
from newsflow.trend.scene_inspection import InspectionRequired
from newsflow.trend.seedance_extend import MODEL, SeedanceExtendClient, candidate, fetch_extension
from newsflow.video.ai.contracts import FetchResult
from test_trend_scene_inspection import setup, opening_assessment


def scope(s):
    ctx=s.ctx
    ctx.update(position=1,settings={'native_resolution':'model_default','sound':'on'},
               preview_settings={'model':'kling','body':{'duration':10,'prompt':'친구에게 우산을 건넨다.'}})
    ctx['prepared']['shooting_preflight']=True
    ctx['policy']['continuation_video_model']=MODEL
    ctx['extension_settings']=candidate(ctx)
    return ctx


@pytest.mark.parametrize('decision,extended',[('same_unfinished_action',True),('new_action',False),('unclear',False)])
def test_only_reviewed_motion_selects_extension_across_restart(setup,decision,extended):
    s=setup
    ctx=scope(s)
    assert ctx['extension_settings']['body']['resolution']=='720p'
    previous={'path':s.frame['path'],'sha256':'e'*64}
    s.author.generate.return_value=opening_assessment(motion_link=decision,motion_evidence='손잡이를 계속 앞으로 민다.')
    for _ in range(2):
        ctx.pop('extend_clip_sha256',None)
        s.check()('opening',1,s.frame,previous)
        assert ctx['extend_clip_sha256']==(previous['sha256'] if extended else None)
    assert s.author.generate.call_count==1
    assert s.author.generate.call_args.args[1]['extension_settings']==ctx['extension_settings']
    with pytest.raises(InspectionRequired):
        s.check()('opening',1,s.frame,dict(previous,sha256='b'*64))


def test_spatial_review_also_required_for_extension(setup):
    s=setup
    ctx=scope(s)
    ctx['prepared']['spatial_preflight']=True
    ready=dict(status='ready',evidence='같은 손잡이가 앞으로 이동한다.')
    s.author.generate.return_value=opening_assessment(route=ready,final_frame=ready,
        motion_link='same_unfinished_action',motion_evidence='손잡이를 계속 앞으로 민다.')
    previous={'path':s.frame['path'],'sha256':'e'*64}
    s.check()('opening',1,s.frame,previous)
    assert ctx['extend_clip_sha256']==previous['sha256']


@pytest.mark.parametrize('change',['cut','new_location','new_view','three_seconds','repaired_still','legacy'])
def test_excluded_routes(setup,change):
    ctx=scope(setup)
    shot=ctx['plan']['scenes'][1]
    if change=='cut': shot['connection']='cut'
    if change=='new_location': ctx['plan']['story']['scenes'][1]['location_link']='new_place'
    if change=='new_view': ctx['plan']['directions']['scenes'][1]['requires_new_view']=True
    if change=='three_seconds': shot['seconds']=3
    if change=='repaired_still': ctx['images']['scenes'][1]['repair_prompt']='바로잡은 화면'
    if change=='legacy': ctx['policy'].pop('continuation_video_model')
    assert candidate(ctx) is None


def test_bound_extension_quote_submit_and_resume(setup):
    from newsflow.character.kling import K3,KlingClient,DEFAULTS,QuoteFormatError
    from newsflow.trend.continuity_frame import _digest
    from bat_distribution.scheduled_trend_video_authority import _ScopedVideo,preview_remaining_shots
    from newsflow.video_models.catalog import CATALOG
    from newsflow.trend.scene_video import submit_scene
    s=setup
    ctx=scope(s)
    run,plan=ctx['run_id'],ctx['plan']
    model=CATALOG.model(K3)
    client=KlingClient(lambda:'test-credential',dict(DEFAULTS,video_model=K3,clip_seconds=10,duration=20,
                       native_resolution=model['default_resolution'],sound='on'),precise=True,requester=Mock())
    ctx.update(model=model,settings=client.settings,reference=None,payload_hash=None,quote_usd=None,
               upload_started=False,quote_started=False,submit_started=False)
    s.access.profile=s.folder
    folder=s.folder/'trend-scene-videos'/run
    folder.mkdir(parents=True)
    prior=folder/f'trend-{run}-scene-000.mp4'
    prior.write_bytes(b'previous reviewed video')
    clipsha=_digest(prior)
    frame_folder=folder/f'frames-{run}-001'
    frame_folder.mkdir()
    frame=frame_folder/('frame-'+clipsha[:32]+'.png')
    frame.write_bytes(b'actual last frame')
    digest=_digest(frame)
    with s.sessions.begin() as session:
        row=session.get(AppSetting,scene_video_journal._key(run))
        ledger=json.loads(row.value)
        ledger['model']=K3
        ledger['scenes'][0].update(state='downloaded',sha256=clipsha,quote_usd='.25')
        row.value=json.dumps(ledger)
    s.video.record_frame(run,plan,1,model=K3,clip_sha256=clipsha,frame_sha256=digest)
    ctx['preview_settings']=preview_remaining_shots(client,model,plan,ctx['images']['scenes'],ledger['scenes'],1)
    ctx['extension_settings']=candidate(ctx)
    s.author.generate.return_value=opening_assessment(motion_link='same_unfinished_action',motion_evidence='손이 아직 전진 중이다.')
    s.check()('opening',1,{'path':frame,'sha256':digest},{'path':prior,'sha256':clipsha})
    price='Standard self-serve rates in USD per video second: 480p: $0.10; 720p: $0.12; 1080p: $0.78. Total price = selected rate × requested extension duration in seconds.'
    rid='mockrequest001'
    upload_data={'upload_url':'https://example.com/put','public_url':'https://example.com/video.mp4','upload_headers':{'Content-Type':'video/mp4'}}
    client.requester.side_effect=[(200,json.dumps(upload_data).encode()),(200,b''),
        (200,json.dumps({'type':'description','pricing_description':price},ensure_ascii=False).encode()),
        (200,json.dumps({'status':'queued','request_id':rid,'status_url':f'https://api.higgsfield.ai/requests/{rid}/status'}).encode())]
    scoped=_ScopedVideo(s.access,client)
    url=scoped.upload(frame,digest)
    packet=scoped.payload(plan['scenes'][1]['motion_prompt'],10,url)
    assert packet == dict(ctx['extension_settings']['body'],video_url=url)
    cost=scoped.quote(packet)
    with pytest.raises(ValueError,match='한도'):
        s.video.quote(run,plan,1,model=K3,payload=packet,quote_usd='2')
    s.video.quote(run,plan,1,model=K3,payload=packet,quote_usd=cost)
    submit_scene(s.video,run,plan,1,model=K3,payload=packet,submit_scoped=scoped.submit)
    paths=[c.args[2] for c in client.requester.call_args_list]
    assert paths==['/files/generate-upload-url','/put','/estimate/'+MODEL,'/'+MODEL]
    assert client.requester.call_args_list[1].args[3]==prior.read_bytes()
    scene=s.video.read_scene(run,plan,1,model=K3)
    assert scene['effective_model']==MODEL and scene['extension_source_sha256']==clipsha and scene['quote_usd']=='1.20'
    assert scene['provider_request_id']==rid and 'https://' not in json.dumps(scene)
    with pytest.raises(ValueError):
        submit_scene(s.video,run,plan,1,model=K3,payload=packet,submit_scoped=scoped.submit)
    assert client.requester.call_count==4
    extension=SeedanceExtendClient.from_base(client)
    client.requester.side_effect=[(200,b'{"type":"description","pricing_description":"unknown unit"}')]
    with pytest.raises(QuoteFormatError):
        extension.estimate(packet)


@pytest.mark.parametrize('combined',[False,True])
def test_extension_file_contains_only_new_video_and_audio(tmp_path,combined):
    from newsflow.video.ai.clips import probe_clip
    from newsflow.trend.continuity_frame import _digest
    import shutil
    ffmpeg=os.environ.get('NEWSFLOW_FFMPEG') or shutil.which('ffmpeg')
    if not ffmpeg:
        pytest.skip('FFmpeg unavailable')
    ffprobe=shutil.which('ffprobe',path=os.path.dirname(ffmpeg))
    if not ffprobe:
        pytest.skip('FFprobe unavailable')
    old=tmp_path/'old.mp4'
    raw=tmp_path/'response.mp4'
    def render(path,filters):
        subprocess.run([ffmpeg,'-nostdin','-v','error','-f','lavfi','-i',filters,'-f','lavfi','-i',
                        'sine=frequency=400','-shortest','-c:v','libx264','-c:a','aac',str(path)],check=True)
    render(old,'color=red:s=180x320:r=12:d=1')
    render(raw,('color=red:s=180x320:r=12:d=1[a];color=blue:s=180x320:r=12:d=4[b];[a][b]concat=n=2:v=1:a=0'
                if combined else 'color=blue:s=180x320:r=12:d=4'))
    def fetch(status,path,event):
        path.write_bytes(raw.read_bytes())
        return FetchResult(path,path.stat().st_size,_digest(path),'example.com')
    target=tmp_path/'scene.mp4'
    client=Mock(fetch=fetch)
    for _ in range(2):
        result=fetch_extension(client,object(),target,old,4,ffmpeg=ffmpeg,ffprobe=ffprobe)
        assert result.sha256==_digest(target)
        meta=probe_clip(target,ffprobe)
        assert abs(meta['duration']-4)<.2 and meta['has_audio']
        pixel=subprocess.check_output([ffmpeg,'-v','error','-i',str(target),'-vf','scale=1:1','-frames:v','1',
                                      '-pix_fmt','rgb24','-f','rawvideo','pipe:1'])
        assert pixel[2]>pixel[0]+80
