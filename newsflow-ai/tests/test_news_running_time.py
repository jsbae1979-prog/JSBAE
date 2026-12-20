from newsflow.intelligence.news_running_time import coverage


def test_spoken_ending_borrows_only_unused_scene_time():
    from newsflow.intelligence.news_running_time import balance_spoken_scenes, spoken_scene_seconds

    scenes = [
        {"seconds": 3, "narration": "무엇이 달라졌을까요?"},
        {"seconds": 9, "narration": "발표가 났습니다."},
        {"seconds": 3, "narration": "대상은 721명입니다."},
        {"seconds": 3, "narration": "결과를 기다리신다면 공식 발표에서 추가 합격 여부를 확인해 보세요."},
    ]
    balance_spoken_scenes(scenes, {})
    assert sum(s["seconds"] for s in scenes) == 18
    assert scenes[-1]["seconds"] >= spoken_scene_seconds(scenes[-1]["narration"], closing=True)
    assert scenes[1]["seconds"] >= spoken_scene_seconds(scenes[1]["narration"])
    original = [s["seconds"] for s in scenes]
    balance_spoken_scenes(scenes, {})
    assert [s["seconds"] for s in scenes] == original


def test_only_selected_reporting_changes_news_duration():
    brief = {"id": 1, "title": "문화관 개관", "summary": "시청이 새 문화관을 엽니다."}
    policy = {"id": 2, "title": "신청 기준 변경", "summary":
              "소득에 따라 지원 대상이 달라집니다. 기존 이용자는 대상에서 제외됩니다. 다음 달부터 시행합니다."}
    articles = [brief, policy]
    short = coverage({"article_ids": [1]}, articles)
    detailed = coverage({"article_ids": [2]}, articles)
    assert short["seconds"] < detailed["seconds"]
    assert "적용 대상과 조건" in detailed["explanations"]
    duplicate = {**brief, "id": 3}
    assert short == coverage({"article_ids": [1, 3]}, articles + [duplicate])


def test_missing_source_details_do_not_expand_script_to_fill_time():
    assert coverage({"article_ids": [1]}, [{"id": 1, "title": "신청 대상 변경 예정"}]) == {
        "seconds": 15, "explanations": [], "points": 0}
