"""Local authenticated Publishing Studio controls for image-derived MP4s."""
import json
import re

from fastapi import APIRouter, Form, HTTPException, Request
from pydantic import ValidationError
from newsflow.publishing.service import PublishingError
from newsflow.meta.contracts import MetaError

router=APIRouter(prefix='/api/studio/image-video-posts')

def service(request):
    svc=getattr(request.app.state,'image_video_delivery',None)
    if svc is None:
        raise HTTPException(409,'현재 실행 환경에서 이미지 영상 게시 연결을 사용할 수 없습니다.')
    return svc

@router.get('')
def info(request: Request, project: str, history_only: bool=False):
    if not re.fullmatch(r'character(?:-studio)?:[a-f0-9]{32}',project):
        raise HTTPException(422,'게시할 완성 영상을 선택하세요.')
    svc=service(request)
    result={'jobs':svc.jobs(project)}
    if not history_only:
        try:
            result.update(sha=svc.media(project)['sha256'],accounts=svc.accounts(show_expired=True))
        except (PublishingError,MetaError) as error:
            raise HTTPException(422,str(error)) from None
    return result

@router.post('')
def submit(request: Request,project: str=Form(max_length=64),sha: str=Form(pattern=r'^[0-9a-f]{64}$'),
           platform: str=Form(max_length=12),account: str=Form(max_length=64),metadata: str=Form(max_length=8192),
           due: str=Form('',max_length=20),audience: str=Form('',max_length=4),privacy: str=Form('',max_length=12),
           consent: bool=Form(False)):
    try:
        svc=service(request)
        key=svc.approve(project,sha,platform,account,json.loads(metadata),due,audience,privacy,consent)
        return {'id':key,'jobs':svc.jobs(project)}
    except (ValueError,ValidationError):
        raise HTTPException(422,'제목·설명·해시태그와 예약 시간을 확인하세요.') from None
    except (PublishingError,MetaError) as error:
        raise HTTPException(422,str(error)) from None

@router.post('/{identifier}/cancel')
def cancel(request: Request,identifier: int):
    if not service(request).change(identifier,'queued','cancelled','게시 요청 취소'):
        raise HTTPException(409,'이미 처리 중이거나 취소된 요청입니다.')
    return {'cancelled':True}

