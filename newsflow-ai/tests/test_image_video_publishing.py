from hashlib import sha256
from types import SimpleNamespace

import pytest

from newsflow.gui import studio_v3
from newsflow.meta.contracts import MetaError
from newsflow.meta.media import resolve_content
from newsflow.publishing.posting_copy import platforms_for, source_for


@pytest.mark.parametrize('finished', [False, True])
def test_image_video_publishing_resolves_previewed_mp4(app, tmp_path, monkeypatch, finished):
    key = 'a' * 32
    project_id = 'character:' + key
    data = b'\x00\x00\x00\x10ftypisom00000000'
    checksum = sha256(data).hexdigest()
    filename = 'final.mp4' if finished else 'scene-1-t2.mp4'
    folder = app.state.config.data_dir / 'character' / key
    folder.mkdir(parents=True, exist_ok=True)
    (folder / filename).write_bytes(data)
    project = dict(id=project_id, kind='image_video', title='비 오는 거리', technicalStatus='completed',
                   mediaUrl=f'/character/{key}/' + ('file' if finished else 'clips/1'))
    job = dict(state='completed' if finished else 'clips_review', output={'sha256':checksum} if finished else None,
               scenes=[dict(position=1, file=filename, state='downloaded', sha256=checksum)])
    monkeypatch.setattr(studio_v3, 'workspace_view', lambda *a, **k: {'projects':[project]})
    monkeypatch.setattr(app.state, 'character', SimpleNamespace(read=lambda k:job, folder=lambda k:folder))
    source = source_for(app.state, project_id)
    assert source['kind'] == 'image_video' and source['content']['output_sha256'] == checksum
    assert set(platforms_for(source)) == {'youtube', 'instagram', 'tiktok', 'facebook'}
    assert resolve_content(app.state, project_id) == dict(path=folder/filename, sha256=checksum, kind='video')
    (folder / filename).write_bytes(data + b'X')
    with pytest.raises(MetaError):
        resolve_content(app.state, project_id)
