from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from newsflow.db.models import IntelligenceRun, utcnow
from newsflow.publishing.calendar import KST
from newsflow.publishing.image_video_delivery import ImageVideoDelivery
from newsflow.publishing.service import PublishingError


@pytest.fixture
def service(app,monkeypatch):
    state=app.state
    state.meta_execution_enabled=True
    meta=Mock()
    meta.accounts.return_value=[dict(id='meta',label='my page',instagramName='insta',instagramId='ig1',
        pageId='fb1',instagramReady=True,facebookReady=True)]
    monkeypatch.setattr(state.youtube,'accounts',lambda:[dict(id=1,label='channel',channel_id='channel-id',ready=True)])
    uploader=Mock(return_value=SimpleNamespace(privacy='private',processing_status='uploaded',
        url='https://www.youtube.com/watch?v=12345678901',video_id='12345678901'))
    publisher=Mock()
    worker=ImageVideoDelivery(state,lambda:(meta,publisher),uploader)
    monkeypatch.setattr(worker,'media',lambda key:dict(sha256='f'*64,path='test.mp4'))
    return worker,publisher,uploader


def args(**overrides):
    return dict(dict(project='character:'+'a'*32,sha='f'*64,platform='youtube',account='1',
        copy={'title':'바닷가','description':'기차 여행','hashtags':['#여행']},
        due='',audience='no',privacy='private',consent=True),**overrides)


def test_expired_channel_visible_but_never_authorized(service,monkeypatch):
    worker,_,uploader=service
    rows=worker.state.youtube.accounts()+[dict(id=2,label='second',ready=False,channel_id='two',channel_handle='@two'),
        dict(id=3,label='pending',ready=False,channel_id='')]
    monkeypatch.setattr(worker.state.youtube,'accounts',lambda:rows)
    choices=[a for a in worker.accounts(show_expired=True) if a['platform']=='youtube']
    assert [a['id'] for a in choices]==['1','2']
    assert choices[1]['expired'] and choices[1]['channel_handle']=='@two'
    with pytest.raises(PublishingError):
        worker.approve(**args(account='2'))
    uploader.assert_not_called()


def test_immediate_youtube_duplicate_and_restart(service):
    worker,meta,uploader=service
    key=worker.approve(**args())
    assert worker.approve(**args())==key
    worker.tick(); worker.tick()
    assert uploader.call_count==1 and worker.jobs(args()['project'])[0]['status']=='published'
    assert worker.approve(**args())==key
    with pytest.raises(PublishingError):
        worker.approve(**args(privacy='public'))


def test_old_reel_timeout_message_is_read_only(service):
    worker, meta, _ = service
    options = args(platform='instagram', account='meta')
    key = worker.approve(**options)
    original = '파일 전송이 거절됐습니다. 바로 게시를 눌러 다시 전송하세요.'
    worker.change(key, 'queued', 'attention', original, {'metaId': 'pub'})
    assert '기존 접수' in worker.jobs(options['project'])[0]['message']
    with worker.state.sessions() as db:
        assert db.get(IntelligenceRun, key).message == original
    meta.check.assert_not_called()
    meta.send.assert_not_called()
    meta.publish.assert_not_called()


def test_character_reel_ambiguous_upload_resume_checks_original_without_resend(service, monkeypatch):
    from newsflow.publishing import image_video_delivery as delivery
    worker, meta, _ = service
    options = args(platform='instagram', account='meta', project='character-studio:'+'b'*32)
    key = worker.approve(**options)
    pending = dict(id='pub', state='upload_unknown', canCheck=True, canRetry=False)
    meta.prepare.return_value = [dict(id='pub', state='draft')]
    meta.send.return_value = pending
    meta.view.return_value = pending
    meta.check.side_effect = [pending, dict(id='pub', state='ready')]
    meta.publish.return_value = dict(id='pub', state='published', remoteId='456')
    worker.tick()
    later = utcnow() + timedelta(minutes=6)
    monkeypatch.setattr(delivery, 'utcnow', lambda: later)
    worker.tick()
    job = worker.jobs(options['project'])[0]
    assert job['status'] == 'attention' and '기존 업로드' in job['message']
    meta.publish.assert_not_called()
    assert worker.approve(**options) == key
    worker.tick()
    meta.send.assert_called_once()
    meta.check.assert_called_with('pub', recover_empty=True)
    meta.publish.assert_called_once()
    assert worker.jobs(options['project'])[0]['status'] == 'published'


def test_rejected_upload_can_finish_without_a_second_transfer(service):
    worker, meta, _ = service
    worker.approve(**args(platform='instagram', account='meta'))
    meta.prepare.return_value = [dict(id='pub', state='draft')]
    meta.send.return_value = dict(id='pub', state='upload_failed', canCheck=True, canRetry=True)
    meta.check.side_effect = [dict(id='pub', state='ready'), dict(id='pub', state='published', remoteId='456')]
    meta.publish.return_value = dict(id='pub', state='published_unverified')
    for _ in range(3):
        worker.tick()
    assert worker.jobs(args()['project'])[0]['status'] == 'published'
    meta.send.assert_called_once()
    meta.publish.assert_called_once()


def test_meta_schedule_survives_reopen_and_polls_without_resend(service,monkeypatch):
    from newsflow.publishing import image_video_delivery as module
    worker,meta,uploader=service
    due=(utcnow()+timedelta(minutes=5)).astimezone(KST).replace(second=0,microsecond=0)
    key=worker.approve(**args(platform='instagram',account='meta',due=due.strftime('%Y-%m-%dT%H:%M')))
    worker.tick();meta.prepare.assert_not_called()
    meta.prepare.return_value=[dict(id='pub',state='draft')]
    meta.send.return_value=dict(id='pub',state='processing')
    meta.check.side_effect=[dict(id='pub',state='ready'),dict(id='pub',state='published',remoteId='456')]
    meta.publish.return_value=dict(id='pub',state='published_unverified')
    monkeypatch.setattr(module,'utcnow',lambda:due)
    for i in range(4):worker.tick()
    meta.send.assert_called_once();meta.publish.assert_called_once()
    assert worker.jobs(args()['project'])[0]['status']=='published'


def test_cancel_and_no_authority(service):
    worker,meta,upload=service
    for change in (dict(consent=False),dict(sha='a'*64),dict(audience=''),dict(account='other')):
        with pytest.raises(PublishingError):worker.approve(**args(**change))
    key=worker.approve(**args())
    assert worker.change(key,'queued','cancelled','취소')
    worker.tick()
    upload.assert_not_called()


@pytest.mark.parametrize("scheduled", [False, True],ids=["immediate","scheduled-channel-removed"])
def test_two_youtube_channels_bind_the_selected_remote_identity(service,monkeypatch,scheduled):
    from newsflow.publishing import image_video_delivery as module
    worker,_,upload = service
    channels=[dict(id=1,label="첫 채널",ready=True,channel_id="UC"+"a"*22,
                   channel_title="첫 채널",channel_handle="@first"),
              dict(id=2,label="둘째 채널",ready=True,channel_id="UC"+"b"*22,
                   channel_title="둘째 채널",channel_handle="@second")]
    monkeypatch.setattr(worker.state.youtube,"accounts",lambda:channels)
    assert [a["channel_handle"] for a in worker.accounts() if a["platform"]=="youtube"] == ["@first","@second"]
    with pytest.raises(PublishingError):
        worker.approve(**args(account=""))
    due=(utcnow()+timedelta(minutes=5)).astimezone(KST).replace(second=0,microsecond=0)
    worker.approve(**args(account="2",due=due.strftime("%Y-%m-%dT%H:%M") if scheduled else ""))
    if scheduled:
        worker.tick()
        upload.assert_not_called()
        channels.pop()
        monkeypatch.setattr(module,"utcnow",lambda:due)
    worker.tick()
    job,=worker.jobs(args()["project"])
    assert job["account"]=="2" and job["channel_id"]=="UC"+"b"*22
    if scheduled:
        assert job["status"]=="blocked"
        upload.assert_not_called()
    else:
        assert job["status"]=="published"
        assert upload.call_args.args[0]["account"]=="2" and upload.call_args.args[0]["identity"]==job["channel_id"]


def test_changed_media_and_unknown_are_not_replayed(service,monkeypatch):
    worker,meta,upload=service
    key=worker.approve(**args())
    monkeypatch.setattr(worker,'media',lambda _:dict(sha256='a'*64))
    worker.tick()
    upload.assert_not_called()
    assert worker.jobs(args()['project'])[0]['status']=='blocked'


def test_music_brief_is_in_the_approved_quote_and_only_sent_when_enabled(tmp_path):
    from test_character_direct_video import setup_episode, check
    from newsflow.creation.image_studio import ImageStudio
    from newsflow.character.schema import CharacterError
    from newsflow.character.service import generation_rows
    worker, video, previous, *_ = setup_episode(tmp_path)
    settings = {**check(worker.read(previous)['studio_selection']), 'duration':15, 'clip_seconds':15, 'sound':'on'}
    images = ImageStudio(None,tmp_path,None)
    asset = images.asset_bytes((worker.folder(previous)/'reference.png').read_bytes())
    opts = dict(reference=images.asset(asset).read_bytes(),settings=settings,reference_asset=asset,
                direct_video=True,image_draft_id=7,request_id=uuid4().hex)
    story, note = '커피를 마시고 시계를 본다.', '따뜻한 일렉트릭 피아노와 잔잔한 리듬'
    key,_ = worker.create_episode(story,'5',background_music=True,music_prompt=note,**opts)
    worker.prepare(key,consent=True,script_reviewed=True)
    job = worker.read(key)
    prompt = job['scenes'][0]['payload']['prompt']
    assert job['character']['image_music_prompt']==note and job['topic']==story
    assert prompt.count(note)==1 and 'instrumental background music' in prompt
    assert generation_rows(job)[0]['prompt']==prompt
    with pytest.raises(CharacterError):
        worker.create_episode(story,'5',background_music=True,music_prompt='다른 음악',**opts)
    opts['request_id']=uuid4().hex
    other,_ = worker.create_episode(story,'5',background_music=False,music_prompt=note,**opts)
    assert note not in worker.read(other)['prompts'][0]['prompt']
    assert not video.sent


def test_music_changes_only_video_prompt_and_quote_identity(tmp_path,monkeypatch):
    from test_character_direct_video import setup_episode,check
    from newsflow.creation.image_studio import ImageStudio
    from newsflow.character.schema import CharacterError
    worker,video,previous,*_=setup_episode(tmp_path)
    settings={**check(worker.read(previous)['studio_selection']),'duration':15,'clip_seconds':15,'sound':'on'}
    images=ImageStudio(None,tmp_path,None)
    asset=images.asset_bytes((worker.folder(previous)/'reference.png').read_bytes())
    original='눈 덮인 언덕에서 썰매를 타요'
    opts=dict(reference=images.asset(asset).read_bytes(),settings=settings,reference_asset=asset,
              direct_video=True,image_draft_id=7,request_id=uuid4().hex)
    old,_=worker.create_episode(original,'5',**opts)
    silent_score_prompt = worker.read(old)['prompts'][0]['prompt']
    assert silent_score_prompt.startswith(original) and 'visible action' in silent_score_prompt
    assert 'instrumental background music' not in silent_score_prompt
    with pytest.raises(CharacterError):worker.create_episode(original,'5',background_music=True,**opts)
    opts['request_id']=uuid4().hex
    from newsflow.character import image_caption
    copy = "산책은 100% 행복! [오늘도]"
    monkeypatch.setattr(image_caption, "draft_caption", lambda sessions, identifier: copy)
    key,_=worker.create_episode(original,'5',background_music=True,**opts)
    assert worker.read(key)['character']['image_caption'] == copy
    monkeypatch.setattr(image_caption,"draft_caption",lambda *_: pytest.fail("frozen copy must survive restart"))
    monkeypatch.setattr(image_caption,"samples",lambda *_: [])
    worker.prepare(key,consent=True,script_reviewed=True)
    job=worker.read(key)
    assert job['topic']==original and job['state']=='quoted'
    payload=job['scenes'][0]['payload']
    assert original in payload['prompt'] and 'instrumental background music' in payload['prompt']
    assert 'on' in (payload.get('sound'),payload.get('generate_audio')) or payload.get('generate_audio') is True
    assert 'visible action' in payload['prompt']
    assert job['character']['image_motion_version'] == 8
    assert job['character']['image_motion_timing'] == 'natural'
    assert 'reaction clearly audible in sync' in payload['prompt']
    assert '한국 사람' in payload['prompt'] and 'Korean (ko-KR) only' in payload['prompt']
    assert 'No spoken words' in payload['prompt'] and '감탄사' in payload['prompt']
    assert copy not in payload['prompt']
    assert '9.9-10.8s' not in payload['prompt']
    assert 'through the last frame' in payload['prompt']
    from newsflow.gui.creation_routes import image_video_status
    from types import SimpleNamespace
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(character=worker)))
    assert [m['at'] for m in image_video_status(req,7,key)['orderMarks']] == [0,7.5,14.96]
    # Reconstruct earlier V8 and V9 requests exactly on resume, independent of the new default.
    from newsflow.character.service import generation_rows
    from newsflow.character.image_direction import ordered_direction
    for version in (8, 9):
        saved = dict(job['character'], image_motion_version=version)
        del saved['image_motion_timing']
        prior = generation_rows(dict(job, character=saved))[0]['prompt']
        assert prior == ordered_direction(original, True, 0, 1, 15, scene_audio=True, korean_cast=True,
                                          audible_reactions=True, flowing=True, expressive=version == 9, caption=copy)
        assert '9.9-10.8s' in prior and ('0.8초' in prior) == (version == 9)
    worker.submit(key,consent=True,quote_hash=job['quote_hash'])
    assert image_video_status(req,7,key)['scenes'][0]['submittedAt']
    worker.check(key,consent=True)
    final = worker.render(key,reviewed=True)
    output=worker.read(key)['output']
    assert output['captions_added'] and output['caption_protection'][0]['text_source']=='image_draft'
    assert worker.render(key,reviewed=True)==final and len(video.sent)==1
    import subprocess
    from PIL import Image
    card=worker.folder(key)/'compose'/'caption-0.png'
    with Image.open(card) as label:
        w,h=label.size
    pos=output['caption_protection'][0]
    coords=f"{w//2*2}:{h//2*2}:{pos['x']}:{pos['y']}"
    data=subprocess.check_output([str(video.ffmpeg),'-v','error','-i',str(final),
        '-vf',f"select='eq(n,0)+eq(n,225)+eq(n,449)',crop={coords}",'-fps_mode','passthrough',
        '-pix_fmt','gray','-f','rawvideo','-'])
    frame_size=(w//2*2)*(h//2*2)
    assert len(data)==3*frame_size
    for offset in range(0,len(data),frame_size):
        frame=data[offset:offset+frame_size]
        assert sum(v>200 for v in frame)>1000 and sum(v<90 for v in frame)>1000
    from array import array
    pcm = subprocess.check_output([str(video.ffmpeg),'-v','error','-i',str(final),
                                   '-vn','-ac','1','-ar','16000','-f','s16le','-'])
    samples = array('h', pcm)
    def peak(second):
        start = round(second * 16000)
        return max(map(abs, samples[start:start+800]))
    assert 0 < peak(14.9) < peak(14.2) < peak(13.0)

