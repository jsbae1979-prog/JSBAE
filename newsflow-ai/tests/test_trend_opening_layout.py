from uuid import uuid4
import pytest
from newsflow.trend.opening_layout import assign_blocking, blocking, still_prompt, inspection_attempt
from newsflow.trend.scene_inspection import request_key


def test_inherited_handheld_alternative_triggers_only_a_new_review():
    from newsflow.trend.opening_layout import ambiguous_cast_prop
    plan={'story':{'cast':[{'name':'유진','appearance':'흰 헬멧, 오른손에 이쑤시개 또는 손전등'}],
           'scenes':[{'visual':'유진이 틈을 확인한다.','movement':'오른손 검지로 틈을 짚는다.'}]},
          'directions':{'scenes':[{'start_state':'검지가 틈에 닿아 있다.','end_state':'손가락이 멈춘다.'}]}}
    audit={'opening_review':{'subject_and_props':{'status':'revise','evidence':'참조 속 이쑤시개가 보이지 않음'}}}
    assert ambiguous_cast_prop(plan,audit)
    first={'staging_correction':'도구를 손에 쥔다','recheck_cast_prop':True}
    assert blocking(first) is None and inspection_attempt(first)==2
    plan['directions']['scenes'][0]['recurring_prop']={'appearance':'손전등'}
    assert not ambiguous_cast_prop(plan,audit)
    plan['directions']['scenes'][0].pop('recurring_prop')
    audit['opening_review']['subject_and_props']['evidence']='흰 헬멧이 보이지 않음'
    assert not ambiguous_cast_prop(plan,audit)


def test_existing_original_only_rejected_for_cast_accessory_is_independently_rechecked():
    from newsflow.trend.opening_layout import prepare_prop_recheck
    original={'sha256':'original','run_id':1,'state':'success'}
    corrected={'sha256':'corrected','original':original,'run_id':2,'repair_prompt':'now add the prop'}
    audit={'opening_review':{'subject_and_props':{'status':'revise'},'physical_start':{'status':'ready'}}}
    first=dict(corrected)
    prepare_prop_recheck(first,audit)
    assert first['sha256']=='original' and first['superseded_opening']==corrected
    assert inspection_attempt(first)==2 and not blocking(first)
    audit['opening_review']['physical_start']['status']='uncertain'
    first=dict(corrected)
    prepare_prop_recheck(first,audit)
    assert first['sha256']=='corrected' and first['original']==original


def test_blocking_follows_contiguous_set_and_preserves_prior_review():
    rows=[{'staging_correction':'이전 교정','repair_prompt':'이전 이미지 요청'}, {}, {}, {}]
    plan={'directions':{'scenes':[{'set_id':x} for x in ('barn','barn','yard','barn')]},
          'story':{'scenes':[{}, {}, {'location_link':'new_place'}, {}]}}
    assign_blocking(rows,plan,'소년이 말 오른편에 서 있다')
    assert rows[0]['staging_correction']=='이전 교정'
    assert blocking(rows[0])==blocking(rows[1])
    assert blocking(rows[2]) is None and blocking(rows[3]) is None
    assert still_prompt(rows[1],'고삐를 쥔다').endswith('\n고삐를 쥔다')
    assert still_prompt(rows[3],'원래 요청')=='원래 요청'
    assert inspection_attempt(rows[0])==2 and inspection_attempt(rows[1])==0
    run=uuid4().hex
    assert len({request_key(run,'opening',0,n) for n in (0,1,2)})==3
    with pytest.raises(ValueError):
        request_key(run,'opening',1,2)


def test_landmark_revision_changes_only_visual_view():
    from newsflow.trend.opening_layout import shooting_view
    plan={'story':{'scenes':[{'visual':'말 왼쪽에 선다','movement':'오른손을 든다','caption':'오른손','narration':'오른손'}]},
          'directions':{'scenes':[{'start_state':'말 왼쪽에 선다'}]},
          'scenes':[{'timed_beat':{'action':'오른손을 든다','start_seconds':0},'motion_prompt':'말 왼쪽에 선다'}]}
    image={'layout_first':True,'layout_edits':[('말 왼쪽','기둥 맞은편'),('오른손','고삐를 쥔 손')]}
    view=shooting_view(plan,[image])
    assert view['story']['scenes'][0]['caption']==view['story']['scenes'][0]['narration']=='오른손'
    assert view['scenes'][0]['timed_beat']['action']=='고삐를 쥔 손을 든다'
    assert view['directions']['scenes'][0]['start_state']=='기둥 맞은편에 선다'
    assert plan['scenes'][0]['motion_prompt']=='말 왼쪽에 선다'
    assert inspection_attempt(image)==3


def test_visual_proposal_alone_cannot_approve_a_shot():
    from newsflow.trend.scene_inspection import OpeningReview
    check={'status':'ready','evidence':'기둥과 고삐가 보인다.'}
    failed={'status':'revise','evidence':'화면의 실제 위치와 촬영 지시가 다르다.'}
    values=dict(subject_and_props=failed,physical_start=check,action_and_timing=check,ending_and_handoff=check,
                correction='기둥과 손의 접촉을 기준으로 촬영 지시를 수정한다.')
    original=OpeningReview.model_validate(values)
    revised=OpeningReview.model_validate({**values,'blocking_proposal':{'landmark':'기둥 건너편',
            'edits':[{'original':'말 왼쪽','replacement':'기둥 반대편'}]}})
    assert original.blocking_proposal is None and revised.blocking_proposal
    assert revised.decision().result==original.decision().result=='repair'

def test_cast_profile_does_not_equip_a_new_prop_on_every_shot():
    from newsflow.trend.scene_continuity import identity_appearance, preserve_appearance

    profile='흰 헬멧, 파란 조끼, 왼손에 흉터, 오른손에 이쑤시개 또는 손전등'
    assert identity_appearance(profile)=='흰 헬멧, 파란 조끼, 왼손에 흉터'
    cast={'cast':[{'name':'유진','appearance':profile}]}
    first={'visual':'유진이 맨 검지로 벽을 짚는다.'}
    second={'visual':'유진이 이쑤시개로 컵을 뚫는다.'}
    scene={'appearance_continuity':True}
    for text,needs_tool in [(first,False),(second,True)]:
        prompt=text['visual']
        output=preserve_appearance({'prompt':prompt},prompt,scene,{},cast,text)['prompt']
        assert ('이쑤시개' in output)==needs_tool
        assert '흰 헬멧' in output and '손전등' not in output
        result=preserve_appearance({'multi_shots':True,'multi_prompt':[{'prompt':prompt}]},
                                   prompt,scene,{},cast,text)
        assert ('이쑤시개' in result['multi_prompt'][0]['prompt'])==needs_tool
    assert inspection_attempt({'recheck_cast_prop':True,'prop_prompt_corrected':True})==3
