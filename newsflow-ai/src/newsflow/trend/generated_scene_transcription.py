"""One scoped generated-scene transcription; dependencies own authorization and ledger.

There is no implicit retry, credential discovery, or provider switch. The ledger
must persist an immutable run/scene/asset binding before any request is sent.
"""
import hashlib
import re
from pathlib import Path
from uuid import uuid4

from newsflow.trend.speech_transcription import default_transport

MAX_BYTES = 24_000_000
MODEL = 'gpt-transcribe'


class GeneratedTranscriptionError(ValueError):
    pass


def transcribe_scene(path, *, run_id, position, expected_sha256, seconds, request_id,
                     authorized, ledger, key_store, transport=default_transport):
    if (authorized is not True or not re.fullmatch(r'[a-f0-9]{32}', str(run_id))
            or not re.fullmatch(r'[a-f0-9]{32}', str(request_id))
            or not re.fullmatch(r'[a-f0-9]{64}', str(expected_sha256))
            or type(position) is not int or not 0 <= position < 8
            or type(seconds) not in (float, int) or not 0 < seconds <= 60):
        raise GeneratedTranscriptionError('생성 장면 전사 범위를 확인하세요.')
    path = Path(path)
    try:
        if path.is_symlink() or path.is_junction() or not path.is_file():
            raise ValueError
        before = path.stat()
        if not 0 < before.st_size <= MAX_BYTES:
            raise ValueError
        data = path.read_bytes()
        after = path.stat()
        if (before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns
                or hashlib.sha256(data).hexdigest() != expected_sha256):
            raise ValueError
    except (OSError, ValueError):
        raise GeneratedTranscriptionError('생성 장면 음성 파일을 확인하세요. 요청은 보내지 않았습니다.') from None
    binding = {'run_id': run_id, 'position': position, 'sha256': expected_sha256,
               'seconds': seconds, 'model': MODEL}
    lookup = getattr(ledger, 'lookup', None)
    if callable(lookup):
        previous = lookup(request_id=request_id, binding=binding)
        if previous is not None:
            return {'position': position, 'asset_sha256': expected_sha256, 'text': previous}
    reservation = ledger.reserve(request_id=request_id, binding=binding)
    try:
        key = key_store.key()
    except Exception:
        ledger.finish(reservation, status='not_sent', text=None, binding=binding)
        raise GeneratedTranscriptionError('음성 전사 키를 확인하세요. 요청은 보내지 않았습니다.') from None
    boundary = 'newsflow-' + uuid4().hex
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\n{MODEL}\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="scene.m4a"\r\n'
            'Content-Type: audio/mp4\r\n\r\n').encode('ascii') + data + f'\r\n--{boundary}--\r\n'.encode('ascii')
    try:
        response = transport(body, 'multipart/form-data; boundary=' + boundary, key)
        text = response.get('text') if isinstance(response, dict) else None
        if not isinstance(text, str) or len(text) > 20000:
            raise ValueError
    except Exception:
        ledger.finish(reservation, status='unknown', text=None, binding=binding)
        raise GeneratedTranscriptionError('장면 전사 결과를 확인하지 못했습니다. 자동 재요청하지 않습니다.') from None
    ledger.finish(reservation, status='success', text=text.strip(), binding=binding)
    return {'position': position, 'asset_sha256': expected_sha256, 'text': text.strip()}
