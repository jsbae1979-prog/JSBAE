"""Acceptance briefs use synthetic director responses and a private temporary library."""
import pytest

from newsflow.character.registry import CharacterRegistry
from newsflow.creation.image_studio import ImageStudio
from newsflow.character.studio_film import dependent_scenes, transition_type
from test_character_registry_v3 import profile, image
from test_character_studio_director_images import plan_for


def scene(key,place,cast,start,action,end,cut):
    return dict(id=key,place=place,characters=cast,start=start,action=action,end=end,
                seconds=8,camera="Track the movement, then hold the end position.",
                transition="continue" if cut=="continuous" else "cut",cut_type=cut)


@pytest.mark.parametrize("existing",[False,True])
def test_office_and_hot_spring_optional_or_mixed_cast(tmp_path,existing):
    images = ImageStudio(None,tmp_path,None)
    registry = CharacterRegistry(tmp_path,images)
    cast = [dict(id=i,name=n,role=r,appearance=a) for i,n,r,a in (
        ('lead','유진','주인공','A grey cat with a striped tail.'),
        ('boss','강','팀장','A red panda with a blue scarf.'),
        ('peer','미소','동료','A human coworker in a green jacket.'))]
    choices = []
    if existing:
        for member, color in zip(cast[:2],('blue','red')):
            hero = registry.save(profile(member['name']),images.asset_bytes(image(color)))
            choices.append(dict(character_id=hero['id'],role=member['role']))
            member['library_id'] = hero['id']
    scenes = [
        scene('a','회의실',['lead','boss','peer'],'팀장이 일어선다','목소리를 높인다','유진이 눈을 감는다','camera_cut'),
        scene('b','온천',['lead'],'수면에 김이 오른다','유진이 숨을 내쉰다','손끝이 물에 닿는다','fantasy_transition'),
        scene('c','온천',['lead'],'손끝이 물에 닿는다','물결을 따라 손을 젓는다','파문이 퍼진다','continuous'),
        scene('d','회의실',['lead','peer'],'물이 담긴 컵이 흔들린다','동료가 컵을 잡는다','유진이 눈을 뜬다','fantasy_transition'),
        scene('e','회의실',['lead','boss','peer'],'팀장이 컵을 본다','단체 온천 휴가를 제안한다','모두 웃는다','camera_cut')]
    raw = dict(title='회의실 온천',world=dict(setting='사무실과 상상 속 온천',time='오후',lighting='따뜻한 색',visual_style='Clay animation'),
               cast=cast,scenes=scenes)
    plan=plan_for(registry,raw,dict(synopsis='팀장님이 소리 지르는 회의, 혼자 눈 감고 온천 모드',
                                    duration_seconds=40,cast=choices,allowed_durations=[8]))
    assert sum(s['seconds'] for s in plan['scenes'])==40
    assert dependent_scenes(plan,'b')==['c']
    assert [m.get('library_id') for m in plan['cast'] if m.get('library_id')]==[c['character_id'] for c in choices]
    assert not plan['cast'][-1]['library_id']


def test_crossing_bridge_to_lake_preserves_action_direction():
    stages=[('숲','나비가 보인다','고양이가 달린다','다리 입구에 도착한다','camera_cut'),
            ('다리','다리 입구에 도착한다','네 발로 다리를 건넌다','호수 쪽 끝에 도착한다','location_cut'),
            ('다리','호수 쪽 끝에 도착한다','나비를 따라 출구로 뛴다','뒷발이 다리를 떠난다','continuous'),
            ('호수','앞발이 호숫가 땅에 닿는다','수면 위 나비를 바라본다','나비가 갈대에 앉는다','match_cut')]
    scenes=[scene('s'+str(i),place,['cat'],start,action,end,cut) for i,(place,start,action,end,cut) in enumerate(stages)]
    raw=dict(title='나비를 따라', world=dict(setting='강변',time='아침',lighting='안개',visual_style='Watercolour'),
             cast=[dict(id='cat',name='보리',role='주인공',appearance='An orange tabby cat.')],scenes=scenes)
    plan=plan_for(None,raw,dict(synopsis='고양이가 나비를 따라 숲속 다리를 건너 호수에 도착한다.',cast=[]))
    assert dependent_scenes(plan,'s1') == ['s2']
    assert [transition_type(s) for s in plan['scenes']] == [stage[-1] for stage in stages]
