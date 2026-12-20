"""Extract a verified local clip's final frame for a subsequent scene."""
import hashlib
from pathlib import Path
import re
import shutil
import subprocess
from uuid import uuid4

from PIL import Image, UnidentifiedImageError
from newsflow.video.engine import FFmpegAdapter, RenderError
from newsflow.video.tts import local_process_env

_HASH = re.compile(r'[a-f0-9]{64}')
_DEMUX = 'mov,mp4,m4a,3gp,3g2,mj2,matroska,webm'


def _digest(path):
    sha = hashlib.sha256()
    with path.open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            sha.update(block)
    return sha.hexdigest()


def extract_final_frame(clip, expected_sha256, output_dir, *, existing_sha256=None, ffmpeg=None, runner=subprocess.run):
    """Extract exactly one frame without overwriting a prior asset or contacting a provider."""
    clip, output_dir = Path(clip), Path(output_dir)
    if (not _HASH.fullmatch(str(expected_sha256)) or clip.is_symlink() or not clip.is_file()
            or output_dir.is_symlink() or output_dir.is_junction() or not output_dir.is_dir()
            or _digest(clip) != expected_sha256):
        raise ValueError('기존 영상 장면의 파일과 해시를 확인하세요.')
    target = output_dir / ('frame-' + expected_sha256[:32] + '.png')
    if target.exists() or target.is_symlink():
        # Resume only with a previously saved frame receipt; an unrelated file
        # with the same deterministic name must never be trusted or overwritten.
        if (isinstance(existing_sha256, str) and _HASH.fullmatch(existing_sha256)
                and not target.is_symlink() and target.is_file()
                and _digest(target) == existing_sha256):
            return {'filename': target.name, 'sha256': existing_sha256, 'clip_sha256': expected_sha256}
        raise ValueError('기존 장면 프레임을 덮어쓰지 않습니다.')
    if existing_sha256 is not None:
        raise ValueError('기존 장면 프레임을 찾을 수 없습니다.')
    temp = output_dir / ('.frame-' + uuid4().hex + '.png')
    created = False
    try:
        executable = FFmpegAdapter.executable('ffmpeg', ffmpeg)
        result = runner([str(executable), '-nostdin', '-n', '-v', 'error', '-protocol_whitelist', 'file',
                         '-format_whitelist', _DEMUX, '-sseof', '-1', '-i', str(clip.resolve()),
                         '-vf', 'reverse', '-frames:v', '1', '-update', '1', str(temp.resolve())],
                        shell=False, env=local_process_env(), capture_output=True, timeout=40, check=False)
        if result.returncode or temp.is_symlink() or not temp.is_file() or temp.stat().st_size > 25_000_000:
            raise ValueError
        with Image.open(temp) as image:
            if image.format != 'PNG' or not 128 <= image.width <= 4096 or not 128 <= image.height <= 4096:
                raise ValueError
            image.verify()
        if _digest(clip) != expected_sha256:
            raise ValueError
        with target.open('xb') as out, temp.open('rb') as source:
            created = True
            shutil.copyfileobj(source, out)
        return {'filename': target.name, 'sha256': _digest(target), 'clip_sha256': expected_sha256}
    except (OSError, RenderError, subprocess.TimeoutExpired, UnidentifiedImageError, ValueError):
        if created and target.is_file() and not target.is_symlink():
            target.unlink()
        raise ValueError('장면의 마지막 프레임을 확인하지 못했습니다.') from None
    finally:
        if temp.is_file() and not temp.is_symlink():
            temp.unlink()
