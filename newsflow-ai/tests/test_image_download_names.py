import hashlib
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import unquote

from newsflow.creation.download_names import image_stem, video_stem
from newsflow.db.models import IntelligenceRun
from newsflow.gui import character_routes, creation_routes
from newsflow.video.service import VideoCoordinator


def test_caption_snapshot_and_safe_fallback():
    job = dict(direct_video=True, image_draft_id=5, topic='밤하늘 산책', character={'image_caption': '오늘도 행복해?'})
    assert video_stem(None, job) == '오늘도 행복해'
    assert video_stem(None, dict(job, image_draft_id='feed:1:1:design:1')) is None
    assert video_stem(None, dict(job, direct_video=False)) is None
    assert image_stem(None, 5, caption='', topic='밤하늘 산책\n시각 스타일: 그림') == '밤하늘 산책'
    assert image_stem(None, 5, caption='../CON.mp4') == '_CON'
    assert image_stem(None, 5, caption='   ...  ') == '이미지 5'
    assert image_stem(None, 5, caption='첫\r\n번째/밤:*?"<>|\\\u202e') == '첫 번째 밤'
    assert len(image_stem(None, 5, topic='주제' * 600)) == 32


def test_old_image_and_video_download_same_caption_without_changing_preview(app, tmp_path):
    with app.state.sessions.begin() as session:
        row = IntelligenceRun(kind='image_draft', status='saved', provider='openai', options={}, evidence={},
            result={'prompt': '빗속의 강아지\n이미지에 넣을 문구(원문 유지): 비 오면 뭐 어때!\n'
                    '문구를 이미지와 조화롭게 디자인하세요. 읽기 쉬운 한글, 여백과 강조색을 사용하고 글자를 자르지 마세요.'},
            message='저장')
        session.add(row)
        session.flush()
        draft = row.id
    for filename in ('final.mp4', 'scene-1.mp4', 'photo.jpg'):
        (tmp_path / filename).write_bytes(b'example')
    digest = hashlib.sha256(b'example').hexdigest()
    job = dict(direct_video=True, image_draft_id=draft, topic='빗속의 강아지', state='completed',
               output={'sha256': digest}, scenes=[dict(position=1, state='downloaded', sha256=digest)])
    service = Mock(sessions=app.state.sessions)
    service.read.return_value = job
    service.folder.return_value = tmp_path
    service.generation.path.return_value = tmp_path / 'photo.jpg'
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(character=service, image_studio=service)))
    for endpoint, args, ext in [(character_routes.output, ('id',), '.mp4'),
                                (character_routes.clip, ('id', 1), '.mp4'),
                                (creation_routes.image_file, (draft,), '.jpg')]:
        assert 'content-disposition' not in endpoint(req, *args).headers
        header = endpoint(req, *args, download=True).headers['content-disposition']
        assert unquote(header) == "attachment; filename*=utf-8''비 오면 뭐 어때!" + ext
    job['direct_video'] = False
    assert 'character-short.mp4' in character_routes.output(req, 'id', True).headers['content-disposition']


def test_copies_use_caption_keep_receipt_and_never_restore_deleted_copy(app, tmp_path):
    stop = Mock()
    worker = SimpleNamespace(sessions=app.state.sessions, root=tmp_path, outputs=tmp_path, _codex_stop=stop)
    def scan():
        stop.is_set.side_effect = [False, False, True]
        VideoCoordinator._codex_export_loop(worker, tmp_path)
    with sqlite3.connect(tmp_path/'codex-export-receipts.sqlite3') as db:
        db.execute('create table policy (id integer primary key, since integer)')
        db.execute('insert into policy values(1,0)')
    folder = tmp_path / 'character' / ('a' * 32)
    folder.mkdir(parents=True)
    (folder/'jobs.json').write_text(json.dumps(dict(direct_video=True, image_draft_id=5,
        character={'image_caption': '오늘의 선물'}, state='completed')))
    dest = tmp_path / 'NewsFlowAI 영상'
    dest.mkdir()
    (dest/'오늘의 선물.mp4').write_bytes(b'old')
    sha = hashlib.sha256(b'new').hexdigest()
    (folder/'final.mp4').write_bytes(b'new')
    (folder/'review.json').write_text(json.dumps(dict(output=dict(file='final.mp4', sha256=sha))))
    scan()
    copy = dest/'오늘의 선물 (2).mp4'
    assert copy.read_bytes() == b'new'
    assert (dest/'오늘의 선물.mp4').read_bytes() == b'old'
    with sqlite3.connect(tmp_path/'codex-export-receipts.sqlite3') as db:
        assert db.execute('select * from exports').fetchall() == [('character-' + 'a'*32 + '.mp4', sha)]
    copy.unlink()
    scan()
    assert list(dest.iterdir()) == [dest/'오늘의 선물.mp4']
