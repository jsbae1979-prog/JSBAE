"""Exercise the real director schema and provider adapters with recording transports."""
import json
import pytest
from types import SimpleNamespace
from newsflow.character.authoring import request_body

from newsflow.character.studio_director import StudioPlan, library_profile, reconcile_timing, review_scene
from newsflow.character.studio_film import FilmEngine, capabilities
from newsflow.character.kling import K3, O3
from newsflow.character.higgsfield_client import MODEL as SEEDANCE
from test_character_studio_director_images import build, plan_for, sample
from test_character_studio_film import Recorder, image, scene


def test_legacy_claude_director_wire_contract_keeps_its_optional_fields():
    options = SimpleNamespace(model="claude-sonnet-4-6", max_tokens=8000, temperature=0.5)
    body = request_body("Direct this story", {}, StudioPlan, options, "claude_api")
    schema = json.loads(body["system"].splitlines()[-1])
    assert "output_config" not in body
    objects = [schema, *schema['$defs'].values()]
    optional = sum(len(set(obj['properties']) - set(obj.get('required',[]))) for obj in objects)
    assert optional <= 24
    assert schema['$defs']['Line']['properties']['shot_id']['anyOf']


def test_local_effect_must_fit_chosen_scene_and_model_retiming():
    raw = sample()
    item = raw['scenes'][0]
    item['directed_effect'] = {'effect_id':'ding','start_seconds':3.5}
    plan = StudioPlan.model_validate(raw).model_dump()
    assert plan['scenes'][0]['directed_effect']['effect_id']=='ding'
    with pytest.raises(ValueError,match='대사와 행동'):
        reconcile_timing([plan['scenes'][0]], [3], 3)
    item['directed_effect']['start_seconds'] = 4
    with pytest.raises(ValueError,match='효과음'):
        StudioPlan.model_validate(raw)


def test_cast_profile_cues_and_speech_floor():
    raw = sample()
    profile = dict(language="ko", timbre="husky", pace="measured")
    raw["cast"][0]["voice_profile"] = profile
    raw["scenes"][0]["dialogue"] = [dict(speaker="builder", text="(속으로) 참 다행이다."),
        dict(speaker="visitor", kind="vocal_reaction", text="brief sigh")]
    plan = plan_for(None, raw, {"synopsis":"다리 건너기"})
    member = plan["cast"][0]
    opening = plan["scenes"][0]
    assert opening["dialogue"] == [dict(speaker="builder", text="참 다행이다.", kind="inner_monologue")]
    assert opening["cast_voice_profiles"]["builder"]["timbre"] == "husky"
    assert opening["vocal_reactions"][0]["text"] == "brief sigh"
    saved = library_profile(member,plan["world"]["visual_style"])
    assert saved["voice_profile"]["pace"] == "measured"
    with pytest.raises(ValueError, match="대사와 행동"):
        reconcile_timing([dict(seconds=3, shots=[], dialogue=[dict(text="넘어가 볼까요? " * 20)])], [3], 3)


@pytest.mark.parametrize("model,switch,value", [(K3,"sound","on"),(O3,"sound","on"),(SEEDANCE,"generate_audio",True)])
def test_native_speech_survives_compression_without_unsupported_fields(tmp_path, model, switch, value):
    lines = [dict(speaker="pilot", text="여기서 멈추세요!", emotion="urgent", pace="brisk")]
    source = scene(action="running " * 200, dialogue=lines, native_dialogue=lines, seconds=5,
                   audio_mode="native",cast_voice_profiles={"pilot":{"timbre":"bright", "voice_id":"do_not_send"}},
                   sound="footsteps",music="jazz")
    body, proof = FilmEngine(lambda _:Recorder()).prepare(model,source,image(tmp_path,"in.png","green"),
                    compress=lambda _: "Run from the fence to the tree and stop.")
    assert body[switch] == value and body["prompt"].count(lines[0]["text"]) == 1
    assert all(s in body["prompt"] for s in ("urgent","brisk","bright","footsteps","Korean", "no".capitalize()+" extra speech"))
    assert "jazz" not in body["prompt"] and "do_not_send" not in str(body)
    assert "voice_id" not in body and "lip_sync" not in body
    assert proof["prompt_bytes"] == len(body["prompt"].encode()) > proof["prompt_chars"]
    assert capabilities(model)["korean_dialogue_quality"] == "unverified"


def test_hybrid_multishot_lines_routed_to_correct_shots(tmp_path):
    shots = [dict(id="a",action="lift",camera="wide"),dict(id="b",action="nod",camera="close")]
    lines = [dict(speaker="pilot",text="출발합니다!",shot_id="a"),
             dict(speaker="pilot",text="늦지 않았겠지?",kind="inner_monologue",shot_id="b")]
    source = scene(dialogue=lines,native_dialogue=lines[:1],audio_mode="hybrid",shots=shots)
    film = FilmEngine(lambda _:Recorder())
    start = image(tmp_path,"start.png","black")
    body, proof = film.prepare(K3,source,start)
    first, second = [s["prompt"] for s in body["multi_prompt"]]
    assert lines[0]["text"] in first and lines[0]["text"] not in second
    assert "Keep lips still" in second and lines[1]["text"] not in str(body)
    assert len(proof["shot_prompt_sizes"]) == 2
    del lines[0]["shot_id"]
    body, _ = film.prepare(K3,source,start)
    assert not body["multi_shots"] and lines[0]["text"] in body["prompt"]


def test_seedance_score_routes_from_director_to_compressed_speech_and_wordless_requests(tmp_path):
    from newsflow.character.studio_audio_policy import scene_audio
    from newsflow.character.studio_director import director_request_settings

    brief = dict(music_enabled=True, music_source="native", model=SEEDANCE, story_direction_version=1)
    instruction, settings = director_request_settings(brief)
    assert settings["music_source"] == "native" and "same motif" in instruction
    assert "mixed after editing" not in instruction and "Start per-clip music with off" not in instruction
    assert "Music is off" in director_request_settings({**brief,"music_enabled":False})[0]
    assert "mixed after editing" in director_request_settings({})[0]
    capability = capabilities(SEEDANCE)
    assert capability["native_music"] and not capabilities(K3)["native_music"] and not capabilities(O3)["native_music"]

    start = image(tmp_path,"source.png","green")
    engine = FilmEngine(lambda _: Recorder())
    theme_lines = []
    for spoken in (True, False):
        plan = {**brief, "genre":"comedy", "dialogue_enabled":spoken, "cast":[{"id":"pilot"}]}
        lines = [{"speaker":"pilot", "text":"지금 가자!"}] if spoken else []
        item = scene(action="move forward " * 190, characters=["pilot"], dialogue=lines, seconds=5,
                     music="rise at the turn", sound="wheel click")
        item.update(scene_audio(plan,item,brief,capability))
        body, evidence = engine.prepare(SEEDANCE,item,start,compress=lambda _: "Follow the rolling wheel.")
        prompt = body["prompt"]
        assert evidence["prompt"] == prompt and body["generate_audio"] is True
        assert all(cue in prompt for cue in ("Follow the rolling wheel.", "rise at the turn","wheel click","No singing or lyrics"))
        assert "or music" not in prompt and "no music" not in prompt.lower()
        assert ("지금 가자!" in prompt) == spoken
        assert ("No intelligible words" in prompt) == (not spoken)
        theme_lines.append(next(line for line in prompt.splitlines() if "instrumental score" in line))
    assert theme_lines[0] == theme_lines[1] and "pizzicato violin at 108 BPM" in theme_lines[0]
    for model, audio in ((K3,True),(SEEDANCE,False)):
        with pytest.raises(ValueError, match="Seedance"):
            engine.prepare(model,item,start,audio=audio)
    body, _ = engine.prepare(SEEDANCE,{**item,"music_enabled":False},start,compress=lambda _: "Follow wheel.")
    assert "or music" in body["prompt"] and "rise at the turn" not in body["prompt"]


def test_visual_qc_can_judge_stt_in_same_request(tmp_path):
    scene_plan = sample()
    item = scene_plan["scenes"][0]
    item["speech_review"] = {"evidence":{"semantic_review_eligible":True,
        "planned":[{"speaker":"builder","text":"지금 자는 겁니까?"}],
        "segments":[{"text":"지금 자고 있는 겁니까?", "local_path":"private-location"}]}}
    verdict = {"status":"pass","reason":"뜻이 같습니다.","planned_line_indices":[0]}
    author, adapter, _ = build("claude_api",{"pass":True,"issues":[],"correction":"","speech_verdict":verdict})
    frames = [image(tmp_path,f"{i}.png","green") for i in range(3)]
    report = review_scene(author,scene_plan,item,frames,model="claude-sonnet-4-6",consent=True,request_id="qc:audio")
    assert report["speech_verdict"] == verdict and len(adapter.bodies) == 1
    data = adapter.bodies[0]["messages"][0]["content"][0]["text"]
    assert "지금 자고 있는 겁니까?" in json.dumps(json.loads(data),ensure_ascii=False) and "private-location" not in data
