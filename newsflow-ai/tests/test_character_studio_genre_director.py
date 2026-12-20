"""Exercise the normal director contract without any provider connection."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from newsflow.character.studio_director import (
    PlanConstraint, PlanFieldRepair, SceneReview, direct,
)
from newsflow.character.studio_images import StudioImages
from test_character_studio_director_images import sample


def run(candidate, **fields):
    sent = []
    def generate(instruction,payload,schema,*args,**kw):
        sent.append((instruction,payload,schema))
        return schema.model_validate(candidate)
    result = direct(SimpleNamespace(generate=generate),None,dict(synopsis='다리를 놓는 이야기',**fields),
                    model='test',request_id='fixture',consent=True)
    return result,sent[0]


def test_genre_selection_reaches_still_and_cast_without_rewriting_story():
    source = sample()
    result, (_instruction,payload,_schema) = run(source,genre='adventure',secondary_genre='healing')
    assert set(payload['genre_direction']) == {'adventure','healing'}
    assert result['scenes'][0]['action'] == source['scenes'][0]['action']
    assert all((s['genre'],s['secondary_genre'])==('adventure','healing') for s in result['scenes'])
    prompt,_ = StudioImages._board(result,result['scenes'][0],dict(builder='a',visitor='b'),'woodcut','start')
    assert 'adventure, healing' in prompt and 'adventure, healing' in StudioImages._portrait_prompt(result['cast'][0],'woodcut')


def test_playful_expression_reaches_the_director_for_role_and_scene_acting():
    candidate = sample()
    result,(instruction,payload,_schema) = run(candidate,expression_tone='playful')
    assert payload['expression_tone'] == 'playful'
    assert 'each new character' in instruction and 'scene start, action and end' in instruction
    assert all(member.get('expression_tone')=='playful' for member in result['cast'])
    assert run(candidate,expression_tone='auto') == run(candidate)


def test_auto_requires_concrete_distinct_choice_and_respects_explicit_primary():
    source = sample()
    with pytest.raises(PlanConstraint,match='자동 장르'):
        run(source,genre='auto')
    source['genre']='mystery'
    assert run(source,genre='auto',secondary_genre='twist')[0]['genre']=='mystery'
    with pytest.raises(PlanConstraint,match='보조 장르'):
        run(source,genre='auto',secondary_genre='mystery')
    with pytest.raises(PlanConstraint,match='주 장르'):
        run(source,genre='daily')


def test_wordless_keeps_sound_but_rejects_spoken_fields_and_disguised_speech():
    source = sample()
    scene = source['scenes'][1]
    with pytest.raises(PlanConstraint,match='대사 OFF'):
        run(source,dialogue_enabled=False)
    scene['dialogue'][0].update(kind='vocal_reaction',text='이제 건널 수 있어요.')
    with pytest.raises(PlanConstraint,match='비언어적 반응'):
        run(source,dialogue_enabled=False)
    scene['dialogue'][0]['text']='sigh'
    scene.update(sound='River rush and tapping planks.',caption='Do not show this',music=None,seconds='4초')
    result = run(source,dialogue_enabled=False)[0]['scenes'][1]
    assert result['dialogue']==[] and result['caption']=='' and result['dialogue_enabled'] is False
    assert result['vocal_reactions'][0]['text']=='sigh' and result['sound']==scene['sound'] and result['seconds']==4
    scene['dialogue'][0].update(text='와!',kind='dialogue')
    result = run(source,dialogue_enabled=False)[0]['scenes'][1]
    assert result['vocal_reactions'][0]['text']=='와!' and result['dialogue']==[]
    scene['action']='She says “이제 가요!”'
    with pytest.raises(PlanConstraint,match='인용한 발화'):
        run(source,dialogue_enabled=False)


def test_partial_repair_replaces_only_missing_field_with_a_small_contract(monkeypatch):
    source = sample()
    del source['scenes'][0]['camera']
    expected = deepcopy(source)
    expected['scenes'][0]['camera']='Dolly left.'
    project={'ledger':{'director:prior:1':{'response_diagnostic':{'reason':'schema'}}}}
    monkeypatch.setattr('newsflow.character.studio_director.saved_candidate',lambda *a:source)
    def generate(_direction,payload,schema,options,**_kwargs):
        assert schema is PlanFieldRepair and options.max_tokens < 8000
        assert payload['fields_in_order']==['camera'] and payload['scene_number']==1
        assert 'cast' not in payload['scene_context'] and 'camera' not in payload['scene_context']
        return {'values':['Dolly left.']}
    fixed=direct(SimpleNamespace(generate=generate),None,{'synopsis':'다리 이야기'},model='test',
                 request_id='repair',consent=True,repair_feedback={'issues':['scenes.0.camera: missing']},
                 repair_source=('ignored',project))
    assert fixed==run(expected)[0] and 'camera' not in source['scenes'][0]


def test_optional_visual_detail_is_a_nonblocking_warning():
    verdict=SceneReview.model_validate({'pass':True,'issues':[],'warnings':['선택 동작의 손 방향 차이'],'correction':''})
    assert verdict.passed and verdict.warnings and not verdict.material_contradiction


def test_director_plans_mid_action_handoffs_without_rewriting_saved_cuts():
    from newsflow.character.studio_director import director_request_settings
    source=sample()
    source['scenes'][1].update(transition='cut',cut_type='time_transition',place='other bank after sunset')
    original=deepcopy(source)
    plan,(instruction,_payload,_schema)=run(source,genre='adventure',dialogue_enabled=True)
    assert 'boundary mid-motion' in instruction and 'same place string verbatim' in instruction
    assert 'cut_type=continuous' in instruction and 'change of camera setup, location, time or fantasy' in instruction
    assert instruction==director_request_settings({'genre':'adventure','dialogue_enabled':True})[0]
    assert plan['scenes'][1]['cut_type']=='time_transition' and source==original


def test_archived_single_field_defect_resumes_from_project_with_only_a_patch(tmp_path,monkeypatch):
    from newsflow.character.studio_projects import Journal
    from test_character_studio_director_repair import setup_project
    class Cipher:
        def protect(self,data,entropy):
            return bytes(b ^ 0x55 for b in data)
        unprotect=protect
    monkeypatch.setattr('newsflow.intelligence.credentials._native_cipher',Cipher)
    candidate=sample()
    del candidate['scenes'][1]['action']
    runtime,p,adapter,budget=setup_project(monkeypatch,candidate)
    assert not runtime.advance(tmp_path,p,Journal(tmp_path,p))
    diagnostic=p['ledger']['director']['response_diagnostic']
    assert 'scenes.1.action' in str(diagnostic['issues']) and (tmp_path/diagnostic['file']).is_file()
    saved=json.loads((tmp_path/'project.json').read_bytes())
    adapter.candidate={'values':['Both travelers walk across the bridge.']}
    assert not runtime.advance(tmp_path,saved,Journal(tmp_path,saved))
    assert saved['stage']=='casting' and saved['plan']['scenes'][1]['action']==adapter.candidate['values'][0]
    assert saved['plan']['scenes'][0]['action']==candidate['scenes'][0]['action']
    assert len(adapter.bodies)==2 and len(budget.reservations)==2
    assert 'output_config' in adapter.bodies[1] and adapter.bodies[1]['max_tokens']==1600
