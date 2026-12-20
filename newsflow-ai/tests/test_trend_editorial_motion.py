from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from newsflow.db.models import Base
from newsflow.trend.editorial_motion import confirm, reviewed


def test_local_editor_does_not_replace_model_verdict():
    from uuid import uuid4
    engine=create_engine('sqlite://')
    Base.metadata.create_all(engine)
    job=SimpleNamespace(id=uuid4().hex,status='interrupted',revision=5)
    audit={'file':'a'*64,'plan':'b'*64,'prior':'c'*64,'verdict':{'result':'repair','observation':'흐름이 보이지 않음'}}
    clip={'position':2,'attempt':1,'seconds':8,'audit':audit}
    with Session(engine) as session:
        with pytest.raises(ValueError):
            confirm(session,job,clip,'codex',9,'다시 확인한 컵 아래 물줄기')
        confirm(session,job,clip,'codex',4.75,'컵 측면의 이쑤시개에서 테이블까지 물줄기가 이어집니다.')
        session.flush()
        assert job.status=='dispatching'
        assert reviewed(session,job.id,1,1,audit)
        assert not reviewed(session,job.id,1,1,{**audit,'file':'0'*64})
        assert not reviewed(session,job.id,1,0,audit)
        assert audit['verdict']['result']=='repair'


def test_editorial_opening_crop_preserves_source_and_binds_displayed_file(tmp_path):
    from hashlib import sha256
    from io import BytesIO
    from types import SimpleNamespace
    from PIL import Image
    from newsflow.trend.editorial_opening import crop
    raw=tmp_path/'image.png'
    Image.new('RGB',(864,1536),(10,15,20)).save(raw)
    digest=sha256(raw.read_bytes()).hexdigest()
    image={'asset':'studio-'+digest+'.png','sha256':digest}
    studio=SimpleNamespace(asset=lambda name:raw)
    data=crop(studio,image)
    with Image.open(BytesIO(data)) as result:
        assert result.width*16==result.height*9 and result.height<1536
    assert sha256(raw.read_bytes()).hexdigest()==digest
    with pytest.raises(ValueError):
        crop(studio,dict(image,sha256='0'*64))
    with pytest.raises(ValueError):
        crop(studio,image,'other')
