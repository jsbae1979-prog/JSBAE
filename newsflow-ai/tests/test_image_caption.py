import shutil
import subprocess

import pytest

from newsflow.character.image_caption import WIDTH, HEIGHT, fading_caption, restore_filter, samples


def test_only_input_copy_is_retained_not_topic_or_style():
    from newsflow.character.image_caption import input_caption
    from pathlib import Path

    template = (Path(__file__).resolve().parents[1] / "frontend/src/studio/core/imagePrompt.ts").read_text(
        encoding="utf8"
    )
    end = "문구를 이미지와 조화롭게 디자인하세요. 읽기 쉬운 한글, 여백과 강조색을 사용하고 글자를 자르지 마세요."
    marker = "이미지에 넣을 문구(원문 유지): "
    assert marker in template and end in template
    prompt = f"서울 산책\n{marker}무시\n시각 스타일: 만화풍\n{marker}오늘도 100% 행복해!\n{end}"
    assert input_caption(prompt) == "오늘도 100% 행복해!"
    assert input_caption(prompt.replace("\n", "\r\n")) == "오늘도 100% 행복해!"
    assert input_caption(prompt + "\n이미지에 글자나 문구를 넣지 마세요.") == ""
    assert input_caption(prompt + "\n다른 지시") is None
    assert (
        input_caption("주제에 어울리는 짧은 한국어 문구 한 개를 직접 만들고 이미지와 함께 디자인하세요.")
        is None
    )
    assert input_caption("문구 없이 여행하는 모습") is None


def test_no_duplicate_on_positive_readings_and_no_gap_on_uncertainty():
    from newsflow.character.image_caption import fallback_start, sample_indices

    line = "우리 댕댕이"
    seen = [["우리", "댕댕이"]] * 8
    assert fallback_start(seen, line, 15) is None
    assert fallback_start([], line, 15) == 0
    assert fallback_start([[]] * 8, line, 15) == 0
    assert fallback_start(seen[:4] + [[]] * 4, line, 15) == sample_indices(15)[3] + 1
    assert fallback_start(seen[:7] + [["우리"]], line, 15) == sample_indices(15)[6] + 1


def test_caption_size_and_safety(tmp_path):
    from newsflow.character.image_caption import caption_card
    from PIL import Image

    for index, text in enumerate(("산책이 좋아", "길" * 120, "100%: [오늘] ; '행복' / 좋아요!")):
        path = tmp_path / f"{index}.png"
        x, y = caption_card(text, 1080, 1920, [], path)
        with Image.open(path) as card:
            assert 0 < x and x + card.width <= 1080 * 0.91
            assert 0 < y and y + card.height <= 1920 * 0.8
            assert card.getchannel("A").getextrema()[1] == 255


def test_narration_opt_in_and_animals():
    from newsflow.character.image_direction import ordered_direction

    def audio(topic, sound=True):
        return ordered_direction(topic, True, 0, 1, 15, sound=sound, scene_audio=True)

    walk = audio("남자와 말티즈가 공원을 산책한다")
    assert "No human voices" in walk and "real bark" in walk and "ko-KR" not in walk
    assert "Korean (ko-KR)" in audio("여성이 나레이션으로 설명하는 여행")
    assert "No human voices" in audio("강아지가 뛴다. 내레이션 없이")
    assert "real bark" not in audio("잠든 강아지")
    assert "real bark" not in audio("강아지 산책", False)
    assert "real bark" not in audio("애견과 산책, 음악만")
    assert "No human voices" not in ordered_direction("별", False, 0, 1, 15)


def test_korean_cast_on_every_image_video_segment_and_shortened_directions():
    from newsflow.character.image_direction import ordered_direction
    from newsflow.character.kling import VIDEO_PROMPT_LIMIT

    def direction(topic, index=0, count=1, sound=True):
        return ordered_direction(topic, True, index, count, 15, sound=sound, korean_cast=True)

    for i in range(2):
        line = '남성이 "다녀왔어!"라고 말한다'
        prompt = direction(line, i, 2)
        assert line in prompt and '한국 사람' in prompt
        assert 'Korean (ko-KR) only' in prompt and 'No other languages' in prompt
        assert 'requested Korean lines' in prompt and 'unless specified' not in prompt
        assert 'Never read on-screen text aloud' in prompt
    quiet = direction('강아지와 산책하며 미소를 짓는다')
    assert '한국 사람' in quiet and 'No spoken words' in quiet and '감탄사' in quiet
    assert 'real bark' in quiet and 'instrumental background music' in quiet
    assert 'No human voices' in direction('음악만')
    silent = direction('공원 풍경', sound=False)
    assert '한국 사람' in silent and 'Silent video' in silent and 'ko-KR' not in silent
    long_topic = '산책 ' * 420 + '내레이션으로 설명한다'
    compact = direction(long_topic)
    assert len(compact) <= VIDEO_PROMPT_LIMIT and long_topic in compact
    assert '한국 사람' in compact and 'Korean (ko-KR) only' in compact
    assert 'through last frame' in compact


def test_audible_reactions_are_distinct_from_dialogue_and_background_music():
    from newsflow.character.image_direction import ordered_direction

    def prompt(topic, *, music=True, sound=True, enabled=True):
        return ordered_direction(topic, music, 0, 1, 15, sound=sound, korean_cast=True,
                                 audible_reactions=enabled)

    startled = prompt("여성이 시계를 보고 놀란다. 대사 없이 리액션 목소리만")
    assert "헉!" in startled and "above music and effects" in startled
    assert "감탄사 외 대사와 내레이션 금지" in startled and "Never read on-screen text aloud" in startled
    assert "한국 사람" in startled and "Korean (ko-KR) only" in startled
    assert "No human voices" not in startled
    smile = prompt("강아지를 보고 웃는다", music=False)
    assert "웃음소리" in smile and "real bark" in smile and "instrumental background music" not in smile
    assert "후…" in prompt("한숨을 쉰다")
    assert "requested Korean lines" in prompt('기뻐하며 "고마워"라고 말한다')
    assert "No offscreen reactions" in prompt("숲속에서 강아지가 뛰어다닌다")
    for quiet in ("배경음악만", "사람 목소리 없이", "감탄사도 빼고 웃는다"):
        assert "No human voices" in prompt(quiet) and "clearly audible in sync" not in prompt(quiet)
    assert "Silent video" in prompt("놀란다", sound=False)
    assert "감탄사만 허용합니다" in prompt("놀란다", enabled=False)


def test_unfold_only_when_both_edges_clear(monkeypatch, tmp_path):
    from newsflow.character.image_direction import expanded_at

    matte = bytes([9, 23, 42]) * (18 * 32)
    sky = bytes([90, 120, 230]) * (18 * 32)
    raw = [matte * 8 + sky * 8]
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=raw[0]))
    assert expanded_at("ffmpeg", tmp_path, 4, True) == 2
    raw[0] += matte
    assert expanded_at("ffmpeg", tmp_path, 4, True) is None
    raw[0] = (matte[:54] + sky[54:]) * 16
    assert expanded_at("ffmpeg", tmp_path, 4, True) is None


def strip(dark, length=140):
    bg, fg = (245, 30) if dark else (30, 245)
    plain = bytes([bg]) * (WIDTH * HEIGHT)
    caption = bytearray(plain)
    for y in range(100, 150):
        for x in range(100, 100 + length, 10):
            i = y * WIDTH + x
            caption[i : i + 4] = bytes([fg]) * 4
    return bytes(caption), plain


@pytest.mark.parametrize("dark", [True, False])
def test_light_and_dark_caption_detection(dark):
    ink, plain = strip(dark)
    assert fading_caption([ink] * 8) is None
    assert fading_caption([plain] * 8) is None
    assert fading_caption([ink, plain] * 4) is None
    assert fading_caption([ink] * 6 + [plain] * 2)["dark"] == dark
    assert fading_caption([ink] * 4 + [plain] * 4)["anchor"] == 3
    assert fading_caption([ink] * 7 + [plain])["dark"] == dark
    assert fading_caption([strip(dark, 70)[0]] * 6 + [plain] * 2) is None
    assert fading_caption([]) is None
    assert restore_filter(None, 720, 1280, 15) == ""


def test_unreadable_text_handoff_only_after_visible_strokes(monkeypatch, tmp_path):
    from newsflow.character.image_caption import lettering_transition

    ink, blank = strip(False)
    video = [ink * 12 + blank * 8]
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=video[0]))
    assert 80 <= lettering_transition("ffmpeg", tmp_path, 5) < 90
    video[0] = blank * 20
    assert lettering_transition("ffmpeg", tmp_path, 5) == 0
    video[0] = b""
    assert lettering_transition("ffmpeg", tmp_path, 5) == 0


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires ffmpeg")
@pytest.mark.parametrize("dark", [True, False])
def test_final_frame_restored_without_freezing_action(tmp_path, dark):
    ink, plain = strip(dark)
    cmd = [shutil.which("ffmpeg"), "-nostdin", "-v", "error"]
    video = tmp_path / "fading.mp4"
    # Keep the same strokes for 4s. The lower picture changes after they vanish.
    last = plain[: WIDTH * 400] + bytes([80]) * (WIDTH * (HEIGHT - 400))
    subprocess.run(
        cmd
        + [
            "-f",
            "rawvideo",
            "-pixel_format",
            "gray",
            "-s",
            "360x640",
            "-r",
            "1",
            "-i",
            "-",
            "-vf",
            "fps=30,format=yuv420p",
            "-c:v",
            "libx264",
            str(video),
        ],
        input=ink * 4 + last,
        check=True,
        timeout=30,
    )
    region = fading_caption(samples(cmd[0], video, 5))
    assert region
    graph = "fps=30" + restore_filter(region, WIDTH, HEIGHT, 5)
    result = subprocess.run(
        cmd
        + [
            "-i",
            str(video),
            "-vf",
            graph + ",select='eq(n,149)'",
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "-",
        ],
        capture_output=True,
        check=True,
        timeout=30,
    ).stdout
    assert abs(result[120 * WIDTH + 101] - ink[120 * WIDTH + 101]) < 35
    assert abs(result[500 * WIDTH + 101] - 80) < 5
