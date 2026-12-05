"""Create a local camera-motion clip from an existing image; no provider calls."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import subprocess
from uuid import uuid4

from sqlalchemy import select
from newsflow.db.models import IntelligenceRun, utcnow
from newsflow.publishing.service import PublishingError
from newsflow.video.engine import FFmpegAdapter


class ImageMotion:
    def __init__(self, studio, data_dir, ffmpeg=None):
        self.studio, self.sessions = studio, studio.sessions
        self.root = Path(data_dir) / 'image-motion'
        self.ffmpeg = ffmpeg

    def _folder(self):
        if self.root.is_symlink() or self.root.is_junction():
            raise PublishingError('영상 저장 위치를 확인하세요.')
        self.root.mkdir(parents=True, exist_ok=True)
        return self.root

    def create(self, draft_id, *, reviewed=False):
        if reviewed is not True:
            raise PublishingError('이미지 내용과 사용 권한을 확인하세요.')
        output = self.studio.output(draft_id)
        if not output or output.status != 'success':
            raise PublishingError('완료된 이미지를 선택하세요.')
        source = self.studio.generation.path(output.id)
        self.studio.images.safe(source, self.studio.generation.outputs)
        return self.create_source(source, {'draft_id': draft_id}, {'source_image_run_id': output.id})

    def create_source(self, source, identity, evidence):
        binary = FFmpegAdapter.executable('ffmpeg', self.ffmpeg)
        root = self._folder()
        name = uuid4().hex + '.mp4'
        dest = root / name
        with self.sessions.begin() as session:
            row = IntelligenceRun(kind='image_motion', status='running', provider='local',
                options={**identity, 'effect': 'slow_zoom', 'duration': 5},
                evidence=evidence, result={}, message='카메라 움직임 영상 제작 중')
            session.add(row); session.flush(); run_id = row.id
        try:
            flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
            subprocess.run([str(binary), '-hide_banner', '-loglevel', 'error', '-nostdin',
                '-loop', '1', '-i', str(source), '-vf',
                "scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2:black,"
                "zoompan=z='min(max(zoom,pzoom)+0.0008,1.10)':"
                "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s=720x1280:fps=24,format=yuv420p",
                '-t', '5', '-an', '-c:v', 'libx264', '-preset', 'veryfast', '-movflags', '+faststart',
                '-n', str(dest)], check=True, timeout=120, capture_output=True, creationflags=flags)
            if dest.is_symlink() or not dest.is_file() or dest.stat().st_size == 0:
                raise ValueError('output missing')
            digest = hashlib.sha256(dest.read_bytes()).hexdigest()
            with self.sessions.begin() as session:
                row = session.get(IntelligenceRun, run_id)
                row.status, row.finished_at = 'success', utcnow()
                row.result, row.message = {'file': name, 'sha256': digest}, '카메라 움직임 영상 생성 완료'
            return run_id
        except Exception:
            if dest.is_file() and not dest.is_symlink():
                dest.unlink()
            with self.sessions.begin() as session:
                row = session.get(IntelligenceRun, run_id)
                row.status, row.finished_at, row.message = 'failed', utcnow(), '영상 생성 실패'
            raise PublishingError('영상을 만들지 못했습니다. FFmpeg와 이미지 상태를 확인하세요.') from None

    def path(self, run_id):
        with self.sessions() as session:
            row = session.get(IntelligenceRun, run_id)
            if not row or row.kind != 'image_motion' or row.status != 'success':
                raise PublishingError('완료된 영상을 찾을 수 없습니다.')
            name, expected = row.result.get('file', ''), row.result.get('sha256', '')
        if len(name) != 36 or not name.endswith('.mp4') or any(c not in '0123456789abcdef' for c in name[:-4]):
            raise PublishingError('영상 파일을 확인하세요.')
        path = self._folder() / name
        if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise PublishingError('영상 파일이 변경됐습니다.')
        return path

    def latest(self, draft_id):
        return self.latest_source({'draft_id': draft_id})

    def latest_source(self, identity):
        with self.sessions() as session:
            rows = session.scalars(select(IntelligenceRun).where(IntelligenceRun.kind == 'image_motion',
                IntelligenceRun.status == 'success').order_by(IntelligenceRun.id.desc()))
            for row in rows:
                if all(row.options.get(k) == v for k,v in identity.items()):
                    return row.id
        return None
