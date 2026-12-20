import hashlib
import json

from newsflow.db.models import WorkspaceRemoval


def test_new_projects_save_cast_by_default_without_changing_opt_out_or_reuse(app):
    studio = app.state.character_studio
    story = {"synopsis": "길 잃은 별이 집을 찾아갑니다."}
    first = studio.create({**story, "save_characters": False})
    second = studio.create(story)
    assert studio.read(first["id"])["brief"]["save_characters"] is False
    brief = studio.read(second["id"])["brief"]
    assert brief["save_characters"] is True
    assert brief["reuse_library"] is False


def test_picker_profile_delete_unlists_future_casts_and_preserves_existing_film(app, client):
    from newsflow.character.studio_director import direct
    from newsflow.character.studio_projects import save
    from test_character_studio_director_images import build, sample
    from test_character_registry_v3 import image, profile
    studio=app.state.character_studio
    registry=studio.runtime.registry
    asset=registry.images.asset_bytes(image())
    original=registry.images.asset(asset).read_bytes()
    removed=registry.save({**profile('봄'), 'voice_id':'spring-voice'},asset)
    other=registry.save(profile('겨울'),asset)
    key=removed['id']
    brief={'synopsis':'다리를 짓는 친구','cast':[{'character_id':key,'role':'건축가'}]}
    project=studio.read(studio.create(brief)['id'])
    author,_,_=build('claude_api',sample(key))
    project['plan']=direct(author,registry,brief,model='claude-sonnet-4-6',request_id='saved-cast',consent=True)
    folder=studio.folder(project['id'])
    save(folder,project)
    before=(folder/'project.json').read_bytes()
    picker='/api/character-studio'
    home=client.get(picker).json()
    row=next(item for item in home['library'] if item['id']==key)
    assert row['revision']==removed['revision']
    url=f'/api/studio/characters/profiles/{key}/delete'
    form={'revision':str(row['revision']), 'csrf_token':home['csrfToken'],'consent':'true'}
    origin={'Origin':'http://127.0.0.1'}
    assert client.post(url,data={**form,'csrf_token':'invalid'},headers=origin).status_code==403
    assert client.post(url,data={**form,'consent':'false'},headers=origin).status_code==422
    registry.save(profile('봄의 새 이름'),asset,key,row['revision'])
    assert client.post(url,data=form,headers=origin).status_code==409
    fresh=next(item for item in client.get(picker).json()['library'] if item['id']==key)
    assert fresh['revision']==2
    reply=client.post(url,data={**form,'revision':str(fresh['revision'])},headers=origin)
    assert reply.status_code==200 and reply.json()=={'deleted':True,'historicalJobsPreserved':True}
    assert [item['id'] for item in client.get(picker).json()['library']]==[other['id']]
    assert (folder/'project.json').read_bytes()==before and registry.images.asset(asset).read_bytes()==original
    old=studio.read(project['id'])['plan']['cast'][0]
    assert old['library_id']==key and old['name']=='봄' and old['asset']==asset and old['voice_id']=='spring-voice'
    assert studio.runtime.images(project).portrait(old,'watercolour')==asset
    author,transport,_=build('claude_api',sample(other['id']))
    direct(author,registry,dict(synopsis='후속 작품',reuse_library=True),model='claude-sonnet-4-6',
           request_id='next-cast',consent=True)
    request=json.loads(transport.bodies[0]['messages'][0]['content'])
    assert [member['id'] for member in request['library']]==[other['id']]


def test_registered_character_exports_follow_edits_and_honor_removal(app, client):
    store = app.state.character_studio
    identifier = 'f' * 32
    key = 'character-studio:' + identifier
    folder = store.folder(identifier)
    folder.mkdir(parents=True)
    poster = 'studio-' + 'a' * 64 + '.png'
    assets = app.state.image_studio.images.assets
    assets.mkdir(parents=True, exist_ok=True)
    (assets / poster).write_bytes(b'poster fixture')
    record = {'id':identifier,'title':'노란 우산','created_at':'2026-12-12T00:00:00Z','scenes':[{'preview_asset':poster}],
              'status':'complete','output':'final-1.mp4','output_sha256':hashlib.sha256(b'first').hexdigest()}
    (folder / 'final-1.mp4').write_bytes(b'first')
    (folder / 'final-22.mp4').write_bytes(b'unregistered')
    manifest = folder / 'project.json'
    def write():
        manifest.write_text(json.dumps(record), encoding='utf8')
    def matching(section='?section=items'):
        res = client.get('/api/studio/modules/library' + section)
        assert res.status_code == 200
        return [row for row in res.json()['projects'] if row['id'] == key]
    write()
    for section in ('?section=items', ''):
        item, = matching(section)
        assert item['kind'] == 'character' and item['href'] == f'/studio/characters?project={identifier}'
        assert item['thumbnailUrl'] == '/image-studio/assets/' + poster
        assert client.get(item['mediaUrl']).content == b'first'
    record.update(output=None, prior_outputs=['final-1.mp4'], status='running'); write()
    assert matching()[0]['mediaUrl'].endswith('/final-1.mp4')
    record.update(output='final-3.mp4', output_sha256=hashlib.sha256(b'retake').hexdigest(), status='complete'); write()
    assert not matching()  # no registered current file yet
    (folder / 'final-3.mp4').write_bytes(b'retake')
    item, = matching()
    assert client.get(item['mediaUrl']).content == b'retake'
    (assets / poster).unlink()
    assert matching()[0]['thumbnailUrl'] is None
    with app.state.sessions.begin() as session:
        session.add(WorkspaceRemoval(key='library:'+key,detail={'state':'purged'}))
    assert not matching()
    with app.state.sessions.begin() as session:
        session.delete(session.get(WorkspaceRemoval, 'library:'+key))
    record.update(output='../elsewhere.mp4'); write()
    assert not matching()
    manifest.write_text('broken',encoding='utf8')
    assert not matching()


def test_studio_removal_is_reversible_and_atomic(app, client):
    from filelock import FileLock
    from newsflow.studio.library_purge import PurgeError, identifiers
    import pytest

    store = app.state.character_studio
    project_id = "b" * 32
    key = "character-studio:" + project_id
    folder = store.folder(project_id)
    folder.mkdir(parents=True)
    clip = folder / "final-1.mp4"
    clip.write_bytes(b"sample")
    p = dict(id=project_id, title="테스트", status="complete", created_at="2026-01-01",
             output=clip.name, output_sha256=hashlib.sha256(clip.read_bytes()).hexdigest())
    (folder / "project.json").write_text(json.dumps(p), encoding="utf8")
    url = "/api/studio/modules/library?section=items"
    token = client.get(url).json()["csrfToken"]

    def post(action, *items):
        return client.post("/api/studio/library/" + action, data=dict(
            csrf_token=token, items=json.dumps(items), confirm="true"), headers={"Origin":"http://127.0.0.1"})

    with FileLock(folder / "worker.lock"):
        assert post("remove", key).status_code == 409
    assert post("remove", key, "character-studio:" + "d"*32).status_code == 404
    assert not client.get(url).json()["collections"]["libraryRemoved"]
    assert post("remove", key).status_code == 200
    removed, = client.get(url).json()["collections"]["libraryRemoved"]
    assert removed["id"] == key and removed["purgeable"] is False
    with pytest.raises(PurgeError):
        identifiers([key])
    assert post("restore", key).status_code == 200
    assert client.get(url).json()["projects"][0]["id"] == key
    assert clip.read_bytes() == b"sample"
