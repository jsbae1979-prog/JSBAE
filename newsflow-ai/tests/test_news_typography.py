import re
from pathlib import Path

from PIL import Image, ImageDraw

from newsflow.video.news_headline import make_brief, read_brief
from newsflow.video.news_typography import emphasis
from newsflow.video.shortform_visuals import choose_caption_y, write_captions
from newsflow.video.engine import font_path


def test_opening_uses_verified_question_and_topic():
    for title, question, palette in (
        ("기준금리 동결", "대출 금리는 어떻게 될까?", "amber"),
        ("야외 음악 축제 개막", "좌석 예약은 언제부터?", "violet"),
        ("월드컵 결승 진출", "다음 상대는 누구?", "blue"),
    ):
        brief = read_brief(make_brief(title, question, ""))
        assert brief["lines"] == [title, question]
        assert brief["style"] == palette and brief["fade_end"] <= 3


def test_emphasis_keeps_limit_and_negation():
    for text, terms in (
        ("추가 합격은 없었습니다", ["없었습니다"]),
        ("아직 폐지하지 않았습니다", ["폐지하지 않았습니다"]),
        ("남은 합격자 721명, 최소 700명", ["721명", "최소 700명"]),
        ("공식 공고에서 확인하세요", ["공식 공고"]),
    ):
        assert [text[a:b] for a,b in emphasis(text, "합격")] == terms


def test_ass_safe_faces_and_timed_text(tmp_path):
    path = tmp_path / "scene.ass"
    cues = [{"text": "추가 합격은 없었습니다.", "start_ms": 1230, "end_ms": 3720},
            {"text": "신청 기간은 언제인가요?", "start_ms": 3900, "end_ms": 6100}]
    write_captions(path, cues, font_path(), news_style="blue", position_y=1280)
    events = [line for line in path.read_text("utf-8-sig").splitlines() if line.startswith("Dialogue:")]
    assert len(events) == 2 and "0:00:01.23,0:00:03.72" in events[0]
    assert all(r"\pos(495,1280)" in line for line in events)
    assert "없었습니다" in events[0] and "신청 기간" in events[1]
    if Path(font_path()).with_name("batang.ttc").is_file():
        assert re.findall(r"\\fn([^}]+)", events[0]) != re.findall(r"\\fn([^}]+)", events[1])


def test_busy_caption_band_moves_as_a_unit():
    frame = Image.new("RGB", (270,480), "black")
    draw = ImageDraw.Draw(frame)
    for x in range(24,225,2):
        draw.line((x,327,x,356),fill="white")
    assert choose_caption_y([frame]*3) != 1370
