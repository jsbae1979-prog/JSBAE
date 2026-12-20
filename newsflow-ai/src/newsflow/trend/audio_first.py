"""Plan scene video requests from already measured narration.

The caller owns synthesis, consent, storage and provider request journals.  This
module performs no I/O and never assumes that a predicted duration is measured.
"""
import hashlib
import json
import math
import re
import shutil
from pathlib import Path

from .story import Story


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                        separators=(',', ':')).encode('utf-8')).hexdigest()


def inspect_completed_audio(position, narration, wav_path, *, allow_unspoken=False):
    """Verify a local completed WAV; the caller must verify its provider receipt.

    The raw unpaced WAV is hashed; ``speed`` is applied once during planning
    and by the existing composer to the same cached audio during rendering.
    """
    from newsflow.video.tts import TTSError, wav_duration, wav_has_signal
    path = Path(wav_path)
    if (type(position) is not int or position < 0 or not isinstance(narration, str)
            or (not narration.strip() and not allow_unspoken) or path.is_symlink() or path.is_junction() or not path.is_file()):
        raise ValueError('완료된 음성 파일과 대본을 확인하세요.')
    try:
        before = path.stat()
        signal = wav_has_signal(path)
        if not 44 <= before.st_size <= 6_000_000 or (bool(narration.strip()) != bool(signal)):
            raise ValueError
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        seconds = wav_duration(path)
        after = path.stat()
        if (before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns
                or not math.isfinite(seconds) or not 0 < seconds <= 120):
            raise ValueError
    except (OSError, TTSError, ValueError):
        raise ValueError('완료된 음성 파일을 확인하세요.') from None
    return {'position': position, 'text_sha256': hashlib.sha256(narration.encode('utf-8')).hexdigest(),
            'wav_sha256': digest, 'seconds': seconds}


def plan_audio_timing(story, receipts, model_durations, *, speed=1.0, version=8):
    """Bind actual WAV measurements to the story and choose supported clip lengths.

    Receipts must come from a caller that has validated the saved WAV, text and
    provider response. The receipt is retained as a hash-bound record; this
    function does not verify the file or authorize any additional TTS request.
    """
    story = Story.model_validate(story)
    if (not isinstance(receipts, list) or len(receipts) != len(story.scenes)
            or not isinstance(model_durations, tuple) or not model_durations
            or tuple(sorted(set(model_durations))) != model_durations
            or any(type(v) is not int or not 1 <= v <= 120 for v in model_durations)
            or type(speed) not in (int, float) or not math.isfinite(speed) or not 0.5 <= speed <= 2
            or type(version) is not int or version not in (1, 2, 3, 4, 5, 6, 7, 8)):
        raise ValueError('음성 측정과 영상 모델 설정을 확인하세요.')
    rows = []
    for index, (scene, receipt) in enumerate(zip(story.scenes, receipts, strict=True)):
        if not isinstance(receipt, dict) or set(receipt) != {'position', 'text_sha256', 'wav_sha256', 'seconds'}:
            raise ValueError('완료된 음성 측정 기록을 확인하세요.')
        seconds = receipt['seconds']
        if version < 6 and not scene.narration.strip():
            raise ValueError('기존 버전에는 음성이 필요합니다.')
        text_hash = hashlib.sha256(scene.narration.encode('utf-8')).hexdigest()
        if (type(receipt['position']) is not int or receipt['position'] != index
                or receipt['text_sha256'] != text_hash
                or not isinstance(receipt['wav_sha256'], str)
                or not re.fullmatch(r'[a-f0-9]{64}', receipt['wav_sha256'])
                or type(seconds) not in (int, float) or not math.isfinite(seconds) or not 0 < seconds <= 120):
            raise ValueError('대본과 완료된 음성 기록이 일치하지 않습니다.')
        # Match the composer's existing frame grid and short final tail.
        spoken = seconds / speed
        if version == 1:
            target = spoken + (0.35 if index == len(receipts) - 1 else 0.1)
        elif version == 2:
            # Give visual actions time to register without padding every scene
            # to the original (often much longer) model estimate.
            target = max(min(scene.duration_seconds, 4.0), spoken + 0.35)
        else:
            # Keep the authored visual beat; extend when measured speech needs it.
            target = max(scene.duration_seconds, spoken + 0.35)
        render = math.ceil(target * 30) / 30
        supported = [length for length in model_durations if length >= render]
        if not supported:
            raise ValueError('음성 길이가 영상 모델의 장면 최대 길이를 초과합니다.')
        rows.append({**receipt, 'render_seconds': round(render, 6), 'video_seconds': supported[0]})
    if version == 8 and sum(row['render_seconds'] for row in rows) > 60.001:
        # Reserve the entire measured line and its tail; distribute only visual hold time.
        floors = [math.ceil(max(min(4.0, scene.duration_seconds), row['seconds']/speed + .35) * 30)
                  for scene, row in zip(story.scenes, rows, strict=True)]
        desired = [round(row['render_seconds'] * 30) for row in rows]
        slack = [frames - floor for frames, floor in zip(desired, floors, strict=True)]
        available = 1800 - sum(floors)
        if available >= 0 and sum(slack) > 0:
            for row, floor, extra in zip(rows, floors, slack, strict=True):
                frames = floor + extra * available // sum(slack)
                row['render_seconds'] = round(frames / 30, 6)
                row['video_seconds'] = next(length for length in model_durations if length * 30 >= frames)
    if version in (2, 3, 4, 5, 6, 7, 8) and sum(row['render_seconds'] for row in rows) > 60.001:
        raise ValueError('음성과 장면을 담으면 영상이 60초를 초과합니다. 대본을 조정하세요.')
    value = {'version': version, 'story_sha256': _hash(story.model_dump()), 'speed': speed,
             'model_durations': list(model_durations), 'scenes': rows}
    return {**value, 'sha256': _hash(value)}


def verify_audio_timing(story, timing, model_durations):
    if not isinstance(timing, dict):
        raise ValueError('음성 측정 기록을 확인하세요.')
    try:
        rows = [{key: row[key] for key in ('position', 'text_sha256', 'wav_sha256', 'seconds')}
                for row in timing['scenes']]
        expected = plan_audio_timing(story, rows, model_durations, speed=timing['speed'],
                                     version=timing['version'])
    except (KeyError, TypeError, ValueError):
        raise ValueError('음성 측정 기록을 확인하세요.') from None
    if timing != expected:
        raise ValueError('음성 측정 기록이 변경됐습니다.')
    return expected


class CachedNarrationTTS:
    """Render-only provider bound to verified audio; it never calls a vendor."""
    def __init__(self, story, receipts, paths, cues, *, voice, attribution_required=False, render_seconds=None):
        self.story = Story.model_validate(story)
        if (not isinstance(receipts, list) or not isinstance(paths, list) or not isinstance(cues, list)
                or len(receipts) != len(self.story.scenes) or len(paths) != len(receipts)
                or len(cues) != len(receipts) or not isinstance(voice, str) or not voice
                or type(attribution_required) is not bool):
            raise ValueError('저장된 음성 목록을 확인하세요.')
        self.receipts, self.paths, self.cues = receipts, paths, cues
        self.voice, self.attribution_required, self.index = voice, attribution_required, 0
        if render_seconds is not None and (not isinstance(render_seconds, list)
                or len(render_seconds) != len(receipts)
                or any(type(v) not in (int, float) or not math.isfinite(v) or not 0 < v <= 60 for v in render_seconds)
                or sum(render_seconds) > 60.001):
            raise ValueError('저장된 장면 시간을 확인하세요.')
        self.render_seconds = render_seconds

    def voices(self):
        return [self.voice]

    def synthesize_timed(self, text, target, voice, seconds, speech=None, *, cancel=None):
        from newsflow.video.tts import TTSError
        index = self.index
        if (cancel is not None and cancel.is_set() or voice != self.voice
                or index >= len(self.story.scenes) or text != self.story.scenes[index].narration):
            raise TTSError('저장된 음성의 장면 순서와 대본을 확인하세요. 새 요청은 보내지 않습니다.')
        try:
            checked = inspect_completed_audio(index, text, self.paths[index], allow_unspoken=not text.strip())
            if checked != self.receipts[index] or checked['seconds'] > seconds + .05:
                raise ValueError
            cues = self.cues[index]
            if not isinstance(cues, list):
                raise ValueError
            last = 0
            for cue in cues:
                if (not isinstance(cue, dict) or not isinstance(cue.get('text'), str)
                        or not cue['text'] or type(cue.get('start_ms')) is not int
                        or type(cue.get('end_ms')) is not int or not last <= cue['start_ms'] < cue['end_ms']
                        or cue['end_ms'] > round(checked['seconds'] * 1000) + 1):
                    raise ValueError
                last = cue['end_ms']
            if cues and ''.join(''.join(c['text'].split()) for c in cues) != ''.join(text.split()):
                raise ValueError
            # Only the caller's temporary render output is written; source is never modified.
            destination = Path(target)
            if destination.exists() or destination.is_symlink() or destination.is_junction():
                raise ValueError
            with Path(self.paths[index]).open('rb') as source, destination.open('xb') as output:
                shutil.copyfileobj(source, output)
            if hashlib.sha256(destination.read_bytes()).hexdigest() != checked['wav_sha256']:
                raise ValueError
        except (OSError, ValueError):
            raise TTSError('저장된 음성과 시간 기록이 일치하지 않습니다. 새 요청은 보내지 않습니다.') from None
        self.index += 1
        return [dict(cue) for cue in cues]
