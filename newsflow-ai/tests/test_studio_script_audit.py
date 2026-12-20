from types import SimpleNamespace
from copy import deepcopy

import pytest
from newsflow.character import studio_script_audit as audit
from newsflow.character.studio_images import StudioImages
from newsflow.character.studio_projects import StudioError, Journal, needs_script_approval
from newsflow.character.studio_runtime import StudioRuntime, stage_validated_plan
from test_character_studio_narrative import editorial_garden, execute


def case():
    brief,raw=editorial_garden()
    plan,_=execute(brief,raw)
    p=dict(id="a"*32,brief=dict(brief,script_review_required=True),ledger={},status="running",
           approval={"max_cost_usd":"2"},config=dict(continuity_audit_version=1,director="claude-sonnet-4-6",
                                                       durations=[5,10],shot_preflight_version=1))
    stage_validated_plan(p,plan)
    return p,dict(checks=[dict(clip=s['id'],wardrobe="같은 작업복",props="컵의 위치 확인")
                         for s in plan['scenes']],edits=[],unresolved="")


def test_review_completed_draft_precedes_user_confirmation(tmp_path,monkeypatch):
    p,result=case()
    assert not needs_script_approval(p)
    result['edits']=[dict(clip="clip1",field="required_props",before="",after="어깨에 멘 가방")]
    calls=[]
    def generate(direction,payload,schema,options,**kw):
        assert len(payload["scenes"])==4 and kw["kind"]=="analysis"
        calls.append(kw["request_id"])
        return result
    rt=SimpleNamespace(authoring=SimpleNamespace(generate=generate),_directed=lambda fn:(fn(),"0.04"))
    monkeypatch.setattr("newsflow.character.studio_director._quote",lambda *args:dict(estimated_max_usd="0.86"))
    journal=Journal(tmp_path,p)
    StudioRuntime.advance(rt,tmp_path,p,journal)
    assert needs_script_approval(p) and p["status"]=="awaiting_script_approval"
    assert "어깨에 멘 가방" in p["plan"]["scenes"][0]["required_props"]
    StudioRuntime.advance(rt,tmp_path,p,journal)
    assert calls==[p['id']+':continuity-audit']


@pytest.mark.parametrize("mode",["omission","order","unresolved","unsafe","mismatch","identity"])
def test_review_fails_closed(mode):
    p,result=case()
    old=deepcopy(p["plan"])
    if mode=="omission":result["checks"].pop()
    if mode=="order":result["checks"].reverse()
    if mode=="unresolved":result["unresolved"]="가방의 소유자 불명"
    if mode in ("unsafe","identity","mismatch"):
        result['edits']=[dict(clip="clip1",field="characters" if mode=="identity" else "required_props",
                            before="missing" if mode=="mismatch" else "",after="A\nB" if mode=="unsafe" else "red")]
    with pytest.raises(ValueError):
        audit.apply(p,result)
    assert p['plan']==old


def test_no_repeat_when_uncertain_or_already_reviewed(tmp_path):
    p,result=case()
    p["ledger"][audit.KEY]={"status":"sending"}
    with pytest.raises(StudioError):
        audit.run(None,p,Journal(tmp_path,p))
    p['scenes'][0]['receipt']={'id':'sent'}
    assert not audit.eligible(p)


def test_opening_does_not_draw_outcome():
    p,result=case()
    plan=audit.apply(p,result)
    scene=plan["scenes"][0]
    scene.update(start="원피스에 파란 배낭을 멘다",end="바닥에 내려놓은 배낭",positions="바닥에 내려놓은 배낭")
    start,_=StudioImages._board(plan,scene,{"gardener":"1.png"},"3D","start")
    assert scene["start"] in start and scene["end"] not in start
    end,_=StudioImages._board(plan,scene,{"gardener":"1.png"},"3D","end")
    assert scene["end"] in end


def test_camera_correction_targets_exact_shot_and_preserves_story():
    p,answer=case()
    p['plan']['resolved_directing_style']='standard'
    scene=p['plan']['scenes'][0]
    scene.update(camera='외부 후면',optional_direction='뒷유리로 얼굴',cut_type='multi_shot',
                 shots=[dict(id='travel',camera='외부 후면',action='열차 출발'),
                        dict(id='look',camera='외부 후면',action='승객 표정')])
    assert audit.document(p)['scenes'][0]['optional_direction']=='뒷유리로 얼굴'
    answer['edits']=[dict(clip='clip1',field='camera',before='후면',after='측면'),
                     dict(clip='clip1',field='optional_direction',before='뒷유리로 얼굴',after='옆 창으로 옆모습'),
                     dict(clip='clip1',field='shot_camera',shot_id='look',before='후면',after='측면')]
    old=deepcopy(p)
    updated=audit.apply(p,answer)
    assert updated['story']==p['plan']['story'] and p==old
    fixed=updated['scenes'][0]
    assert fixed['camera']=='외부 측면' and fixed['optional_direction']=='옆 창으로 옆모습'
    assert [s['camera'] for s in fixed['shots']]==['외부 후면','외부 측면']
    for invalid in [dict(before=''),dict(before='없는 값'),dict(shot_id='wrong')]:
        bad=deepcopy(answer)
        bad['edits'][-1].update(invalid)
        with pytest.raises(StudioError):
            audit.apply(p,bad)
        assert p==old


def test_resuming_original_audit_keeps_original_document():
    p,_=case()
    p['plan']['scenes'][0]['optional_direction']='목표 구도'
    new=audit.document(p)
    p['ledger'][audit.KEY]={'status':'received'}
    assert 'optional_direction' not in audit.document(p)['scenes'][0]
    p['audit_view_version']=2
    assert audit.document(p)==new
