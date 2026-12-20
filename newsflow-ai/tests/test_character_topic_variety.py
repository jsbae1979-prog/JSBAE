import json
from uuid import uuid4

import pytest
from sqlalchemy import select

from newsflow.character.topic_variety import PREFIX, recommend
from newsflow.db.models import AppSetting
from newsflow.gui.creation_routes import synopsis_instruction, synopsis_payload


@pytest.fixture
def sessions(app):
    return app.state.sessions


@pytest.mark.parametrize("extra", [
    {"task": "topic", "topic_mode": "fresh"},
    {"task": "topic", "topic_mode": "guided", "idea": "기차에 갇힌 형사"},
    {"topic": "정차하지 않는 열차의 비밀"},
])
def test_explicit_genre_directions_reach_theme_and_story(sessions,extra):
    from newsflow.character.studio_genres import GENRE_DIRECTION
    payload = synopsis_payload(json.dumps(dict(studio="character", genre="mystery",
        secondary_genre="comedy", dialogue=False, **extra)), uuid4().hex, sessions)
    instructions = synopsis_instruction(payload)
    assert GENRE_DIRECTION["mystery"] in instructions and GENRE_DIRECTION["comedy"] in instructions
    assert payload["dialogue"] is False


def fresh(sessions, **kwargs):
    return synopsis_payload(json.dumps(dict(studio="character", task="topic",
        topic_mode="fresh", **kwargs)), "b"*32, sessions)


def test_history_only_keeps_displayed_topics_and_rotates_genres(sessions):
    def add(topic):
        return recommend({"topic_mode":"guided"}, {"topic":topic}, sessions, uuid4().hex)
    for i in range(32):
        add(f"야구장 사건 {i}")
    add("야구장 사건 31!")
    data = fresh(sessions,genre="comedy",idea="입력한 줄거리",topic="직전 주제",cast=["검은 고양이"])
    assert data["recent_topics"] == [f"야구장 사건 {i}" for i in range(31,1,-1)]
    assert data["candidate_genres"]==["comedy"]*3 and data["cast"]==["검은 고양이"]
    assert "idea" not in data and "topic" not in data
    with sessions() as db:
        assert len(db.scalars(select(AppSetting).where(AppSetting.key.startswith(PREFIX))).all())==30
    candidates = dict(first="야구장 사건 31", second="마지막 골을 넣어야 하는 골키퍼",third="https://private.invalid/주소")
    assert recommend(data, candidates, sessions, uuid4().hex)=={"topic": candidates["second"]}
    next_data = fresh(sessions,secondary_genre="action")
    assert not {"comedy","action"} & set(next_data["candidate_genres"])
    assert next_data["recent_topics"][0]==candidates["second"]
    assert fresh(sessions,secondary_genre="action")==next_data


def test_similar_titles_not_paid_again_or_saved(sessions):
    topic = "달리는 기차에서 마지막 우산을 양보한 두 친구"
    recommend({"topic_mode":"guided"}, {"topic":topic}, sessions, uuid4().hex)
    data = fresh(sessions)
    assert "detail" in recommend(data,dict(first=topic.replace(" ",""),second=topic.replace("달리는","떠나는"),
                                           third=topic+"의 사연"),sessions,uuid4().hex)
    assert fresh(sessions)["recent_topics"]==[topic]


@pytest.mark.parametrize("form", [
    dict(studio="character",topic_mode="guided",task="topic",idea=" "),
    dict(studio="character",topic_mode="fresh"),
    dict(studio="image",task="topic",topic_mode="fresh"),
    dict(studio="character",task="topic",topic_mode="fresh",recent_topics=["잘못된 입력"]),
])
def test_invalid_modes_and_client_supplied_history_are_rejected(form):
    with pytest.raises(ValueError):
        synopsis_payload(json.dumps(form),uuid4().hex)
