"""Single-attempt OpenAI speech transcription; caller supplies the scoped key and ledger."""
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from .reference_audio import MAX_AUDIO_BYTES, MAX_DURATION_SECONDS

MODEL = 'gpt-transcribe'
URL = 'https://api.openai.com/v1/audio/transcriptions'
MIME_EXT = {'audio/mp4': 'm4a', 'audio/webm': 'webm', 'audio/mpeg': 'mp3'}


class TranscriptionError(ValueError):
    def __init__(self, message, *, reason='unknown'):
        super().__init__(message)
        self.reason = reason


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def default_transport(body, content_type, key):
    request = Request(URL, data=body, method='POST', headers={
        'Authorization': 'Bearer ' + key, 'Content-Type': content_type, 'Accept': 'application/json'})
    try:
        with build_opener(_NoRedirect()).open(request, timeout=120) as response:
            raw = response.read(1_000_001)
        if len(raw) > 1_000_000:
            raise ValueError
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError
        return result
    except HTTPError as exc:
        reason = ('authentication' if exc.code in (401, 403) else
                  'rate_limit' if exc.code == 429 else
                  'request' if 400 <= exc.code < 500 else 'service')
        raise TranscriptionError('음성 전사 서비스 응답을 확인하세요.', reason=reason) from None
    except (URLError, OSError, TimeoutError):
        raise TranscriptionError('음성 전사 연결 결과를 확인하지 못했습니다.', reason='connection') from None
    except (ValueError, UnicodeError):
        raise TranscriptionError('음성 전사 응답 형식을 확인하지 못했습니다.', reason='response') from None


def transcribe_audio(path, *, mime, video_id, request_id, duration, authorized, limit, ledger, key_store,
                     transport=default_transport):
    """Reserve once, send once, persist success or uncertain status through ledger."""
    if authorized is not True or not re.fullmatch(r'[A-Za-z0-9_-]{11}', str(video_id)):
        raise TranscriptionError('선택 영상과 음성 전사 설정을 확인하세요.')
    if not re.fullmatch(r'[a-f0-9]{32}', str(request_id)) or mime not in MIME_EXT:
        raise TranscriptionError('음성 전사 요청을 확인하세요.')
    try:
        seconds = Decimal(str(duration))
        maximum = Decimal(str(limit))
        if (not seconds.is_finite() or not 0 < seconds <= MAX_DURATION_SECONDS
                or not maximum.is_finite() or maximum <= 0):
            raise ValueError
        path = Path(path)
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_AUDIO_BYTES:
            raise ValueError
        data = path.read_bytes()
        if not 0 < len(data) <= MAX_AUDIO_BYTES:
            raise ValueError
    except (OSError, InvalidOperation, TypeError, ValueError):
        raise TranscriptionError('음성 파일이나 영상 길이를 확인하세요.') from None
    boundary = 'newsflow-' + uuid4().hex
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\n{MODEL}\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="reference.{MIME_EXT[mime]}"\r\n'
            f'Content-Type: {mime}\r\n\r\n').encode('ascii') + data + f'\r\n--{boundary}--\r\n'.encode('ascii')
    reservation = ledger.reserve(request_id=request_id, video_id=video_id, seconds=seconds,
                                 model=MODEL, max_cost_usd=maximum, key_store=key_store)
    try:
        key = key_store.key()
    except Exception:
        ledger.finish(reservation, status='not_sent', result=None, video_id=video_id, text=None)
        raise TranscriptionError('음성 전사 키를 확인하세요. 요청은 전송하지 않았습니다.') from None
    try:
        result = transport(body, 'multipart/form-data; boundary=' + boundary, key)
        text = result.get('text') if isinstance(result, dict) else None
        if isinstance(text, str) and not text.strip():
            raise TranscriptionError('음성에서 분석할 문장을 얻지 못했습니다.', reason='empty_text')
        if not isinstance(text, str) or len(text) > 20000:
            raise TranscriptionError('음성 전사 응답 형식을 확인하세요.', reason='response')
    except Exception as exc:
        reason = exc.reason if isinstance(exc, TranscriptionError) else 'unknown'
        ledger.finish(reservation, status='unknown', result={'failure_reason': reason}, video_id=video_id, text=None)
        raise TranscriptionError('음성 전사 결과를 확인하지 못했습니다. 자동 재전송하지 않습니다.', reason=reason) from None
    try:
        ledger.finish(reservation, status='success', result=result, video_id=video_id, text=text.strip())
    except Exception:
        raise TranscriptionError('음성 전사 기록을 확인하지 못했습니다. 자동 재전송하지 않습니다.') from None
    return {'video_id': video_id, 'text': text.strip(), 'source': 'audio_transcription'}
