from newsflow.character.image_direction import image_direction
from newsflow.character.kling import VIDEO_PROMPT_LIMIT
from newsflow.studio.project_publications import visible_projects


def test_ordered_motion_uses_a_visible_pause_and_defaults_to_korean():
    from newsflow.character.image_direction import order_marks, ordered_direction
    topic = "한 여성이 양을 세다가 잠에 든다"
    prompt = ordered_direction(topic, True, 0, 1, 15)
    marks = order_marks(topic, 15)
    assert [m["at"] for m in marks] == [2.4, 9.9, 10.8, 13.8]
    assert "9.9-10.8s: show empty space AND both eyes OPEN" in prompt
    assert "10.8-13.8s: only now close" in prompt
    assert "Korean (ko-KR)" in prompt and "instrumental background music" in prompt
    other = ordered_direction("문을 열고 나서 안으로 들어간다", False, 0, 1, 10)
    assert "6.6-7.2s" in other and "sheep" not in other and "Korean" in other
    assert "through the last frame" in other and "unsolicited speech" in other
    assert "sheep" not in ordered_direction("양을 세지만 잠들지 않는 아이",False,0,1,15)
    assert "Silent video" in ordered_direction(topic, False, 0, 1, 15, sound=False)


def test_ordered_motion_continuation_and_length_limits():
    import pytest
    from newsflow.character.image_direction import ordered_direction
    from newsflow.character.schema import CharacterError
    assert "Do not show the outcome" in ordered_direction("달리기",False,0,2,10)
    assert "supplied last frame" in ordered_direction("달리기",False,1,2,10)
    with pytest.raises(CharacterError) as error:
        ordered_direction("가"*VIDEO_PROMPT_LIMIT,True,0,1,15)
    assert error.value.code == 'prompt_length'


def test_new_motion_title_and_subject_are_independent():
    from newsflow.character.image_direction import persistent_direction
    sleep = persistent_direction("양을 세다가 잠에 든다", True, 0, 1)
    assert 'through the last frame' in sleep and 'One at a time' in sleep
    assert 'pulls it up' in sleep and 'instrumental background music' in sleep
    other = persistent_direction("겨울 길을 걷는 여행자", False, 0, 1)
    assert 'visible action' in other and 'sheep' not in other and 'music' not in other
    assert 'fade out' not in other and 'no zoom' in other


def test_padded_image_reveal_only_on_opening(tmp_path):
    from PIL import Image
    from newsflow.character.image_direction import reveal_filter
    ref = tmp_path / "original.png"
    Image.new("RGB", (400, 500)).save(ref)
    opening = reveal_filter(ref, 720, 1280, True)
    assert "crop=720:900:0:190" in opening and "clip(t-2,0,1)" in opening
    assert "color=" not in reveal_filter(ref, 720, 1280, False)
    assert reveal_filter(ref, 400, 500, True) == ""


def test_image_motion_has_distinct_beats_and_optional_caption_effect():
    topic = "주말 아침, 주인공은 잠든 채로 있다"
    single = image_direction(topic, False, 0, 1)
    assert single.startswith(topic) and "lasting end state" in single
    assert "should stay still" in single and "as one graphic" in single and "No new text" in single
    first = image_direction(topic, True, 0, 2)
    last = image_direction(topic, True, 1, 2)
    assert "instrumental background music" in first and "underway" in first
    assert "supplied last frame" in last and "No new text or repeated title animation" in last
    assert len(image_direction("가" * VIDEO_PROMPT_LIMIT, False, 0, 1)) == VIDEO_PROMPT_LIMIT


def test_receipt_only_export_stays_distinct_from_original_and_other_deliveries():
    original = {"id":"character:source","title":"같은 제목","updatedAt":"2026-12-05","technicalStatus":"completed"}
    edited = {"projectId":"export:edit","platform":"instagram","mediaKind":"video","title":original["title"],
              "at":"2026-12-06","permalink":"https://www.instagram.com/reel/test/"}
    records = [edited, {**edited, "platform":"facebook"}, {**edited,"projectId":"export:photo","mediaKind":"image"}]
    export, source = visible_projects([original], records, set(), True)
    assert export["id"] == edited["projectId"] and export["publishedUrl"] == edited["permalink"]
    assert set(export["publishedPlatforms"]) == {"instagram", "facebook"}
    assert source["id"] == original["id"] and not source.get("publishedPlatforms")
    assert len(visible_projects([original], records, {"library:export:edit"}, True)) == 1
    assert len(visible_projects([original], records, set(), False)) == 1
    published, = visible_projects([original], [{**edited,"projectId":original["id"]}], set(), True)
    assert published["publishedAt"] == edited["at"] and published["updatedAt"] == original["updatedAt"]
