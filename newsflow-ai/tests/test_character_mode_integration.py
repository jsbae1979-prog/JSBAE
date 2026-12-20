"""Compare the three unmodified request builders against one new fictional story."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from newsflow.character.studio_audio_policy import scene_audio
from newsflow.character.studio_director import direct, PlanConstraint, prepare_director
from newsflow.character.studio_film import FilmEngine, K45, SEEDANCE, capabilities
from newsflow.character.studio_images import StudioImages
from newsflow.character.studio_single_video import pack, timed_scene, valid_take
from newsflow.character.studio_story_direction import score_weights
from test_character_studio_film import image, Recorder
from test_character_studio_narrative import execute

PLOT = "무대 뒤에서 그림자를 잃은 종이 마술사가 반딧불을 따라가자 그림자가 객석에서 먼저 박수를 친다."
EVENTS = ["마술사가 사라진 그림자를 찾는다", "반딧불을 따라 객석으로 달린다", "그림자가 먼저 박수를 친다"]


def case(mode):
    brief = dict(production_mode=mode,model=K45,genre='fantasy',secondary_genre='comedy',
                 synopsis=PLOT,topic='먼저 도착한 관객',duration_seconds=45,directing_style='dynamic',
                 style='Paper cutout',allowed_durations=list(range(1,46)),story_direction_version=1,
                 script_evidence_version=1, performance_version=1,staging_version=1,
                 kling_timeline_version=1, dialogue_enabled=False,subtitles_enabled=False,
                 top_title_enabled=False, music_source='native', music_enabled=True, publishing_copy_version=1)
    raw = dict(title='먼저 온 관객',resolved_directing_style='dynamic',genre='fantasy',secondary_genre='comedy',
               publishing_copy=dict(title='내 그림자가 맨 앞줄에?',description=PLOT,hashtags=['#마술사','#그림자']),
               world=dict(setting='theater',time='dusk',lighting='amber',visual_style='Paper cutout'),
               cast=[dict(id='magician',name='빛',role='마술사',appearance='Paper magician',wardrobe='blue hat')])
    common = dict(characters=['magician'],location='극장',sound='날갯소리',transition='camera_cut')
    starts = ['막 뒤의 마술사','반딧불이 나타난다','객석에 도착한다','그림자의 박수']
    boards = [dict(common,seconds=15,start=starts[i],action=event,end=starts[i+1],camera=angle)
              for i,(event,angle) in enumerate(zip(EVENTS,['무대 전경','이동 구도','객석 가까이']))]
    span = dict(opening_characters=['magician'],dialogue=[],music='pizzicato',required_props=['모자'])
    if mode == 'precise':
        raw.update(story=dict(summary=PLOT,hook=starts[0],viewer_question='그림자는 어디에?',climax=EVENTS[1],
                  ending=EVENTS[-1],requirements=[dict(source='그림자를 잃은',story_scene_id='theater')],
                  scenes=[dict(id='theater',stage='반전',purpose='공연',event=PLOT,goal='그림자 찾기',
                               motivation='공연을 해야 한다',emotion='당황에서 안도',visual_cue=starts[-1])]),
                  story_review=dict(scores=score_weights('fantasy',45),notes=['첫 관객의 정체'],improvements=[],findings=[],
                  script_evidence=dict(opening=dict(clip='p0',quote=starts[0]),choice=dict(clip='p1',quote=EVENTS[1]),
                                       result=dict(clip='p2',quote=starts[-1]),focal_character='magician',handoffs=[])),
                  scenes=[dict(span,id=f'p{i}',characters=b['characters'],place=b['location'],seconds=b['seconds'],
                               start=b['start'],action=b['action'],end=b['end'],camera=b['camera'],sound=b['sound'],
                               transition='cut',story_scene_id='theater',staging=dict(action_seconds=8,settle_seconds=1,
                               together=[],cue_trigger='')) for i,b in enumerate(boards)])
    else:
        if mode=='auto':
            span.update(common,start=starts[0],end=starts[-1],key_events=EVENTS)
        else:
            span.update(boards=boards)
        raw.update(duration_seconds=45,story_summary=PLOT,clips=[span])
    return brief,raw


def compare(tmp_path, mode):
    brief,raw = case(mode)
    plan,body = execute(brief,raw)
    scenes = [dict(id=s['id'],status='planned',seconds=s['seconds']) for s in plan['scenes']]
    p = dict(brief=brief,config={'model':K45},plan=plan,scenes=scenes,ledger={})
    pack(p)
    assert len(plan['scenes'])==1 and valid_take(p,0,45)
    scene = plan['scenes'][0]
    plan.update(music_enabled=True,music_source='native',audible_reactions=True,opening_only_version=1)
    still,refs = StudioImages._board(plan,scene,{'magician':'hat'},'Paper cutout','start')
    assert refs==['hat'] and '그림자의 박수' not in still
    if plan.get('single_video'):
        scene = timed_scene(plan,scene)
    scene.update(scene_audio(plan,scene,brief,capabilities(K45)),kling_mode='direct')
    recorder = Recorder()
    video,_ = FilmEngine(lambda _: recorder).prepare(K45,scene,image(tmp_path,mode+'.png','blue'))
    assert not recorder.submissions and video['duration']==45 and video['draft'] is False
    assert all(e in video['prompt'] for e in EVENTS)
    return dict(claude=body['system'],payload=json.loads(body['messages'][0]['content']),
                image=still,video=video['prompt'],fields=sorted(video))


def test_three_contracts_same_cast_plot_style_and_model(tmp_path):
    results = [compare(tmp_path,m) for m in ('auto','storyboard','precise')]
    for key in ('claude','image','video'):
        assert len({r[key] for r in results})==3
    for r in results:
        assert r['payload']['directing_style']=='dynamic' and r['payload']['synopsis']==PLOT
    assert 'Shot' not in results[0]['claude'] and 'Board' not in results[0]['claude']
    assert 'Board' in results[1]['claude'] and 'Shot' in results[2]['claude']
    assert 'shot_timeline' not in results[0]['video']


@pytest.mark.parametrize("mode", ["auto","storyboard"])
def test_split_only_at_capacity_and_respect_intended_time_cut(mode):
    brief,raw = case(mode)
    brief.update(model=SEEDANCE,allowed_durations=list(range(4,16)))
    brief.pop("kling_timeline_version")
    original=raw["clips"][0]
    with pytest.raises(PlanConstraint):
        direct(SimpleNamespace(generate=lambda *a,**k:raw),None,brief,model='claude-sonnet-4-6',request_id='fake',consent=True)
    raw["clips"]=[]
    for i,event in enumerate(EVENTS):
        span=deepcopy(original)
        transition=["camera_cut","continuous","time_transition"][i]
        if mode=="auto":
            span.update(key_events=[event],transition=transition)
        else:
            span.update(boards=[dict(original["boards"][i],transition=transition)])
            span['end_image_needed']=True
        raw["clips"].append(span)
    plan,body=execute(brief,raw)
    assert json.loads(body["messages"][0]["content"])["delivery_lengths"]==[15]*3
    assert [s['transition'] for s in plan['scenes']]==['cut','continue','cut']
    assert not any(s['end_image_needed'] for s in plan['scenes'])


def test_auto_kling_recovers_story_sections_without_losing_events_or_aliases():
    brief,raw=case("auto")
    brief.update(duration_seconds=None,cast=[dict(character_id="cast-1",role="마술사 솔")],synopsis="마술사 솔의 "+PLOT)
    raw["cast"][0].update(name="솔",role="마술사 솔",library_id="cast-1")
    registry=SimpleNamespace(snapshot=lambda k:dict(id=k,name_ko="별",appearance="Paper magician",
                               asset="m.png",revision=2,reference_image={"asset":"m.png"}))
    first=raw["clips"][0]
    events=[event+" 아주 밝은 무대 조명 아래"*12 for event in EVENTS]
    raw['clips']=[dict(first,key_events=[e],start="시작"+str(i),end="끝"+str(i),
                       required_props=["모자","소품"+str(i)],sound="효과"+str(i),
                       opening_characters=[] if i else first["opening_characters"],
                       transition="time_transition" if i else "camera_cut") for i,e in enumerate(events)]
    prepared=prepare_director(registry,brief,model="claude-sonnet-4-6")
    assert prepared[-1][1]["delivery_count"]==1
    def run():
        return direct(SimpleNamespace(generate=lambda *a,**k:raw),registry,brief,
                      model='claude-sonnet-4-6',request_id='fake',consent=True)
    plan=run()
    scene,=plan["scenes"]
    assert plan["cast"][0]["name"]=="솔" and plan["cast"][0]["revision"]==2
    assert scene["seconds"]==45 and scene["key_events"]==events and len(scene["action"])>400
    assert scene["start"]=="시작0" and scene["end"]=="끝2" and scene["opening_characters"]==["magician"]
    assert scene["required_props"]==["모자","소품0","소품1","소품2"] and "효과2" in scene["sound"]
    raw['clips'][-1]['opening_characters']=["ghost"]
    with pytest.raises(PlanConstraint):
        run()


def test_legacy_and_explicit_precise_director_request_identical():
    brief,_=case("precise")
    old=brief.copy()
    del old["production_mode"]
    assert prepare_director(None,old,model="claude-sonnet-4-6") == prepare_director(None,brief,model="claude-sonnet-4-6")


@pytest.mark.parametrize("mode", ["auto","storyboard","precise"])
@pytest.mark.parametrize("seconds", [24,45,46])
def test_story_duration_cap_applies_to_total_only(mode,seconds):
    brief,raw=case(mode)
    brief["duration_seconds"]=None
    lengths=[seconds//3,seconds//3,seconds-2*(seconds//3)]
    if mode=="precise":
        for scene,n in zip(raw["scenes"],lengths,strict=True):
            scene["seconds"]=n
            scene["staging"]["action_seconds"]=n-1
        raw["story_review"]["scores"]=score_weights("fantasy",None)
    else:
        raw["duration_seconds"]=seconds
        for board,n in zip(raw["clips"][0].get("boards",[]),lengths):
            board["seconds"]=n
    _,payload,_,_=prepare_director(None,brief,model="claude-sonnet-4-6")[-1]
    assert payload["max_total_seconds"]==45
    if seconds>45:
        with pytest.raises(PlanConstraint,match="45초"):
            execute(brief,raw)
    else:
        plan,_=execute(brief,raw)
        assert sum(s["seconds"] for s in plan["scenes"])==seconds
    brief["duration_seconds"]=60
    assert "max_total_seconds" not in prepare_director(None,brief,model="claude-sonnet-4-6")[-1][1]
    brief.pop("production_mode")
    brief["duration_seconds"]=None
    assert "max_total_seconds" not in prepare_director(None,brief,model="claude-sonnet-4-6")[-1][1]


@pytest.mark.parametrize("mode", ["auto","storyboard"])
def test_manual_repair_preserves_cast_and_matching_board(mode):
    from newsflow.character.studio_projects import revise_storyboard
    from newsflow.character.studio_story_history import _sketch
    brief,raw=case(mode)
    plan,_=execute(brief,raw)
    p=dict(plan=plan,scenes=[dict(id="S1",status="planned",attempt=1)],
           ledger={"s1-t1:start":{"status":"invalid_response","draft_id":91}})
    revise_storyboard(p,[dict(id="S1",start="푸른 모자를 쓴 마술사",
                               action=" → ".join(["마술사가 커튼을 젖힌다",*EVENTS[1:]]))],91)
    assert plan["scenes"][0]["key_events"]==plan["key_events"]
    assert plan["key_events"][0]=="마술사가 커튼을 젖힌다"
    if mode=="storyboard":
        assert plan["boards"][0]["start"]=="푸른 모자를 쓴 마술사"
        assert plan["boards"][0]["action"]==plan["key_events"][0]
    assert _sketch(plan,brief)["summary"]==PLOT


@pytest.mark.parametrize("mode", ["auto","storyboard"])
def test_new_dialogue_preserved_with_offscreen_arrival_and_no_music(tmp_path,mode):
    brief,raw=case(mode)
    brief.update(dialogue_enabled=True,subtitles_enabled=True, music_enabled=False,music_source="post")
    span=raw["clips"][0]
    span["dialogue"]=[dict(speaker="magician",text="내 그림자가 어디 갔지?",kind="dialogue")]
    span["opening_characters"]=[]
    plan,_=execute(brief,raw)
    scene=plan["scenes"][0]
    still,refs=StudioImages._board(plan,scene,{"magician":"original"},"paper","start")
    assert not refs and "Empty opening" in still
    scene.update(scene_audio(plan,scene,brief,capabilities(K45)))
    video,_=FilmEngine(lambda _: Recorder()).prepare(K45,scene,image(tmp_path,"start.png","red"))
    assert video["prompt"].count("내 그림자가 어디 갔지?")==1
    assert "music." in video["prompt"] and "pizzicato" not in video["prompt"]
