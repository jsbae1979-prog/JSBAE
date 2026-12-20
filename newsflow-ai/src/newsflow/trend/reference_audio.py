"""Bounded, single-attempt audio extraction for a selected public reference."""
from contextlib import contextmanager
from pathlib import Path
import math
import json
import re
import subprocess
from tempfile import TemporaryDirectory

from .transcript import TranscriptRateLimited, TranscriptUnavailable, load_youtube_dl

MAX_AUDIO_BYTES = 24_000_000
MAX_DURATION_SECONDS = 240
_VIDEO_ID = re.compile(r'^[A-Za-z0-9_-]{11}$')
_FORMATS = {'m4a': 'audio/mp4', 'webm': 'audio/webm', 'mp3': 'audio/mpeg'}


def _filter(info, *, incomplete=False):
    duration = info.get('duration')
    if (info.get('is_live') or type(duration) not in (int, float)
            or not math.isfinite(duration) or not 0 < duration <= MAX_DURATION_SECONDS):
        return '영상 길이 또는 라이브 상태를 확인하세요.'
    return None


def audio_duration(path, *, ffprobe=None):
    """Measure the downloaded local media before reserving transcription cost."""
    from newsflow.video.engine import FFmpegAdapter, RenderError
    from newsflow.video.tts import local_process_env
    try:
        executable = FFmpegAdapter.executable('ffprobe', ffprobe)
        output = subprocess.run([str(executable), '-v', 'error', '-protocol_whitelist', 'file',
            '-show_entries', 'format=duration:stream=codec_type', '-of', 'json', str(path)],
            shell=False, env=local_process_env(), capture_output=True, timeout=20, check=False)
        if output.returncode or len(output.stdout) > 100000:
            raise ValueError
        data = json.loads(output.stdout)
        if not any(row.get('codec_type') == 'audio' for row in data['streams']):
            raise ValueError
        seconds = float(data['format']['duration'])
        if not math.isfinite(seconds) or not 0 < seconds <= MAX_DURATION_SECONDS:
            raise ValueError
        return seconds
    except (RenderError, OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired):
        raise TranscriptUnavailable('음성 길이를 검증하지 못했습니다. 전사 요청은 보내지 않았습니다.') from None


@contextmanager
def reference_audio(video_id, *, work_dir, youtube_dl_factory=None, duration_probe=audio_duration):
    """Yield (path, duration, mime); temporary media is removed on every exit."""
    if not isinstance(video_id, str) or not _VIDEO_ID.fullmatch(video_id):
        raise ValueError('선택한 영상 정보를 확인하세요.')
    factory = youtube_dl_factory or load_youtube_dl()
    with TemporaryDirectory(prefix='trend-audio-', dir=Path(work_dir)) as temp:
        root = Path(temp)
        opts = {'quiet': True, 'no_warnings': True, 'ignoreconfig': True, 'noplaylist': True,
                'format': 'bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio[ext=mp3]',
                'outtmpl': str(root / '%(id)s.%(ext)s'), 'match_filter': _filter,
                'max_filesize': MAX_AUDIO_BYTES, 'socket_timeout': 20,
                'retries': 0, 'extractor_retries': 0, 'file_access_retries': 0}
        try:
            with factory(opts) as client:
                info = client.extract_info('https://www.youtube.com/watch?v=' + video_id, download=True)
        except Exception as exc:
            if 'HTTP Error 429' in str(exc):
                raise TranscriptRateLimited('유튜브가 음성 요청을 일시 제한했습니다. 잠시 후 다시 시도하세요.') from None
            raise TranscriptUnavailable('선택 영상의 음성을 가져오지 못했습니다.') from None
        if not isinstance(info, dict) or info.get('id') != video_id or _filter(info):
            raise TranscriptUnavailable('선택 영상의 음성과 길이를 확인하세요.')
        extension = info.get('ext')
        if extension not in _FORMATS:
            raise TranscriptUnavailable('지원하지 않는 음성 형식입니다.')
        path = root / (video_id + '.' + extension)
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_AUDIO_BYTES:
            raise TranscriptUnavailable('영상 음성 파일의 크기와 상태를 확인하세요.')
        yield path, duration_probe(path), _FORMATS[extension]
