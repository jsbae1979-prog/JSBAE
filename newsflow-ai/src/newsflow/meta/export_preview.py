"""Keep a small local poster for a published export even when its source file is moved."""
from base64 import b64encode
from hashlib import file_digest
from pathlib import Path
import re
from sqlalchemy.dialects.sqlite import insert
from newsflow.db.models import AppSetting
from newsflow.video.thumbnails import thumbnail


def preview_key(owner, digest):
    return 'meta.export-poster:' + owner + ':' + digest


def retain_preview(sessions, owner, media, ffmpeg=None):
    path = Path(media['path'])
    digest = media['sha256']
    if media['kind'] != 'video' or not re.fullmatch(r'[0-9a-f]{64}', digest):
        return False
    key = preview_key(owner, digest)
    with sessions() as db:
        if db.get(AppSetting, key):
            return True
    if not path.is_file() or any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)):
        return False
    with path.open('rb') as stream:
        if file_digest(stream, 'sha256').hexdigest() != digest:
            return False
    original = path.stat()
    image = thumbnail(path, ffmpeg)
    current = path.stat()
    if (current.st_ino, current.st_size, current.st_mtime_ns) != (original.st_ino, original.st_size, original.st_mtime_ns):
        return False
    with sessions.begin() as db:
        db.execute(insert(AppSetting).values(key=key, value=b64encode(image).decode('ascii')).on_conflict_do_nothing(index_elements=['key']))
    return True
