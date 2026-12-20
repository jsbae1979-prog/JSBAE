"""An offline Claude envelope, real asset library, draft service and fake OpenAI transport."""
import json
from types import SimpleNamespace
from decimal import Decimal

import pytest
from pydantic import ValidationError
from PIL import Image

from newsflow.character.schema import CharacterError
from newsflow.character.registry import CharacterRegistry
from newsflow.character.studio_director import (
    StudioPlan, compact_motion, direct, director_quote, director_usage_usd, review_quote, review_scene,
)
from newsflow.character.studio_images import StudioImages
from newsflow.creation.catalog import DEFAULTS
from newsflow.creation.image_studio import ImageStudio
from test_character_authoring_v3 import build, png
from test_character_registry_v3 import profile
from test_image_generation import jpeg


def sample(key=None):
    cast = [dict(id='builder', name='강', role='건축가', appearance='Tall man in a grey coat.', library_id=key),
            dict(id='visitor', name='눈', role='의뢰인', appearance='Short person in a red jacket.')]
    opening = dict(id='a', place='bridge', seconds=4, start='Standing on the left bank.',
                   action='They lay down a plank.', end='Plank rests on both banks.',
                   camera='Wide, fixed.', characters=['builder','visitor'], transition='cut')
    return dict(title='다리를 놓는 두 사람',
                publishing_copy=dict(title='널빤지 하나로 강을 건널 수 있을까?', description='강과 눈이 힘을 합쳐 다리를 놓습니다.',
                                     hashtags=['#다리','#모험','#캐릭터쇼츠']),
                world=dict(setting='river town', time='dawn',
                lighting='warm rim light', visual_style='Woodcut illustration'), cast=cast,
                scenes=[opening, {**opening, 'id':'b', 'start':opening['end'], 'action':'They cross.',
                'end':'Both on the right bank.', 'transition':'continue',
                'dialogue':[{'speaker':'visitor','text':'이제 건널 수 있어요.'}]}])


def plan_for(registry, raw, brief):
    author, adapter, _ = build('claude_api', raw)
    result = direct(author, registry, brief, model='claude-sonnet-4-6', request_id='director:demo', consent=True)
    body = adapter.bodies[0]
    assert 'output_config' not in body and 'base64' not in json.dumps(body)
    contract = json.loads(body['system'].splitlines()[-1])
    assert set(contract['required']) == {'title', 'world', 'cast', 'scenes'}
    assert 'dialogue' in contract['$defs']['Scene']['properties']
    return result


@pytest.mark.parametrize("playful",[False,True],ids=["automatic-expression","playful-expression"])
def test_selected_and_additional_cast_pinned_then_img_edit_and_recovery(tmp_path, app, playful):
    generation = app.state.image_generation
    generation.keys = SimpleNamespace(key=lambda:'test-no-network')
    calls = []
    def generate(prompt, key, **kwargs):
        calls.append((prompt, kwargs))
        return jpeg(), {'input_tokens':50,'output_tokens':100,'total_tokens':150}
    generation.adapter = SimpleNamespace(generate=generate)
    images = ImageStudio(app.state.sessions,tmp_path,generation)
    registry = CharacterRegistry(tmp_path,images)
    hero = registry.save({**profile(), 'voice_id':'original_voice','wardrobe':'Brown vest'}, images.asset_bytes(png()))
    before = images.asset(hero['asset']).read_bytes()
    brief = {'synopsis':'다리를 짓는 이야기','style':'판화','duration_seconds':8,
             'cast':[{'character_id':hero['id'], 'role':'건축가'}], 'reuse_library':False}
    if playful:
        brief["expression_tone"] = "playful"
        brief["new_character_description"] = "키가 작고 빨간 재킷을 입은 손님"
    plan = plan_for(registry,sample(hero['id']),brief)
    first, guest = plan['cast']
    assert "expression_tone" not in first
    assert first['asset'] == hero['asset'] and first['appearance'] == hero['appearance']
    assert first['voice_id'] == 'original_voice' and first['wardrobe'] == 'Brown vest'
    assert 'new_character_description' not in first
    engine = StudioImages(images,registry,DEFAULTS['image'])
    style = plan['world']['visual_style']
    assert engine.portrait(first, style) == hero['asset'] and not calls
    with pytest.raises(CharacterError):
        engine.portrait(guest,style,consent=True,max_reserved_usd='0')
    assert not calls
    guest_asset = engine.portrait(guest,style,consent=True)
    assert ("expectant look" in calls[-1][0]) is playful
    if playful:
        assert guest["role"] in calls[-1][0]
        assert brief["new_character_description"] in calls[-1][0]
    saved = engine.save_member(guest,guest_asset,style)
    assert saved == engine.save_member(guest,guest_asset,style) and len(registry.list()) == 2
    refs = {'builder':hero['asset'], 'visitor':guest_asset}
    with pytest.raises(CharacterError):
        engine.storyboard(plan,plan['scenes'][0],refs,style,consent=True)
    drafts = []
    board = engine.storyboard(plan,plan['scenes'][0],refs,style,consent=True,reference_consent=True,
                              on_draft=drafts.append)
    assert calls[-1][1]['reference'] == [images.asset(asset).read_bytes() for asset in refs.values()]
    assert engine.recover(drafts[0]) == board and len(calls) == 2
    assert engine.last_receipt['observed_usd'] is None  # fake edit reports no input split
    assert not images.recent() and images.asset(hero['asset']).read_bytes() == before
    assert len(registry.list()) == 2 and registry.get(hero['id'])['revision'] == 1
    # Legacy edits that omit studio fields preserve the user's chosen wardrobe/voice.
    updated = registry.save(profile(),hero['asset'],hero['id'],1)
    assert updated['voice_id'] == 'original_voice' and updated['wardrobe'] == 'Brown vest'


def test_real_pricing_bounds_for_direction_and_image_review(app):
    from test_api_settings import configured
    from newsflow.intelligence.api_settings import FakeAPIBudgetService
    configured(app.state.sessions)
    budget = FakeAPIBudgetService(app.state.sessions)
    author = SimpleNamespace(budget=budget,last_reservation=None)
    model = 'claude-sonnet-4-6'
    assert director_usage_usd(author) is None
    for kind, tokens, quote in [('script',8000,director_quote),('analysis',2000,review_quote)]:
        request = 'probe:' + kind
        author.last_reservation = budget.reserve(provider='claude_api',request_id=request,kind=kind,
                  model=model,max_output_tokens=tokens,key_store=SimpleNamespace(status=lambda:{'configured':True}))
        assert Decimal(quote(author,model)['estimated_max_usd']) == author.last_reservation.reserved_usd
        budget.finish(author.last_reservation.id,status='success',usage={'prompt_tokens':20,'completion_tokens':10})
        assert Decimal(director_usage_usd(author)) == Decimal('0.000210')


def test_board_describes_one_view_even_after_multishot_review():
    plan = sample()
    scene = {**plan['scenes'][0], 'camera':'Zoom out, then pan to the other actor.',
             'correction':'Opening frame: Head and shoulders of the manager.\nEnd frame: Employee closes her eyes.\nThen cut to a wide shot.'}
    refs = {'builder':'one','visitor':'two'}
    for kind, wanted, other in [('start','Head and shoulders','Employee closes'),('end','Employee closes','Head and shoulders')]:
        prompt, assets = StudioImages._board(plan,scene,refs,'cinematic',kind)
        assert assets == ['one','two'] and wanted in prompt and other not in prompt
        assert scene[kind] in prompt and scene['camera'] not in prompt and 'Then cut' not in prompt


def test_no_cast_no_library_reads_when_not_selected():
    registry = SimpleNamespace(list=lambda: pytest.fail('unselected library accessed'))
    value = plan_for(registry,sample(),{'synopsis':'강에 다리를 세워요','cast':[],'duration_seconds':8})
    assert all(not row['library_id'] for row in value['cast'])


def test_acting_notes_are_not_sent_to_speech_or_captions():
    raw = sample()
    raw['scenes'][0].update(dialogue=[
        {'speaker':'visitor','text':'(속으로) [속삭이며] 아… 제발…'},
        {'speaker':'visitor','text':'(피부색) 이야기예요.'},
        {'speaker':'builder','text':'(웃으며)'},
        {'speaker':'builder','text':'예시 (예: 하루 한 번)를 들어요.'}],
        caption='（마음속으로） 아… 제발…')
    scene = plan_for(None,raw,{'synopsis':'다리에서 속으로 말해요','cast':[]})['scenes'][0]
    assert [line['text'] for line in scene['dialogue']]==[
        '아… 제발…','(피부색) 이야기예요.','예시 (예: 하루 한 번)를 들어요.']
    assert scene['caption']=='아… 제발…'


def test_forbidden_cast_or_wrong_duration_prevents_generation():
    with pytest.raises(ValueError):
        plan_for(None,sample('unknown'),{'synopsis':'다리를 지어요','cast':[]})
    with pytest.raises(ValueError):
        plan_for(None,sample(),{'synopsis':'다리를 지어요','duration_seconds':15})
    raw = sample()
    raw['scenes'][1]['place'] = 'cafe'
    with pytest.raises(ValidationError):
        StudioPlan.model_validate(raw)
    raw['scenes'][1]['transition'] = 'cut'
    raw['scenes'][1]['dialogue'][0]['speaker'] = 'ghost'
    with pytest.raises(ValidationError):
        StudioPlan.model_validate(raw)


def test_semantic_qc_uses_actual_frames_and_only_returns_evidence(tmp_path):
    files = []
    for number,color in enumerate(['red','green','blue','white']):
        path = tmp_path/f'{number}.jpg'
        Image.new('RGB',(128,192),color).save(path)
        files.append(path)
    plan = StudioPlan.model_validate(sample()).model_dump()
    plan["render_style"] = "Photorealistic live action"
    author, adapter, _ = build('claude_api',{'pass':False,'issues':['널빤지가 사라짐'],'correction':'Keep the plank on both banks.'})
    result = review_scene(author,plan,plan['scenes'][1],files,model='claude-sonnet-4-6',
                          consent=True,request_id='qc:synthetic')
    assert not result['pass'] and result['issues']
    content = adapter.bodies[0]['messages'][0]['content']
    assert content[1]['source']['data'] and 'Plank rests on both banks' in content[0]['text']
    assert 'Photorealistic live action' in content[0]['text']
    assert 'test_semantic' not in json.dumps(adapter.bodies)
    with pytest.raises(CharacterError):
        review_scene(author,plan,plan['scenes'][1],files,model='claude-sonnet-4-6',request_id='blocked')
    assert len(adapter.bodies) == 1


def test_semantic_compression_keeps_action_and_endpoint_or_fails_closed():
    scenario = sample()['scenes'][0]
    answer = {'prompt':'They lay a plank across the gap in a wide shot.', 'preserved':['start','action','camera','end']}
    options = dict(model='claude-sonnet-4-6',consent=True,request_id='compact:demo')
    author, _, _ = build('claude_api',answer)
    assert compact_motion(author,scenario,limit=80,**options) == answer['prompt']
    author, _, _ = build('claude_api',answer)
    with pytest.raises(ValueError):
        compact_motion(author,scenario,limit=5,**options)


def test_supported_scene_times_preserve_total_speech_and_actions_without_new_request():
    raw = sample()
    for s in raw['scenes']:
        s['seconds']=5
    raw['scenes'][0]['dialogue']=[dict(speaker='builder',text='강 건너에 사는 친구에게 이 나무다리를 선물하고 싶어요.')]
    brief={'synopsis':'다리 선물','allowed_durations':[4,6],'duration_seconds':10}
    plan=plan_for(None,raw,brief)
    assert [s['seconds'] for s in plan['scenes']]==[6,4]
    assert [s['action'] for s in plan['scenes']]==[s['action'] for s in raw['scenes']]
    assert plan['scenes'][0]['dialogue']==raw['scenes'][0]['dialogue']
    with pytest.raises(ValueError,match='대사와 행동'):
        plan_for(None,raw,{**brief,'duration_seconds':8})
    with pytest.raises(ValueError,match='대사와 행동'):
        plan_for(None,raw,{**brief,'allowed_durations':[2,8]})


@pytest.mark.parametrize(("kind","appearance"), [
    ("human", "A young human artist in blue overalls."),
    ("animal", "A small red fox with a white tail tip."),
    ("plant", "A living sunflower with two green leaves and exposed roots."),
])
def test_new_cast_kind_reaches_director_and_portrait_without_changing_library(kind, appearance):
    raw = sample("existing")
    raw["cast"][1].update(character_kind=kind, appearance=appearance)
    registry = SimpleNamespace(snapshot=lambda _:dict(name_ko="기존 배우", appearance="Grey robot",
        asset="saved", revision=2, reference_image={"version":2}))
    brief = dict(synopsis="다리를 건너는 친구들",new_character_kind=kind,cast=[{"character_id":"existing","role":"건축가"}])
    author, adapter, _ = build("claude_api",raw)
    result = direct(author,registry,brief,model="claude-sonnet-4-6",request_id="cast-demo",consent=True)
    assert json.loads(adapter.bodies[0]["messages"][0]["content"])["new_character_kind"] == kind
    old, new = result["cast"]
    assert old["appearance"] == "Grey robot" and old["asset"] == "saved"
    assert f"Character type: {kind}" in StudioImages._portrait_prompt(new, "watercolour")
    board, refs = StudioImages._board(result,result["scenes"][0],{"builder":"saved","visitor":"portrait"},"watercolour","start")
    assert appearance in board and refs == ["saved","portrait"]
    raw["cast"][1]["character_kind"] = "other"
    with pytest.raises(ValueError, match="캐릭터 종류"):
        plan_for(registry,raw,brief)

def test_review_uses_the_actual_multishot_plan_and_keeps_neighboring_faces_in_separate_tiles(tmp_path):
    from base64 import b64decode
    from io import BytesIO
    frame = tmp_path/"frame.jpg"
    Image.new("RGB",(216,320),"white").save(frame)
    author, adapter, _ = build("claude_api",{"pass":True,"issues":[],"correction":""})
    plan = sample()
    scene = plan["scenes"][0]
    scene.update(shots=[{"id":"wide","action":"Meet at the counter","camera":"Wide pair"},
                        {"id":"insert","action":"Raise stamp","camera":"Single face behind stamp"}],
                 executed_shot_seconds=[2,2],action_times=[1.833,2,2.167])
    review_scene(author,plan,scene,[frame]*6,model="claude-sonnet-4-6",consent=True,request_id="qc:cut")
    assert len(adapter.bodies)==1
    content=adapter.bodies[0]["messages"][0]["content"]
    evidence=json.loads(content[0]["text"])
    assert evidence["requested_shots"][1]=={**scene["shots"][1],"requested_seconds":2}
    with Image.open(BytesIO(b64decode(content[1]["source"]["data"]))) as sheet:
        assert sheet.width==648 and max(sheet.getpixel((215,128))) < 30

@pytest.mark.parametrize("still",[False,True])
def test_only_studio_scene_review_can_send_a_larger_labelled_sheet(tmp_path,still):
    from base64 import b64decode
    from io import BytesIO
    import random
    from newsflow.character.authoring import request_body
    from newsflow.character.studio_director import REVIEW_DIRECTION,SceneReview
    from newsflow.intelligence.api_providers import AnthropicProvider,APIInputNotDispatched,MAX_REQUEST_BYTES,MAX_CURATION_REQUEST_BYTES
    from newsflow.intelligence.provider import Options, ProviderResponseError
    pic=Image.frombytes("RGB",(700,1520),random.Random(7).randbytes(700*1520*3))
    f=BytesIO()
    pic.save(f,format="JPEG",quality=88)
    opts=Options(model="claude-sonnet-4-6",max_tokens=2000,timeout=180)
    body=request_body(REVIEW_DIRECTION,{"action_times_seconds":[1,2,3]},SceneReview,opts,"claude_api",f.getvalue())
    if still:
        from newsflow.character.studio_image_review import StillVerdict, DIRECTION
        body=request_body(DIRECTION,{"requested_still":"a landscape"},StillVerdict,opts,"claude_api",f.getvalue())
    raw=b64decode(body["messages"][0]["content"][1]["source"]["data"])
    assert max(Image.open(BytesIO(raw)).size)>896
    wire=len(json.dumps(body,ensure_ascii=False,separators=(",",":")).encode())
    assert MAX_REQUEST_BYTES<wire<=MAX_CURATION_REQUEST_BYTES
    sent=[]
    provider=AnthropicProvider(lambda:"fixture")
    def fake(req,*a):
        sent.append(len(req.data))
        raise ProviderResponseError()
    provider._open=fake
    with pytest.raises(ProviderResponseError):
        provider._post_once(body,opts)
    assert sent==[wire]
    body["output_config"]["format"]["schema"]={"type":"object","properties":{}}
    with pytest.raises(APIInputNotDispatched):
        provider._post_once(body,opts)
    assert sent==[wire]
