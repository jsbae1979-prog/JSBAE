"""Local-only coverage of large casts, with real PNGs and recording adapters."""
from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image
from pydantic import ValidationError

from newsflow.character.studio_director import StudioPlan, check_staging, review_scene
from newsflow.character.studio_film import FilmEngine, SEEDANCE
from newsflow.character.studio_image_review import review_input, repair_spec
from newsflow.character.studio_images import StudioImages
from newsflow.character.studio_kling45 import K45
from newsflow.character.studio_projects import Journal
from newsflow.character.studio_runtime import StudioRuntime
from newsflow.character.studio_single_video import pack, timed_scene
from newsflow.creation.catalog import DEFAULTS
from newsflow.creation.image_studio import ImageStudio
from test_character_studio_director_images import plan_for, sample
from test_character_studio_film import Recorder
from test_image_generation import jpeg


def raw(n):
    plan=sample()
    plan["cast"]=[dict(id=f"c{i}",name=f"직원{i}",role=f"사원{i}",appearance=f"Animal in jacket {i}")
                  for i in range(n)]
    ids=[member["id"] for member in plan["cast"]]
    shot=dict(plan["scenes"][0],place="Office",seconds=5,characters=ids,opening_characters=ids,
              action="Everyone poses.",start="Everyone faces the camera.",end="Everyone waves.",
              staging=dict(action_seconds=3,settle_seconds=2,together=ids,cue_trigger=""))
    plan["scenes"]=[shot]
    return plan


def pic(store, color):
    data=BytesIO()
    Image.new("RGB",(192,256),color).save(data,"PNG")
    return store.asset_bytes(data.getvalue())


def setup(tmp_path,n,generation=None,sessions=None):
    store=ImageStudio(sessions,tmp_path,generation)
    images=StudioImages(store,None,DEFAULTS["image"])
    assets={f"c{i}":pic(store,(i*15,8,22)) for i in range(n)}
    plan=StudioPlan.model_validate(raw(n)).model_dump()
    return store,images,assets,plan


@pytest.mark.parametrize("n",[4,5,10,12,15])
def test_director_and_actual_still_edits(tmp_path,app,n):
    generation=app.state.image_generation
    generation.keys=SimpleNamespace(key=lambda:"test-no-network")
    calls=[]
    def generate(prompt,key,**kwargs):
        calls.append((prompt,kwargs["reference"]))
        return jpeg(),{"input_tokens":50,"output_tokens":100,"total_tokens":150}
    generation.adapter=SimpleNamespace(generate=generate)
    store,images,assets,plan=setup(tmp_path,n,generation,app.state.sessions)
    plan=plan_for(None,raw(n),dict(synopsis=f"직원 {n}명이 함께 단체사진을 찍는다",cast=[],duration_seconds=5,staging_version=1,script_evidence_version=1))
    shot=plan["scenes"][0]
    check_staging(shot)
    original=deepcopy(assets)
    count=n if n<=4 else (n+4)//5
    quote=images.storyboard_quote(plan,shot,assets,"warm")
    assert quote["referenceCount"]==count and not calls
    image=images.storyboard(plan,shot,assets,"warm",consent=True,reference_consent=True,
                            max_reserved_usd=quote["reserveUsd"])
    assert len(calls)==1 and len(calls[0][1])==count
    assert f"exactly {n} featured characters" in calls[0][0]
    assert assets==original and all(store.asset(key).exists() for key in assets.values())
    if n<=4:
        return
    for i in range(n):
        with Image.open(BytesIO(calls[0][1][i//5])) as page:
            assert page.getpixel((448*((i%5)%3)+224,608*((i%5)//3)+304))==(i*15,8,22)
    key="s1-t1:start"
    p=dict(plan=plan,cast_assets=assets,brief=dict(auto_image_repair=True),config={"image_review_version":1},
           scenes=[dict(id="a",attempt=1,status="planned")],
           ledger={key:dict(status="received",draft_id=1,result=image)})
    # Rehydrate the exact production style when checking original references.
    plan["world"]["visual_style"]="warm"
    payload,_,signature,_=review_input(p,images,key)
    assert payload["panels"]==[f"CAST {i+1}" for i in range(n)]
    assert payload["requested_still"]==calls[0][0]
    p["ledger"]["still:"+key]=dict(status="received",result=dict(signature=signature,asset=image,
        decision=dict(still_status="defect",evidence="한 명 누락",correction="Restore the last actor.")))
    _,refs,_=repair_spec(p,images,key)
    assert len(refs)==count+1 and refs[-1]==image and len(refs)<=4
    assert [store.asset(x).read_bytes() for x in refs[:-1]]==calls[0][1]


def test_reject_overflow_and_duplicates():
    with pytest.raises(ValidationError):
        StudioPlan.model_validate(raw(16))
    plan=deepcopy(raw(12))
    plan["scenes"][0]["characters"][0]="c2"
    with pytest.raises(ValidationError):
        StudioPlan.model_validate(plan)


def test_kling_single_take_and_late_arrivals(tmp_path):
    store,images,assets,plan=setup(tmp_path,12)
    shot=plan["scenes"][0]
    shot.update(seconds=45,opening_characters=["c0"],start="Only the lead runs toward camera.")
    p=dict(plan=plan,brief=dict(duration_seconds=45,model=K45,kling_timeline_version=1),
           config=dict(model=K45),scenes=[dict(status="planned")],ledger={})
    pack(p)
    take=plan["scenes"][0]
    assert images.storyboard_quote(plan,take,assets,"warm")["referenceCount"]==1
    assert images.storyboard_quote(plan,take,assets,"warm",kind="end")["referenceCount"]==3
    timeline=timed_scene(plan,take)
    timeline.update(kling_mode="direct",dialogue_enabled=False,audio_mode="native",music_source="native")
    recorder=Recorder()
    payload,evidence=FilmEngine(lambda _:recorder).prepare(K45,timeline,store.asset(assets["c0"]))
    assert len(recorder.uploads)==1 and payload["duration"]==45 and not recorder.submissions
    assert "12 specified actors in ONE frame" in payload["prompt"] and "At 0s show only: c0." in payload["prompt"]
    assert "neighbours" in payload["prompt"] and "world positions" in payload["prompt"]
    assert "c11 off screen" in payload["prompt"] and "No intelligible words" in payload["prompt"]
    assert "image_urls" not in payload and len(evidence["shot_timeline"])==1


def test_seedance_runtime_keeps_every_portrait(tmp_path):
    store,images,assets,plan=setup(tmp_path,15)
    board=pic(store,"green")
    row=dict(id="a",status="planned",attempt=1,seconds=5,voices=[])
    p=dict(plan=plan,config={"model":SEEDANCE},brief={},scenes=[row],id="b"*32,cast_assets=assets,
           ledger={"s1-t1:start":dict(status="received",bound_usd="0.15",result=board)},
           approval=dict(max_cost_usd="3"),history=[])
    recorder=Recorder()
    runtime=StudioRuntime.__new__(StudioRuntime)
    runtime.state=SimpleNamespace(image_studio=store)
    runtime.film=FilmEngine(lambda _:recorder)
    runtime._scene(tmp_path,p,Journal(tmp_path,p),images,0,plan["scenes"][0],row,None)
    assert len(recorder.submissions)==1
    body=recorder.submissions[0][0]
    assert len(body["image_urls"])==4 and "사진 순서" in body["prompt"] and "c14" in body["prompt"]


def test_review_includes_last_member_and_all_action_samples(tmp_path):
    store,_,assets,plan=setup(tmp_path,15)
    scene=plan["scenes"][0]
    scene.update(action_times=list(range(18)))
    frames=[store.asset(assets["c0"])]*21+[store.asset(key) for key in assets.values()]
    def generate(instruction,payload,schema,options,**kwargs):
        assert len(payload["reference_roles"])==15 and payload["reference_roles"][-1]["identity"]=="c14"
        assert "matching wide views" in payload["ensemble_review"]
        with Image.open(BytesIO(kwargs["image_bytes"])) as sheet:
            assert sheet.height<=4096
        return {"pass":False,"issues":["인물 수 확인"],"correction":"Keep all faces visible."}
    result=review_scene(SimpleNamespace(generate=generate),plan,scene,frames,model="claude-sonnet-4-6",
                        request_id="review:group",consent=True)
    assert not result["pass"]



def test_ensemble_fix_keeps_all_twelve_and_updates_each_page_number(tmp_path):
    from newsflow.character.studio_image_review import compact_board_retry
    store,images,assets,plan=setup(tmp_path,12)
    key='s1-t1:start'
    image=pic(store,'magenta')
    p=dict(plan=plan,cast_assets=assets,brief=dict(auto_image_repair=True,review_mode='image'),
        config=dict(image_review_version=1),scenes=[dict(id='a',attempt=1,status='planned')],
        ledger={key:dict(status='received',draft_id=1,result=image)})
    _,_,sig,_=review_input(p,images,key)
    p['ledger']['still:'+key]=dict(status='received',result=dict(signature=sig,asset=image,
        decision=dict(still_status='defect',evidence='인물 혼동',correction='Restore the fox character (CAST 2).')))
    p.update(status='needs_review',stage='storyboard',current_scene_id='a')
    row=p['scenes'][0]
    row.update(status='review',inspection_asset=image,quality_message='이미지 수정 전 중단')
    assert compact_board_retry(p)['source']==key
    row['status']='planned'
    p['compact_board_source']=key
    prompt,refs,_=repair_spec(p,images,key)
    assert len(refs)==3 and refs[-1]==image
    assert 'fox character' not in prompt
    for i in range(12):
        assert f'CAST {i+1} (page {i//6+1}, cell {i%6+1})' in prompt
        with Image.open(store.asset(refs[i//6])) as page:
            assert page.getpixel((448*(i%3)+224,608*((i%6)//3)+304))==(i*15,8,22)
    row.update(status='review',receipt={'request':'prior'})
    assert compact_board_retry(p) is None

@pytest.mark.parametrize("cut_type, carried", [("multi_shot",True), ("location_cut",False)])
def test_ensemble_slots_exclude_late_arrivals(tmp_path,cut_type,carried):
    from newsflow.character.studio_single_video import compile_prompt

    _,_,_,plan=setup(tmp_path,5)
    first=plan["scenes"][0]
    first.update(positions="By the entrance in two rows.")
    second=deepcopy(first)
    second.update(id="take2",cut_type=cut_type,opening_characters=["c0","c1","c2"],start="Three waiting")
    plan["scenes"].append(second)
    p=dict(plan=plan,brief=dict(duration_seconds=10,model=K45,kling_timeline_version=1),
           config=dict(model=K45),scenes=[dict(status="planned"),dict(status="planned")],ledger={})
    pack(p)
    take=timed_scene(plan,plan["scenes"][0])
    prompt=compile_prompt(take, True)
    assert ("At 5s carry forward the last positions of c0, c1, c2 except" in prompt) == carried
    assert "Keep c3, c4 off screen" in prompt
    assert "Keep row, neighbours" in compile_prompt(take, True, compact=True)
