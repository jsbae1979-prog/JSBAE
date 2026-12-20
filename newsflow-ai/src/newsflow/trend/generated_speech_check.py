"""Bounded local extraction and single-attempt generated-scene speech review."""
import hashlib
import math
import re
import subprocess
import tempfile
from pathlib import Path

from newsflow.video.tts import local_process_env
from newsflow.trend.generated_scene_transcription import transcribe_scene, GeneratedTranscriptionError
from newsflow.trend.generated_speech_review import compare_caption


def _sha(path):
    result = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


def check_scene(clip, *, expected_clip_sha256, expected_caption, ffmpeg, work_dir, run_id,
                position, seconds, request_id, ledger, key_store, authorized, transport):
    """Review a verified video file without claiming word timestamps or factual accuracy."""
    clip, ffmpeg, work_dir = Path(clip), Path(ffmpeg), Path(work_dir)
    if (authorized is not True or not re.fullmatch(r'[a-f0-9]{64}', str(expected_clip_sha256))
            or not re.fullmatch(r'[a-f0-9]{32}', str(run_id))
            or not re.fullmatch(r'[a-f0-9]{32}', str(request_id))
            or type(position) is not int or not 0 <= position < 8
            or type(seconds) not in (int,float) or not math.isfinite(seconds) or not 0 < seconds <= 60
            or clip.is_symlink() or clip.is_junction() or not clip.is_file() or
            not 0 < clip.stat().st_size <= 200_000_000 or _sha(clip) != expected_clip_sha256
            or not ffmpeg.is_absolute() or not ffmpeg.is_file() or work_dir.is_symlink()
            or work_dir.is_junction() or not work_dir.is_dir()):
        raise ValueError('생성 장면이나 작업 위치를 확인하세요. 전사 요청은 보내지 않았습니다.')
    if not isinstance(expected_caption, str):
        raise ValueError('장면 자막을 확인하세요.')
    if not expected_caption.strip():
        return {'position':position, 'clip_sha256':expected_clip_sha256, 'status':'not_requested'}
    with tempfile.TemporaryDirectory(prefix='scene-speech-', dir=work_dir) as folder:
        audio = Path(folder) / 'scene.m4a'
        try:
            result = subprocess.run([str(ffmpeg), '-nostdin', '-hide_banner', '-loglevel', 'error',
                '-protocol_whitelist', 'file,pipe', '-i', str(clip), '-vn', '-map', '0:a:0',
                '-ac', '1', '-ar', '16000', '-c:a', 'aac', '-b:a', '48k', '-t', str(seconds), '-n', str(audio)],
                shell=False, env=local_process_env(), capture_output=True, timeout=30, check=False)
            if result.returncode or not audio.is_file() or not 0 < audio.stat().st_size <= 24_000_000:
                raise ValueError
            if _sha(clip) != expected_clip_sha256:
                raise ValueError
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return {'position':position, 'clip_sha256':expected_clip_sha256, 'status':'unverified',
                    'reason':'audio_extraction'}
        try:
            response = transcribe_scene(audio, run_id=run_id, position=position, expected_sha256=_sha(audio),
                seconds=seconds, request_id=request_id, authorized=authorized, ledger=ledger,
                key_store=key_store, transport=transport)
        except (GeneratedTranscriptionError, ValueError):
            return {'position':position, 'clip_sha256':expected_clip_sha256, 'status':'unverified',
                    'reason':'transcription'}
        decision = compare_caption(expected_caption, response['text'])
        return {'position':position, 'clip_sha256':expected_clip_sha256, **decision}
