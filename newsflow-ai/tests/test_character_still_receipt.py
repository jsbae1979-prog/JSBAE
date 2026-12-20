from contextlib import nullcontext
from types import SimpleNamespace
import pytest
from newsflow.character.studio_image_review import ensure_not_dispatched, StillBlocked, review_id


def test_unaffordable_fix_offers_review_without_receipt_or_automatic_approval(monkeypatch):
    from newsflow.character import studio_image_review as checks
    from newsflow.character.studio_projects import QuoteOverLimit
    key = "s1-t1:start"
    row = dict(id="one", status="planned", attempt=1)
    result = dict(asset="a.png",signature="sig",decision=dict(still_status="defect",
                  evidence="위치 차이",correction="Place at center"))
    p = dict(stage="storyboard",current_scene_id="one", scenes=[row],brief=dict(auto_image_repair=True),
             config=dict(image_review_version=1,director="claude"),ledger={
                 key:dict(status="received",result="a.png",draft_id=4),
                 "still:"+key:dict(status="received",result=result)})
    def refuse(*args):
        raise QuoteOverLimit("한도")
    monkeypatch.setattr(checks,"review_input",lambda *_:({},b"","sig","1번"))
    monkeypatch.setattr(checks,"repair_spec",lambda *_:("place",[],"fix"))
    runtime = SimpleNamespace(_image=refuse)
    images = SimpleNamespace(_quote=lambda *_:dict(reserveUsd="3.2"))
    with pytest.raises(StillBlocked,match="직접 확인"):
        checks.checked_asset(runtime,None,p,None,images,key,row=row)
    assert len(p["ledger"]) == 2 and "accepted_stills" not in row
    row["status"]="review"
    p["status"]="needs_review"
    assert checks.held_board(p)["asset"]=="a.png"


def test_held_board_operator_acceptance_is_pinned_to_reviewed_still(monkeypatch):
    from newsflow.character import studio_image_review as checks
    from newsflow.character.studio_projects import StudioError
    key = "s1-t1:start"
    verdict = dict(still_status="defect",evidence="약한 미소",correction="Neutral lips")
    inspection = dict(decision=verdict,signature="abc",asset="a.png")
    row = dict(id="start",status="review",attempt=1,inspection_asset="a.png")
    p = dict(status="needs_review",stage="storyboard",updated_at="stamp",current_scene_id="start",
             config=dict(image_review_version=1,director="claude"),brief=dict(auto_reshoots=0),
             scenes=[row],operator_events=[{}], ledger={
                 key:dict(status="received",result="a.png",draft_id=11),
                 "still:"+key:dict(status="received",result=inspection)})
    board = checks.held_board(p)
    assert board["asset"]=="a.png"
    for invalid in ({},dict(reviewed_board=board,expected_updated_at="stale"),
                    dict(reviewed_board={**board,"asset":"other.png"},expected_updated_at="stamp")):
        with pytest.raises(StudioError):
            checks.accept_board(p,invalid)
    for key2,status in [("s1-t1:video","received"),("other","sending")]:
        p["ledger"][key2]=dict(status=status)
        assert not checks.held_board(p)
        del p["ledger"][key2]
    checks.accept_board(p,dict(reviewed_board=board,expected_updated_at="stamp"))
    assert row["status"]=="planned" and p["operator_events"][-1]["action"]=="accept-board"
    assert not checks.held_board(p)
    def run(signature):
        monkeypatch.setattr(checks,"review_input",lambda *_:({},b"",signature,"장면"))
        return checks.checked_asset(None,None,p,None,None,key,row=row)
    assert run("abc")=="a.png"
    assert inspection["decision"]["still_status"]=="defect"
    with pytest.raises(StillBlocked):
        run("changed")


@pytest.mark.parametrize('change',[{},dict(status='unknown'),dict(status='success'),dict(usage={}),
                                    dict(estimated_usd='0.10'),dict(finished_at=None)])
def test_review_receipt(change):
    key='still:portrait:cat'
    p=dict(id='1'*32,config=dict(director='claude'),ledger={})
    rid=review_id(p,key)
    p['ledger'][key+':prior:1']=dict(status='not_sent',actual_usd='0')
    assert review_id(p,key)==rid+':sheet2'
    row=SimpleNamespace(status='failed',kind='analysis',provider='claude_api',model='claude',
        usage=dict(prompt_tokens=0,completion_tokens=0,search_calls=0),estimated_usd='0.000000',finished_at=True)
    vars(row).update(change)
    results=iter([None,row])
    sessions=lambda:nullcontext(SimpleNamespace(scalar=lambda _:next(results)))
    with pytest.raises(StillBlocked) if change else nullcontext():
        ensure_not_dispatched(sessions,p,key)


def test_only_legacy_marker_receives_one_separate_review(tmp_path):
    from newsflow.character.studio_image_review import inspection_key, _sheet
    from PIL import Image
    from io import BytesIO
    path=tmp_path/'portrait.png'
    Image.new('RGB',(540,960),'green').save(path)
    store=SimpleNamespace(asset=lambda _:path)
    for panels in ([],[('CAST 1','sample')]):
        im=Image.open(BytesIO(_sheet(store,'sample',panels)))
        assert im.getpixel((0,0))[1]>=120 and im.getpixel((15,10))[1]>=120
        assert im.width==792+318*len(panels)
    source='portrait:item'
    key='still:'+source
    result=dict(asset='a',decision=dict(still_status='defect',evidence='TARGET label'))
    p=dict(ledger={key:dict(status='received',result=result),source:dict(result='a')})
    assert inspection_key(p,source)==key+':clean'
    result['sheet_version']=2
    assert inspection_key(p,source)==key
def test_corrected_portrait_one_enlarged_inspection_only(tmp_path):
    from newsflow.character.studio_image_review import inspection_key,detail_sheet
    from PIL import Image
    from io import BytesIO
    path=tmp_path/'top.png'
    Image.new('RGB',(420,850),'red').save(path)
    store=SimpleNamespace(asset=lambda _:path)
    raw=path.read_bytes()
    with Image.open(BytesIO(detail_sheet(store,'a'))) as im:
        assert im.width>1200 and im.getpixel((im.width-20,640))[0]>210
    assert path.read_bytes()==raw
    source='fix:fix:portrait:Lead'
    review='still:'+source
    result=dict(asset='a',decision=dict(still_status='defect'),signature='x',sheet_version=2)
    p=dict(config=dict(image_review_version=1,shot_preflight_version=1),brief=dict(auto_image_repair=True),
           ledger={source:dict(status='received',result='a',draft_id=2),review:dict(status='received',result=result)})
    assert inspection_key(p,source)==review+':clean'
    p['ledger'][review+':clean']=dict(status='received',result=result)
    assert inspection_key(p,source)==review+':clean'
    result['decision']['still_status']='pass'
    assert inspection_key(p,source)==review
    result['decision']['still_status']='defect'
    p['ledger'][source]['result']='changed'
    assert inspection_key(p,source)==review
