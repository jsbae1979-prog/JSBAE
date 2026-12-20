from io import BytesIO
from threading import local
from types import SimpleNamespace
from PIL import Image
import pytest

from newsflow.character.higgsfield_client import MODEL
from newsflow.character.studio_film import FilmEngine
from newsflow.character.studio_images import StudioImages, can_share_cast_sheet
from newsflow.character.studio_projects import Journal, StudioError
from newsflow.character.studio_runtime import StudioRuntime
from newsflow.creation.image_studio import ImageStudio
from test_character_studio_film import Recorder, scene


def setup(tmp_path):
    store=ImageStudio(None,tmp_path,None)
    assets={}
    for key,color in [("a","red"),("b","yellow"),("c","blue")]:
        blob=BytesIO()
        Image.new("RGB",(192,256),color).save(blob,"PNG")
        assets[key]=store.asset_bytes(blob.getvalue())
    images=StudioImages.__new__(StudioImages)
    images.images=store
    images._state=local()
    characters=list(assets)
    before=scene("S2",characters=characters,seconds=5)
    after=scene("S3",characters=characters,seconds=5,cut_type="camera_cut",required_props=["umbrella"])
    rows=[dict(id="S2",attempt=1,status="submitted",preview_asset=assets["b"]),
          dict(id="S3",attempt=1,status="planned",seconds=5,voices=[])]
    p=dict(id="c"*32,history=[],config={"model":MODEL},scenes=rows,brief={},cast_assets=assets,
           ledger={"s1-t1:start":dict(status="received",result=assets["b"],bound_usd="0.1",actual_usd=None)},
           approval={"max_cost_usd":"2"},plan=dict(cast=[dict(id=k,name=k,role=k,appearance=k) for k in assets],
           scenes=[before,after],world=dict(visual_style="soft",time="day",lighting="soft")))
    return images,store,p,after,rows[1]


def test_sheet_preserves_every_original_in_order_and_rejects_unrelated_cuts(tmp_path):
    engine,store,p,after,_=setup(tmp_path)
    assert can_share_cast_sheet(p,1)
    name=engine.cast_sheet(p,1)
    assert engine.cast_sheet(p,1)==name and list(p["cast_assets"])==["a","b","c"]
    with Image.open(store.asset(name)) as sheet:
        assert sheet.size==(1536,768)
        assert [sheet.getpixel((256+512*i,384)) for i in range(3)] == [(255,0,0),(255,255,0),(0,0,255)]
    for key,change in (("characters",["a","b"]),("place","elsewhere"),("cut_type","match_cut"),("transition","continue")):
        before=after[key]
        after[key]=change
        assert not can_share_cast_sheet(p,1)
        after[key]=before
    p["ledger"]["s1-t1:start"]["result"]="another"
    assert not can_share_cast_sheet(p,1)


@pytest.mark.parametrize("limit,refs", [("2",1),("5",3),("0.9",0)])
def test_journal_applies_real_bound_and_video_keeps_full_cast(tmp_path,limit,refs):
    engine,store,p,after,row=setup(tmp_path)
    engine._quote=lambda prompt,values: {"reserveUsd":str(len(values))}
    sent=[]
    def generate(prompt,values,purpose,consent,ceiling,callback):
        assert consent and purpose=="character_scene" and "umbrella" in prompt
        assert all("cast ID "+member in prompt for member in after["characters"])
        assert int(ceiling)==len(values)
        callback(42)
        sent.append(values)
        engine._state.receipt={"observed_usd":"0.04"}
        rendered=BytesIO()
        Image.new("RGB",(192,256),"green").save(rendered,"PNG")
        return store.asset_bytes(rendered.getvalue())
    engine._generate=generate
    p["approval"]["max_cost_usd"]=limit
    runtime=StudioRuntime.__new__(StudioRuntime)
    recorder=Recorder()
    runtime.film=FilmEngine(lambda _:recorder)
    runtime.state=SimpleNamespace(image_studio=store)
    journal=Journal(tmp_path,p)
    if not refs:
        with pytest.raises(StudioError,match="승인액"):
            runtime._scene(tmp_path,p,journal,engine,1,after,row,None)
        assert sent==[] and recorder.submissions==[] and "s2-t1:start" not in p["ledger"]
        return
    runtime._scene(tmp_path,p,journal,engine,1,after,row,None)
    assert len(sent)==1 and len(sent[0])==refs
    assert len(recorder.uploads)==4 and recorder.uploads[1:]==[p["cast_assets"][k][7:-4] for k in after["characters"]]
    assert row["status"]=="submitted"
