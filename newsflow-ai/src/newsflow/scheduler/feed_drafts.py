"""Local, unreviewed scheduled-feed drafts. No account or publishing access."""
from copy import deepcopy
from hashlib import sha256

from newsflow.db.models import AppSetting, IntelligenceRun, utcnow
from .content_workflow import PLATFORMS, WorkflowError

KIND = 'sched_feed_draft'


def create_feed_drafts(feeds, batch_id, platforms, *, allow_simulated=False):
    if not isinstance(platforms, list) or not platforms or any(p not in PLATFORMS for p in platforms):
        raise WorkflowError('게시 초안 플랫폼을 확인하세요.')
    platforms = sorted(set(platforms))
    batch = feeds.get(batch_id)
    if batch.options.get('simulation') and allow_simulated is not True:
        raise WorkflowError('모의 이미지는 실제 게시 초안으로 저장할 수 없습니다.')
    items, sources = batch.result['items'], batch.evidence['sources']
    if {x.get('rank') for x in items} != {1, 2, 3} or any(x.get('status') != 'success' for x in items):
        raise WorkflowError('완료된 이미지 세 장을 확인하세요.')
    prepared = []
    for item in sorted(items, key=lambda x: x['rank']):
        source = next((x for x in sources if x.get('rank') == item['rank']), None)
        if not source or not item.get('generation_id'):
            raise WorkflowError('이미지와 뉴스 출처를 확인하세요.')
        # Existing path() verifies the file, hash, containment, batch and rank.
        path = feeds.path(batch_id, item['rank'])
        actual = sha256(path.read_bytes()).hexdigest()
        if actual != item.get('sha256'):
            raise WorkflowError('이미지 파일이 변경됐습니다.')
        binding = {'batch_id': batch_id, 'analysis_id': batch.evidence['analysis_id'],
                   'rank': item['rank'], 'generation_id': item['generation_id'],
                   'sha256': actual, 'source': deepcopy(source), 'content': deepcopy(item['content'])}
        prepared.append(binding)
    ids = []
    with feeds.sessions.begin() as session:
        session.connection().exec_driver_sql('BEGIN IMMEDIATE')
        for payload in prepared:
            for platform in platforms:
                key = f"sched-feed-draft:{batch_id}:{payload['rank']}:{platform}"
                existing = session.get(AppSetting, key)
                if existing:
                    saved = session.get(IntelligenceRun, int(existing.value))
                    if not saved or saved.kind != KIND or saved.evidence != payload:
                        raise WorkflowError('기존 게시 초안과 이미지 연결이 다릅니다.')
                    ids.append(saved.id)
                    continue
                row = IntelligenceRun(kind=KIND, status='review_required', provider='local',
                    options={'platform':platform, 'simulation':bool(batch.options.get('simulation'))},
                    evidence=payload,
                    result={'published':False, 'human_review_required':True},
                    message='로컬 게시 초안 · 내용과 출처 확인 필요', finished_at=utcnow())
                session.add(row)
                session.flush()
                session.add(AppSetting(key=key, value=str(row.id)))
                ids.append(row.id)
    return ids
