"""Idempotent local platform drafts for an existing completed character video."""
from hashlib import sha256
from pathlib import Path
import re
from uuid import UUID

from newsflow.db.models import AppSetting, IntelligenceRun, utcnow
from .content_workflow import PLATFORMS, WorkflowError

KIND = 'sched_char_draft'


def create_character_drafts(sessions, characters, run_id, job_id, platforms):
    try:
        UUID(run_id)
    except (ValueError, TypeError, AttributeError):
        raise WorkflowError('예약 실행 기록을 확인하세요.') from None
    if (not isinstance(job_id, str) or not re.fullmatch(r'[a-f0-9]{32}', job_id)
            or not isinstance(platforms, list) or not platforms
            or any(p not in PLATFORMS for p in platforms)):
        raise WorkflowError('캐릭터 영상과 게시 초안 대상을 확인하세요.')
    job = characters.read(job_id)
    output = job.get('output') or {}
    digest = output.get('sha256')
    folder = Path(characters.folder(job_id)).resolve()
    candidate = folder / 'final.mp4'
    path = candidate.resolve()
    if (job.get('id') != job_id or job.get('state') != 'completed'
            or not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest)
            or candidate.is_symlink() or path.parent != folder or not path.is_file()):
        raise WorkflowError('완성된 캐릭터 영상을 확인하세요.')
    with path.open('rb') as stream:
        hasher = sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b''): hasher.update(block)
    if hasher.hexdigest() != digest:
        raise WorkflowError('캐릭터 영상 파일이 변경됐습니다.')
    title = str((job.get('script') or {}).get('title') or '').strip()
    if not title or len(title) > 200:
        raise WorkflowError('캐릭터 영상의 제목을 확인하세요.')
    evidence = {'run_id':run_id, 'character_job_id':job_id, 'sha256':digest, 'title':title}
    identifiers = []
    with sessions.begin() as session:
        session.connection().exec_driver_sql('BEGIN IMMEDIATE')
        for platform in sorted(set(platforms)):
            key = f'sched-character-draft:{run_id}:{platform}'
            existing = session.get(AppSetting,key)
            if existing:
                try: row = session.get(IntelligenceRun,int(existing.value))
                except (ValueError, TypeError): row = None
                if not row or row.kind != KIND or row.evidence != evidence or row.options.get('platform') != platform:
                    raise WorkflowError('기존 게시 초안과 영상 연결이 다릅니다.')
            else:
                row = IntelligenceRun(kind=KIND,status='draft',provider='local',
                    options={'platform':platform},evidence=evidence,
                    result={'published':False,'human_reviewed':False},
                    message='로컬 게시 초안 · 자동 제작 완료',finished_at=utcnow())
                session.add(row); session.flush(); session.add(AppSetting(key=key,value=str(row.id)))
            identifiers.append(row.id)
    return identifiers
