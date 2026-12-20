import json

from test_character_registry_v3 import image, profile


def test_series_style_keeps_cast_independent_and_resolves_new_and_approved_stills(app,client):
    from test_character_mode_integration import case
    from test_character_studio_narrative import execute
    from newsflow.character.studio_runtime import apply_series_film_style
    studio = app.state.character_studio
    registry = studio.runtime.registry
    registry.root.mkdir(parents=True,exist_ok=True)
    (registry.root/"series-cast.json").write_text(json.dumps(dict(version=1,groups=[],
        series_styles={"도시":"실사풍","미등록":"arbitrary prompt"})))
    assert client.get('/api/character-studio').json()['series_styles']=={"도시":"실사풍"}
    another=studio.create(dict(synopsis="주인공이 달린다.",series_name="비",style="수채화"))
    assert studio.read(another["id"])["brief"]["style"]=="수채화"
    item=studio.create(dict(synopsis="주인공이 달린다.",series_name="도시",style="auto"))
    assert studio.read(item["id"])["brief"]["style"]=="실사풍"
    for mode in ("auto","storyboard","precise"):
        brief,raw=case(mode)
        brief.update(series_name="도시",style="auto")
        studio._bind_series_style(brief)
        plan,body=execute(brief,raw)
        assert 'Photorealistic' in body["system"] and 'Photorealistic' in plan['world']['visual_style']
    original={"production_mode":"auto","visual_style":"3D 애니메이션"}
    shot=apply_series_film_style(brief,original)
    assert 'Photorealistic' in shot['visual_style'] and '3D' not in shot['visual_style']
    assert '3D' in original['visual_style'] and apply_series_film_style({},original) is original
    from newsflow.character.studio_film import _story_prompt, capabilities, K45
    brief,raw=case("auto")
    plan,_=execute(brief,raw)
    scene=plan["scenes"][0]
    scene.update(cast_looks={"magician":"other ages", "extra":"green coat"},characters=["magician","extra"])
    prompt=_story_prompt(apply_series_film_style(dict(series_style="실사풍"),scene),True,capabilities(K45))
    assert "green coat" in prompt and "other ages" not in prompt and "현재 나이" in prompt


def test_manual_style_beats_series_through_image_review_and_camera(app, tmp_path):
    from test_character_mode_integration import case, execute, K45, pack, timed_scene, scene_audio, capabilities
    from newsflow.character.studio_director import RENDER_STYLES
    from newsflow.character.studio_images import StudioImages
    from newsflow.character.studio_runtime import stage_validated_plan, apply_series_film_style
    from newsflow.character.studio_film import FilmEngine
    from newsflow.character.studio_image_review import _inspection_direction
    from test_character_mode_integration import Recorder, image as still
    studio = app.state.character_studio
    root = studio.runtime.registry.root
    root.mkdir(parents=True,exist_ok=True)
    source=root/"series-cast.json"
    source.write_text(json.dumps(dict(version=1,groups=[],series_styles={"도시":"실사풍"})))
    original=source.read_bytes()
    for choice in (*RENDER_STYLES, "auto"):
        expected="실사풍" if choice=="auto" else choice
        style=RENDER_STYLES[expected]
        item=studio.create(dict(synopsis="마술사가 사라진 그림자를 찾는다.",series_name="도시",style=choice))
        saved=studio.read(item["id"])["brief"]
        assert saved["style"]==expected and saved["render_style"]==style
        assert ("series_style" in saved)==(choice=="auto")
        for mode in ("auto","storyboard","precise"):
            brief,raw=case(mode)
            brief.update(style=expected,render_style=saved["render_style"])
            plan,body=execute(brief,raw)
            assert style in body["system"] and plan["world"]["visual_style"]==style
            # A recovered director draft may still contain the old style.
            plan["world"]["visual_style"]="Paper cutout"
            p=dict(brief=brief,config=dict(model=K45,durations=list(range(1,46))),ledger={})
            stage_validated_plan(p,plan)
            pack(p)
            plan=p["plan"]
            plan.update(music_enabled=True,music_source="native",audible_reactions=True,opening_only_version=1)
            scene=plan["scenes"][0]
            board,refs=StudioImages._board(plan,scene,{"magician":"hat"},plan["world"]["visual_style"],"start")
            assert refs==["hat"] and style in board and "Paper cutout" not in board
            assert style in StudioImages._portrait_prompt(plan["cast"][0],plan["world"]["visual_style"])
            assert "different medium" in _inspection_direction(dict(production_mode=mode,required_render_style=style))
            if plan.get("single_video"):
                scene=timed_scene(plan,scene)
            scene.update(scene_audio(plan,scene,brief,capabilities(K45)),kling_mode="direct")
            scene=apply_series_film_style(brief,scene)
            recorder=Recorder()
            video,_=FilmEngine(lambda _:recorder).prepare(K45,scene,still(tmp_path,mode+".png","blue"))
            assert style in video["prompt"] and not recorder.submissions
            assert ("Photorealistic" in video["prompt"])==(expected=="실사풍")
    assert source.read_bytes()==original


def test_series_groups_use_live_ids_and_respect_manual_roles(app,client):
    studio=app.state.character_studio
    registry=studio.runtime.registry
    members=[registry.save(profile('팀장'),registry.images.asset_bytes(image(color))) for color in ('red','blue')]
    a,b=[m['id'] for m in members]
    path=registry.root/'series-cast.json'
    before={m['id']:registry.snapshot(m['id']) for m in members}
    def groups():
        result=client.get('/api/character-studio')
        assert result.status_code==200
        return result.json()['cast_groups']
    assert groups()==[]
    first=dict(series='시리즈',name='기획팀',cast={a:'기획팀 팀장'})
    second=dict(series='시리즈',name='영업팀',cast={b:'영업팀 팀장'})
    path.write_text(json.dumps(dict(version=1,groups=[first,second,first,dict(series='a',name='b',cast={a:'',b:'B'}),None])))
    assert groups()==[first,second]
    roles={**first['cast'],**second['cast']}
    work=studio.create(dict(synopsis='두 팀장이 의자를 바꾸다.',series_name='시리즈',
                            cast=[dict(character_id=k,role=v) for k,v in roles.items()]))
    assert [r['role'] for r in studio.read(work['id'])['brief']['cast']]==list(roles.values())
    assert before=={m['id']:registry.snapshot(m['id']) for m in members}
    registry.delete(a,members[0]['revision'])
    assert groups()==[second]
    path.write_bytes(b'bad data')
    assert groups()==[]
