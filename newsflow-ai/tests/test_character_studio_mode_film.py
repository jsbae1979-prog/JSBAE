"""Offline contracts, with the same story and cast for all three director modes."""
from copy import deepcopy
import json

import pytest
from test_character_studio_film import Recorder, image, scene
from test_character_studio_kling_pipeline import setup  # noqa: F401

from newsflow.character.studio_film import FilmEngine, K3, K45, O3, SEEDANCE, capabilities
from newsflow.character.studio_kling45 import _generation
from newsflow.character.studio_single_video import clip_lengths, pack, public_timeline, valid_take


def take(mode, seconds=12, **changes):
    s = scene(seconds=seconds, production_mode=mode, clip_number=1, clip_count=1,
              story_summary="은하 정거장에서 탈출한 구슬은 사실 잠든 작은 별이었다.",
              key_events=["구슬이 책상에서 달아난다", "별이 깨어난다"],
              genre="fantasy", secondary_genre="adventure", visual_style="종이 인형",
              resolved_directing_style="dynamic", characters=["pilot"], opening_characters=["pilot"],
              cast_identity={"pilot": "조종사 / 은하"}, cast_looks={"pilot": "달 모양 헬멧"},
              required_props=["푸른 구슬"], dialogue_enabled=False, sound="table tap",
              shots=[dict(id="q1", action="Drop", camera="Zoom"), dict(id="q2", action="Catch", camera="Pan")])
    s["boards"] = [dict(seconds=seconds//2, characters=["pilot"], location="정거장",
                        start="은하의 책상", action="구슬이 달아난다", end="책상 모서리",
                        transition="cut", camera="구슬 뒤를 따라가기", sound="또르르"),
                   dict(seconds=seconds-seconds//2, characters=["pilot"], location="정거장",
                        start="책상 모서리", action="별이 깨어난다", end="창밖",
                        transition="match", camera="창가", sound="반짝")]
    s.update(changes)
    return s


@pytest.mark.parametrize("model,seconds,takes", [
    ("auto", 44, [44]), (K45, 45, [45]), (K45, 46, [23, 23]), (K45, 90, [45, 45]),
    (K3, 16, [8, 8]), (O3, 31, [11, 10, 10]), (SEEDANCE, 61, [13, 12, 12, 12, 12]),
])
def test_fewest_balanced_requests(model, seconds, takes):
    assert clip_lengths(model, seconds) == takes


@pytest.mark.parametrize("model", [SEEDANCE, K3, K45, O3])
def test_shared_story_three_distinct_prompts(tmp_path, model):
    client = Recorder()
    engine = FilmEngine(lambda _: client)
    start = image(tmp_path, "first.png", "blue")
    actor = image(tmp_path, "cast.png", "yellow")
    prompts = {}
    for mode in ("auto", "storyboard", "precise"):
        source = take(mode)
        body, evidence = engine.prepare(model, source, start, references=[actor])
        if model == K45:
            _generation(body)
        elif model == SEEDANCE:
            assert body["generate_audio"] is True
        else:
            assert body[capabilities(model)["audio_parameter"]] == "on"
        assert "production_mode" not in body and "boards" not in body
        assert len(evidence["inputs"]) == 1
        if model in (K3, K45):
            assert "image_url" in body and "image_urls" not in body
        else:
            assert len(body["image_urls"]) == 2 and "image_url" not in body
        prompts[mode] = prompt = body["prompt"]
        if mode != "precise":
            assert evidence["production_mode"] == mode
            assert not body.get("multi_prompt") and not body.get("multi_shots")
            assert "Zoom" not in prompt and "Locked medium shot" not in prompt
            assert all(s in prompt for s in [source["story_summary"], *source["key_events"],
                       "은하", "달 모양 헬멧", "dynamic", "fantasy", "adventure", "종이 인형", "푸른 구슬",
                       "No intelligible words", "웃음", "table tap", "9:16"])
    assert "장면 수" in prompts["auto"] and "또르르" not in prompts["auto"]
    assert "6s" in prompts["storyboard"] and "구슬 뒤를 따라가기" in prompts["storyboard"]
    assert "또르르" in prompts["storyboard"]
    assert "Locked medium shot" in prompts["precise"] and "장면 수" not in prompts["precise"]
    assert not client.submissions


@pytest.mark.parametrize("mode", ["auto", "storyboard"])
def test_autonomy_does_not_repack_or_invent_a_timeline(mode):
    source = take(mode, 45)
    p = dict(brief=dict(model=K45, duration_seconds=45, kling_timeline_version=1, production_mode=mode),
             config=dict(model=K45, kling_mode="direct"), plan=dict(scenes=[source]),
             scenes=[dict(id=source["id"], seconds=45, status="planned")], ledger={})
    saved = deepcopy(p)
    pack(p)
    assert p == saved
    assert valid_take(p, 0, 45)
    assert public_timeline(p, True) == {"single_video": True, "video_generations": 0, "video_finalizations": 0}
    p["scenes"][0]["seconds"] -= 1
    assert not valid_take(p, 0, 44)
    p["brief"]["production_mode"] = "precise"
    assert not valid_take(p, 0, 45)


def test_split_seedance_reference_and_native_audio(tmp_path):
    source = take("auto", clip_number=2, clip_count=3, transition="continue", music_source="native",
                  dialogue_enabled=True, dialogue=[dict(speaker="pilot", text="잠깐만!")])
    source["native_dialogue"] = source["dialogue"]
    start = image(tmp_path, "last.png", "blue")
    body, evidence = FilmEngine(lambda _: Recorder()).prepare(SEEDANCE, source, start)
    assert evidence["continuity_input"]["role"] == "reference_image"
    assert evidence["clip_number"] == 2 and "2/3" in body["prompt"]
    assert "직전 끝 화면" in body["prompt"] and "이번 구간만 촬영" in body["prompt"]
    assert body["prompt"].count('"잠깐만!"') == 1 and "Original instrumental" in body["prompt"]
    assert "No intelligible words" not in body["prompt"]


def test_seedance_split_public_clip_count_and_integrity():
    sources = [take("auto", 15, id=f"s{i}", clip_number=i, clip_count=3) for i in (1, 2, 3)]
    p = dict(brief=dict(model=SEEDANCE, duration_seconds=45, production_mode="auto"),
             config=dict(model=SEEDANCE), plan=dict(scenes=sources),
             scenes=[dict(id=s["id"], seconds=15) for s in sources],
             ledger={"s1-t1:video": {"status":"received"}, "s2-t1:video": {"status":"reserved"}})
    assert public_timeline(p, True) == {"single_video": False, "video_generations": 1, "video_finalizations": 0}
    assert all(valid_take(p, i, 15) for i in range(3))
    sources[1]["clip_number"] = 1
    assert not valid_take(p, 1, 15)


def test_limits_are_local_and_malformed_plans_are_blocked_before_upload(tmp_path):
    client = Recorder()
    engine = FilmEngine(lambda _: client)
    start = image(tmp_path, "still.png", "blue")
    source = take("storyboard")
    source["boards"][0]["seconds"] += 1
    with pytest.raises(ValueError, match="스토리보드"):
        engine.prepare(K45, source, start)
    huge = take("auto", story_summary="A" * 2300)
    with pytest.raises(ValueError, match="한도"):
        engine.prepare(SEEDANCE, huge, start)
    with pytest.raises(ValueError):
        clip_lengths(SEEDANCE, 3)
    assert not client.uploads
    body, _ = engine.prepare(K45, huge, start)
    assert huge["story_summary"] in body["prompt"]


def test_condense_without_losing_events_or_dialogue(tmp_path):
    client = Recorder()
    engine = FilmEngine(lambda _: client)
    start = image(tmp_path, "still.png", "white")
    source = take("auto", cast_looks={"pilot": "도면상 확인된 의상" * 230}, dialogue_enabled=True,
                  dialogue=[dict(speaker="pilot", text="이게 뭐야?")])
    body, _ = engine.prepare(SEEDANCE, source, start)
    assert len(body["prompt"]) <= 2000
    assert all(value in body["prompt"] for value in [*source["key_events"], source["story_summary"],
                                                     "조종사 / 은하", "이게 뭐야?", source["end"]])


@pytest.mark.parametrize("mode", ["auto", "storyboard"])
@pytest.mark.parametrize("route", ["direct", "draft"])
def test_runtime_uses_one_45s_job_and_resumes_at_receipt(setup, mode, route, tmp_path):  # noqa: F811
    p, row, client, _, tick = setup
    p["brief"].update(production_mode=mode, duration_seconds=45, model=K45, kling_timeline_version=1)
    p["plan"].update(production_mode=mode, scenes=[take(mode, 45, music_source="native")])
    p["config"]["kling_mode"] = route
    p["approval"]["max_cost_usd"] = "12"
    client.estimate_final = lambda rid, duration: "8.865"
    row["seconds"] = 45
    tick()
    # Simulate interruption after acceptance was journalled, before the row was saved.
    p.update(json.loads((tmp_path / "project.json").read_text(encoding="utf-8")))
    row = p["scenes"][0]
    assert row["status"] == "planned" and row["request"]["production_mode"] == mode
    tick()
    assert len(client.submissions) == 1
    for _ in range(5 if route == "draft" else 2):
        tick()
    assert row["status"] == "approved"
    body = client.submissions[0][0]
    assert body["duration"] == 45 and "Original instrumental" in body["prompt"]
    assert ("스토리보드" in body["prompt"]) == (mode == "storyboard")
    assert len(client.submissions) == (2 if route == "draft" else 1)
    if route == "draft":
        assert set(client.submissions[-1][0]) == {"draft_id"}
