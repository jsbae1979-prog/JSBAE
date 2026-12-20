"""Move verified trend clips into the existing AI-video composition store.

No voice synthesis or final rendering is started here. The caller must use the
existing authorized video composer after checking the associated draft contract.
"""
import os
from pathlib import Path
import shutil
from uuid import UUID, uuid5

from newsflow.video.ai.clips import probe_clip
from .continuity_frame import _digest


def composition_specs(journal, identifier, plan, *, model, source_dir, clip_store, ffprobe=None):
    source_dir = Path(source_dir)
    if source_dir.is_symlink() or source_dir.is_junction() or not source_dir.is_dir():
        raise ValueError('장면 영상 저장 위치를 확인하세요.')
    try:
        namespace = UUID(identifier)
    except (TypeError, ValueError, AttributeError):
        raise ValueError('영상 작업을 확인하세요.') from None
    specs = []
    for position, direction in enumerate(plan['scenes']):
        scene = journal.read_scene(identifier, plan, position, model=model)
        filename = f'trend-{identifier}-scene-{position:03}.mp4'
        source = source_dir / filename
        if (scene.get('state') != 'downloaded' or scene.get('filename') != filename
                or source.is_symlink() or source.is_junction() or not source.is_file()
                or _digest(source) != scene.get('sha256')):
            raise ValueError('합성할 장면 영상과 기록을 확인하세요.')
        info = probe_clip(source, ffprobe)
        if info['duration'] < direction['seconds'] - .2:
            raise ValueError('합성할 장면 영상의 길이를 확인하세요.')
        identity = f"{position}:{scene['sha256']}"
        name = f'clip-{uuid5(namespace, identity).hex}.mp4'
        target = clip_store.path(name)
        created = False
        try:
            if target.exists() or target.is_symlink():
                if target.is_symlink() or target.is_junction() or not target.is_file() or _digest(target) != scene['sha256']:
                    raise ValueError('기존 합성 영상과 장면 기록이 다릅니다.')
            else:
                with source.open('rb') as reader, target.open('xb') as writer:
                    created = True
                    shutil.copyfileobj(reader, writer, length=1024 * 1024)
                    writer.flush()
                    os.fsync(writer.fileno())
                if _digest(target) != scene['sha256'] or _digest(source) != scene['sha256']:
                    raise ValueError('장면 영상을 복사하는 동안 파일이 변경됐습니다.')
        except (OSError, ValueError):
            if created and target.is_file() and not target.is_symlink() and not target.is_junction():
                target.unlink()
            raise
        specs.append({'material': '', 'clip': name, 'clip_format': info['format'],
                      'sha256': scene['sha256'], 'media': info})
    return specs
