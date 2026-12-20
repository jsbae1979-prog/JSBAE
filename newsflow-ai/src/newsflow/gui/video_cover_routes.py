"""Authenticated local thumbnails. GET never initiates rendering."""
import re

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse

from newsflow.character.registry import safe_path
from newsflow.character import studio_covers
from newsflow.character.studio_covers import COVER
from newsflow.studio.video_covers import Movie
from newsflow.db.models import WorkspaceRemoval
from newsflow.publishing.service import PublishingError
from newsflow.studio.video_covers import character, news_movie, update

router = APIRouter(prefix="/api/studio/video-covers")


def _resolve(request, key):
    state = request.app.state
    if not re.fullmatch(r"news-[1-9][0-9]{0,17}|(?:character|studio)-[0-9a-f]{32}", key):
        raise HTTPException(404)
    kind, identifier = key.split("-")
    try:
        if kind == "studio":
            kind = "character-studio"
        with state.sessions() as db:
            if db.get(WorkspaceRemoval, f"library:{kind}:{identifier}"):
                raise HTTPException(404)
        if kind == "character-studio":
            from newsflow.studio.character_library import committed_movie
            service = state.character_studio
            project, name = committed_movie(service, identifier)
            folder = service.folder(identifier)
            version = studio_covers.version(project)
            if not version:
                raise HTTPException(404)
            return Movie(key, folder / name, folder, version), service
        if kind == "news":
            return news_movie(state.video, identifier), state.video.engine
        service = state.character
        return character(service.folder(identifier), service.read(identifier)), service
    except (PublishingError, ValueError, KeyError, TypeError, OSError):
        raise HTTPException(404, "저장된 영상을 찾을 수 없습니다.") from None


def _view(request, movie, info):
    result = dict(version=movie.version, csrfToken=request.state.csrf)
    if info:
        result.update(selected=info["selected"], urls={k: movie.url(v) for k, v in info["files"].items()
                                                     if k in ("a", "b")},
                      labels={k: {"reference": "원본 이미지", "framed": "프레임 디자인"}.get(
                          info.get("review", {}).get(k, {}).get("source"), "영상 장면") for k in ("a", "b")})
    return result


@router.get("/{key}")
def view(request: Request, key: str, receipt: int | None = None):
    movie, _ = _resolve(request, key)
    if receipt is not None:
        if not key.startswith("news-") or not 0 < receipt < 2**63:
            raise HTTPException(404)
        try:
            review = request.app.state.unified_publishing.get(receipt)
        except PublishingError:
            raise HTTPException(404) from None
        if key != f'news-{review["render_job_id"]}':
            raise HTTPException(404)
        for target in review["targets"]:
            if target["platform"] == "youtube" and target.get("job_id"):
                return {"message": target.get("message", "")}
        raise HTTPException(404)
    return _view(request, movie, movie.info())


@router.get("/{key}/{filename}")
def picture(request: Request, key: str, filename: str):
    movie, _ = _resolve(request, key)
    info = movie.info()
    if not info or not COVER.fullmatch(filename) or filename not in info["files"].values():
        raise HTTPException(404)
    return FileResponse(safe_path(movie.folder / filename, movie.folder), media_type="image/jpeg")


@router.post("/{key}")
def save(request: Request, key: str, version: str = Form(...), choice: str = Form(...)):
    movie, service = _resolve(request, key)
    if movie.version != version:
        raise HTTPException(409, "영상이 변경됐습니다. 다시 확인해 주세요.")
    if choice not in ("a", "b", "prepare"):
        raise HTTPException(422)
    try:
        if key.startswith("studio-"):
            studio_covers.change(service, key[7:], dict(version=version, choice=choice))
            info = movie.info()
        else:
            info = update(movie, choice, getattr(service, "ffmpeg", None), getattr(service, "ffprobe", None))
    except Exception:
        raise HTTPException(503, "썸네일만 다시 시도해 주세요. 영상은 그대로 보관됩니다.") from None
    latest, _ = _resolve(request, key)
    if latest.version != version:
        raise HTTPException(409, "영상이 변경됐습니다. 다시 확인해 주세요.")
    return _view(request, movie, info)
