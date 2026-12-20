from hashlib import sha256
from concurrent.futures import Future
import json
from unittest.mock import Mock

import pytest

from newsflow.character.studio_projects import save
from newsflow.db.models import WorkspaceRemoval
from newsflow.meta.contracts import MetaError
from newsflow.meta.media import resolve_content
from newsflow.publishing.image_video_delivery import ImageVideoDelivery
from newsflow.publishing.tiktok_direct import TikTokDirect
from newsflow.publishing.service import PublishingError


def test_claude_story_copy_reaches_project_and_publishing_without_overwriting_user_edits(app, client):
    from newsflow.character.studio_director import direct, PlanConstraint
    from test_character_studio_director_images import build, sample
    studio = app.state.character_studio
    key = studio.create({'synopsis':'두 사람이 강을 건넌다.'})['id']
    project = studio.read(key)
    brief = {'synopsis':project['brief']['synopsis'],
             'publishing_copy_version':project['brief']['publishing_copy_version']}
    raw = sample()
    raw['screen_headline'] = ['강 위의 널빤지', '두 사람이 나섰다']
    authored = {'title':'널빤지 하나로 강을 건널 수 있을까?', 'description':'두 사람이 강 양쪽에 널빤지를 걸치고 건넌다.',
                'hashtags':['#다리','#모험','#캐릭터쇼츠']}
    author, adapter, _ = build('claude_api', {**raw, 'publishing_copy':authored})
    plan = direct(author, None, brief, model='claude-sonnet-4-6', request_id='director:copy', consent=True)
    contract = json.loads(adapter.bodies[0]['system'].splitlines()[-1])
    assert 'publishing_copy' in contract['required'] and len(adapter.bodies)==1
    assert plan['screen_headline']==raw['screen_headline'] and plan['title']==raw['title']
    raw.pop('publishing_copy')
    with pytest.raises(PlanConstraint, match='publishing_copy'):
        direct(Mock(generate=Mock(return_value=raw)), None, brief, model='test', request_id='fixture', consent=True)
    folder = studio.folder(key)
    data = b'fixture cut'
    (folder/'final-1.mp4').write_bytes(data)
    project.update(title=plan['title'], plan=plan, output='final-1.mp4', output_sha256=sha256(data).hexdigest(),
                   stage='complete', status='complete')
    save(folder,project)
    assert studio.view(key)['publishing_copy']==authored
    params = {'project_id':'character-studio:'+key}
    details = client.get('/api/studio/publishing/copy',params=params).json()
    assert details['copy']==authored
    edited = {**authored, 'title':'직접 고른 제목'}
    token = client.get('/api/character-studio').json()['csrfToken']
    saved = client.post('/api/studio/publishing/copy/save',headers={'Origin':'http://127.0.0.1'},
                        data={**params,'csrf_token':token,'source_hash':details['sourceHash'],
                              'revision':details['revision'],'copy':json.dumps(edited)})
    assert saved.status_code==200 and client.get('/api/studio/publishing/copy',params=params).json()['copy']==edited
    assert studio.view(key)['publishing_copy']==authored


def test_character_masters_to_publishing_without_automatic_post(app,client,monkeypatch):
    state = app.state
    studio = state.character_studio
    doc = studio.create({"synopsis":"꼬마 여우가 빨간 연을 찾아 나섭니다."})
    key = doc["id"]
    project_id = "character-studio:" + key
    project = studio.read(key)
    folder = studio.folder(key)
    raw = b"\x00\x00\x00\x18ftypisom0000fixture"
    def export(generation, data):
        filename = f"final-{generation}.mp4"
        (folder/filename).write_bytes(data)
        project.update(output=filename, output_sha256=sha256(data).hexdigest(),
                       status="complete",stage="complete",generation=generation,title="빨간 연")
        save(folder,project)
    def candidates(module):
        return [p for p in client.get("/api/studio/modules/"+module).json()["projects"] if p["id"]==project_id]
    def copy():
        return client.get("/api/studio/publishing/copy",params={"project_id":project_id})
    uploader = Mock()
    accounts = Mock()
    accounts.accounts.return_value = []
    worker = ImageVideoDelivery(state, lambda:(accounts,Mock()), uploader)
    monkeypatch.setattr(state,"image_video_delivery",worker,raising=False)
    monkeypatch.setattr(state.youtube,"accounts",lambda:[dict(id=1,label="테스트",channel_id="channel",ready=True)])
    info_url="/api/studio/image-video-posts"
    task = Future()
    studio._futures[key] = task
    assert client.get("/api/studio/modules/publishing").json()["characterStudioPending"] is True
    task.set_result(None)
    assert client.get("/api/studio/modules/publishing").json()["characterStudioPending"] is False
    assert not candidates("publishing") and copy().status_code == 409
    export(1,raw)
    item, = candidates("publishing")
    assert item==candidates("library")[0] and client.get(item["mediaUrl"]).content==raw
    details=copy().json()
    assert details["copy"]["title"]=="빨간 연" and details["copy"]["description"]==doc["synopsis"]
    assert details["copy"]["hashtags"] and not details["published"]
    assert set(details["platforms"])=={"youtube","instagram","facebook","tiktok"}
    token = client.get("/api/character-studio").json()["csrfToken"]
    prepared=client.post("/api/studio/publishing/copy/prepare",headers={"Origin":"http://127.0.0.1"},
                         data={"csrf_token":token,"project_id":project_id,"source_hash":details["sourceHash"],
                               "revision":0,"copy":json.dumps(details["copy"]),
                               "preparation":json.dumps({"platforms":details["platforms"],"content_reviewed":True,
                                                        "rights_reviewed":True,"sources_reviewed":True})})
    assert prepared.status_code==200 and prepared.json()["preparation"]["transmission_approved"] is False
    info=client.get(info_url,params={"project":project_id}).json()
    assert info["sha"]==sha256(raw).hexdigest() and info["jobs"]==[]
    assert TikTokDirect(state,None).media(project_id)["path"] == folder/"final-1.mp4"
    assert resolve_content(state,project_id)["kind"]=="video"
    approval=dict(project=project_id,sha=info["sha"],platform="youtube",account="1",copy=details["copy"],
                  due="",audience="no",privacy="private",consent=False)
    with pytest.raises(PublishingError):
        worker.approve(**approval)
    assert worker.jobs(project_id)==[]
    project.update(output=None,prior_outputs=["final-1.mp4"],status="running")
    save(folder,project)
    assert candidates("publishing")[0]["mediaUrl"]==item["mediaUrl"]
    assert worker.media(project_id)["sha256"]==info["sha"]
    export(2,raw+b"second cut")
    assert candidates("publishing")[0]["mediaUrl"].endswith("final-2.mp4")
    assert copy().json()["sourceHash"]!=details["sourceHash"]
    assert copy().json()["preparationCurrent"] is False
    assert worker.media(project_id)["path"]==folder/"final-2.mp4"
    with pytest.raises(PublishingError,match="변경"):
        worker.approve(**{**approval,"consent":True})
    assert worker.jobs(project_id)==[]
    (folder/"final-2.mp4").write_bytes(raw+b"tampered")
    with pytest.raises(MetaError):
        worker.media(project_id)
    with state.sessions.begin() as session:
        session.add(WorkspaceRemoval(key="library:"+project_id,detail={"state":"purged"}))
    assert not candidates("publishing") and copy().status_code==409
    assert client.get(info_url,params={"project":project_id}).status_code==422
    uploader.assert_not_called()
