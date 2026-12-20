"""Inspect actual decoded frames, cut the scenes, and mix local tracks at measured offsets."""
from __future__ import annotations

import itertools
import json
import math
import shutil
import textwrap
import wave
from array import array
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageChops, ImageStat

from newsflow.trend.continuity_frame import _digest, extract_final_frame
from newsflow.video.ai.clips import FORMAT_WHITELIST, probe_clip
from newsflow.video.engine import FFmpegAdapter
from newsflow.video.tts import wav_duration, wav_has_signal
from newsflow.video_models.catalog import CONFIG

from .compose import run
from .editing import _ass_time, synthesize_sfx
from .episode_policy import load_edit_presets, load_sfx_map
from .studio_film import transition_type
from .studio_speech_captions import measured_cues, write_transcript
from .studio_underscore import (
    make_segmented_underscore,
    make_underscore,
    score_segments,
    underscore_mood,
    uses_native_music,
)

TECHNICAL_ISSUES = {
    "duration": ("촬영된 길이가 계획과 다릅니다.", "Complete the action and reach its end pose within the requested duration."),
    "aspect_ratio": ("화면이 세로 구도가 아닙니다.", "Use the vertical storyboard as the full portrait composition."),
    "black_last_frame": ("마지막 프레임이 암전되었습니다.", "Keep the closing action illuminated and visible right to the final frame. Do not fade out."),
    "no_observed_motion": ("계획한 동작이 화면에서 확인되지 않습니다.", "Show a single legible physical movement from its starting position to the described end position."),
    "luminance_flicker": ("장면 안에서 밝기가 반복해서 튑니다.", "Lock exposure and keep lighting stable throughout the action."),
    "continuity_jump": ("이전 장면 끝과 새 장면 시작 화면에 큰 차이가 있습니다.", "Begin exactly on the supplied preceding end frame, holding camera axis and prop positions before continuing."),
    "audio_missing": ("필요한 원본 오디오 트랙이 없습니다.", "Include the planned native audio track."),
    "audio_silent": ("원본 음향이 무음이거나 매우 작습니다.", "Keep the requested scene sounds audible."),
}


def _rgb(path):
    with Image.open(path) as image:
        return image.convert("RGB").resize((64, 64))


def _difference(first, second):
    return round(sum(ImageStat.Stat(ImageChops.difference(first, second)).mean) / 765, 5)


def _samples(binary, clip, folder, filter_, limit, *, tail=False):
    # Decode bounded thumbnail pixels, not the original frames, for temporal scans.
    with TemporaryDirectory(dir=folder) as scratch:
        raw = Path(scratch) / "samples.rgb"
        args = [binary, "-nostdin", "-n", "-v", "error", "-protocol_whitelist", "file", "-format_whitelist",
                FORMAT_WHITELIST]
        if tail:
            args.extend(["-sseof", "-1"])
        # Windows can open long absolute media paths but rejects long process working directories.
        run(args + ["-i", str(Path(clip).resolve()), "-an", "-vf", filter_, "-frames:v", str(limit),
                    "-pix_fmt", "rgb24", "-f", "rawvideo", str(raw.resolve())], Path(binary).parent)
        stride = 32 * 32 * 3
        if not raw.is_file() or not stride <= raw.stat().st_size <= stride * limit:
            raise ValueError("장면 움직임을 분석할 수 없습니다.")
        data = raw.read_bytes()
    return [Image.frombytes("RGB", (32, 32), data[i:i+stride]) for i in range(0, len(data), stride)]


def shot_boundaries(indices, sample_count, shot_seconds):
    """Use the existing nine tiles for planned cuts as well as action bursts."""
    if len(indices) != 9 or len(shot_seconds) < 2:
        return indices
    boundaries = []
    elapsed = 0
    for duration in shot_seconds[:-1]:
        elapsed += duration
        center = round(elapsed * 12)
        if not 2 <= center < sample_count-2:
            return indices
        boundaries.append(center)
    # At most three non-overlapping bursts fit on the review sheet.
    if len(boundaries) > 3:
        boundaries = [boundaries[0], boundaries[len(boundaries)//2], boundaries[-1]]
    centers = list(boundaries)
    remaining = list(indices[1::3])
    while len(centers) < 3:
        if not remaining:
            return indices
        center = max(remaining,key=lambda k:min(abs(k-b) for b in centers))
        remaining.remove(center)
        if all(abs(center-b) > 4 for b in centers):
            centers.append(center)
    return [sample for center in sorted(centers) for sample in (center-2,center,center+2)]


def _timed_actions(shots, diffs, limit=9):
    """Allocate review tiles using motion inside each planned shot."""
    count = len(diffs) + 1
    spans = []
    for shot in shots:
        start = max(0, math.ceil(shot["start"] * 12))
        stop = min(count, math.ceil(shot["end"] * 12))
        if start < stop:
            spans.append((start, stop))
    if len(spans) > limit:
        spans = [spans[round(i * (len(spans) - 1) / (limit - 1))] for i in range(limit)]
    # Subdivide longer shots first, so a short insert always gets its own tile.
    slots = [1] * len(spans)
    while spans and sum(slots) < limit:
        widths = [(b - a) / n for (a, b), n in zip(spans, slots, strict=True)]
        if max(widths) <= 1:
            break
        slots[widths.index(max(widths))] += 1
    indices = set()
    for (start, stop), n in zip(spans, slots, strict=True):
        for tile in range(n):
            left = start + (stop - start) * tile // n
            right = start + (stop - start) * (tile + 1) // n
            margin = (right - left) // 4
            center = (left + right) / 2
            candidates = range(left + margin, right - margin)
            indices.add(max(candidates, key=lambda i: (diffs[i - 1] if i > start else 0, -abs(i - center))))
    # A truncated take may have no decodable frames in some planned windows.
    while len(indices) < min(limit, count):
        anchors = {*indices, -1, count}
        indices.add(max(range(count), key=lambda i: min(abs(i - j) for j in anchors)))
    return sorted(indices)


def _temporal(binary, clip, work, seconds, shots=None, *, rhythm=False):
    fps = "fps=12:start_time=0" if rhythm else "fps=12"
    frames = _samples(binary, clip, work, f"{fps},scale=32:32", math.ceil(seconds * 12) + 2)
    means = [ImageStat.Stat(f.convert("L")).mean[0] / 255 for f in frames]
    delta = [b-a for a, b in itertools.pairwise(means)]
    alternations = [a * b < 0 and min(abs(a), abs(b)) > .18 for a, b in itertools.pairwise(delta)]
    diffs = [_difference(a, b) for a, b in itertools.pairwise(frames)]
    summary = {"sample_count": len(frames), "sample_fps": 12, "max_motion": max(diffs, default=0),
               "luminance_flicker": any(a and b for a, b in itertools.pairwise(alternations))}
    if shots:
        limit = min(18, max(9, len(shots))) if rhythm else 9
        indices = _timed_actions(shots, diffs, limit)
        if rhythm:
            summary["_deltas"] = diffs
        summary["shot_samples"] = [
            {"id": shot["id"], "scene_id": shot["scene_id"],
             "action_samples": [n for n, i in enumerate(indices, 1) if shot["start"] <= i / 12 < shot["end"]]}
            for shot in shots
        ]
        return {"action_indices": indices, **summary}
    # Sample an ordered burst in each third. A late reaction or a camera move must
    # not consume every sample that could otherwise show the main action.
    action_indices = []
    for third in range(3):
        start = len(frames) * third // 3
        stop = len(frames) * (third + 1) // 3
        if stop - start >= 5:
            peak = max(range(start + 2, stop - 2), key=lambda i: diffs[i-1])
            action_indices.extend((peak - 2, peak, peak + 2))
    return {"action_indices": action_indices, **summary}


def _audio_levels(binary, clip, work, info, *, windows=None):
    """Measure the first decoded track. Full-scale PCM samples only indicate clipping risk."""
    levels = {"has_audio": info["has_audio"], "type_of_sound_verified": False}
    if not info["has_audio"]:
        return levels
    path = work / "levels.wav"
    audio_filter = "aformat=channel_layouts=mono|stereo"
    if windows is not None:
        # Keep a delayed stream on the same origin as the video samples.
        audio_filter += ",aresample=48000:async=1:first_pts=0"
    run([binary, "-nostdin", "-v", "error", "-n", "-protocol_whitelist", "file", "-format_whitelist",
         FORMAT_WHITELIST, "-i", str(clip.resolve()), "-map", "0:a:0", "-t", str(info["duration"]),
         "-af", audio_filter, "-ar", "48000", "-c:a", "pcm_s16le",
         str(path.resolve())], Path(binary).parent)
    peak = energy = full_scale = count = active = 0
    with wave.open(str(path), "rb") as stream:
        rate = stream.getframerate()
        per_second = rate * stream.getnchannels()
        while samples := array("h", stream.readframes(rate // 20)):
            peak = max(peak, max(samples), -min(samples))
            window = sum(v * v for v in samples)
            if windows is not None:
                windows.append(window / len(samples))
            if window >= len(samples) * 65**2:  # Same 50 ms RMS threshold as speech review.
                active += len(samples)
            energy += window
            full_scale += samples.count(32767) + samples.count(-32768)
            count += len(samples)
        levels.update(seconds=round(count / per_second, 3), active_seconds=round(active / per_second, 3),
                      peak_pcm=peak, full_scale_samples=full_scale,
                      peak_dbfs=round(20 * math.log10(peak / 32768), 2) if peak else None,
                      rms_dbfs=round(10 * math.log10(energy / (count * 32768**2)), 2) if energy else None)
    return levels


def _match_boundary(binary, left, right, folder):
    before = _samples(binary, left, folder, "scale=32:32,reverse", 1, tail=True)[0]
    after = _samples(binary, right, folder, "fps=30,scale=32:32", 6)
    duplicate = 0
    if _difference(before, after[0]) <= .008:
        for frame in after[:3]:
            if _difference(after[0], frame) > .001:
                break
            duplicate += 1
    # Only balance a small exposure variation at a visually matching continuation.
    # Deliberate lighting changes and unrelated camera cuts keep their own grading.
    bias = 0
    if _difference(before, after[0]) < .09:
        delta = (ImageStat.Stat(before.convert("L")).mean[0]-ImageStat.Stat(after[0].convert("L")).mean[0])/255
        if .008 < abs(delta) < .045:
            bias = round(delta, 4)
    return {"trim_start": duplicate / 30, "brightness_bias": bias}


def inspect_clip(engine, clip, directory, scene, previous_frame):
    if directory.is_symlink() or directory.is_junction():
        raise ValueError("검수 저장 위치를 확인하세요.")
    directory.mkdir(parents=True, exist_ok=True)
    info = probe_clip(clip, engine.ffprobe)
    source_hash = _digest(clip)
    binary = str(FFmpegAdapter.executable("ffmpeg", engine.ffmpeg))
    with TemporaryDirectory(dir=directory) as work:
        work = Path(work)
        shots = scene.get("shot_timeline")
        inspect_story = bool(shots) or scene.get("production_mode") in ("auto", "storyboard")
        rhythm = bool(shots and scene.get("resolved_directing_style"))
        temporal = _temporal(binary, clip, work, info["duration"], shots, rhythm=rhythm)
        indices = temporal.pop("action_indices")
        if inspect_story:
            windows = [] if rhythm else None
            temporal["audio"] = _audio_levels(binary, clip, work, info, windows=windows)
            if rhythm:
                from .studio_rhythm_qc import rhythm_evidence

                temporal["rhythm"] = rhythm_evidence(scene, temporal.pop("_deltas"), windows)
        else:
            indices = shot_boundaries(indices, temporal["sample_count"], scene.get("executed_shot_seconds", []))
        end = extract_final_frame(clip, source_hash, work, ffmpeg=engine.ffmpeg)
        decoded = [work / "first.png", work / "middle.png", work / end["filename"]]
        for seconds, target in zip((0, info["duration"] / 2), decoded):
            run([binary, "-nostdin", "-v", "error", "-n", "-protocol_whitelist", "file", "-format_whitelist",
                 FORMAT_WHITELIST, "-i", str(clip.resolve()), "-ss", str(seconds), "-frames:v", "1",
                 "-update", "1", str(target.resolve())], Path(binary).parent)
        strips = []
        if indices:
            # Use the same decoding pass. Auxiliary frames never renumber action evidence.
            context = []
            if scene.get("native_marks"):
                last_index = temporal["sample_count"] - 1
                context = [[max(0, min(last_index, i+step)) for step in (-2, 3, 8)] for i in indices]
            selected = sorted(set(indices).union(*context))
            select = "+".join(f"eq(n,{n})" for n in selected)
            fps = "fps=12:start_time=0" if rhythm else "fps=12"
            run([binary, "-nostdin", "-v", "error", "-n", "-protocol_whitelist", "file", "-format_whitelist",
                 FORMAT_WHITELIST, "-i", str(clip.resolve()), "-an", "-vf",
                 f"{fps},select='{select}',scale=216:320:force_original_aspect_ratio=decrease",
                 "-fps_mode", "vfr", "-frames:v", str(len(selected)), str(work.resolve() / "burst-%02d.png")], Path(binary).parent)
            burst = {n:work / f"burst-{j:02d}.png" for j,n in enumerate(selected,1)}
            decoded.extend(burst[n] for n in indices)
            # Read the auxiliary views before moving the original evidence. They stay transient.
            for group in context:
                strip = Image.new("RGB", (216,128))
                for j,n in enumerate(group):
                    with Image.open(burst[n]) as picture:
                        picture.thumbnail((72,128))
                        strip.paste(picture,(j*72+(72-picture.width)//2, (128-picture.height)//2))
                strips.append(strip)
        from .studio_endpoint import required_end_relation
        closing_time = None
        if required_end_relation(scene) or inspect_story:
            closing_time = max(0,info["duration"]-min(.8,info["duration"]*.16))
            near = work/"near-end.png"
            run([binary, "-nostdin", "-v", "error", "-n", "-protocol_whitelist", "file", "-format_whitelist",
                 FORMAT_WHITELIST, "-i", str(clip.resolve()), "-ss", f"{closing_time:.4f}", "-frames:v", "1",
                 "-update", "1", str(near.resolve())], Path(binary).parent)
            decoded.append(near)
        frames = []
        for raw in decoded:
            digest = _digest(raw)
            out = directory / ("frame-" + digest + ".png")
            if out.exists() or out.is_symlink():
                if out.is_symlink() or _digest(out) != digest:
                    raise ValueError("기존 검수 프레임 해시가 다릅니다.")
            else:
                raw.rename(out)
            frames.append(str(out.resolve()))
    near_end_frame = frames.pop() if closing_time is not None else None
    action_frames = frames[3:]
    frames = frames[:3]
    first, middle, last = [_rgb(p) for p in frames]
    metrics = {"first_to_middle": _difference(first, middle), "middle_to_last": _difference(middle, last),
               "boundary_difference": None, **temporal}
    issues = []
    if abs(info["duration"] - scene["seconds"]) > 0.35:
        issues.append("duration")
    if info["width"] >= info["height"]:
        issues.append("aspect_ratio")
    if sum(last.convert("L").histogram()[:12]) / (last.width * last.height) > .98:
        issues.append("black_last_frame")
    if max(metrics["first_to_middle"], metrics["middle_to_last"], metrics["max_motion"]) < .0015:
        issues.append("no_observed_motion")
    if temporal["luminance_flicker"]:
        issues.append("luminance_flicker")
    if inspect_story and scene.get("audio_mode", "native") != "external":
        if not info["has_audio"]:
            issues.append("audio_missing")
        elif metrics["audio"]["peak_pcm"] < 65:  # Same near-silence threshold as speech review.
            issues.append("audio_silent")
    if previous_frame is not None and scene["transition"] == "continue":
        metrics["boundary_difference"] = _difference(_rgb(previous_frame), first)
        if metrics["boundary_difference"] > .23:
            issues.append("continuity_jump")
    result = {
        "status": "review" if issues else "pass", "issues": issues, "metrics": metrics, "media": info,
        "first_frame": frames[0], "middle_frame": frames[1], "last_frame": frames[2], "frames": frames,
        "action_frames": action_frames, "action_times": [round(i / 12, 3) for i in indices],
        "near_end_frame": near_end_frame, "near_end_seconds": closing_time,
        "clip_sha256": source_hash, "last_frame_sha256": end["sha256"], "semantic_review": "not_assessed",
        "issue_labels": [TECHNICAL_ISSUES[k][0] for k in issues],
        "corrective_direction": " ".join(TECHNICAL_ISSUES[k][1] for k in issues),
    }
    if strips:
        result["effect_context"] = strips
    if engine.reviewer is not None:
        review = engine.reviewer(scene, frames, previous_frame)
        if not isinstance(review, dict) or review.get("status") not in {"pass", "review"}:
            raise ValueError("연출 검수 응답을 확인하세요.")
        result["semantic_review"] = review
        if review["status"] == "review":
            result["status"] = "review"
            result["issues"].append("direction_review")
    return result


def _caption(text):
    raw = " ".join(str(text).split())
    if any(ord(c) < 32 for c in raw):
        raise ValueError("자막에 사용할 수 없는 제어 문자가 있습니다.")
    plain = raw.translate(str.maketrans({"\\": "＼", "{": "｛", "}": "｝"}))
    return r"\N".join(textwrap.wrap(plain, width=22, break_long_words=True))


def _write_captions(work, cues, speakers=(), *, transcript=(), shots=None, design_seed=None):
    style = load_edit_presets()["caption"]
    font = CONFIG.parent / style["font"]
    (work / "fonts").mkdir()
    shutil.copyfile(font, work / "fonts" / "caption.ttf")
    if transcript and shots:
        from .studio_caption_layout import arrange
        arrange(work, *shots, transcript, font, design_seed=design_seed)
    from .studio_caption_layout import caption_fonts
    used_faces = {(cue.get("layout") or {}).get("family") for cue in transcript}
    for family, path in caption_fonts(font).items():
        if family in used_faces and path != font:
            shutil.copyfile(path, work / "fonts" / path.name)
    main_style = f'Style: Main,{style["family"]},72,&H00FFFFFF,&H00FFFFFF,&H00110F13,&H80000000,-1,0,0,0,100,100,0,0,1,4,1,2,100,150,390,1'
    text = ["[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920", "",
            "[V4+ Styles]", "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            main_style,
            "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    palette = {}
    for speaker in dict.fromkeys(name for name in speakers if name):
        number = len(palette)
        palette[speaker] = f"Speaker{number+1}"
        color = ("&H00FFFFFF","&H00BDEEFF","&H00E7FFE0")[number % 3]
        text.insert(text.index("[Events]"), main_style.replace("Style: Main,", f"Style: {palette[speaker]},")
                    .replace("&H00FFFFFF", color, 1))
    for index, (start, end, caption) in enumerate(cues):
        if caption and end > start:
            name = " ".join(speakers[index].replace(",", " ").split()) if speakers else ""
            selected = palette.get(speakers[index], "Main") if speakers else "Main"
            rendered = _caption(caption)
            if transcript and transcript[index].get("layout"):
                from .studio_caption_layout import ass_text
                rendered = ass_text(transcript[index], font, _caption)
            text.append(f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},{selected},{name},0,0,0,,{rendered}")
    (work / "captions.ass").write_text("\n".join(text) + "\n", encoding="utf-8-sig")


def _track(track):
    path = Path(track).resolve(strict=True)
    if not path.is_file() or path.suffix.lower() != ".wav" or Path(track).is_symlink():
        raise ValueError("음성·효과음·음악은 읽을 수 있는 로컬 PCM WAV 파일이어야 합니다.")
    duration = wav_duration(path)
    if duration <= 0 or not wav_has_signal(path):
        raise ValueError("로컬 오디오에 실제 소리가 있는지 확인하세요.")
    return path, duration


def finish(engine, plan, clips, directory, *, voices, music, effects):
    scenes = plan["scenes"]
    measured = plan.get("audio_policy_version") == 2
    native_music = uses_native_music(plan)
    wordless = plan.get("dialogue_enabled") is False
    if wordless and (not measured or voices or any(s.get("dialogue") or s.get("speech_cues") for s in scenes)):
        raise ValueError("대사 OFF 작품에 발화, 음성 대체 또는 대사 자막이 포함되어 있습니다.")
    write_sidecars = measured and not wordless and not plan.get("omit_caption_files", False)
    burn_captions = not wordless and plan.get("subtitles_enabled", True)
    transcript = []
    if len(scenes) != len(clips) or not scenes:
        raise ValueError("모든 장면이 준비되면 편집할 수 있습니다.")
    if directory.is_symlink() or directory.is_junction():
        raise ValueError("완성본 폴더를 확인하세요.")
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / "final.mp4"
    seal = directory / "verified-edit.json"
    if output.is_symlink() or seal.is_symlink():
        raise ValueError("완성본 저장 위치를 확인하세요.")
    binary = str(FFmpegAdapter.executable("ffmpeg", engine.ffmpeg))
    voices, effects = list(voices or ()), list(effects or ())
    speech, extras, by_scene, timeline, cues = {}, [], {}, [], []
    for kind, tracks in (("voice", voices), ("effect", effects)):
        for track in tracks:
            if track["scene_id"] not in {s["id"] for s in scenes}:
                raise ValueError("오디오 장면이 연출 계획에 없습니다.")
            path, duration = _track(track["path"])
            offset = float(track.get("start_seconds", 0))
            if not math.isfinite(offset) or offset < 0:
                raise ValueError("오디오 시작 시간을 확인하세요.")
            item = (path, offset, duration, track.get("text"), kind, track.get("speech_cues", []))
            by_scene.setdefault(track["scene_id"], []).append(item)
            if kind == "voice":
                speech[track["scene_id"]] = max(speech.get(track["scene_id"], 0), offset + duration)
    # Voice and picture share a single timeline. Modest rate adjustment allows a
    # complete phrase to finish without cutting syllables or padding with stills.
    cursor = 0
    for clip, scene in zip(clips, scenes):
        info = probe_clip(Path(clip), engine.ffprobe)
        planned = scene["seconds"]
        if abs(info["duration"] - planned) > .35:
            raise ValueError("장면 영상 길이를 다시 검수하세요.")
        voice_end = speech.get(scene["id"], 0)
        if scene.get("shot_timeline"):
            if voice_end > planned + 1e-6:
                raise ValueError("별도 음성이 단일 영상의 예정 종료 시각을 넘습니다.")
            seconds = planned
        else:
            seconds = max(planned, math.ceil(voice_end * 30) / 30)
        if seconds > planned * 1.25:
            raise ValueError("음성에 맞춰 장면 계획을 조정하세요. 대사가 영상보다 깁니다.")
        tracks = by_scene.get(scene["id"], [])
        voice_windows = []
        for path, offset, duration, text, kind, words in tracks:
            if offset >= seconds:
                raise ValueError("오디오가 장면 밖에서 시작합니다.")
            extras.append((path, cursor + offset, min(duration, seconds - offset), kind))
            if measured and kind == "voice":
                voice_windows.append([offset, offset + duration])
                transcript.extend(measured_cues(words, scene["id"], offset=cursor+offset, trim=0,
                                                duration=duration, source="external"))
            elif kind == "voice" and text:
                cues.append((cursor + offset, cursor + offset + duration, text))
        if not measured and scene.get("caption") and not any(track[3] and track[4] == "voice" for track in tracks):
            cues.append((cursor + .12, cursor + seconds - .12, scene["caption"]))
        boundary = (_match_boundary(binary, clips[len(timeline)-1], clip, directory)
                    if timeline and scene["transition"] == "continue" else {"trim_start":0, "brightness_bias":0})
        mode = scene.get("audio_mode", "native")
        use_native = info["has_audio"] and (scene["id"] not in speech or scene.get("external_voice"))
        if measured:
            if mode not in {"native", "hybrid", "external"} or (mode == "native" and voice_windows):
                raise ValueError("장면의 원본 음성과 대체 음성 설정을 확인하세요.")
            use_native = info["has_audio"] and mode != "external"
            if native_music and not use_native and not scene.get("mute_native_audio"):
                raise ValueError("모델 생성 배경음악을 보존하려면 검수한 원본 오디오가 필요합니다.")
        use_native = bool(use_native and not scene.get("mute_native_audio"))
        if wordless and not use_native:
            raise ValueError("대사 OFF 작품의 표현음과 환경음에는 검수한 원본 음향이 필요합니다.")
        row = dict(id=scene["id"], start=cursor, seconds=seconds, info=info,
                   cut_type=transition_type(scene), **boundary, use_native_audio=use_native)
        reframe = scene.get("picture_reframe")
        if (reframe and wordless and not plan.get("top_title_enabled") and plan.get("single_video")
                and len(scenes) == 1 and scene.get("shot_timeline") and info["width"]*16 == info["height"]*9):
            a, b, side = (reframe.get(k) for k in ("start","end","side"))
            if (not all(type(t) in (int,float) and math.isfinite(t) for t in (a,b))
                    or not (0 <= a < b <= seconds and .5 <= b-a <= 4 and b-a < seconds)
                    or side not in ("left","right","top","bottom")):
                raise ValueError("검수한 화면 재구도 구간과 방향을 확인하세요.")
            row["picture_reframe"] = dict(start=a, end=b, side=side)
        if scene.get("story_scene_id"):
            row.update(story_scene_id=scene["story_scene_id"], planned_shot_ids=[shot["id"] for shot in scene.get("shots", [])])
        if measured:
            row.update(audio_mode=mode, replacement_windows=voice_windows)
            if use_native:
                trim = boundary["trim_start"]
                native = measured_cues(scene.get("speech_cues", []), scene["id"], offset=cursor,
                                       trim=trim, duration=info["duration"], scale=seconds/(info["duration"]-trim),
                                       source="native")
                overlapping_windows = []
                for cue in native:
                    overlaps = [w for w in voice_windows if cursor+w[0] < cue["end"] and cursor+w[1] > cue["start"]]
                    if overlaps and not any(cursor+a <= cue["start"]+.02 and cursor+b >= cue["end"]-.02
                                            for a,b in overlaps):
                        raise ValueError("대체 음성이 원본 대사의 일부에 겹칩니다. 대사 전체를 교체하세요.")
                    if overlaps:
                        overlapping_windows.extend(overlaps)
                    else:
                        transcript.append(cue)
                if (native_music or (plan.get("audible_reactions") and mode == "hybrid")) and voice_windows:
                    # Lower the instrumental mix for dubbing. A reviewed edit
                    # that actually replaces a native line must still mute it.
                    row["replacement_windows"] = [w for w in voice_windows if w in overlapping_windows]
                    row["duck_windows"] = [w for w in voice_windows if w not in overlapping_windows]
        timeline.append(row)
        cursor += seconds
    if measured:
        transcript.sort(key=lambda cue: (cue["start"],cue["end"]))
        if plan.get("caption_corrections"):
            fields = ("scene_id","speaker","source","start","end")
            edits = {tuple(c[k] for k in fields) + (c["recognized_text"],):c["text"]
                     for c in plan["caption_corrections"]}
            for cue in transcript:
                replacement = edits.get(tuple(cue[k] for k in fields) + (cue["text"],))
                if replacement:
                    cue.update(recognized_text=cue["text"],text=replacement)
        cues = [(c["start"], c["end"], c["text"]) for c in transcript]
    post_music = plan.get("music_enabled", True) and not native_music
    if not post_music:
        music = None
    mood = (underscore_mood(scenes, plan.get("genre"), plan.get("secondary_genre"))
            if measured and not music and post_music else None)
    segments = []
    score_scenes, score_clock = scenes, timeline
    if measured and not music and post_music and plan.get("single_video") and plan.get("source_scenes"):
        parts = plan["source_scenes"]
        clock, offset = [], 0
        for part in parts:
            clock.append({"start":offset,"seconds":part["seconds"],"trim_start":0,
                          "cut_type":part.get("cut_type"),"info":{"duration":part["seconds"]}})
            offset += part["seconds"]
        if offset != cursor:
            raise ValueError("단일 영상과 후반 음악 시간표의 길이가 다릅니다.")
        score_scenes, score_clock = parts, clock
    if measured and not music and post_music and (score_clock is not timeline or all(s.get("story_scene_id") for s in scenes)):
        segments = score_segments(score_scenes, score_clock, plan.get("genre"), plan.get("secondary_genre"))
        mood = "scene_score" if len(segments) > 1 else segments[0]["mood"]
    if music:
        music_path, _ = _track(music)
    from .studio_performance import edit_beats, score_filter
    accents = edit_beats(score_scenes, score_clock, wordless and mood)
    effect_routes = []
    recipes = load_sfx_map() if measured and any(s.get("directed_effect") for s in scenes) else {}
    if measured:
        for scene,row in zip(scenes,timeline,strict=True):
            local_effects = [t for t in by_scene.get(scene["id"],[]) if t[4]=="effect"]
            directed = scene.get("directed_effect")
            route = {"scene_id":scene["id"]}
            if local_effects:
                route.update(source="supplied_wav",files=[{"sha256":_digest(t[0]),"start_seconds":t[1]} for t in local_effects])
            elif row["use_native_audio"]:
                route.update(source="native_mix",reason="retained_original_sound")
            elif not directed:
                route.update(source="none",reason="no_matching_effect_directed")
            else:
                effect_id = directed.get("effect_id")
                at = directed.get("start_seconds")
                if effect_id not in recipes or type(at) not in (float,int) or not math.isfinite(at) or not 0<=at<scene["seconds"]:
                    raise ValueError("장면에 등록된 효과음과 재생 시점을 확인하세요.")
                route.update(source="local_cc0",effect_id=effect_id,start_seconds=at,
                             file=f"effect-{len(effect_routes)+1}-{effect_id}.wav")
            effect_routes.append(route)
    inputs = {"clips": [_digest(Path(clip)) for clip in clips], "timeline": timeline,
              "tracks": [(_digest(path), start, duration, kind) for path, start, duration, kind in extras],
              "cues": cues, "music": _digest(music_path) if music else None}
    if measured:
        inputs.update(audio_policy_version=2, subtitles_enabled=burn_captions, transcript=transcript,
                      original_score=("v1-"+mood) if mood else None)
        if accents:
            inputs["score_accents"] = accents
        if native_music:
            inputs["music_source"] = "native"
        if segments:
            inputs["score_segments"] = segments
        if any(r["source"]=="local_cc0" for r in effect_routes):
            inputs["directed_effects"] = [(r,recipes[r["effect_id"]]) for r in effect_routes if r["source"]=="local_cc0"]
    if plan.get("omit_caption_files"):
        inputs["omit_caption_files"] = True
    retain_mix_offset = bool(wordless and plan.get("single_video") and scenes[0].get("shot_timeline")
                             and (scenes[0].get("resolved_directing_style") or plan.get("resolved_directing_style")))
    if wordless:
        inputs["wordless_edit_version"] = 2 if retain_mix_offset else 1
        if music or mood:
            inputs["wordless_music_mix"] = "audible-v2"
    # Sealed older edits keep their original layout unless a user chooses a new one.
    title_enabled = plan.get("top_title_enabled", plan.get("fixed_top_title",False) and not wordless)
    title = plan.get("title") if title_enabled else None
    if title:
        inputs["top_title_v1"] = title
    title_image = None
    prior = json.loads(seal.read_text("utf-8")) if seal.is_file() else {}
    if title and plan.get("safe_title_layout"):
        from .studio_title_layout import layout_hook_title, layout_title, picture_box, protect_title_picture
        font = CONFIG.parent / load_edit_presets()["caption"]["font"]
        from .studio_title_styles import EDITORIAL_STYLES
        full_width = plan.get("screen_title_style") in ("full_width_hook","paper_tag_v2",*EDITORIAL_STYLES)
        if full_width or plan.get("screen_title_style") == "two_line_hook":
            title_image, title_layout = layout_hook_title(title, plan, scenes, font)
        else:
            title_image, title_layout = layout_title(title, plan.get("title_emphasis"), scenes, font)
        inputs["safe_title_v1"] = title_layout
        # Existing sealed renders must still resolve to their original edit ID.
        # Only reproduce the old crop for a previously saved timeline.
        previous = prior.get("result",{}).get("timeline",[])
        for i,row in enumerate(timeline):
            dimensions = row["info"]["width"], row["info"]["height"], title_image.height
            if full_width:
                old = previous[i] if i < len(previous) else {}
                if "source_crop" in old and "title_framing" not in old:
                    from .studio_title_layout import full_width_layout
                    row["picture_box"], row["source_crop"] = full_width_layout(*dimensions)
                else:
                    protect_title_picture(row, title_image.height)
            else:
                row["picture_box"] = picture_box(*dimensions)
    design_seed = plan.get("caption_design_seed")
    if design_seed:
        inputs["caption_design_v1"] = design_seed
    from .studio_marks import arrange, attach
    marks = arrange(plan.get("reaction_style","off"),plan,scenes,timeline,
                    cues if burn_captions else (),title_image.height if title_image else (410 if title else 0))
    proposed_marks=len(marks)
    if marks and plan.get("reaction_library_version") in (2,3,4):
        from .studio_mark_tracking import refine
        # Reopening a sealed edit must not depend on replaying a decoder from a different release.
        inputs[f"reaction_library_v{plan['reaction_library_version']}"] = [marks,plan.get("reaction_seed"),plan.get("reaction_design"),
                                         plan.get("reaction_art"),plan.get("resolved_directing_style")]
        if not output.exists():
            marks=refine(binary,clips,timeline,marks,plan,effect_routes,extras,cues)
    elif marks:
        inputs["reaction_marks_v1"] = marks
    from .studio_mark_recovery import SCAN_VERSION, policy, recover
    scan_version = prior.get("mark_scan_version",SCAN_VERSION)
    check = policy(plan, scenes,version=scan_version)
    scan_failed = False
    # Never reopen an existing sealed picture just to run a newer local scan.
    if check and (not prior or prior.get("mark_scan_version") in (1,2,SCAN_VERSION)):
        inputs[f"mark_scan_v{scan_version}"] = check
        if not output.exists():
            previous_count = len(marks)
            marks, scan_failed = recover(binary, clips, timeline, check, marks, cues if burn_captions else (),
                                         title_image.height if title_image else (410 if title else 0))
            proposed_marks += len(marks) - previous_count
    edit_id = sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    if prior and prior.get("edit_id") != edit_id:
        raise ValueError("편집 내용이 달라졌습니다. 새 버전 폴더를 사용하세요.")
    if output.exists():
        if not prior or prior["result"]["sha256"] != _digest(output):
            raise ValueError("기존 완성본과 편집 검증 기록이 일치하지 않습니다.")
        if write_sidecars:
            missing = [name for name in ("captions.ass","captions.srt","captions.json")
                       if not (directory/name).exists()]
            if missing:
                with TemporaryDirectory(dir=directory) as scratch:
                    work = Path(scratch)
                    layout = prior["result"].get("caption_layout")
                    if layout is not None:
                        for cue,position in zip(transcript,layout,strict=True):
                            if position:
                                cue["layout"] = position
                    _write_captions(work, cues, [c["speaker"] for c in transcript],
                                    transcript=transcript, shots=None if layout is not None else (binary, clips, timeline, scenes),
                                    design_seed=design_seed)
                    write_transcript(work, transcript)
                    for name in missing:
                        (work/name).replace(directory/name)
        return prior["result"]
    with TemporaryDirectory(dir=directory) as work:
        work = Path(work)
        for route,row in zip(effect_routes,timeline):
            if route["source"]=="local_cc0":
                path = work/route["file"]
                recipe = recipes[route["effect_id"]]
                synthesize_sfx(path,recipe)
                route["sha256"] = _digest(path)
                # Offset follows the action through the same cut and time stretch as the picture.
                t = (route["start_seconds"]-row["trim_start"])*row["seconds"]/(row["info"]["duration"]-row["trim_start"])
                if not 0<=t<row["seconds"]:
                    route.update(source="none",reason="action_trimmed_out")
                    route.pop("file")
                    route.pop("sha256")
                    continue
                route["timeline_start"] = row["start"]+t
                extras.append((path,route["timeline_start"],min(recipe["seconds"],row["seconds"]-t),"effect"))
        args = [binary, "-nostdin", "-v", "error", "-n"]
        filters, joins, mix = [], [], ["[ambience]"]
        for i, (clip, row) in enumerate(zip(clips, timeline)):
            args.extend(["-protocol_whitelist", "file", "-format_whitelist", FORMAT_WHITELIST, "-threads", "1",
                         "-i", str(Path(clip).resolve())])
            trim = row["trim_start"]
            factor = row["seconds"] / (row["info"]["duration"] - trim)
            balance = (f"eq=brightness='{row['brightness_bias']}*max(0,1-t/0.35)':eval=frame,"
                       if row["brightness_bias"] else "")
            fades = {"time_transition": (.16, "black"), "fantasy_transition": (.24, "0x303850")}
            junction = ""
            if row.get("fade_in"):
                junction += f"fade=t=in:st=0:d={row['fade_in']}:color={row['fade_color']},"
            elif i > 0 and row["cut_type"] in fades and "transition_light" not in row:
                secs, color = fades[row["cut_type"]]
                junction += f"fade=t=in:st=0:d={secs}:color={color},"
            following = timeline[i+1] if i+1 < len(timeline) else {}
            if following.get("fade_out_previous"):
                secs = following["fade_out_previous"]
                junction += f"fade=t=out:st={row['seconds']-secs}:d={secs}:color={following['fade_color']},"
            elif following.get("cut_type") in fades and "transition_light" not in following:
                secs, color = fades[timeline[i+1]["cut_type"]]
                junction += f"fade=t=out:st={row['seconds']-secs}:d={secs}:color={color},"
            framing = "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,"
            if "picture_box" in row:
                x, y, w, h = row["picture_box"]
                framing = f"scale={w}:{h},pad=1080:1920:{x}:{y}:color=0x171c25,"
                if "content_box" in row:
                    # Only the soft backdrop is cropped. Both branches share
                    # the same presentation timestamps, colour and transitions.
                    left, top, fw, fh = row["content_box"]
                    bh = max(4, round(h/8)*2)
                    framing = (f"split=2[bg{i}][fg{i}];"
                               f"[bg{i}]scale=270:{bh}:force_original_aspect_ratio=increase,"
                               f"crop=270:{bh},boxblur=14:2,scale={w}:{h},setsar=1[fill{i}];"
                               f"[fg{i}]scale={fw}:{fh},setsar=1[subject{i}];"
                               f"[fill{i}][subject{i}]overlay={left-x}:{top-y}:shortest=1,"
                               f"pad=1080:1920:{x}:{y}:color=0x171c25,")
                elif "source_crop" in row:
                    cx, cy, cw, ch = row["source_crop"]
                    framing = f"crop={cw}:{ch}:{cx}:{cy}," + framing
            elif "picture_reframe" in row:
                # Fixed 90% 9:16 window. Motion and audio retain their original time base.
                edit = row["picture_reframe"]
                x, y = {"left":(108,96), "right":(0,96), "top":(54,192), "bottom":(54,0)}[edit["side"]]
                a = (edit["start"]-trim)*factor
                b = row["seconds"] if edit["end"] == row["seconds"] else (edit["end"]-trim)*factor
                framing += (f"setsar=1,split=2[whole{i}][detail{i}];"
                            f"[detail{i}]crop=972:1728:{x}:{y},scale=1080:1920,setsar=1[cut{i}];"
                            f"[whole{i}][cut{i}]overlay=0:0:enable='gte(t,{a:.6f})*lt(t,{b:.6f})':shortest=1,")
            filters.append(f"[{i}:v]trim=start={trim},setpts=(PTS-STARTPTS)*{factor:.8f},fps=30,{balance}{junction}{framing}"
                           f"setsar=1,format=yuv420p,tpad=stop_mode=clone:stop_duration=0.1,trim=duration={row['seconds']}[v{i}]")
            gain = .40 if not measured and row["id"] in speech else 1
            replace = "".join(f",volume=0:enable='between(t,{a:.6f},{b:.6f})'"
                              for a,b in row.get("replacement_windows", []))
            duck = "".join(f",volume=0.30:enable='between(t,{a:.6f},{b:.6f})'"
                           for a,b in row.get("duck_windows", []))
            # A delayed mix can open with several seconds of intentional silence.
            # Materialize that gap before rebasing timestamps in new wordless films.
            mix_timing = (f"aresample=48000:async=1:first_pts=0,atrim=start={trim},asetpts=PTS-STARTPTS"
                          if retain_mix_offset else f"atrim=start={trim},asetpts=PTS-STARTPTS,aresample=48000")
            audio = (f"[{i}:a]{mix_timing},"
                     f"aformat=channel_layouts=stereo,atempo={1/factor:.8f},volume={gain}{replace}{duck},apad"
                     if row["use_native_audio"] else "anullsrc=r=48000:cl=stereo")
            filters.append(f"{audio},atrim=duration={row['seconds']},asetpts=PTS-STARTPTS[a{i}]")
            joins.append(f"[v{i}][a{i}]")
        filters.append("".join(joins) + f"concat=n={len(joins)}:v=1:a=1[video][ambience]")
        for i, (path, start, duration, kind) in enumerate(extras, start=len(clips)):
            args.extend(["-protocol_whitelist", "file", "-f", "wav", "-i", str(path)])
            gain = .45 if kind == "effect" else 1
            filters.append(f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo,atrim=duration={duration},"
                           f"volume={gain},adelay={round(start * 1000)}:all=1[t{i}]")
            mix.append(f"[t{i}]")
        if music or mood:
            if mood:
                music_path = work / "underscore.wav"
                if len(segments) > 1:
                    make_segmented_underscore(music_path, segments)
                else:
                    make_underscore(music_path,mood)
            i = len(clips) + len(extras)
            args.extend(["-stream_loop", "-1", "-protocol_whitelist", "file", "-f", "wav", "-i", str(music_path)])
            fade = min(1.2, cursor / 4)
            # Start lowering the score just before speech and release it gradually.
            envelopes = [f"clip(min((t-{c['start']-.12:.4f})/.12,({c['end']+.24:.4f}-t)/.24),0,1)"
                         for c in transcript]
            duck = f",volume='1-0.6*min(1,{'+'.join(envelopes)})':eval=frame" if envelopes else ""
            entrance = ",afade=t=in:st=0:d=0.16" if measured else ""
            bed_level = "loudnorm=I=-22:LRA=8:TP=-4,aresample=48000" if wordless else "volume=0.15"
            filters.append(f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo,atrim=duration={cursor},"
                           f"{bed_level}{duck}{score_filter(accents)}{entrance},afade=t=out:st={cursor-fade}:d={fade}[bed]")
            if wordless:
                # The provider supplies a mixed track. Duck the bed under its
                # actual peaks, retaining softer ambience between reactions.
                filters.extend(["[ambience]asplit[original][trigger]",
                                "[bed][trigger]sidechaincompress=threshold=0.12:ratio=1.6:attack=35:release=300[under]"])
                mix[0] = "[original]"
                mix.append("[under]")
            else:
                mix.append("[bed]")
        filters.append("".join(mix) + f"amix=inputs={len(mix)}:normalize=0,alimiter=limit=0.95,"
                       f"apad,atrim=duration={cursor}[audio]")
        vout = "[video]"
        if title:
            from .studio_caption_layout import draw_top_title
            font = CONFIG.parent / load_edit_presets()["caption"]["font"]
            (title_image if title_image is not None else draw_top_title(title, font)).save(work / "top-title.png")
            image_index = len(clips) + len(extras) + int(bool(music or mood))
            args.extend(["-i", str(work / "top-title.png")])
            filters.append(f"[video][{image_index}:v]overlay=0:0:eof_action=repeat[titled]")
            vout = "[titled]"
        if cues or write_sidecars:
            _write_captions(work, cues, [c["speaker"] for c in transcript],
                            transcript=transcript, shots=(binary, clips, timeline, scenes), design_seed=design_seed)
        if write_sidecars:
            write_transcript(work, transcript)
        base_args,base_filters,base_video=args,filters,vout
        master=candidate=None
        def render_marks(marks,attempt):
            nonlocal candidate,master
            args,filters,vout=base_args.copy(),base_filters.copy(),base_video
            if marks:
                graphics=work/f"marks-{attempt}"
                graphics.mkdir()
                vout = attach(graphics,args,filters,vout,marks)
            master = work/f"caption-picture-{attempt}.mp4" if measured and cues and burn_captions else None
            if cues and burn_captions:
                if master:
                    filters.append(vout+"split[clean][beforetext]")
                filters.append(("[beforetext]" if master else vout)+"subtitles=captions.ass:fontsdir=fonts[captioned]")
                vout = "[captioned]"
            candidate = work / f"candidate-{attempt}.mp4"
            clean_output = (["-map","[clean]","-an","-c:v","libx264","-crf","16","-preset","veryfast",
                             "-threads","2","-t",str(cursor),str(master.resolve())] if master else [])
            run(args + ["-filter_complex_threads", "1", "-filter_complex", ";".join(filters), "-map", vout,
                        "-map", "[audio]", "-c:v", "libx264", "-crf", "21", "-preset", "veryfast", "-threads", "2",
                        "-c:a", "aac", "-ar", "48000", "-ac", "2", "-movflags", "+faststart",
                        "-t", str(cursor), str(candidate.resolve()),*clean_output], work)
            return candidate
        reaction_check=None
        if proposed_marks and plan.get("reaction_library_version")==4:
            from .studio_mark_finish import checked_render
            marks,reaction_check=checked_render(binary,marks,render_marks)
            reaction_check["omitted"]=proposed_marks-len(marks)
        else:
            render_marks(marks,0)
        if check:
            if reaction_check is None:
                reaction_check = dict(status="checked",verified=0,adjusted=0,omitted=0,passes=1)
            reaction_check["recovered"] = sum(m.get("source")=="motion_scan" for m in marks)
            observed = any(o.get("status")=="present" for s in check["scenes"] for o in s["observed"])
            if scan_failed:
                reaction_check["status"] = "scan_failed"
            elif not marks and not observed:
                reaction_check["status"] = "no_safe_slot"
        info = probe_clip(candidate, engine.ffprobe, max_seconds=cursor + .12)
        if ((info["width"], info["height"], info["video_codec"]) != (1080, 1920, "h264")
                or not info["has_audio"] or abs(cursor - info["duration"]) > .12):
            raise ValueError("완성본 규격이나 음성·영상 길이가 일치하지 않습니다.")
        result = {
            "file": "final.mp4", "sha256": _digest(candidate), "media": info, "timeline": timeline,
            "caption_cues": cues, "voice_added": bool(voices), "effects_added": any(t[3] == "effect" for t in extras),
            "music_added": bool(music or mood), "captions_added": bool(cues and burn_captions),
            "human_quality": "not_reviewed",
        }
        if reaction_check:
            result["reaction_check"]=reaction_check
        if marks:
            result["reaction_marks"] = marks
        if len(scenes) == 1 and scenes[0].get("shot_timeline"):
            from .studio_audio_timing import measure_mix
            power = []
            result["audio_levels"] = _audio_levels(binary, candidate, work, info, windows=power)
            result["audio_timing"] = measure_mix(candidate, plan, timeline, power=power)
        elif measured and any(scene.get("directed_effect") or scene.get("audio_cue") for scene in scenes):
            from .studio_audio_timing import measure_mix
            result["audio_timing"] = measure_mix(candidate, plan, timeline, ffmpeg=binary)
        if title:
            result["top_title"] = title
        if title_image is not None:
            result["title_layout"] = title_layout
        if measured:
            result["scene_effects"] = effect_routes
            if native_music:
                result["music"] = {"source": "native_mix", "retained_scene_ids": [
                    row["id"] for row in timeline if row["use_native_audio"]]}
            for route in effect_routes:
                if route["source"]=="local_cc0":
                    (work/route["file"]).replace(directory/route["file"])
            result["caption_layout"] = [cue.get("layout") for cue in transcript]
            if cues:
                result["caption_picture"] = {"file":"caption-picture.mp4" if master else "final.mp4",
                                             "sha256":_digest(master) if master else result["sha256"]}
                if master:
                    master.replace(directory/"caption-picture.mp4")
                result["caption_json_sha256"] = _digest(work/"captions.json")
            if music or mood:
                result["music"] = {"source":"original_procedural" if mood else "supplied_wav","mood":mood,
                                   "recipe":"v1" if mood else None,"sha256":_digest(music_path)}
                if segments:
                    result["music"]["segments"] = segments
                if accents:
                    result["music"]["gesture_seconds"] = accents
                if wordless:
                    result["music"]["mix"] = "audible-v2"
            result["sidecars"] = {kind: f"captions.{kind}" for kind in ("ass","srt","json")} if write_sidecars else {}
            for filename in result["sidecars"].values():
                (work / filename).replace(directory / filename)
        pending = work / "edit.json"
        seal_data = {"edit_id":edit_id, "result":result}
        if f"mark_scan_v{scan_version}" in inputs:
            seal_data["mark_scan_version"] = scan_version
        pending.write_text(json.dumps(seal_data), encoding="utf-8")
        pending.replace(seal)
        candidate.rename(output)
    return result
