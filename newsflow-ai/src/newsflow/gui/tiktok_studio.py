"""Authenticated studio actions for a single chosen creator and post."""
import json
from fastapi import APIRouter, Form, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from newsflow.oauth.tiktok_protocol import TikTokError
from newsflow.publishing.service import PublishingError
from .tiktok_routes import SecretSafeRoute

router = APIRouter(prefix="/api/studio/tiktok", route_class=SecretSafeRoute)


class PostOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    privacy: str
    music_consent: bool
    allow_comment: bool = False
    allow_duet: bool = False
    allow_stitch: bool = False
    branded: bool = False
    own_brand: bool = False
    brand_consent: bool = False


def run(request, operation):
    state = request.app.state
    if not getattr(state, "tiktok_direct", None):
        raise HTTPException(403, "이 실행 환경에서는 TikTok 연결을 사용할 수 없습니다.")
    try:
        return operation(state)
    except (TikTokError, PublishingError) as error:
        raise HTTPException(422, str(error)) from None
    except Exception:
        raise HTTPException(422, "요청을 완료하지 못했습니다. 계정과 해당 영상의 게시 기록을 확인하세요.") from None


@router.get("/status")
def status(request: Request, project: str = ""):
    def get(state):
        data = state.tiktok.status()
        return {"configured":data["client"]["configured"], "accounts":data["accounts"], "pending":data["pending"],
                "redirect":data["redirect"], "jobs":state.tiktok_direct.jobs(project) if project else []}
    return run(request, get)


@router.post("/client")
def client(request: Request, client_key: str = Form(max_length=128), client_secret: str = Form(max_length=256)):
    def save(state):
        state.tiktok.save_client(json.dumps({"client_key":client_key.strip(),"client_secret":client_secret.strip(),"port":0}))
        return {"saved":True}
    return run(request, save)


@router.post("/connect")
def connect(request: Request, consent: bool = Form(False), account: int | None = Form(None, ge=1)):
    return run(request, lambda s: {"account":s.tiktok.begin(consent=consent, account_id=account)})


@router.post("/creator")
def creator(request: Request, project: str = Form(max_length=100), account: int = Form(ge=1)):
    return run(request, lambda s:s.tiktok_direct.creator(project,account))


@router.post("/post")
def post(request: Request, project: str = Form(max_length=100), account: int = Form(ge=1),
         sha: str = Form(pattern=r"^[a-f0-9]{64}$"), caption: str = Form(max_length=2200),
         options: str = Form(max_length=2048), consent: bool = Form(False), ai: bool = Form(False)):
    if not consent:
        raise HTTPException(422,"선택한 계정에 영상 게시를 승인해 주세요.")
    try:
        parsed = PostOptions.model_validate_json(options)
    except ValueError:
        raise HTTPException(422,"TikTok 게시 설정을 확인하세요.") from None
    return run(request, lambda s:s.tiktok_direct.post(project,account,sha,caption,parsed.model_dump(),ai))


@router.post("/check")
def check(request: Request, project: str = Form(max_length=100), job: int = Form(ge=1)):
    return run(request, lambda s:s.tiktok_direct.check(project,job))
