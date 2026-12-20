"""Local Studio commands. Status and media reads never start generation."""
from __future__ import annotations

import json
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import ValidationError

from newsflow.character.schema import CharacterError
from newsflow.character.studio_projects import StudioError

router = APIRouter(prefix="/api/character-studio")


def fields(payload):
    data = json.loads(payload)
    if not isinstance(data,dict):
        raise ValueError
    return data


def problem(error):
    if isinstance(error, (StudioError,CharacterError)):
        return HTTPException(409,str(error))
    return HTTPException(422,"입력한 줄거리·배역·모델 또는 저장된 설정을 확인하세요.")


def suggestion_limit(state):
    if not getattr(state,"sessions",None):
        return None
    try:
        from newsflow.intelligence.api_settings import read_api_settings, APIBudgetService, _prices
        from newsflow.intelligence.api_providers import MAX_REQUEST_BYTES
        config = read_api_settings(state.sessions, "claude_api")
        bound = APIBudgetService._cost(dict(prompt_tokens=MAX_REQUEST_BYTES, completion_tokens=400,
                                             search_calls=0), _prices(config))
        return str(bound) if bound > 0 else None
    except (ValueError, TypeError, LookupError, AttributeError, ArithmeticError):
        return None


@router.get("")
def home(request: Request):
    from newsflow.character.studio_film import capabilities
    studio = request.app.state.character_studio
    try:
        registry = studio.runtime.registry
        characters = [{"id":c["id"], "name":c["name_ko"], "preview_url":c["url"], "revision":c["revision"]}
                      for c in registry.list()]
        return {"library":characters, "models":capabilities(), "projects":studio.listing(),
                "cast_groups":registry.series_groups({c["id"] for c in characters}),
                "series_styles":registry.series_styles(),
                "csrfToken":request.state.csrf, "suggestion_limit_usd":suggestion_limit(request.app.state)}
    except (ValueError,OSError) as exc:
        raise problem(exc) from None


@router.post("/projects",status_code=201)
def create(request: Request, payload: str = Form(max_length=48000)):
    try:
        return request.app.state.character_studio.create(fields(payload))
    except (ValueError,ValidationError,OSError) as exc:
        raise problem(exc) from None


@router.get("/projects/{identifier}")
def project(request: Request,identifier: str):
    try:
        return request.app.state.character_studio.view(identifier)
    except (OSError, ValueError):
        raise HTTPException(404,"작품을 찾을 수 없습니다.") from None


@router.post("/projects/{identifier}/{action}")
def command(request: Request, identifier: str, action: str, payload: str = Form(max_length=48000)):
    try:
        if action not in {"save-edit","save-captions"} and len(payload)>4000:
            raise ValueError
        return request.app.state.character_studio.command(identifier,action,fields(payload))
    except (ValueError,OSError) as exc:
        raise problem(exc) from None


@router.get("/projects/{identifier}/assets/{filename}")
def media(request: Request,identifier: str, filename: str):
    try:
        path = request.app.state.character_studio.media(identifier,filename)
        if not path.is_file():
            raise ValueError
        if path.suffix == ".jpg":
            return FileResponse(path,media_type="image/jpeg",headers={"X-Content-Type-Options":"nosniff"})
        mime = {".srt":"application/x-subrip",".ass":"text/plain",".json":"application/json"}
        if path.suffix in mime:
            return FileResponse(path, media_type=mime[path.suffix], filename=filename)
        return FileResponse(path, media_type="video/mp4")
    except (ValueError,OSError):
        raise HTTPException(404,"저장된 영상을 찾을 수 없습니다.") from None
