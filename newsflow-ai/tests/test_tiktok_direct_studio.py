from hashlib import sha256
from types import SimpleNamespace

import pytest
from newsflow.db.models import Base
from newsflow.db.session import make_engine, session_factory
from newsflow.publishing.media import FakeMediaInspector
from newsflow.publishing.platforms import TikTokPublisher
from newsflow.publishing.service import PublishingError
from newsflow.publishing.tiktok_direct import TikTokDirect
from test_social_platforms import Transport


@pytest.fixture
def studio(tmp_path,monkeypatch):
    engine=make_engine(tmp_path/"studio.db")
    Base.metadata.create_all(engine)
    service=TikTokDirect(SimpleNamespace(sessions=session_factory(engine)),FakeMediaInspector())
    path=tmp_path/"video.mp4"
    path.write_bytes(b"test file data")
    asset={"path":path,"sha256":sha256(path.read_bytes()).hexdigest(),"kind":"video"}
    transport=Transport("tiktok")
    transport.creator["creator_username"]="demo"
    monkeypatch.setattr(service,"client",lambda account: (TikTokPublisher(transport),"owner-"+str(account)))
    monkeypatch.setattr(service,"media",lambda project: asset)
    args=("news:27",3,asset["sha256"],"제목 #영상",{"privacy":"SELF_ONLY","music_consent":True},False)
    yield service,transport,args
    engine.dispose()


def test_direct_post_tracks_processing_and_reopen_without_duplicate(studio):
    service,wire,args=studio
    wire.waiting=True
    assert service.creator(args[0],3)["choices"]==["SELF_ONLY"]
    first=service.post(*args)
    assert first["state"]=="processing" and first["checkable"]
    assert service.post(*args)["id"]==first["id"]
    assert sum("video/init/" in call[1] for call in wire.calls)==1
    service.recover()
    wire.waiting=False
    result=service.check(args[0],first["id"])
    assert result["state"]=="published" and result["url"] is None
    assert service.jobs(args[0])==[result]
    with pytest.raises(PublishingError):
        service.check("news:99",first["id"])


def test_upload_uncertainty_preserves_reference_and_never_reposts(studio):
    service,wire,args=studio
    wire.fail_at=3
    result=service.post(*args)
    assert result["state"]=="unknown" and result["checkable"]
    n=len(wire.calls)
    assert service.post(*args)["id"]==result["id"] and len(wire.calls)==n


def test_constraints_are_checked_before_any_upload(studio):
    service,wire,args=studio
    invalid=list(args)
    invalid[4]={"privacy":"PUBLIC_TO_EVERYONE","music_consent":True}
    assert service.post(*invalid)["state"]=="failed"
    assert all("video/init/" not in c[1] for c in wire.calls)
    invalid[2]="0"*64
    with pytest.raises(PublishingError):
        service.post(*invalid)
