from newsflow.video.news_visual_review import PLURAL_CLOCKS, choose_crop, clock_boxes, title_matches


def test_duplicate_perimeter_prop_keeps_one_complete_clock():
    boxes = [[(.70, 0, 1, .335), (.745, .364, 1, .627)]] * 3
    w,h,x,y = choose_crop(boxes, True)
    assert w / h == 9 / 16 and y / 1920 > .335
    assert y / 1920 < .364 and (x+w) / 1080 >= .99


def test_impossible_crop_is_not_forced():
    assert choose_crop([[ (.2, .15, .75, .65), (.3,.35,.7,.8) ]] * 3, True) is None


def test_scene_intentionally_contains_multiple_clocks():
    for phrase in ('두 개의 시계가 걸린 벽', '여러 시계', 'two wall clocks', 'different time zones'):
        assert PLURAL_CLOCKS.search(phrase)
    assert not PLURAL_CLOCKS.search('시계 아래 시험 안내문')


def test_anchors_for_one_clock_count_once():
    hits = [[6660,.90,-.7,.6,1.89,2.61],[6659,.86,.36,.60,1.87,2.61],
            [7180,.91,-.33,.68,1.80,2.35]]
    assert len(clock_boxes(hits)) == 2
    assert len(clock_boxes(hits[:2])) == 1
    assert clock_boxes([]) == []


def test_match_approved_title_lines_and_count_repetitions():
    assert title_matches(['시험 쉬는 시간,','AI를 써도 될까?'],
                         ['시험 쉬는 시간','AI를 써도 될까', 'AI를써도될까?']) == [1,2]
