"""Bounded FFmpeg argument arrays, image cards, validated MP4 output."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import struct
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Event
from typing import Protocol
from urllib.parse import urlsplit

from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

from newsflow.intelligence.korean import split_sentences
from newsflow.shortform import Shortform

from .tts import SpeechSettings, TTSProvider, local_process_env, wav_duration


class RenderError(Exception):
    def __init__(self, message: str, kind: str = "render", exit_code: int | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.exit_code = exit_code


@dataclass(frozen=True)
class ScenePlan:
    seconds: float
    narration: str
    caption: str
    image: Path | None = None
    # Phase 5D: a validated provider clip shown behind the text layer, always labelled as AI-generated.
    clip: Path | None = None
    ai_generated: bool = False
    clip_format: str = "mov"
    effect: str = "cut"
    clip_duration: float | None = None
    full_clip_fit: bool = False
    native_audio: bool = False
    location_caption: str = ''
    visual_brief: str = ''
    voice_focus: str = ''
    voice_link: str = ''


@dataclass(frozen=True)
class RenderPlan:
    title: str
    scenes: list[ScenePlan]
    sources: list[dict]
    voice: str = "offline-silence"
    font_size: int = 48
    subtitle_y: int = 1420
    # Phase 5C: narration speed/pauses and audio-fit timing for real Korean voices.
    speech: SpeechSettings = field(default_factory=SpeechSettings)
    fit_audio: bool = False
    # New API drafts must return to review instead of silently padding or rewriting speech.
    strict_audio_fit: bool = False
    shortform: Shortform = field(default_factory=Shortform)
    voice_attribution: bool = False
    auto_story_timing: bool = False
    news_audio_timing: bool = False
    news_opening: dict | None = None
    news_footage: bool = False
    news_voice_direction: bool = False
    name_readings: dict = field(default_factory=dict)
    news_caption_design: dict = field(default_factory=dict)

    @property
    def duration(self) -> float:
        return sum(scene.seconds for scene in self.scenes)

    @property
    def silent(self) -> bool:
        return self.voice == "offline-silence"

    def validate(self) -> None:
        if self.shortform.enabled and not (15 <= self.duration <= 35 or self.duration in (45, 60)):
            raise RenderError("숏폼 영상 길이를 확인하세요.")
        if not 1 <= len(self.scenes) <= 8 or not 0 < self.duration <= 60:
            raise RenderError("장면 수 또는 길이가 잘못되었습니다.")
        if not 36 <= self.font_size <= 64 or not 1100 <= self.subtitle_y <= 1500:
            raise RenderError("자막은 안전 영역 안의 크기와 위치를 선택하세요.")
        if any(
            not 0.1 <= s.seconds <= 60 or len(s.narration) > 400 or len(s.caption) > 150 for s in self.scenes
        ):
            raise RenderError("장면 시간 또는 텍스트 길이를 확인하세요.")
        if any(s.effect not in {"cut", "fade"} or type(s.full_clip_fit) is not bool
               or type(s.native_audio) is not bool or (s.native_audio and s.clip is None) for s in self.scenes):
            raise RenderError("지원하는 장면 효과를 선택하세요.")


AUDIO_TAIL_SECONDS = 0.35
API_MIN_AUDIO_COVERAGE = 0.90
API_MAX_SCENE_TAIL_SECONDS = 2.0


def fit_api_timings(audio_seconds: list[float], total: float) -> list[float]:
    """Fit measured WAVs, with at most 10% overall slack and a two-second scene tail.

    WAV duration includes the selected engine's pauses; this is a pacing check,
    not a claim about phoneme alignment or listening quality. Short tails are
    shared evenly so a planned long scene cannot consume all remaining slack.
    """
    try:
        if sum(audio_seconds) < total * API_MIN_AUDIO_COVERAGE:
            raise RenderError("음성 분량 부족")
        fitted = fit_timings(audio_seconds, [1.0] * len(audio_seconds), total)
        if any(seconds - audio > API_MAX_SCENE_TAIL_SECONDS + 0.001
               for seconds, audio in zip(fitted, audio_seconds)):
            raise RenderError("장면 무음 초과")
    except RenderError:
        raise RenderError(
            "음성 분량이 목표 영상 길이와 맞지 않습니다. 대본을 검토·편집한 뒤 다시 제작하세요. "
            "음성 축약·가속·추가 API 요청은 실행하지 않았습니다.", kind="audio_review",
        ) from None
    return fitted


def fit_timings(audio_seconds: list[float], planned: list[float], total: float) -> list[float]:
    """Give every scene at least its narration plus a short tail, then share the slack.

    Scene order and the exact total are preserved. When narration cannot fit, the
    error names how much is over so the user can shorten the script or lengthen the video.
    """
    if len(audio_seconds) != len(planned) or not planned:
        raise RenderError("장면 수와 음성 수가 일치하지 않습니다.", kind="audio")
    if not math.isfinite(total) or total <= 0 or any(
        not math.isfinite(value) or value <= 0 for value in audio_seconds + planned
    ):
        raise RenderError("음성 길이가 유효하지 않습니다.", kind="audio")
    # Quantize scene boundaries to the renderer's 30 fps grid, so concatenated frames
    # and persisted subtitle starts cannot accumulate fractional-frame drift.
    minimum_frames = [math.ceil((a + AUDIO_TAIL_SECONDS) * 30) for a in audio_seconds]
    minimum = [frames / 30 for frames in minimum_frames]
    over = sum(minimum) - total
    if over > 0.001:
        raise RenderError(
            f"음성 총 길이가 영상 길이를 {over:.1f}초 초과합니다. 대본을 줄이거나 영상 길이를 늘리세요.", kind="audio"
        )
    slack_frames = round(total * 30) - sum(minimum_frames)
    weights = [max(p, 0.1) for p in planned]
    extra_frames = [int(slack_frames * w / sum(weights)) for w in weights]
    extra_frames[-1] += slack_frames - sum(extra_frames)
    result = [round((m + e) / 30, 3) for m, e in zip(minimum_frames, extra_frames)]
    result[-1] = round(total - sum(result[:-1]), 3)
    if any(value < 0.1 for value in result):
        raise RenderError("장면 시간이 너무 짧습니다.", kind="audio")
    return result


def prepare_audio(plan: RenderPlan, work: Path, tts: TTSProvider, cancel: Event, binary: Path | None = None) -> tuple[list[ScenePlan], list[dict]]:
    """Measure once for API drafts; retain legacy whole-sentence fitting for older projects."""
    scenes = list(plan.scenes)
    measured, cue_lists = [], []
    delivery = {}
    pronunciation = {}

    def synthesize(index: int) -> None:
        if cancel.is_set():
            raise RenderError("음성 생성이 취소되었습니다.")
        scene, audio = scenes[index], work / f"scene-{index:03d}.wav"
        timed = getattr(tts, "synthesize_timed", None)
        if callable(timed):
            news_voice = getattr(tts, "synthesize_news_timed", None)
            news = not plan.auto_story_timing and (plan.news_voice_direction or plan.news_audio_timing or plan.news_footage)
            if news:
                from .news_pronunciation import readings, display_cues, check_audio
                spoken, names = readings(scene.narration, plan.name_readings)
            if plan.news_voice_direction and callable(news_voice):
                voice_text = spoken if news and len(spoken) <= 400 else scene.narration
                cues = news_voice(voice_text, audio, plan.voice, 120, plan.speech,
                                  cancel=cancel, position=index, count=len(scenes))
                if news:
                    from .news_delivery import direct_voice
                    focus, link = scene.voice_focus, scene.voice_link
                    if voice_text != scene.narration:
                        focus = readings(focus, plan.name_readings)[0]
                        link = readings(link, plan.name_readings)[0]
                    delivery[index] = direct_voice(audio, voice_text, getattr(tts, "news_character_times", None),
                                                   scene.caption, focus, link, closing=index == len(scenes)-1)
                    cues = display_cues(scene.narration, voice_text, cues)
            else:
                cues = timed(scene.narration, audio, plan.voice, 120, plan.speech, cancel=cancel)
        else:
            tts.synthesize(scene.narration, audio, plan.voice, 120, plan.speech)
            cues = []
        if callable(timed) and news and names:
            from functools import partial
            pickup = getattr(tts, "synthesize_news_pickup", None)
            pickup = (partial(pickup, voice=plan.voice, speech=plan.speech, cancel=cancel, position=index,
                              count=len(scenes), scene_text=scene.narration)
                      if plan.news_voice_direction and callable(pickup) else None)
            cues, review = check_audio(binary, audio, names, cues, cancel, getattr(tts, "news_character_times", None), pickup)
            pronunciation[index] = review
        if plan.shortform.enabled and not plan.news_audio_timing and plan.shortform.speed != 1:
            if binary is None:
                raise RenderError("숏폼 음성 속도 처리를 위한 FFmpeg가 필요합니다.")
            sped = work / f"scene-{index:03d}-paced.wav"
            FFmpegAdapter.execute([str(binary), "-nostdin", "-v", "error", "-n", "-i", str(audio),
                                   "-af", f"atempo={plan.shortform.speed:.3f}", str(sped)], work, cancel)
            sped.replace(audio)
            cues = [{**cue, **({"word_starts_ms": [round(t / plan.shortform.speed) for t in cue["word_starts_ms"]]}
                               if "word_starts_ms" in cue else {}), "start_ms": round(cue["start_ms"] / plan.shortform.speed),
                     "end_ms": round(cue["end_ms"] / plan.shortform.speed)} for cue in cues]
        duration = wav_duration(audio)
        if cues and plan.shortform.enabled and not plan.news_audio_timing and plan.shortform.speed != 1:
            for cue in cues:
                cue["end_ms"] = min(cue["end_ms"], round(duration * 1000))
        if not math.isfinite(duration) or not 0 < duration <= 120:
            raise RenderError("음성 길이가 유효하지 않습니다.", kind="audio")
        if not cues and scene.narration.strip():
            # No word/sentence alignment is claimed for adapters without timestamps.
            cues = [{"start_ms": 0, "end_ms": round(duration * 1000), "text": scene.narration if plan.shortform.enabled and plan.shortform.hook and index == 0 else scene.caption or scene.narration}]
        previous = 0
        for cue in cues:
            if (not isinstance(cue.get("text"), str) or not 0 < len(cue["text"]) <= 400
                    or not previous <= cue["start_ms"] < cue["end_ms"] <= round(duration * 1000) + 1):
                raise RenderError("엔진 문장 타임스탬프가 잘못되었습니다.", kind="audio")
            previous = cue["end_ms"]
        if index == len(measured):
            measured.append(duration)
            cue_lists.append(cues)
        else:
            measured[index], cue_lists[index] = duration, cues

    for index in range(len(scenes)):
        synthesize(index)
    if plan.news_audio_timing:
        # The planned time guides writing only; join whole video frames after each WAV.
        fitted = [math.ceil((seconds + (0.35 if index == len(measured)-1 else 0.15))*30)/30
                  for index, seconds in enumerate(measured)]
    elif plan.shortform.enabled:
        if plan.shortform.hook and measured[0] > 3 and not plan.auto_story_timing:
            raise RenderError("훅 음성이 3초를 넘습니다. 대본 검토에서 첫 문장을 줄이세요. 자동 재호출하지 않습니다.", kind="audio_review")
        if plan.shortform.tight_ending:
            # Frame-grid tails only; never fill the target with a long silent ending.
            planned = getattr(tts, 'render_seconds', None) if plan.auto_story_timing else None
            if planned is not None:
                if (len(planned) != len(measured) or any(not math.isfinite(s) or s + .05 < a
                        for s, a in zip(planned, measured))):
                    raise RenderError('저장된 장면 시간과 음성 길이를 확인하세요.', kind='audio_review')
                fitted = list(planned)
            else:
                fitted = [math.ceil((a + (0.35 if i == len(measured)-1 else 0.1))*30)/30 for i,a in enumerate(measured)]
            timing_limit = 60 if plan.auto_story_timing else plan.duration
            minimum = 0 if plan.auto_story_timing else 15
            if not 0 < sum(fitted) <= timing_limit + .001 or sum(fitted) < minimum:
                raise RenderError("실제 음성 분량이 목표 길이를 초과합니다. 대본을 검토하세요. 자동 재생성하지 않습니다.", kind="audio_review")
        else:
            fitted = fit_api_timings(measured, plan.duration)
    elif plan.strict_audio_fit:
        fitted = fit_api_timings(measured, plan.duration)
    for attempt in range(0 if plan.news_audio_timing or plan.strict_audio_fit or plan.shortform.enabled else 9):
        try:
            fitted = fit_timings(measured, [s.seconds for s in scenes], plan.duration)
            break
        except RenderError:
            candidates = [index for index, scene in enumerate(scenes) if len(split_sentences(scene.narration)) > 1]
            if attempt == 8 or not candidates:
                raise RenderError(
                    "음성이 목표 길이를 초과합니다. 완전한 문장 단위 축약으로 맞출 수 없어 중단했습니다. "
                    "대본을 검토·축약한 뒤 다시 제작하세요. 음성은 자르지 않았습니다.", kind="audio"
                ) from None
            index = max(candidates, key=lambda i: measured[i])
            shortened = " ".join(split_sentences(scenes[index].narration)[:-1])
            # Do not leave a caption claiming material removed from narration.
            caption = split_sentences(shortened)[0]
            if len(caption) > 150:
                raise RenderError("축약 대본 자막을 검토하세요.", kind="subtitle") from None
            scenes[index] = replace(scenes[index], narration=shortened, caption=caption)
            synthesize(index)
    metadata, start = [], 0
    for index, seconds in enumerate(fitted):
        if not scenes[index].narration.strip() and scenes[index].caption.strip() and not cue_lists[index]:
            # The requested scene-dialogue caption has only scene-level timing;
            # no word-level alignment with the generated clip is claimed.
            cue_lists[index] = [{'start_ms': 0, 'end_ms': round(seconds * 1000),
                                 'text': scenes[index].caption}]
        metadata.append({"seconds": seconds, "audio_seconds": round(measured[index], 3),
                         "start_ms": start, "audio_end_ms": start + round(measured[index] * 1000),
                         "narration": scenes[index].narration, "caption": scenes[index].caption,
                         "shortened": scenes[index].narration != plan.scenes[index].narration,
                         "timing_source": "scene_dialogue_estimate" if not scenes[index].narration.strip() and scenes[index].caption.strip()
                         else "measured_sentences" if callable(getattr(tts, "synthesize_timed", None))
                         else "scene_audio_only",
                         **({"voice_delivery": delivery[index]} if index in delivery else {}),
                         **({"name_review": pronunciation[index]} if index in pronunciation else {}),
                         "sentence_cues": cue_lists[index]})
        start += round(seconds * 1000)
    return [replace(scene, seconds=seconds) for scene, seconds in zip(scenes, fitted)], metadata


def write_ass(path: Path, cues: list[dict], plan: RenderPlan, font: Path) -> None:
    def timestamp(milliseconds: int) -> str:
        centiseconds = round(milliseconds / 10)
        return f"{centiseconds // 360000}:{centiseconds // 6000 % 60:02}:{centiseconds // 100 % 60:02}.{centiseconds % 100:02}"

    lines = ["[Script Info]", "PlayResX: 1080", "PlayResY: 1920", "WrapStyle: 0", "[V4+ Styles]",
             "Format: Name,Fontname,Fontsize,PrimaryColour,BackColour,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV",
             f"Style: Default,Malgun Gothic,{plan.font_size},&H00FFFFFF,&H80000000,3,3,0,2,90,90,{1920 - plan.subtitle_y - 150}",
             "[Events]", "Format: Layer,Start,End,Style,Text"]
    draw = ImageDraw.Draw(Image.new("RGB", (1080, 1920)))
    selected = ImageFont.truetype(str(font), plan.font_size)
    for cue in cues:
        wrapped, line = [], ""
        for word in cue["text"].split():
            candidate = f"{line} {word}".strip()
            if line and draw.textlength(candidate, font=selected) > 900:
                wrapped.append(line)
                line = ""
            pieces = text_lines(draw, word, selected, 900)
            if len(pieces) > 1:
                if line:
                    wrapped.append(line)
                wrapped.extend(pieces[:-1])
                line = pieces[-1]
            else:
                line = f"{line} {word}".strip()
        if line:
            wrapped.append(line)
        if len(wrapped) > 4:
            raise RenderError("문장 자막이 안전 영역을 초과합니다. 대본을 줄이세요.", kind="subtitle")
        # Never allow untrusted ASS override tags or newline injection.
        text = r"\N".join(line.replace("\\", "＼").replace("{", "｛").replace("}", "｝") for line in wrapped)
        lines.append(f"Dialogue: 0,{timestamp(cue['start_ms'])},{timestamp(cue['end_ms'])},Default,{text}")
    path.write_text("\n".join(lines), encoding="utf-8-sig")


class RenderEngine(Protocol):
    def render(
        self, plan: RenderPlan, work: Path, tts: TTSProvider, progress: Callable[[int], None], cancel: Event
    ) -> tuple[Path, dict]: ...


def font_path() -> Path:
    custom = os.environ.get("NEWSFLOW_FONT_PATH")
    candidates = (
        [Path(custom)]
        if custom
        else [
            Path(os.environ.get("SystemRoot", "C:/Windows")) / "Fonts/malgun.ttf",
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        ]
    )
    for path in candidates:
        if path.is_file() and path.suffix.lower() in {".ttf", ".ttc", ".otf"}:
            return path.resolve()
    raise RenderError(
        "한국어 글꼴을 찾지 못했습니다. NEWSFLOW_FONT_PATH에 설치된 한국어 글꼴 경로를 설정하세요."
    )


def load_image(path: Path) -> Image.Image:
    try:
        if (
            path.is_symlink()
            or path.stat().st_size > 20 * 1024 * 1024
            or path.suffix.lower() not in {".png", ".jpg", ".jpeg"}
        ):
            raise RenderError("이미지는 20MB 이하의 로컬 PNG/JPEG만 허용합니다.")
        with Image.open(path) as opened:
            if opened.format not in {"PNG", "JPEG"} or opened.width * opened.height > 16_000_000:
                raise RenderError("이미지 형식 또는 픽셀 크기를 확인하세요.")
            opened.load()
            return ImageOps.exif_transpose(opened).convert("RGB")
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise RenderError("이미지 파일을 안전하게 읽지 못했습니다.") from None


def text_lines(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, width: int) -> list[str]:
    lines, current = [], ""
    for char in text.replace("\r", "").replace("\n", " "):
        if current and draw.textlength(current + char, font=font) > width:
            lines.append(current)
            current = ""
        current += char
    if current:
        lines.append(current)
    return lines



def draw_title(draw: ImageDraw.ImageDraw, title: str, font: Path, top: int) -> None:
    # Fit the complete title; never silently discard a factual suffix.
    for size in (56, 52, 48, 44, 40, 36, 32):
        selected = ImageFont.truetype(str(font), size)
        lines = text_lines(draw, title, selected, 900)
        if len(lines) <= 4:
            for index, line in enumerate(lines):
                draw.text((90, top + index * 74), line, font=selected, fill="#f0f4ff")
            return
    raise RenderError("제목이 안전 영역을 초과합니다. 제목을 검토해 줄이세요.", kind="title")


def draw_voice_attribution(draw: ImageDraw.ImageDraw, plan: RenderPlan, font: Path) -> None:
    if plan.voice_attribution:
        selected = ImageFont.truetype(str(font), 28)
        draw.rounded_rectangle((90, 590, 990, 634), radius=8, fill="#101726")
        draw.text((108, 596), "음성 제공 · elevenlabs.io", font=selected, fill="#c8d9f0")


def draw_sources(draw: ImageDraw.ImageDraw, sources: list[dict], font: Path) -> None:
    # One reference per line keeps hostnames intact. Full URLs remain in the review UI.
    names = []
    for source in sources[:100]:
        publisher = str(source.get("publisher", "")).strip()
        host = urlsplit(source.get("url", "")).hostname or ""
        label = " · ".join(part for part in (publisher, host) if part)
        if label and label not in names:
            names.append(label[:200])
        if len(names) == 3:
            break
    for index, label in enumerate(names):
        text = ("출처: " if index == 0 else "") + label
        for size in (26, 24, 22, 20, 18):
            selected = ImageFont.truetype(str(font), size)
            if draw.textlength(text, font=selected) <= 900:
                break
        while text and draw.textlength(text, font=selected) > 878:
            text = text[:-1]
        if text != ("출처: " if index == 0 else "") + label:
            text += "…"
        draw.text((90, 1805 + index * 33), text, font=selected, fill="#9ba9c1")


def card(plan: RenderPlan, scene: ScenePlan, index: int, target: Path, font: Path) -> None:
    if plan.shortform.enabled:
        from .shortform_visuals import visual
        if scene.image:
            load_image(scene.image).close()
        visual(plan, scene, target, font)
        return
    image = Image.new("RGB", (1080, 1920), "#101726")
    draw = ImageDraw.Draw(image)
    title_font = ImageFont.truetype(str(font), 56)
    body_font = ImageFont.truetype(str(font), plan.font_size)
    small_font = ImageFont.truetype(str(font), 28)
    draw.rounded_rectangle((90, 105, 990, 115), fill="#8b83ff", radius=5)
    draw.text((90, 145), "NEWSFLOW · 미확인 보도 · 사람 검토 필요", font=small_font, fill="#b7adff")
    audio_label = "무음 검토영상 · 음성 없음" if plan.silent else "한국어 음성 · 발음 품질 미검증"
    draw.text((990 - draw.textlength(audio_label, font=small_font), 1762), audio_label, font=small_font, fill="#8d9ab3")
    draw_title(draw, plan.title, font, 230)
    draw_voice_attribution(draw, plan, font)
    if scene.image:
        asset = ImageOps.fit(load_image(scene.image), (900, 650))
        image.paste(asset, (90, 650))
    else:
        draw.rounded_rectangle((90, 650, 990, 1000), radius=35, fill="#272d46")
        draw.ellipse((750, 710, 920, 880), fill="#524980")
        draw.text((140, 735), f"장면 {index + 1:02d}", font=title_font, fill="#e7ecf5")
        draw.text((140, 835), "텍스트 기반 뉴스 브리핑", font=small_font, fill="#aaa5ff")
    lines = text_lines(draw, scene.caption, body_font, 900)
    if len(lines) > 4 or plan.subtitle_y + len(lines) * (plan.font_size + 16) > 1790:
        raise RenderError(
            "자막이 안전 영역을 초과했습니다. 자막을 줄이거나 크기를 낮추세요.", kind="subtitle"
        )
    for i, line in enumerate(lines):
        draw.text(
            (90, plan.subtitle_y + i * (plan.font_size + 16)),
            line,
            font=body_font,
            fill="#ffffff",
            stroke_width=1,
        )
    draw_sources(draw, plan.sources, font)
    image.save(target, format="PNG")


AI_SCENE_LABEL = "AI 생성 장면 · 실제 현장 영상 아님"
CLIP_DEMUXERS = frozenset({"mov", "matroska"})
# Constant filter graph: scale/crop the clip to the vertical frame, then draw the RGBA text layer.
# setsar=0 and setparams=...unknown leave the aspect-ratio and colour tags unset, exactly like the
# PNG card scenes, so every scene file has a byte-identical H.264 header for the '-c copy' concat.
CLIP_FILTER = (
    "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,fps=30,setsar=0,"
    "setparams=range=unknown:color_primaries=unknown:color_trc=unknown:colorspace=unknown[bg];"
    "[bg][1:v]overlay=0:0:format=auto,format=yuv420p[v]"
)


def overlay(plan: RenderPlan, scene: ScenePlan, index: int, target: Path, font: Path) -> None:
    """Transparent title and caption layer for a generated clip."""
    if plan.shortform.enabled:
        from .shortform_visuals import visual
        visual(plan, scene, target, font, transparent=True)
        return
    image = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    body_font = ImageFont.truetype(str(font), plan.font_size)
    small_font = ImageFont.truetype(str(font), 28)
    draw.rectangle((0, 0, 1080, 600), fill=(16, 23, 38, 214))
    draw.rounded_rectangle((90, 105, 990, 115), fill="#8b83ff", radius=5)
    draw.text((90, 145), "NEWSFLOW · 미확인 보도 · 사람 검토 필요", font=small_font, fill="#b7adff")
    draw_title(draw, plan.title, font, 210)
    draw_voice_attribution(draw, plan, font)
    lines = text_lines(draw, scene.caption, body_font, 900)
    if len(lines) > 4 or plan.subtitle_y + len(lines) * (plan.font_size + 16) > 1790:
        raise RenderError(
            "자막이 안전 영역을 초과했습니다. 자막을 줄이거나 크기를 낮추세요.", kind="subtitle"
        )
    draw.rectangle((0, plan.subtitle_y - 40, 1080, 1920), fill=(16, 23, 38, 214))
    for i, line in enumerate(lines):
        draw.text((90, plan.subtitle_y + i * (plan.font_size + 16)), line, font=body_font, fill="#ffffff", stroke_width=1)
    audio_label = "무음 검토영상 · 음성 없음" if plan.silent else "한국어 음성 · 발음 품질 미검증"
    draw.text((990 - draw.textlength(audio_label, font=small_font), 1762), audio_label, font=small_font, fill="#8d9ab3")
    draw_sources(draw, plan.sources, font)
    image.save(target, format="PNG")


class FakeRenderAdapter:
    def __init__(self, error: Exception | None = None) -> None:
        self.error, self.calls = error, []
        # The AI clip coordinator also uses this adapter's probe configuration.
        self.ffprobe = None

    def render(
        self, plan: RenderPlan, work: Path, tts: TTSProvider, progress: Callable[[int], None], cancel: Event
    ) -> tuple[Path, dict]:
        self.calls.append(plan)
        if self.error:
            raise self.error
        if cancel.is_set():
            raise RenderError("사용자 종료로 영상 제작이 중단되었습니다.")
        plan.validate()
        for index, scene in enumerate(plan.scenes):
            tts.synthesize(scene.narration, work / f"audio-{index}.wav", plan.voice, scene.seconds, plan.speech)
        path = work / "result.mp4"
        path.write_bytes(b"FAKE_RENDER_NOT_PLAYABLE")
        progress(95)
        return path, {"adapter": "fake", "playable": False, "duration": plan.duration}


class FFmpegAdapter:
    @staticmethod
    def _silence_intervals(log: str, duration: float):
        if not isinstance(log, str) or len(log) > 100_000 or not math.isfinite(duration) or not 0.5 <= duration <= 60:
            return None
        events = re.findall(r'silence_(start|end):\s*([0-9]+(?:\.[0-9]+)?)', log)
        silence, start = [], None
        for kind, raw in events:
            value = min(duration, float(raw))
            if kind == 'start':
                if start is not None:
                    return None
                start = value
            else:
                if start is None or value < start:
                    return None
                silence.append((start, value)); start = None
        if start is not None:
            silence.append((start, duration))
        return silence

    @staticmethod
    def isolated_sound_window(log: str, duration: float):
        """Return a conservative activity window; signal is not proof of speech."""
        silence = FFmpegAdapter._silence_intervals(log, duration)
        if not silence or silence[0][0] > .05 or silence[-1][1] < duration - .05:
            return None
        active, cursor = [], 0.0
        for left, right in silence:
            if left < cursor:
                return None
            if left > cursor:
                active.append((cursor, left))
            cursor = right
        if cursor < duration:
            active.append((cursor, duration))
        major = [span for span in active if span[1] - span[0] >= .25]
        if len(major) != 1 or major[0][1] - major[0][0] < .4:
            return None
        if major[0][0] < .15 or major[0][1] > duration - .15:
            return None
        return major[0]

    @staticmethod
    def audible_span(log: str, duration: float):
        """Trim quiet edges only. Keep interior pauses and overlapping scene sounds."""
        silence = FFmpegAdapter._silence_intervals(log, duration)
        if not silence:
            return None
        # A trailing codec transient or one video frame beyond the audio can
        # separate the detected quiet tail from the container boundary.
        left, right = silence[0]
        start = right if left <= .1 and right-left >= .45 else 0.
        left, right = silence[-1]
        end = left if right >= duration-.1 and right-left >= .45 else duration
        if (start == 0 and end == duration) or end - start < .5:
            return None
        return start, end

    @staticmethod
    def native_dialogue_window(binary: Path, scene: ScenePlan):
        if scene.clip is None or scene.clip_format not in CLIP_DEMUXERS or not scene.native_audio:
            return None
        duration = scene.clip_duration
        if duration is None or not math.isfinite(duration) or not 0.5 <= duration <= 60:
            return None
        try:
            result = subprocess.run([str(binary), '-nostdin', '-hide_banner', '-nostats',
                '-protocol_whitelist', 'file,pipe', '-f', scene.clip_format, '-i', str(scene.clip),
                '-af', 'silencedetect=noise=-35dB:d=0.2,silencedetect@edges=noise=-42dB:d=0.45', '-f', 'null', '-'],
                shell=False, env=local_process_env(), capture_output=True, timeout=30, check=False)
            if result.returncode or len(result.stderr) > 100_000:
                return None
            lines = result.stderr.decode('utf-8', 'replace').splitlines()
            window = FFmpegAdapter.isolated_sound_window('\n'.join(line for line in lines if 'silencedetect@edges' not in line), duration)
            if window is None:
                window = FFmpegAdapter.audible_span('\n'.join(line for line in lines if 'silencedetect@edges' in line), duration)
            if window is None:
                return None
            ratio = scene.seconds / duration
            factor = ratio if scene.full_clip_fit else max(.8, min(1.25, ratio))
            start = max(0, round((window[0] * factor - .1) * 1000))
            end = min(round(scene.seconds * 1000), round((window[1] * factor + .1) * 1000))
            return (start, end) if end - start >= 300 else None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None

    @staticmethod
    def caption_position(binary: Path, scene: ScenePlan, *, allow_upper=False) -> int:
        """Choose a safe band using three local frames; fall back on any error."""
        if scene.clip is None or scene.clip_format not in CLIP_DEMUXERS:
            return 1370
        try:
            from io import BytesIO
            from .shortform_visuals import choose_caption_y
            duration = scene.clip_duration or scene.seconds
            if not math.isfinite(duration) or not 0.5 <= duration <= 60:
                return 1370
            result = subprocess.run([str(binary), '-nostdin', '-hide_banner', '-loglevel', 'error',
                '-protocol_whitelist', 'file,pipe', '-f', scene.clip_format,
                '-i', str(scene.clip), '-frames:v', '1', '-vf',
                f'fps=3/{duration:.3f},scale=270:480:force_original_aspect_ratio=increase,crop=270:480,tile=3x1',
                '-f', 'image2pipe', '-vcodec', 'png', 'pipe:1'], shell=False, env=local_process_env(),
                capture_output=True, timeout=20, check=False)
            if result.returncode or not 0 < len(result.stdout) <= 2_000_000:
                return 1370
            with Image.open(BytesIO(result.stdout)) as frame:
                frame.load()
                if frame.size != (810, 480):
                    return 1370
                return choose_caption_y([frame.crop((x, 0, x + 270, 480)) for x in (0, 270, 540)], allow_upper=allow_upper)
        except (OSError, ValueError, subprocess.TimeoutExpired, UnidentifiedImageError):
            return 1370

    def __init__(self, ffmpeg: Path | None = None, ffprobe: Path | None = None) -> None:
        self.ffmpeg, self.ffprobe = ffmpeg, ffprobe

    @staticmethod
    def inspect_scene_sound(binary: Path, scene_file: Path, seconds: float) -> str:
        """Check for a measurable signal in a rendered scene, not speech correctness."""
        if not math.isfinite(seconds) or not 0 < seconds <= 60:
            return 'unavailable'
        try:
            result = subprocess.run(
                [str(binary), '-hide_banner', '-loglevel', 'error', '-nostdin',
                 '-protocol_whitelist', 'file,pipe', '-i', str(scene_file), '-t', f'{seconds:.3f}',
                 '-vn', '-ac', '1', '-ar', '8000', '-f', 's16le', 'pipe:1'],
                shell=False, env=local_process_env(), capture_output=True, timeout=15, check=False)
            raw = result.stdout
            if result.returncode or not raw or len(raw) > 1_000_000 or len(raw) % 2:
                return 'unavailable'
            audible_samples = sum(abs(value[0]) >= 128 for value in struct.iter_unpack('<h', raw))
            return 'signal' if audible_samples >= 400 else 'quiet'
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return 'unavailable'

    @staticmethod
    def executable(name: str, explicit: Path | None) -> Path:
        selected = (
            str(explicit) if explicit else os.environ.get("NEWSFLOW_" + name.upper()) or shutil.which(name)
        )
        if not selected or not Path(selected).is_file():
            raise RenderError(
                f"{name} 실행 파일을 찾지 못했습니다. 설치 후 PATH 또는 실행 파일 설정을 확인하세요.",
                kind="dependency",
            )
        return Path(selected).resolve()

    def check(self) -> tuple[Path, Path, str]:
        binaries = [self.executable("ffmpeg", self.ffmpeg), self.executable("ffprobe", self.ffprobe)]
        version = ""
        for name, path in zip(("ffmpeg", "ffprobe"), binaries):
            try:
                result = subprocess.run(
                    [str(path), "-version"],
                    shell=False,
                    env=local_process_env(),
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
                match = re.search(
                    name + r" version ([0-9][a-zA-Z0-9._-]{0,60})",
                    result.stdout[:4096].decode(errors="replace"),
                )
                if result.returncode != 0 or not match:
                    raise RenderError("FFmpeg/ffprobe 버전 확인에 실패했습니다.", kind="dependency")
                if name == "ffmpeg":
                    version = match.group(1)
            except (OSError, subprocess.TimeoutExpired):
                raise RenderError("FFmpeg 실행 파일 또는 버전 확인 제한시간을 확인하세요.") from None
        return binaries[0], binaries[1], version

    @staticmethod
    def command(binary: Path, scene: ScenePlan, image: Path, audio: Path, target: Path) -> list[str]:
        return [
            str(binary),
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-n",
            "-loop",
            "1",
            "-framerate",
            "30",
            "-i",
            str(image),
            "-i",
            str(audio),
            "-t",
            f"{scene.seconds:.3f}",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-r",
            "30",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-af",
            "apad",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-threads",
            "2",
            "-movflags",
            "+faststart",
            str(target),
        ]

    @staticmethod
    def dialogue_gain(binary, scene, window):
        """Measure the matched line, so a loud effect or a quiet lead-in does not set its level."""
        if not window or window[2] != 'local_speech_text_estimate' or not scene.clip_duration:
            return 0.
        scale = scene.clip_duration / scene.seconds
        start, length = window[0]*scale/1000, (window[1]-window[0])*scale/1000
        if length < .4:
            return 0.
        try:
            result = subprocess.run([str(binary), '-nostdin', '-hide_banner', '-nostats',
                '-protocol_whitelist','file,pipe','-f',scene.clip_format,'-ss',f'{start:.3f}','-i',str(scene.clip),
                '-vn','-af',f'atrim=duration={length:.3f},loudnorm=print_format=json','-f','null','-'],
                capture_output=True,timeout=12,check=True,env=local_process_env())
            log = result.stderr.decode('utf8','replace')
            reading = json.JSONDecoder().raw_decode(log[log.rfind('{'):])[0]
            level = float(reading['input_i'])
            if not math.isfinite(level) or level < -45 or abs(level + 20) < 1:
                return 0.
            return round(max(-4., min(4., -20.-level)), 2)
        except (OSError,ValueError,KeyError,subprocess.SubprocessError):
            return 0.

    @staticmethod
    def matching_framing(binary, previous, scene):
        """Check the end of the previous shot against both the opening and middle of a silent action beat."""
        if not all(s.clip and s.native_audio and s.full_clip_fit and s.clip_format in CLIP_DEMUXERS
                   and s.clip_duration and 0 < s.clip_duration <= 60 for s in (previous, scene)):
            return False
        def frame(s, fraction):
            return subprocess.run([str(binary),'-nostdin','-v','error','-protocol_whitelist','file,pipe',
                '-f',s.clip_format,'-ss',f'{s.clip_duration*fraction:.3f}','-i',str(s.clip),'-frames:v','1',
                '-vf','scale=12:20:flags=area','-pix_fmt','rgb24','-f','rawvideo','pipe:1'],
                env=local_process_env(),capture_output=True,check=True,timeout=10).stdout
        try:
            end=frame(previous,.88)
            if len(end)!=720 or max(end)-min(end)<45:
                return False
            for fraction,threshold in ((.08,9),(.50,15)):
                sample=frame(scene,fraction)
                if len(sample)!=len(end) or sum(abs(a-b) for a,b in zip(end,sample)) > threshold*len(end):
                    return False
            return True
        except (OSError,ValueError,subprocess.SubprocessError):
            return False

    @staticmethod
    def clip_command(binary: Path, scene: ScenePlan, overlay_png: Path, audio: Path, target: Path,
                     *, dialogue_gain_db=0., closer=False, dialogue_windows=()) -> list[str]:
        """Generated clip (looped, scaled and cropped to 1080x1920) under the labelled text layer.

        Only local files can be read (``-protocol_whitelist file``) and the demuxer is fixed from
        the ffprobe result, so a crafted clip cannot open network or playlist inputs. The clip's
        own audio is dropped; the scene narration WAV is the only sound.
        """
        if scene.clip is None or scene.clip_format not in CLIP_DEMUXERS:
            raise RenderError("생성 장면 파일 형식을 확인하세요.", kind="clip")
        graph = CLIP_FILTER
        if closer:
            graph = graph.replace('scale=1080:1920:', 'scale=1200:2134:', 1)
        factor = 1.0
        if scene.clip_duration is not None:
            if not math.isfinite(scene.clip_duration) or scene.clip_duration <= 0:
                raise RenderError("생성 장면 길이를 확인하세요.", kind="clip")
            # Audio-first scenes are generated to the nearest supported model
            # duration and retimed in full to the measured narration. Legacy
            # scenes keep their original bounded speed behavior.
            ratio = scene.seconds / scene.clip_duration
            factor = ratio if scene.full_clip_fit else max(0.8, min(1.25, ratio))
            graph = graph.replace('[0:v]', f'[0:v]setpts={factor:.6f}*(PTS-STARTPTS),', 1)
        if scene.native_audio:
            # The caller may set this only after ffprobe confirms a real audio stream.
            # Match audio to the video speed, then mix under the separately generated narration.
            tempo = 1.0 / factor
            if not math.isfinite(tempo) or not 0.5 <= tempo <= 2.0:
                raise RenderError('장면 음성과 영상의 재생 속도를 확인하세요.', kind='audio')
            volume = 0.35 if scene.narration.strip() else 1.0
            gain = f',volume={dialogue_gain_db:.2f}dB' if dialogue_gain_db else ''
            if scene.narration.strip() and dialogue_windows:
                # The local recognizer has already excluded intervals with overlapping narrator cues.
                # Crossfade only for the actor's line, retaining the ambient bed between lines.
                envelopes = []
                for cue in dialogue_windows:
                    start,end=cue['start_ms']/1000,cue['end_ms']/1000
                    if not 0 <= start < end <= scene.seconds + .002:
                        raise RenderError('장면 음성 구간을 확인하세요.',kind='audio')
                    envelopes.append(f'clip(min((t-{start:.3f}+0.08)/0.08,({end:.3f}+0.14-t)/0.14),0,1)')
                blend = envelopes[0]
                for envelope in envelopes[1:]:
                    blend = f'max({blend},{envelope})'
                target_gain = 10 ** (dialogue_gain_db/20)
                volume=f"'0.35+({target_gain:.5f}-0.35)*({blend})':eval=frame"
                gain=''
            if dialogue_gain_db > 0:
                gain += ',alimiter=limit=0.84:level=false:latency=true'
            graph += (f';[0:a]asetpts=PTS-STARTPTS,atempo={tempo:.6f},volume={volume}{gain}[ambient];'
                      '[2:a]asetpts=PTS-STARTPTS[narration];'
                      '[ambient][narration]amix=inputs=2:duration=longest:normalize=0,apad[aout]')
        return [
            str(binary), "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
            "-protocol_whitelist", "file", "-f", scene.clip_format, "-stream_loop", "-1", "-i", str(scene.clip),
            "-loop", "1", "-framerate", "30", "-i", str(overlay_png),
            "-i", str(audio),
            "-filter_complex", graph,
            "-map", "[v]", "-map", "[aout]" if scene.native_audio else "2:a",
            "-t", f"{scene.seconds:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-r", "30",
            "-c:a", "aac", "-b:a", "128k", *([] if scene.native_audio else ["-af", "apad"]), "-ar", "48000", "-ac", "2",
            "-threads", "2", "-movflags", "+faststart", str(target),
        ]

    @staticmethod
    def add_filter(command: list[str], value: str) -> list[str]:
        command = list(command)
        if "-filter_complex" in command:
            i = command.index("-filter_complex") + 1
            marker = f"style{command[i].count(chr(59))}"
            command[i] = command[i].replace("[v]", f"[{marker}];[{marker}]{value}[v]")
        elif "-vf" in command:
            command[command.index("-vf") + 1] += "," + value
        else:
            command[-1:-1] = ["-vf", value]
        return command

    @staticmethod
    def apply_effect(command: list[str], scene: ScenePlan) -> list[str]:
        """Apply only our enum-based filters after captions; preserve narration/timing."""
        if scene.effect not in {"cut", "fade"}:
            raise RenderError("지원하는 장면 효과를 선택하세요.")
        command = list(command)
        if scene.effect == "cut":
            return command
        duration = min(0.25, scene.seconds / 4)
        effect = f"fade=t=in:st=0:d={duration:.3f},fade=t=out:st={scene.seconds-duration:.3f}:d={duration:.3f}"
        if "-filter_complex" in command:
            index = command.index("-filter_complex") + 1
            command[index] = command[index].replace("[v]", f"[effectbase];[effectbase]{effect}[v]")
        elif "-vf" in command:
            index = command.index("-vf") + 1
            command[index] += "," + effect
        else:
            command[-1:-1] = ["-vf", effect]
        return command

    @staticmethod
    def execute(args: list[str], work: Path, cancel: Event, timeout: float = 600) -> None:
        try:
            with subprocess.Popen(
                args,
                shell=False,
                env=local_process_env(),
                cwd=work,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ) as process:
                deadline = time.monotonic() + timeout
                while process.poll() is None:
                    if cancel.is_set() or time.monotonic() > deadline:
                        process.kill()
                        process.wait(timeout=10)
                        raise RenderError("영상 제작이 종료되었거나 렌더링 제한시간을 초과했습니다.")
                    cancel.wait(0.1)
                if process.returncode != 0:
                    raise RenderError(
                        f"FFmpeg 렌더링에 실패했습니다 (종료 코드 {process.returncode}). 코덱·입력·디스크 공간을 확인하세요.",
                        exit_code=process.returncode,
                    )
        except OSError:
            raise RenderError("FFmpeg 실행 또는 파일 접근에 실패했습니다.") from None

    @staticmethod
    def inspect(probe: Path, target: Path, expected: float) -> dict:
        try:
            result = subprocess.run(
                [str(probe), "-v", "error", "-show_streams", "-show_format", "-of", "json", str(target)],
                shell=False,
                env=local_process_env(),
                capture_output=True,
                timeout=20,
                check=False,
            )
            if result.returncode != 0 or len(result.stdout) > 1_000_000:
                raise ValueError
            payload = json.loads(result.stdout)
            video = next(s for s in payload["streams"] if s["codec_type"] == "video")
            audio = next(s for s in payload["streams"] if s["codec_type"] == "audio")
            duration = float(payload["format"]["duration"])
            if (
                not math.isfinite(duration)
                or "mp4" not in payload["format"].get("format_name", "")
                or video["codec_name"] != "h264"
                or (video["width"], video["height"]) != (1080, 1920)
                or video.get("pix_fmt") != "yuv420p"
                or audio["codec_name"] != "aac"
                or abs(duration - expected) > 0.25
            ):
                raise ValueError
            return {
                "adapter": "ffmpeg",
                "playable": True,
                "video_codec": "h264",
                "audio_codec": "aac",
                "width": 1080,
                "height": 1920,
                "duration": duration,
                "expected_duration": expected,
                "audio_channels": audio["channels"],
                "bytes": target.stat().st_size,
            }
        except (OSError, ValueError, KeyError, StopIteration, subprocess.TimeoutExpired):
            raise RenderError(
                "완성 MP4의 코덱·해상도·길이·오디오 검증에 실패했습니다.", kind="validation"
            ) from None

    def render(
        self, plan: RenderPlan, work: Path, tts: TTSProvider, progress: Callable[[int], None], cancel: Event
    ) -> tuple[Path, dict]:
        plan.validate()
        binary, probe, version = self.check()
        font = font_path()
        progress(5)
        scenes = list(plan.scenes)
        timings: list[dict] = []
        native_without_narration = (plan.silent and plan.auto_story_timing and
                                    all(s.native_audio and not s.narration.strip()
                                        for s in scenes) and
                                    getattr(tts, 'render_seconds', None) is not None)
        if (plan.fit_audio or plan.strict_audio_fit or plan.shortform.enabled) and (not plan.silent or native_without_narration):
            scenes, timings = prepare_audio(plan, work, tts, cancel, binary)
        if plan.shortform.enabled and plan.silent and not native_without_narration:
            raise RenderError("숏폼 훅·종료 검사는 실제 음성이 필요합니다. 저장한 음성을 확인하세요.", kind="audio_review")
        rendered_duration = sum(scene.seconds for scene in scenes)
        if getattr(tts, "attribution_required", False):
            plan = replace(plan, voice_attribution=True)
        review_commands = {}
        news_review = (plan.news_footage or plan.news_opening or plan.news_audio_timing) and not plan.auto_story_timing
        opening_review = None
        caption_design = {}
        scene_sound_checks = []
        for index, scene in enumerate(scenes):
            if cancel.is_set():
                raise RenderError("영상 제작이 중단되었습니다.")
            image, audio, target = (
                work / f"scene-{index:03d}{suffix}" for suffix in (".png", ".wav", ".mp4")
            )
            cues = timings[index].get("sentence_cues", []) if timings else []
            alignment = None
            separate = []
            native_caption = (timings and plan.auto_story_timing and scene.native_audio
                              and scene.caption.strip() and scene.caption.strip() != scene.narration.strip())
            if native_caption:
                from .dialogue_alignment import dialogue_cues
                spoken = dialogue_cues(binary, scene, work) or []
                narration = cues if scene.narration.strip() else []
                # Never stack two speakers' lines. Keep the measured narrator in overlapping passages.
                separate = [s for s in spoken if not any(s['start_ms'] < n['end_ms'] and
                            n['start_ms'] < s['end_ms'] for n in narration)]
                cues = sorted([*narration, *separate],key=lambda c:c['start_ms'])
                if separate:
                    alignment=(separate[0]['start_ms'],separate[-1]['end_ms'],'local_speech_text_estimate')
                timings[index]['sentence_cues']=cues
                timings[index]['dialogue_alignment']='local_speech_text_estimate' if separate else 'no_separate_matching_speech'
                if not narration:
                    timings[index]['timing_source']=timings[index]['dialogue_alignment']
            if news_review and not cues and plan.shortform.enabled and plan.shortform.captions and scene.caption.strip():
                cues = [{"start_ms": 0, "end_ms": round(scene.seconds * 1000), "text": scene.caption}]
            visual_scene = replace(scene, caption="") if cues or native_caption else scene
            if scene.clip is not None:
                overlay(plan, visual_scene, index, image, font)
            else:
                card(plan, visual_scene, index, image, font)
            if not timings:
                tts.synthesize(scene.narration, audio, plan.voice, scene.seconds, plan.speech)
            if wav_duration(audio) > scene.seconds + 0.05:
                raise RenderError("음성이 장면 길이를 초과했습니다. 대본을 수정하세요.", kind="audio")
            if scene.clip is not None:
                gain = self.dialogue_gain(binary, scene, alignment)
                closer = bool(native_without_narration and plan.shortform.enabled and index and not scene.caption.strip()
                              and not timings[index-1].get('closer_framing')
                              and self.matching_framing(binary, scenes[index-1], scene))
                if timings:
                    if closer:
                        timings[index]['closer_framing'] = True
                    if gain:
                        timings[index]['dialogue_gain_db'] = gain
                command = self.clip_command(binary, scene, image, audio, target, dialogue_gain_db=gain, closer=closer,
                                            dialogue_windows=separate)
            else:
                command = self.command(binary, scene, image, audio, target)
            if plan.shortform.enabled and plan.shortform.motion and scene.clip is None:
                command = self.add_filter(command,
                    "zoompan=z='1+0.025*mod(on,90)/90':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d=1:s=1080x1920:fps=30")
            title_filter = None
            if index == 0 and plan.news_opening and scene.clip:
                from .headline_review import correction_filter, native_title_matches, native_fade_filter
                from .news_headline import timing
                layout = {}
                native = native_title_matches(binary, scene, plan.news_opening, work, layout)
                if native:
                    title_filter = native_fade_filter(plan.news_opening, scene.seconds)
                elif layout.get("title_bottom"):
                    from .news_visual_review import clean_title_filter
                    title_filter = clean_title_filter(binary,scene.clip,0,scene.clip_duration/2,True,
                        work,scene,plan.news_opening,font,height=layout["title_bottom"]+190)
                else:
                    title_filter = correction_filter(scene, plan.news_opening, font, work)
                command = self.add_filter(command, title_filter)
                start, end = timing(plan.news_opening, scene.seconds)
                opening_review = {**plan.news_opening, **layout, "fade_start": start, "fade_end": end,
                                  "result": "native_verified" if native else "locally_typeset"}
            elif index == 0 and news_review and plan.shortform.enabled and scene.clip is None:
                from .news_headline import opening_design, timing
                from .headline_review import correction_filter
                opening = opening_design(plan.title, scene.caption)
                title_filter = correction_filter(scene, opening, font, work, clean_background=True)
                command = self.add_filter(command, title_filter)
                start, end = timing(opening, scene.seconds)
                opening_review = {**opening, "fade_start": start, "fade_end": end, "result": "locally_typeset"}
            location_caption = scene.location_caption if plan.auto_story_timing and plan.shortform.captions else ''
            if cues or location_caption:
                ass = work / f"scene-{index:03d}.ass"
                if news_review and cues:
                    saved = plan.news_caption_design.get(str(index))
                    if saved:
                        from .news_caption_retake import restore
                        restore(ass, saved, cues)
                        style, position_y = saved["palette"], saved["position_y"]
                        caption_design[str(index)] = {**saved,"ass":ass.read_text(encoding="utf-8-sig"),"cues":cues}
                    else:
                        from .shortform_visuals import write_captions, choose_caption_y
                        from .news_typography import palette
                        style = (opening_review or plan.news_opening or {}).get("style")
                        if style not in ("amber", "teal", "blue", "violet"):
                            style = palette(plan.title + " " + " ".join(s.caption for s in scenes))
                        if scene.clip:
                            position_y = self.caption_position(binary, scene, allow_upper=index > 0)
                        else:
                            with Image.open(image) as still:
                                position_y = choose_caption_y(still, allow_upper=index > 0)
                        visible = cues
                        if index == 0 and opening_review:
                            # Only suppress identical wording while the same title is already visible.
                            def compact(value):
                                return "".join(c for c in value if c.isalnum()).casefold()
                            titles = {compact(value) for value in opening_review["lines"]}
                            titles.add(compact(" ".join(opening_review["lines"])))
                            fade_ms = round(opening_review["fade_end"] * 1000)
                            visible = []
                            for cue in cues:
                                wording = compact(cue["text"])
                                if wording in titles and cue["start_ms"] < fade_ms:
                                    continue
                                visible.append(cue)
                        write_captions(ass, visible, font, 64, position_y=position_y,
                                       news_style=style, focus=scene.voice_focus)
                        caption_design[str(index)] = {
                            "ass": ass.read_text(encoding="utf-8-sig"), "cues": cues,
                            "palette": style, "position_y": position_y,
                        }
                    if timings:
                        timings[index]["news_caption_style"] = {"palette": style, "position_y": position_y}
                elif location_caption or (plan.shortform.enabled and (plan.shortform.captions or index == 0 and plan.shortform.hook)):
                    from .shortform_visuals import write_captions
                    position_y = self.caption_position(binary, scene) if plan.auto_story_timing and scene.clip else 1370
                    write_captions(ass, cues, font, 72 if index == 0 and plan.shortform.hook else 64,
                                   position_y=position_y, location_caption=location_caption)
                    if timings and location_caption:
                        timings[index]['location_caption'] = location_caption
                else:
                    write_ass(ass, cues, plan, font)
                command = self.add_filter(command, f"ass={ass.name}")
            command = self.apply_effect(command, scene)
            if news_review and scene.clip:
                review_commands[index] = command, title_filter
            self.execute(command, work, cancel)
            if plan.auto_story_timing and scene.native_audio and not scene.narration.strip():
                scene_sound_checks.append({'position': index,
                    'status': self.inspect_scene_sound(binary, target, scene.seconds),
                    'dialogue_caption': bool(scene.caption.strip())})
            progress(10 + int((index + 1) / len(scenes) * 75))
        manifest = work / "concat.txt"
        manifest.write_text(
            "".join(f"file 'scene-{i:03d}.mp4'\n" for i in range(len(scenes))), encoding="utf-8"
        )
        final = work / "result.mp4"
        def join(manifest, final):
            self.execute(
                [
                    str(binary),
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-nostdin",
                    "-n",
                    "-protocol_whitelist",
                    "file,pipe",
                    "-f",
                    "concat",
                    "-safe",
                    "1",
                    "-i",
                    str(manifest),
                    "-t",
                    f"{rendered_duration:.3f}",
                    "-c",
                    "copy",
                    "-movflags",
                    "+faststart",
                    str(final),
                ],
                work,
                cancel,
            )

        join(manifest, final)
        visual_review = None
        if review_commands:
            progress(90)
            from .news_visual_review import verify_and_repair
            visual_review = verify_and_repair(self, binary, probe, final, work, scenes, review_commands,
                                              opening_review, font, cancel, join, caption_design=caption_design)
        for key, design in caption_design.items():
            if timings:
                timings[int(key)]["news_caption_style"]["position_y"] = design["position_y"]
        progress(95)
        metadata = self.inspect(probe, final, rendered_duration)
        metadata["ffmpeg_version"] = version
        metadata["audio"] = "native_scene_audio" if native_without_narration else "silent" if plan.silent else "voice"
        metadata["audio_fit"] = bool(timings)
        if plan.news_audio_timing and timings:
            metadata.update(timing_mode="news_narration", target_duration=plan.duration,
                            measured_total_frames=round(rendered_duration * 30))
        if plan.shortform.enabled:
            from dataclasses import asdict
            metadata["shortform"] = asdict(plan.shortform)
            metadata["target_duration"] = plan.duration
            metadata["hook_audio_seconds"] = timings[0]["audio_seconds"]
            metadata["final_tail_seconds"] = round(scenes[-1].seconds - timings[-1]["audio_seconds"], 3)
            metadata["caption_alignment"] = "engine_sentence_timestamps_or_scene_estimate"
            metadata["human_review_required"] = True
        if plan.voice == "elevenlabs":
            metadata["tts_provider"] = "elevenlabs"
            metadata["attribution_required"] = bool(getattr(tts, "attribution_required", False))
            metadata["non_commercial_only"] = metadata["attribution_required"]
        if timings:
            metadata["scene_timings"] = timings
            metadata["script_shortened"] = any(t["shortened"] for t in timings)
            metadata["human_review_required"] = True
        if caption_design:
            metadata["news_caption_design"] = caption_design
        if visual_review:
            metadata["news_visual_review"] = visual_review
        if opening_review:
            metadata["opening_title_review"] = opening_review
        if scene_sound_checks:
            metadata['scene_sound_checks'] = scene_sound_checks
        # Every clip scene carries the label (overlay), so every clip scene is listed as AI-generated.
        ai_scenes = [index for index, scene in enumerate(scenes) if scene.clip is not None or scene.ai_generated]
        if ai_scenes:
            metadata["ai_generated_scenes"] = ai_scenes
            metadata["ai_label"] = None
        from .quality_summary import summarize
        metadata["automatic_quality"] = summarize(metadata)
        return final, metadata

