from newsflow.video.news_face_captions import observations, relocate, safe_y
from newsflow.video.news_pitch import change_for


def test_caption_moves_only_if_a_visible_cue_intersects_a_face():
    ass = r"Dialogue: 0,0:00:00.10,0:00:01.50,Default,{\an5\pos(495,590)}첫째 줄\N둘째 줄"
    events = observations(ass,2)
    assert all(.1 < e[0] < 1.5 for e in events)
    faces = [[[259,312,105,148]]] * len(events)
    assert safe_y(590,events,faces,False) == 1370
    assert safe_y(1370,events,faces,False) == 1370
    assert relocate(ass,590,1370) == ass.replace("495,590","495,1370")


def test_uncertain_pitch_and_ordinary_declarative_fall_are_preserved():
    assert change_for("settle",None) == change_for("settle",-1.3) == 0
    assert change_for("settle",3.1) > 0
    assert change_for("settle",-7) < 0
    assert change_for("smooth",1.2) == 0
    assert change_for("smooth",8) > 0
