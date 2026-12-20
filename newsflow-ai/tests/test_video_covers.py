"""Deliberately offline. A new upload is never a thumbnail retry mechanism."""
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from PIL import Image
from pydantic import SecretStr
import pytest
from conftest import csrf
from test_image_video_delivery import args, service
from test_live_publishing import CHANNEL, VIDEO, environment
from test_unified_publishing import environment as unified, instagram_environment, arguments, save

from newsflow.character import studio_covers
from newsflow.db.models import AppSetting, IntelligenceRun, PublishJob
from newsflow.oauth.identity import IDENTITY_LINK_SCOPES
from newsflow.publishing import youtube_covers as yt
from newsflow.publishing.auth import TokenBundle
from newsflow.publishing.youtube import UploadHTTPResponse
from newsflow.studio.video_covers import _jpeg, rendered, update

def pair(movie):
    movie.folder.mkdir(exist_ok=True,parents=True)
    data = [_jpeg(Image.new("RGB", studio_covers.SIZE, shade)) for shade in ("cyan","orange")]
    studio_covers.store_pair(movie.folder, movie.project, data)
    return data

def access(account):
    return TokenBundle(access_token=SecretStr("fake"),scopes=IDENTITY_LINK_SCOPES,
                       expires_at=datetime.now(UTC)+timedelta(minutes=5)), CHANNEL

class Transport:
    def __init__(self, status="succeeded", *, error=False):
        self.status, self.error = status, error
        self.gets, self.posts = [], []

    def request(self, method, url, headers, body):
        if method=="GET":
            self.gets.append(url)
            assert url.startswith(yt.READ)
            data=dict(items=[dict(id=url[len(yt.READ):],snippet=dict(channelId=CHANNEL),
                             processingDetails=dict(processingStatus=self.status))])
        else:
            assert method=="POST" and url.startswith(yt.WRITE) and headers["Content-Type"]=="image/jpeg"
            self.posts.append((url,body))
            if self.error:
                raise TimeoutError
            data=dict(kind="youtube#thumbnailSetResponse",items=[dict(default={})])
        return UploadHTTPResponse(200,{},json.dumps(data).encode())

def test_render_wait_then_apply_approved_image_once(environment,monkeypatch):
    publisher,sessions,draft,file,_,video=environment
    movie=rendered(1,file)
    data=pair(movie)
    update(movie,"b")
    job=publisher.execute(draft,1,consent=True)
    update(movie,"a")
    state=SimpleNamespace(sessions=sessions,video=SimpleNamespace(outputs=file.parent))
    transport=Transport("processing")
    now=int(yt.time.time())
    monkeypatch.setattr(yt,"time", SimpleNamespace(time=lambda:now))
    yt.tick(state,access,transport)
    assert transport.gets==[yt.READ+VIDEO] and not transport.posts
    now+=15
    transport.status="succeeded"
    yt.tick(state,access,transport)
    yt.tick(state,access,transport)
    assert transport.posts==[(yt.WRITE+VIDEO,data[1])] and len(video.calls)==1
    with sessions() as db:
        assert db.get(AppSetting,yt.PREFIX+VIDEO) is None
        assert yt.MESSAGES["saved"] in db.get(PublishJob,job).message


def test_review_freezes_jpeg_for_scheduled_upload(unified):
    env = unified
    movie = rendered(env.render_id, env.path)
    data = pair(movie)
    update(movie,"b")
    approved = save(env,accounts={"youtube":env.accounts["youtube"]})
    update(movie,"a")
    result=env.service.execute(approved,**arguments(env,approved))
    assert yt.MESSAGES["wait"] in result["targets"][0]["message"]
    transport=Transport()
    yt.tick(SimpleNamespace(sessions=env.sessions,video=SimpleNamespace(outputs=env.path.parent)),access,transport)
    assert transport.posts==[(yt.WRITE+VIDEO,data[1])]
    assert yt.MESSAGES["saved"] in env.service.get(approved)["targets"][0]["message"]
    assert len(env.yt_adapter.calls)==1

@pytest.mark.parametrize("outcome",["saved","unknown","access","missing","failed"])
def test_motion_only_after_approved_upload(service,monkeypatch,outcome):
    worker,_,uploader=service
    state=worker.state
    key="a"*32
    folder=state.character_studio.folder(key)
    folder.mkdir(exist_ok=True,parents=True)
    file=folder/"final-1.mp4"
    file.write_bytes(b'fixture')
    sha=studio_covers.digest(file)
    project=dict(output=file.name,output_sha256=sha)
    data=pair(SimpleNamespace(folder=folder,project=project))
    monkeypatch.setattr(worker,"media",lambda key:dict(path=file,sha256=sha))
    monkeypatch.setattr(state.youtube,"accounts",lambda:[dict(id=1,label="fake",channel_id=CHANNEL,ready=True)])
    job=worker.approve(**args(project="character-studio:"+key,sha=sha))
    sender=Transport(status="failed" if outcome=="failed" else "succeeded",error=outcome=="unknown")
    yt.tick(state,access,sender)
    assert not sender.gets
    worker.tick()
    if outcome=="missing":
        (folder/studio_covers.read(folder,project)["files"]["a"]).write_bytes(b"changed")
    account=access if outcome!="access" else lambda i:(access(i)[0],"UC"+"b"*22)
    yt.tick(state,account,sender)
    yt.tick(state,access,sender)
    worker.tick()
    assert uploader.call_count==1
    assert sender.posts==([(yt.WRITE+"12345678901",data[0])] if outcome in ("saved","unknown") else [])
    with state.sessions() as db:
        row=db.get(IntelligenceRun,job)
        assert row.status=="published" and row.result["thumbnailStatus"]==outcome

def test_local_cover_form_keeps_selection_and_blocks_stale_file(client,app,monkeypatch):
    token=csrf(client)
    folder=app.state.character.folder("c"*32)
    folder.mkdir(parents=True,exist_ok=True)
    file=folder/"final.mp4"
    file.write_bytes(b"media")
    sha=studio_covers.digest(file)
    job=dict(id=folder.name,state="completed",output={"sha256":sha},image_draft_id=2,direct_video=True)
    (folder/"jobs.json").write_text(json.dumps(job))
    monkeypatch.setattr(app.state.character,"read",lambda _:job)
    from newsflow.studio.video_covers import character
    movie=character(folder,job)
    pics=pair(movie)
    endpoint="/api/studio/video-covers/"+movie.key
    info=client.get(endpoint).json()
    assert info["selected"]=="a" and info["csrfToken"]==token
    form=dict(version=sha,choice="b")
    assert client.post(endpoint,data=form).status_code==403
    response=client.post(endpoint,data=dict(form,csrf_token=token))
    assert response.status_code==200 and response.json()["selected"]=="b"
    assert client.get(info["urls"]["b"]).content==pics[1]
    assert yt.selected("character:"+folder.name,file,sha)==info["urls"]["b"].split("/")[-1]
    assert client.post(endpoint,data=dict(form,csrf_token=token,version="9"*64)).status_code==409
    assert client.get(endpoint).json()["selected"]=="b" and file.read_bytes()==b"media"
