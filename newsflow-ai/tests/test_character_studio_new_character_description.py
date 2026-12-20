import json
from types import SimpleNamespace

import pytest

from newsflow.character.studio_director import PlanConstraint, direct
from newsflow.character.studio_projects import save
from test_character_studio_director_images import build, sample


def test_project_api_persists_the_casting_description_and_preserves_blank_random_and_old_projects(app,client,monkeypatch):
    data='/api/character-studio'
    token=client.get(data).json()['csrfToken']
    def create(**values):
        return client.post(data+'/projects',data={'csrf_token':token,'payload':json.dumps(
            dict(synopsis='다리를 건너는 친구',casting_mode='random',**values))},headers={'Origin':'http://127.0.0.1'})
    draws=[]
    def choose(kinds):
        draws.append(kinds)
        return 'plant'
    monkeypatch.setattr('newsflow.character.studio_projects.secrets.choice',choose)
    entry=create(new_character_description='  붉은 수달,\n흰 꼬리 끝  ')
    assert entry.status_code==201, entry.text
    result=entry.json()
    store=app.state.character_studio
    view=client.get(data+'/projects/'+result['id']).json()
    saved=store.read(result['id'])
    assert saved['brief']['new_character_description']==view['new_character_description']=='붉은 수달, 흰 꼬리 끝'
    assert not draws and view['new_character_kind']=='auto' and not saved['ledger']
    blank=create(new_character_description='  ').json()
    assert blank['new_character_kind']=='plant' and blank['new_character_description']=='' and len(draws)==1
    assert create(new_character_description='a'*601).status_code==422
    saved['brief'].pop('new_character_description')
    save(store.folder(result['id']),saved)
    assert client.get(data+'/projects/'+result['id']).json()['new_character_description']==''


def new_cast(raw,description):
    author,adapter,_=build('claude_api',raw)
    registry=SimpleNamespace(snapshot=lambda _key:dict(name_ko='기존 배우',appearance='Grey robot',
                             asset='saved',revision=2,reference_image={'version':2}))
    selections=[{'character_id':'old','role':'건축가'}] if raw['cast'][0].get('library_id') else []
    plan=direct(author,registry,dict(synopsis='다리를 건너는 친구들',cast=selections,
                new_character_description=description),model='claude-sonnet-4-6',request_id='described-guest',consent=True)
    return plan,adapter.bodies[0]


def test_two_requested_guests_get_only_their_own_traits_in_portraits():
    from newsflow.character.studio_images import StudioImages
    raw=sample()
    parts=['흰 꼬리 수달','둥근 안경 개구리']
    description=' · '.join(parts)
    for member,part in zip(raw['cast'],parts,strict=True):
        member['description_excerpt']=part
    plan,body=new_cast(raw,description)
    assert json.loads(body['messages'][0]['content'])['new_character_description']==description
    assert 'Freely vary only details' in body['system']
    for idx,member in enumerate(plan['cast']):
        prompt=StudioImages._portrait_prompt(member,'paper cutout')
        assert parts[idx] in prompt and parts[1-idx] not in prompt


def test_described_new_cast_cannot_replace_a_library_member_or_be_omitted():
    raw=sample('old')
    raw['cast'][0]['description_excerpt']='푸른 깃털'
    with pytest.raises(PlanConstraint,match='새로 만드는 배역'):
        new_cast(raw,'푸른 깃털')
    raw['cast'][0].pop('description_excerpt')
    raw['cast'][1]['library_id']='another'
    with pytest.raises(PlanConstraint,match='신규 캐릭터를 출연'):
        new_cast(raw,'푸른 깃털')
    raw=sample()
    raw['cast'][0]['description_excerpt']='지정하지 않은 종'
    with pytest.raises(PlanConstraint,match='그대로 인용'):
        new_cast(raw,'푸른 깃털')
