"""Offline director envelopes, including narrative review before the paid media boundary."""
import json
from types import SimpleNamespace

import pytest

from newsflow.character.studio_director import PlanConstraint, direct, director_request_settings
from newsflow.character.studio_projects import Journal
from newsflow.character.studio_story_direction import score_weights
from test_character_studio_director_images import build
from test_character_studio_director_repair import setup_project


SYNOPSIS = '빗물을 모으던 정원사가 마지막 한 컵을 나눈다. 다음 날 이웃의 빈 화분에서 새싹을 발견한다.'


def test_short_pacing_respects_model_and_does_not_force_three_clips():
    from newsflow.character.studio_story_direction import pacing_direction, review_story
    assert 'counts: 2, 3.' in pacing_direction(30, range(4,16))
    assert 'counts: 6.' in pacing_direction(30, [5])
    assert 'counts: 2.' in pacing_direction(30, [15])
    assert not pacing_direction(30, [7]) and not pacing_direction(60, [10])
    brief,plan=garden()
    plan['story']['scenes'] = [
        {**plan['story']['scenes'][0], 'id':s['id']} for s in plan['scenes']]
    for s in plan['scenes']:
        s['story_scene_id']=s['id']
    for item in plan['story']['requirements']:
        item['story_scene_id']=plan['scenes'][-1]['id']
    review_story(plan,brief)
    assert any('이야기 전환' in note for note in plan['story_review']['warnings'])


def garden():
    brief = dict(synopsis=SYNOPSIS, genre='healing', secondary_genre='heartwarming',
                 dialogue_enabled=False, duration_seconds=30, allowed_durations=[5,10],
                 story_direction_version=1)
    story = dict(summary='정원사가 아껴 둔 물 한 컵을 이웃의 빈 화분에 붓고 이튿날 작은 싹을 발견한다.',
                 hook='마른 우물가, 한 컵에 마지막 빗방울이 떨어진다.', viewer_question='정원사는 물을 어디에 쓸까?',
                 climax='정원사가 컵을 기울여 빈 화분에 마지막 물을 흘려 보낸다.',
                 ending='이튿날 마른 흙을 밀고 나온 작은 싹에 빗방울이 맺힌다.',
                 requirements=[dict(source='마지막 한 컵을 나눈다',story_scene_id='gift'),
                               dict(source='새싹을 발견한다',story_scene_id='dawn')])
    story['scenes'] = [
        dict(id='rain',stage='발견',purpose='물의 희소성을 보인다',event='비가 그친다',goal='빗물 모으기',
             motivation='흙이 말랐다',emotion='기대에서 걱정으로',visual_cue='빈 두레박 옆의 한 컵'),
        dict(id='gift',stage='선택과 절정',purpose='누구를 위한 물인지 보여 준다',event='정원사가 이웃 화분에 물을 나눈다',
             goal='빈 화분 살리기',motivation='갈라진 흙을 본다',emotion='망설임에서 결심으로',visual_cue='컵의 물줄기가 흙에 닿는다'),
        dict(id='dawn',stage='결말',purpose='나눔의 결과를 발견한다',event='새싹이 보인다',goal='화분 확인하기',
             motivation='전날의 선택',emotion='걱정에서 안도로',visual_cue='작은 잎 아래 컵을 내려놓는다'),
    ]
    clips = []
    for number,(sid,seconds,start,action,end) in enumerate([
        ('rain',5,'An upturned cup rests under a leak.','The gardener catches the last drop.','The leak stops.'),
        ('gift',10,'The gardener holds a cup at the shared fence.','She notices her neighbor’s cracked soil.','Her hand pauses over her own pot.'),
        ('gift',10,'Her hand pauses over her own pot.','She tips the cup into the neighbor’s pot.','The soil darkens around the last drop.'),
        ('dawn',5,'The next dawn lights the pot.','She bends down to inspect a green shoot.','She smiles at the shoot.'),
    ]):
        clips.append(dict(id=f'clip{number+1}', story_scene_id=sid, place='allotment', seconds=seconds,
                          characters=['gardener'],start=start, action=action, end=end, camera='Fixed near the fence.',
                          transition='continue' if number==2 else 'cut', camera_start='Close, rim of the pot.',
                          performance='Her fingers hover, then relax.', audio_cue='Breath before the drop.', music='gentle'))
    review = dict(scores=score_weights('healing',30), notes=['빈 컵과 갈라진 흙이 선택의 이유를 보여 준다.'],
                  improvements=['결말에 싹을 읽을 시간을 남기도록 다음 날 장면을 분리했다.'], findings=[])
    plan = dict(title='마지막 한 컵',genre='healing',secondary_genre='heartwarming',story=story,story_review=review,
                cast=[dict(id='gardener',name='정원사',role='나누는 이웃',appearance='Gardener with a blue scarf.')],
                world=dict(setting='allotment',time='rain then dawn',lighting='soft',visual_style='Watercolor'),
                scenes=clips)
    return brief, plan


def execute(brief, plan):
    author, adapter, _ = build('claude_api',plan)
    result = direct(author,None,brief,model='claude-sonnet-4-6',request_id='fixture',consent=True)
    assert len(adapter.bodies) == 1
    return result,adapter.bodies[0]


def test_new_wordless_story_bound_to_clips_and_reviewed_in_one_envelope():
    brief, raw = garden()
    raw['scenes'][2]['shots'] = [
        dict(id='cup',action='She tilts the cup.',camera='Tight on her hand.'),
        dict(id='soil',action='The soil darkens.',camera='Macro at ground level.')]
    raw['scenes'][2].update(transition='cut',cut_type='multi_shot')
    plan, body = execute(brief,raw)
    assert len(plan['story']['scenes']) == 3 and len(plan['scenes']) == 4
    assert len(plan['scenes'][2]['shots']) == 2 and sum(s['seconds'] for s in plan['scenes']) == 30
    assert all(not s['dialogue'] and not s['caption'] and s['audio_cue'] for s in plan['scenes'])
    assert plan['story_review']['total'] == 100 and plan['story_review']['originality']['compared'] == 0
    assert 'output_config' not in body and body['max_tokens'] == 8000
    schema = json.loads(body['system'].splitlines()[-1])
    assert {'story','story_review'} <= set(schema['required'])
    assert 'story_scene_id' in schema['$defs']['Scene']['required']
    sent=json.loads(body['messages'][0]['content'])
    assert '2–3 narrative beats' in sent['duration_direction']
    assert 'counts: 3.' in sent['editing_rhythm']
    assert 'one continuous take' in body['system']
    assert sent['score_maxima'] == plan['story_review']['weights']
    assert sent['genre_direction'].keys() == {'healing','heartwarming'}


def test_seventy_second_adventure_keeps_library_lead_voice_and_reveals_the_clue_on_screen():
    synopsis='정비사가 사라진 등대 불빛을 찾아간다. 빈 등대에서 구조 요청을 보내는 배를 발견하고 수동 거울로 답한다.'
    brief=dict(synopsis=synopsis,genre='adventure',secondary_genre='mystery',dialogue_enabled=True,
               duration_seconds=70,allowed_durations=[10],story_direction_version=1,
               cast=[dict(character_id='lighthouse-keeper', role='정비사')])
    beats=[
        ('signal','도입','꺼진 등대 아래 물결에서 세 번 반짝인다','등대 불빛의 근원 찾기','신호가 바다에서 돌아온다','호기심','빈 등대 창'),
        ('climb','장애와 전개','정비사가 잠긴 계단 대신 외벽 사다리를 탄다','반사경에 닿기','상단에서 바다가 보인다','조바심에서 결심으로','조수 표시를 지나 올라가는 발'),
        ('answer','발견과 절정','정비사가 배의 신호를 읽고 수동 거울을 돌린다','구조 신호에 응답하기','갑판 위 반짝임의 간격을 알아본다','놀람에서 집중으로','거울이 보내는 세 번의 반짝임'),
        ('shore','결말','선원이 답신하고 배를 항구로 돌린다','응답 확인하기','배가 빛을 따라온다','안도','항구로 향하는 뱃머리'),
    ]
    story=dict(summary='등대가 꺼진 밤, 정비사가 탑에 올라 배의 조난 신호를 알아보고 거울로 항로를 안내한다.',
               hook=beats[0][2],viewer_question='꺼진 등대 아래서 무엇이 빛을 보내는가?',climax=beats[2][2],
               ending=beats[3][2],requirements=[dict(source='수동 거울로 답한다',story_scene_id='answer')],
               scenes=[dict(id=sid,stage=stage,purpose=event,event=event,goal=goal,motivation=why,emotion=emotion,visual_cue=cue)
                       for sid,stage,event,goal,why,emotion,cue in beats])
    actions=[
        ('signal','jetty','A dark tower looms.','A blue flash skips over the water.','The mechanic notices three flashes.'),
        ('climb','jetty','The tower door sticks.','The mechanic pulls a ladder alongside the wall.','The ladder hooks beside a tide gauge.'),
        ('climb','wall','One boot lands by the tide gauge.','The mechanic climbs past a salt stripe.','The mechanic grips the window ledge.'),
        ('answer','lantern room','The glass housing is empty.','The mechanic follows a flash to the small boat.','The sailor is visible on deck.'),
        ('answer','boat deck','A lantern sits beneath a wet coat.','The sailor signals three times.','The light lifts toward the tower.'),
        ('answer','lantern room','The mirror faces the wall.','The mechanic turns the hand mirror toward the boat.','Three glints sweep the safe inlet.'),
        ('shore','boat deck','The glints reach the bow.','The sailor steers into the lit inlet.','The boat passes the harbor post.'),
    ]
    clips=[dict(id=f'c{i}',story_scene_id=sid,place=place,characters=['sailor' if place=='boat deck' else 'mechanic'],
                seconds=10,start=start,action=action,end=end,camera='Hold, then follow the light.',transition='cut')
           for i,(sid,place,start,action,end) in enumerate(actions)]
    clips[3]['dialogue']=[dict(speaker='mechanic',text='등대가 아니었어.',kind='dialogue')]
    clips[-1]['dialogue']=[dict(speaker='sailor',text='보입니다!',kind='dialogue')]
    raw=dict(title='꺼진 등대의 답장',genre='adventure',secondary_genre='mystery',story=story,
             story_review=dict(scores=score_weights('adventure',70),notes=['세 번의 반짝임이 발견과 답신을 잇는다.'],
                               improvements=[],findings=[]),scenes=clips,
             world=dict(setting='harbor',time='night',lighting='lanterns',visual_style='Oil on board'),
             cast=[dict(id='mechanic',name='정비사',role='정비사',appearance='Blue overalls.',library_id='lighthouse-keeper'),
                   dict(id='sailor',name='선원',role='실종 선박 선원',appearance='Green slicker.')])
    registry=SimpleNamespace(snapshot=lambda key: dict(id=key,name_ko='솔',appearance='Grey braid.',asset='test.png',
                             revision=3,reference_image={},voice_id='keeper-voice'))
    brief['script_evidence_version'] = 1
    raw['story_review']['script_evidence'] = {
        'opening':dict(clip='c0',quote=actions[0][3]), 'choice':dict(clip='c5',quote=actions[5][3]),
        'focal_character':'mechanic','result':dict(clip='c6',quote='보입니다!'),'handoffs':[]}
    author,adapter,_=build('claude_api',raw)
    result=direct(author,registry,brief,model='claude-sonnet-4-6',request_id='lighthouse',consent=True)
    assert len(adapter.bodies)==1 and len(result['scenes'])==7 and len(result['story']['scenes'])==4
    assert result['cast'][0]['voice_id']=='keeper-voice' and result['cast'][1]['library_id'] is None
    assert result['scenes'][-1]['dialogue'][0]['text']=='보입니다!' and result['story']['ending']==beats[-1][2]


def test_high_score_never_hides_a_cited_material_defect_and_repair_is_bounded(tmp_path,monkeypatch):
    brief, raw = garden()
    raw['story_review']['findings'] = [dict(kind='ending',story_scene_id='dawn',evidence='새싹을 발견한다')]
    raw['scenes'][-1]['action']='She leaves the allotment.'
    runtime,p,adapter,_ = setup_project(monkeypatch,raw)
    p['brief'].update(brief)
    p['config']['durations']=[5,10]
    journal=Journal(tmp_path,p)
    runtime.advance(tmp_path,p,journal)
    assert 'plan' not in p and '결말' in str(p['director_repair']['feedback'])
    assert set(p['ledger']) == {'director'}
    restored=json.loads((tmp_path/'project.json').read_bytes())
    adapter.candidate = garden()[1]
    runtime.advance(tmp_path,restored,Journal(tmp_path,restored))
    assert restored['stage']=='casting' and restored['plan']['story_review']['total']==100
    assert len(adapter.bodies)==2 and set(restored['ledger'])=={'director','director:prior:1'}


def test_low_score_or_uncited_interpretation_can_proceed_without_extra_call():
    brief, raw = garden()
    review=raw['story_review']
    review['scores'] = dict.fromkeys(review['scores'],1)
    review['findings'] = [dict(kind='causality',story_scene_id='gift',evidence='이 구절은 촬영 대본에 없다')]
    plan,_=execute(brief,raw)
    assert plan['story_review']['total'] == 8 and plan['story_review']['warnings']


def editorial_garden():
    brief,raw = garden()
    brief.update(script_evidence_version=1,subtitles_enabled=False)
    raw['story_review']['script_evidence'] = dict(
        opening=dict(clip='clip1',quote='catches the last drop'),focal_character='gardener',
        choice=dict(clip='clip3',quote='tips the cup into the neighbor’s pot'),
        result=dict(clip='clip4',quote='smiles at the shoot'),handoffs=[
            dict(item='cup',outgoing=dict(clip='clip2',quote='Her hand pauses over her own pot.'),
                 incoming=dict(clip='clip3',quote='Her hand pauses over her own pot.'),
                 outgoing_state='gardener holding water over her pot',incoming_state='gardener holding water over her pot')])
    return brief,raw


def test_review_uses_clip_evidence_in_one_request_for_a_quiet_wordless_story():
    brief,raw=editorial_garden()
    plan,body=execute(brief,raw)
    wire=json.loads(body['system'].splitlines()[-1])
    assert 'script_evidence' in wire['$defs']['StoryReview']['required']
    assert json.loads(body['messages'][0]['content'])['subtitles_enabled'] is False
    assert plan['story_review']['script_evidence']['result']['clip']=='clip4'
    assert not plan['story_review']['warnings']


@pytest.mark.parametrize('error,match', [('missing','첫 장면'),('wrong_clip','실제 촬영'),
    ('passive','출연진'),('removed_voice','별도 음성'),('unexplained','소품의 형태'),('nonadjacent','바로 다음')])
def test_editorial_faults_survive_a_perfect_self_score(error,match):
    brief,raw=editorial_garden()
    evidence=raw['story_review']['script_evidence']
    if error=='missing':
        del raw['story_review']['script_evidence']
    elif error=='wrong_clip':
        evidence['result']['clip']='other'
    elif error=='passive':
        evidence['focal_character']='absent'
    elif error=='removed_voice':
        brief['dialogue_enabled']=True
        raw['scenes'][0]['dialogue']=[dict(kind='inner_monologue',speaker='gardener',text='비밀이야.')]
        evidence['opening']['quote']='비밀이야.'
    elif error=='unexplained':
        evidence['handoffs'][0]['incoming_state']='empty cup in neighbor’s hand'
    else:
        evidence['handoffs'][0]['incoming']['clip']='clip4'
    with pytest.raises(PlanConstraint,match=match):
        execute(brief,raw)


def test_intended_prop_change_and_intended_verbal_callback_are_editable():
    brief,raw=editorial_garden()
    brief['dialogue_enabled']=True
    clips=raw['scenes']
    h=raw['story_review']['script_evidence']['handoffs'][0]
    h.update(outgoing_state='cup in hand',incoming_state='cup on sill',change=dict(clip='clip3',quote='places the cup'))
    clips[1].update(end='She holds the cup just above the sill.')
    clips[2].update(start='The cup touches the sill as she sets it down.',
                    action='She places the cup on the sill, then tips the cup into the neighbor’s pot.')
    h['outgoing']['quote']=clips[1]['end']
    h['incoming']['quote']=clips[2]['start']
    for clip,kind in [(clips[0],'inner_monologue'),(clips[-1],'dialogue')]:
        clip['dialogue']=[dict(kind=kind,speaker='gardener',text='드디어 피었네.')]
    plan,_=execute(brief,raw)
    assert any('1번 별도 음성과 4번 대사' in text for text in plan['story_review']['warnings'])


def test_deliberate_flashback_can_open_with_the_outcome():
    brief,raw=editorial_garden()
    evidence=raw['story_review']['script_evidence']
    raw['scenes'][0]['start']='Morning: a green shoot fills the pot.'
    evidence['result']=dict(clip='clip1',quote='a green shoot fills the pot')
    raw['scenes'][1].update(cut_type='time_transition',start='The previous evening by the shared fence.')
    plan,_=execute(brief,raw)
    assert plan['story_review']['warnings']==[]


def test_transferred_item_review_needs_no_genre_or_project_specific_object():
    from newsflow.character.studio_story_direction import continuity_notes
    clips=[{'end':'로봇의 손에 열쇠가 들려 있다.'},
           {'start':'밤의 관제실이다.', 'action':'안내원이 열쇠를 돌린다.'}]
    assert '열쇠' in continuity_notes(clips)[0]
    clips[1]['start']='안내원이 열쇠를 받아 쥔다.'
    assert continuity_notes(clips)==[]


def test_material_location_conflict_can_cite_the_clip_heading():
    brief,raw=editorial_garden()
    raw['scenes'][2]['place']='pond-side starting line'
    raw['scenes'][2]['transition']='cut'
    raw['story_review']['findings']=[dict(kind='contradiction',story_scene_id='gift',evidence='pond-side starting line')]
    with pytest.raises(PlanConstraint,match='pond-side starting line'):
        execute(brief,raw)


@pytest.mark.parametrize('defect,reason',[
    ('missing_review','자체 검토'),('wrong_reference','이야기 순서'),('interleaved','이야기 순서'),
    ('unmapped_requirement','원 줄거리'),('score_above_cap','배점'),('hidden_spoken_line','인용한 발화'),
])
def test_material_contract_errors(defect,reason):
    brief, raw = garden()
    if defect=='missing_review':
        raw.pop('story_review')
    elif defect=='wrong_reference':
        raw['scenes'][0]['story_scene_id']='absent'
    elif defect=='interleaved':
        raw['scenes'][2]['story_scene_id']='rain'
    elif defect=='unmapped_requirement':
        raw['story']['requirements'][0]['source']='빵을 굽는다'
    elif defect=='score_above_cap':
        raw['story_review']['scores']['hook']=20
    else:
        raw['scenes'][0]['performance']='She whispers “물을 줘.”'
    with pytest.raises(PlanConstraint,match=reason):
        execute(brief,raw)


def test_legacy_request_keeps_its_compact_schema_and_does_not_require_a_review():
    from test_character_studio_director_images import sample
    plan,body=execute(dict(synopsis='다리를 놓는다'),sample())
    schema=json.loads(body['system'].splitlines()[-1])
    assert 'story' not in schema['properties'] and 'story_scene_id' not in schema['$defs']['Scene']['properties']
    assert not plan.get('story_review')


@pytest.mark.parametrize(('duration','primary','phrase'),[
    (10,'comedy','one or two'),(30,'twist','climax'),(60,'adventure','interaction'),
    (75,'heartwarming','middle'),(None,'auto','shortest')])
def test_length_and_genre_choose_the_supplied_guidance(duration,primary,phrase):
    _,payload=director_request_settings(dict(story_direction_version=1,duration_seconds=duration,genre=primary))
    assert phrase in payload['duration_direction'] and sum(payload['score_maxima'].values()) == 100
    if primary=='auto':
        assert len(payload['genre_direction'])==12
    else:
        assert set(payload['genre_direction'])=={primary}


def test_native_model_limits_reach_the_director_without_media_or_price_requests():
    from newsflow.character.studio_film import SEEDANCE
    from newsflow.character.kling import K3
    _,seed=director_request_settings(dict(story_direction_version=1,model=SEEDANCE))
    _,auto=director_request_settings(dict(story_direction_version=1,model='auto'))
    assert seed['film_capabilities']['id']==SEEDANCE and seed['film_capabilities']['multishot'] is False
    assert seed['film_capabilities']['frame_combination']=='reference_array_only'
    assert auto['film_capabilities']['id']==K3 and auto['film_capabilities']['multishot'] is True
