"""Read a selected video's available Korean captions for reference analysis.

This adapter does not use login cookies or download video or audio. Its caller
must provide permission to use the reference and owns any external AI request.
"""
from html import unescape
import hashlib
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

_VIDEO_ID = re.compile(r'^[A-Za-z0-9_-]{11}$')
_TIMING = re.compile(r'^\d{2}:\d{2}(?::\d{2})?\.\d{3}\s+-->')
_TAGS = re.compile(r'<[^>]*>')
_BUNDLED_NAME = 'yt_dlp-2026.11.23-py3-none-any.whl'
_BUNDLED_SHA256 = 'e9188e0c559905f7ee05acc1ba0b6fb3f310e7565bf6dea5f62b5300e0775e35'


class TranscriptUnavailable(ValueError):
    pass


class TranscriptRateLimited(TranscriptUnavailable):
    """YouTube refused a caption request temporarily; do not retry automatically."""


class TranscriptNotPresent(TranscriptUnavailable):
    """The extractor confirmed that the selected video has no supported captions."""


class FallbackTranscriptSource:
    """Optionally transcribe audio only when captions are confirmed absent.

    Both sources are injected. The caller must reserve and authorize any paid
    fallback before calling this adapter. Never use it to bypass a rate limit.
    """
    def __init__(self, captions, audio_transcript):
        self.captions = captions
        self.audio_transcript = audio_transcript

    def fetch(self, video_id):
        try:
            return self.captions.fetch(video_id)
        except TranscriptNotPresent:
            result = self.audio_transcript.fetch(video_id)
            if not isinstance(result, dict) or result.get('video_id') != video_id:
                raise TranscriptUnavailable('음성과 선택한 영상이 일치하지 않습니다.')
            text = result.get('text')
            if not isinstance(text, str) or not text.strip() or len(text) > 20000:
                raise TranscriptUnavailable('음성에서 분석할 대본을 얻지 못했습니다.')
            return result


class KoreanCaptionSource:
    """Injectable caption source; work_dir should be an app-owned temporary folder."""
    def __init__(self, work_dir, *, youtube_dl_factory=None):
        self.work_dir = Path(work_dir)
        self.youtube_dl_factory = youtube_dl_factory

    def fetch(self, video_id):
        return fetch_korean_captions(video_id, work_dir=self.work_dir,
                                     youtube_dl_factory=self.youtube_dl_factory)


def load_youtube_dl():
    try:
        from yt_dlp import YoutubeDL
    except ImportError:
        bundle = Path(__file__).parent / 'vendor' / _BUNDLED_NAME
        try:
            if bundle.is_symlink() or hashlib.sha256(bundle.read_bytes()).hexdigest() != _BUNDLED_SHA256:
                raise ValueError
            sys.path.append(str(bundle))
            from yt_dlp import YoutubeDL
        except (OSError, ValueError, ImportError):
            raise TranscriptUnavailable('영상 음성·자막 도구가 설치되어 있지 않습니다.') from None
    return YoutubeDL


def parse_vtt(text):
    """Remove VTT markup and consecutive duplicated roll-up caption lines."""
    if not isinstance(text, str) or len(text) > 500_000 or not text.lstrip('\ufeff').startswith('WEBVTT'):
        raise TranscriptUnavailable('영상 자막 형식을 확인하세요.')
    result = []
    in_cue = False
    for raw in text.splitlines()[1:]:
        line = raw.strip()
        if not line:
            in_cue = False
            continue
        if _TIMING.match(line):
            in_cue = True
            continue
        if not in_cue:
            continue
        value = ' '.join(unescape(_TAGS.sub('', line)).split())
        if value and (not result or value != result[-1]):
            result.append(value)
    transcript = ' '.join(result)
    if not transcript or len(transcript) > 20_000:
        raise TranscriptUnavailable('분석할 수 있는 자막이 없습니다.')
    return transcript


def fetch_korean_captions(video_id, *, work_dir, youtube_dl_factory=None):
    """Return bounded transcript and provenance, or an explicit unavailable error."""
    if not isinstance(video_id, str) or not _VIDEO_ID.fullmatch(video_id):
        raise ValueError('선택한 영상 정보를 확인하세요.')
    if youtube_dl_factory is None:
        youtube_dl_factory = load_youtube_dl()
    with TemporaryDirectory(prefix='trend-caption-', dir=Path(work_dir)) as temp:
        root = Path(temp)
        options = {'quiet': True, 'no_warnings': True, 'ignoreconfig': True,
                   'skip_download': True, 'writesubtitles': True, 'writeautomaticsub': True,
                   'subtitleslangs': ['ko', 'en'], 'subtitlesformat': 'vtt',
                   'outtmpl': str(root / '%(id)s.%(ext)s'), 'noplaylist': True,
                   'socket_timeout': 15, 'retries': 0, 'extractor_retries': 0,
                   'file_access_retries': 0}
        try:
            with youtube_dl_factory(options) as client:
                info = client.extract_info('https://www.youtube.com/watch?v=' + video_id, download=True)
        except Exception as exc:
            # yt-dlp wraps HTTP exceptions. Inspect only the fixed status marker;
            # never show its raw message, which can contain URLs or request data.
            if 'HTTP Error 429' in str(exc):
                raise TranscriptRateLimited('유튜브가 자막 요청을 일시 제한했습니다. 잠시 후 다시 시도하세요.') from None
            raise TranscriptUnavailable('선택 영상의 자막을 가져오지 못했습니다.') from None
        if not isinstance(info, dict) or info.get('id') != video_id:
            raise TranscriptUnavailable('선택한 영상의 자막인지 확인할 수 없습니다.')
        language = next((lang for lang in ('ko', 'en')
                         if (root / (video_id + '.' + lang + '.vtt')).is_file()), None)
        if language is None:
            tracks = (info.get('subtitles') or {}, info.get('automatic_captions') or {})
            if any(isinstance(track, dict) and any(lang in track for lang in ('ko', 'en')) for track in tracks):
                raise TranscriptUnavailable('자막은 있지만 가져오지 못했습니다. 잠시 후 다시 확인하세요.')
            raise TranscriptNotPresent('선택 영상의 한국어 또는 영어 자막이 없습니다.')
        path = root / (video_id + '.' + language + '.vtt')
        if path.is_symlink() or path.stat().st_size > 500_000:
            raise TranscriptUnavailable('선택 영상의 자막 파일을 확인하세요.')
        try:
            transcript = parse_vtt(path.read_text(encoding='utf-8-sig'))
        except (OSError, UnicodeError):
            raise TranscriptUnavailable('영상 자막을 읽지 못했습니다.') from None
        manual = isinstance(info.get('subtitles'), dict) and language in info['subtitles']
        return {'video_id': video_id, 'text': transcript, 'language': language,
                'source': 'provided_captions' if manual else 'automatic_captions'}
