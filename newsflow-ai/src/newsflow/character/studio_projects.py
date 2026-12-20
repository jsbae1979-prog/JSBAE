"""Versioned project journal for the character studio. All asset paths are project-relative."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import secrets
from threading import Event, Lock
from time import sleep
from typing import Literal
from uuid import uuid4

from filelock import FileLock, Timeout
from pydantic import Field, model_validator

from .registry import atomic_json, safe_path, safe_text
from .schema import Strict
from .studio_genres import Genre
from .studio_steps import workflow_view, approve_step
from . import studio_covers


class StudioError(ValueError):
    pass


class QuoteOverLimit(StudioError):
    """The ledger refused dispatch before creating a new receipt."""


SCRIPT_REVIEW_MESSAGE = "대본과 장면별 대사를 확인하세요. 승인하면 캐릭터 이미지와 영상 제작을 시작합니다."


def needs_script_approval(project):
    return (project.get("brief", {}).get("script_review_required") is True
            and (project.get("config",{}).get("continuity_audit_version") != 1 or bool(project.get("continuity_audit")))
            and bool(project.get("plan")) and not project.get("script_approved_at"))


def can_reference_previous(project, index, folder):
    from .higgsfield_client import MODEL as SEEDANCE
    if index < 1 or project.get("config", {}).get("model") != SEEDANCE:
        return False
    previous = project["scenes"][index - 1]
    name = previous.get("last_frame")
    return bool(previous["status"] == "approved" and name
                and re.fullmatch(r"[a-f0-9]{64}", previous.get("last_frame_sha256") or "")
                and safe_path(folder / name, folder).is_file())


def retake_settings(project, folder, data):
    direction = data.get("retake_direction", "")
    use_frame = data.get("reference_previous", False)
    if not isinstance(direction, str) or len(direction) > 400 or type(use_frame) is not bool:
        raise StudioError("재촬영 수정 지시는 400자 이내로 입력하고 앞 장면 참조 여부를 선택하세요.")
    direction = " ".join(direction.splitlines()).strip()
    safe_text(direction)
    index = next((i for i, row in enumerate(project["scenes"]) if row["id"] == data.get("scene_id")), None)
    if index is None:
        raise StudioError("다시 촬영할 장면을 선택하세요.")
    from .studio_costs import moderated
    repair = None
    if moderated(project["scenes"][index]):
        from .studio_moderation import analyze
        repair = analyze(project, index)
        if repair:
            if repair["blocked"]:
                if not direction or not repair["manual"]:
                    raise StudioError(repair["blocked"])
                if repair.get("provider") == "입력 이미지" and not re.match(r"(시작 프레임|첫 화면|start frame|opening frame)[:：]\s*\S", direction, re.I):
                    raise StudioError("첫 화면: 뒤에 수정할 이미지 연출을 적어 주세요.")
                repair = None
            else:
                direction = direction or repair["direction"]
        prior = [*project.get("history",[]),project["scenes"][index]]
        def normalized(value):
            return "".join(c for c in value.casefold() if c.isalnum())
        if not normalized(direction) or any(
                r.get("id")==data["scene_id"] and moderated(r)
                and normalized(r.get("retake_direction",""))==normalized(direction) for r in prior):
            raise StudioError("안전 검수에서 거절된 촬영입니다. 기존과 다른 연출 수정 내용을 입력하세요.")
    settings = {"retake_direction": direction, "correction": direction} if direction else {}
    if repair:
        settings["moderation_repair"] = repair
    if use_frame:
        if not can_reference_previous(project, index, folder):
            raise StudioError("이 장면에서 참조할 수 있는 앞 장면의 검수 프레임이 없습니다.")
        from .studio_runtime import verified_endpoint
        previous = project["scenes"][index - 1]
        verified_endpoint(folder, previous)
        settings.update(reference_previous=True, reference_previous_sha256=previous["last_frame_sha256"])
    return index, settings


class NotDispatched(StudioError):
    """The adapter positively confirmed no generation request was sent."""


class ResponseRejected(StudioError):
    """The provider returned a result that failed local validation."""


class ClaudeOutcomeUnknown(StudioError):
    """A paid request may have reached Claude. Keep the journal reservation open."""
    REASONS = {
        "timeout": "응답 대기 시간이 초과됐습니다.",
        "connection": "응답을 받기 전에 연결이 중단됐습니다.",
        "authentication": "계정 인증 오류가 보고됐습니다.",
        "request_rejected": "공급사가 오류를 반환했습니다.",
        "schema_invalid": "공급사가 요청의 출력 형식을 거절했습니다.",
        "schema_complexity": "공급사가 요청의 출력 형식이 너무 복잡하다고 알렸습니다.",
        "credit_balance_low": "공급사가 크레딧 부족을 알렸습니다.",
        "response_unavailable": "처리 결과를 확인하지 못했습니다.",
    }

    FIELDS = {"schema":"출력 형식", "output_config":"응답 설정", "model":"모델",
              "max_tokens":"출력 분량", "temperature":"생성 설정", "messages":"입력 자료",
              "system":"지시문", "required":"필수 항목", "enum":"선택값",
              "$ref":"형식 참조", "additionalProperties":"추가 항목"}

    def __init__(self, reason=None, http_status=None, fields=None):
        self.reason = reason if isinstance(reason,str) and reason in self.REASONS else "response_unavailable"
        self.fields = [k for k in self.FIELDS if isinstance(fields,(list,tuple)) and k in fields]
        self.http_status = http_status if type(http_status) is int and 400 <= http_status <= 599 else None
        code = f" (HTTP {self.http_status})" if self.http_status is not None else ""
        hint = " 오류에 언급된 항목은 "+", ".join(self.FIELDS[k] for k in self.fields)+"입니다." if self.fields else ""
        super().__init__("Claude"+code+" · "+self.REASONS[self.reason]+hint)


def unresolved_message(key, item):
    if key == "director":
        stage = "스토리·장면 기획"
    elif match := re.fullmatch(r"s([1-9]\d*)-t[1-9]\d*:(qc|compress)(?::[a-f0-9]{16})?",key):
        stage = f"{match[1]}번 장면 " + ("품질 검사" if match[2] == "qc" else "촬영 지시 압축")
    elif key.startswith("still:"):
        stage = "촬영 전 이미지 검수"
    elif key.startswith("fix:"):
        stage = "촬영 전 이미지 수정"
    elif key.startswith("speech-check:"):
        stage = "실제 발화 의미 검사"
    else:
        stage = "공급사 요청"
    details = item.get("outcome_diagnostic") or {}
    cause = str(ClaudeOutcomeUnknown(details.get("reason"),details.get("http_status"),
                                     details.get("request_fields"))) if details else "접수 결과를 확인해야 합니다."
    return f"{stage} · {cause} 공급사 사용 내역을 확인하세요. 이 요청은 자동 재전송하지 않습니다."


def storyboard_rejection(project):
    fallback = project.get("config",{}).get("cast_reference_fallback") or {}
    for index, row in enumerate(project.get("scenes", [])):
        for kind in ("start","end"):
            key = f"s{index+1}-t{row['attempt']}:{kind}"
            item = project["ledger"].get(key,{})
            if (key == fallback.get("key") and item.get("draft_id") == fallback.get("draft_id")
                    and kind == "start" and cast_reference_resolution(project)):
                continue
            if (item.get("status") == "invalid_response" and item.get("draft_id")
                    and project.get("revised_drafts",{}).get(key) != item["draft_id"]):
                return index, kind, key, item["draft_id"]
    return None


def cast_reference_resolution(project):
    """Only opt in after an explicit decision. Keep the failed draft in the cost ledger."""
    from .higgsfield_client import MODEL
    from .studio_image_review import inspection_key
    cfg = project["config"]
    route = cfg.get("cast_reference_fallback")
    if not route:
        return None
    ledger = project["ledger"]
    item = ledger.get(route["key"],{})
    if (cfg["model"] != MODEL or route["resolution"] not in ("480p","720p")
            or cfg.get("image_review_version") != 1 or item.get("status") != "invalid_response"
            or not item.get("draft_id") or route["draft_id"] != item["draft_id"]):
        raise StudioError("원본 요청 기록과 Seedance 참조 설정을 확인하세요.")
    for scene in project["plan"]["scenes"]:
        if not scene["characters"]:
            raise StudioError("배경만 있는 장면에는 시작 이미지가 필요합니다.")
        for actor in scene["characters"]:
            key = "portrait:"+actor
            source = ledger.get(key,{})
            asset = project["cast_assets"].get(actor)
            if not asset or source.get("status") != "received" or source.get("result") != asset:
                raise StudioError("생성된 캐릭터 참조 원본이 필요합니다.")
            check = ledger.get(inspection_key(project,key),{})
            result = check.get("result") or {}
            if (check.get("status") != "received" or result.get("asset") != asset
                    or (result.get("decision") or {}).get("still_status") != "pass"):
                raise StudioError("검수를 통과한 캐릭터 이미지만 참조할 수 있습니다.")
    return route["resolution"]


def enable_cast_references(project,resolution):
    blocked = storyboard_rejection(project)
    if (project["status"] != "error" or not blocked or blocked[:2] != (0,"start")
            or any(r["status"] != "planned" or r["attempt"] != 1 for r in project["scenes"])
            or any(v["status"] in {"sending","unknown"} or k.endswith(":video")
                   for k,v in project["ledger"].items())):
        raise StudioError("첫 시작 이미지가 거절되고 아직 촬영하지 않은 작품만 전환할 수 있습니다.")
    route = dict(key=blocked[2],draft_id=blocked[3],resolution=resolution)
    config = dict(project["config"],cast_reference_fallback=route)
    cast_reference_resolution(dict(project,config=config))
    project["config"] = config
    project.setdefault("operator_events",[]).append(dict(action="cast_references",
        at=datetime.now(UTC).isoformat(),**route))


def editable_scenes(p, first):
    for idx in range(first, len(p["scenes"])):
        row = p["scenes"][idx]
        prefix = f"s{idx+1}-t{row['attempt']}:"
        if row["status"] != "planned" or any(p["ledger"].get(prefix+suffix,{}).get("status")
                in {"received","sending"} for suffix in ("start","end","video","draft:video")) and idx != first:
            break
        yield p["plan"]["scenes"][idx]


def revise_storyboard(project,revisions,rejected_id):
    from .studio_director import Scene, safe_text
    blocked = storyboard_rejection(project)
    if not blocked or type(rejected_id) is not int or rejected_id != blocked[3]:
        raise StudioError("현재 거절된 이미지의 접수 기록을 다시 확인하세요.")
    first,kind,key,_ = blocked
    editable = {s["id"]:s for s in editable_scenes(project,first)}
    primary = project["plan"]["scenes"][first]["id"]
    changes = {}
    allowed = {"start","action","end","positions"}
    if not isinstance(revisions,list) or not 1 <= len(revisions) <= len(editable):
        raise StudioError("수정할 미촬영 장면을 선택하세요.")
    for revision in revisions:
        if not isinstance(revision,dict):
            raise StudioError("연출 수정 형식을 확인하세요.")
        scene_id = revision.get("id")
        if not isinstance(scene_id,str) or scene_id not in editable or scene_id in changes or set(revision)-allowed-{"id"}:
            raise StudioError("수정할 수 없는 장면 또는 항목입니다.")
        original = editable[scene_id]
        updates = {k:v for k,v in revision.items() if k!="id" and v!=original.get(k)}
        if not updates or any(not isinstance(v,str) or not v.strip() for v in updates.values()):
            raise StudioError("각 수정 장면에 새로운 화면 묘사를 입력하세요.")
        checked = {**original,**updates}
        if original.get("production_mode") in ("auto","storyboard"):
            if "action" in updates:
                events = [e.strip() for e in updates["action"].split("→")]
                if not all(events) or len(events) != len(original["key_events"]):
                    raise StudioError("행동 수정 시 기존 사건 순서와 화살표(→) 구분을 유지하세요.")
                checked["key_events"] = events
            if original.get("boards"):
                checked["boards"] = [dict(b,action=event) for b,event in
                                     zip(original["boards"],checked["key_events"],strict=True)]
                checked["boards"][0]["start"] = checked["start"]
                checked["boards"][-1]["end"] = checked["end"]
        safe_text(checked)
        scene_type = Scene
        if original.get('production_mode') == 'auto' and original.get('clip_count') == 1 and len(original['action']) > 400:
            from .studio_production_mode import SingleDeliveryScene
            scene_type = SingleDeliveryScene
        scene_type.model_validate({k:v for k,v in checked.items() if k in Scene.model_fields})
        changes[scene_id] = {"before":dict(original),"after":checked}
    if primary not in changes or changes[primary]["before"][kind] == changes[primary]["after"][kind]:
        raise StudioError("거절된 이미지의 시작 또는 종료 화면 묘사를 변경해야 합니다.")
    for scene_id,revision in changes.items():
        editable[scene_id].update(revision["after"])
        parts = project["plan"].get("source_scenes")
        if parts:
            for key_name, value in revision["after"].items():
                if revision["before"].get(key_name) != value:
                    parts[-1 if key_name == "end" else 0][key_name] = value
            from .studio_single_video import schedule
            editable[scene_id]["shot_timeline"] = schedule(parts)[0]
    if project["plan"].get("production_mode") in ("auto","storyboard"):
        project["plan"]["key_events"] = [e for scene in project["plan"]["scenes"] for e in scene["key_events"]]
    if project["plan"].get("production_mode") == "storyboard":
        project["plan"]["boards"] = [b for scene in project["plan"]["scenes"] for b in scene["boards"]]
    project.setdefault("scene_revisions",[]).append({"draft_id":rejected_id,"ledger_key":key,
                        "at":datetime.now(UTC).isoformat(),"changes":list(changes.values())})
    project.setdefault("revised_drafts",{})[key] = rejected_id


class Selected(Strict):
    character_id: str = Field(min_length=1, max_length=100)
    role: str = Field(default="", max_length=100)


class Brief(Strict):
    topic: str = Field(default="", max_length=160)
    synopsis: str = Field(min_length=1, max_length=3000)
    script_review_required: bool = False
    reaction_design: Literal["auto","volume","ink","pop"] = "auto"
    reaction_style: Literal["auto","off","soft","comic","bold"] = "auto"
    review_mode: Literal["auto","script","image","manual"] | None = None
    series_name: str = Field(default="",max_length=60)
    use_performance: bool = False
    reference_project: str = Field(default="", pattern=r"^(?:[0-9a-f]{32})?$")
    watch_seconds: float | None = Field(default=None, ge=0, le=360, allow_inf_nan=False)
    retention: float | None = Field(default=None, ge=0, le=1000, allow_inf_nan=False)
    dropoff_seconds: float | None = Field(default=None, ge=0, le=180, allow_inf_nan=False)
    genre: Genre | Literal["auto"] = "auto"
    secondary_genre: Genre | None = None
    dialogue_enabled: bool = True
    style: str = Field(default="auto", min_length=1, max_length=240)
    duration_seconds: int | None = Field(default=None, ge=3, le=180)
    model: str = Field(default="auto", min_length=1, max_length=160)
    kling_mode: Literal["draft", "direct"] = "draft"
    cast: list[Selected] = Field(default_factory=list, max_length=24)
    casting_mode: Literal["auto", "human", "animal", "plant", "random"] = "auto"
    new_character_description: str = Field(default="", max_length=600)
    expression_tone: Literal["auto", "playful"] = "auto"
    production_mode: Literal["auto", "storyboard", "precise"] = "auto"
    directing_style: Literal["auto","standard","dynamic","slapstick","cinematic","gentle"] = "auto"
    reuse_library: bool = False
    save_characters: bool = True
    audio_preference: Literal["auto", "external"] = "auto"
    subtitles_enabled: bool = True
    top_title_enabled: bool = True
    music_enabled: bool = True
    music_source: Literal["post", "native"] = "native"
    auto_reshoots: Literal[0, 1] = 0
    # None keeps the combined policy on saved projects and older clients.
    auto_image_repair: bool | None = True

    @model_validator(mode="after")
    def unique_cast(self):
        self.series_name = " ".join(self.series_name.split())
        if self.series_name:
            safe_text(self.series_name)
        if self.review_mode is not None:
            self.script_review_required = self.review_mode != "auto"
        self.topic = " ".join(self.topic.split())
        if self.topic:
            safe_text(self.topic)
        self.synopsis = self.synopsis.strip()
        if not self.synopsis:
            raise ValueError("줄거리를 입력하세요.")
        self.new_character_description = " ".join(self.new_character_description.split())
        safe_text(self.new_character_description)
        if len({c.character_id for c in self.cast}) != len(self.cast):
            raise ValueError("같은 캐릭터를 두 번 선택했습니다.")
        if self.genre == self.secondary_genre:
            raise ValueError("주 장르와 보조 장르는 서로 다르게 선택하세요.")
        if not self.dialogue_enabled:
            self.subtitles_enabled = False
            self.audio_preference = "auto"
        from .studio_kling45 import K45
        if self.model == "auto":
            self.model = K45
        if not self.music_enabled:
            self.music_source = "post"
        elif self.music_source == "native":
            from .higgsfield_client import MODEL as SEEDANCE
            if self.model not in (K45, SEEDANCE) and "music_source" not in self.model_fields_set:
                self.music_source = "post"
            elif self.model not in (K45, SEEDANCE):
                raise ValueError("장면과 함께 배경음악을 생성하려면 Kling 4.5 또는 Seedance 모델을 선택하세요.")
        return self


def money(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0:
            raise ValueError
        return amount
    except (InvalidOperation, ValueError):
        raise StudioError("비용 근거를 확인할 수 없습니다.") from None


def _journal_io(operation):
    # Windows may deny either side of a simultaneous read and atomic replacement.
    for attempt in range(5):
        try:
            return operation()
        except PermissionError as exc:
            if os.name != "nt" or getattr(exc,"winerror",None) not in (None,5,32,33) or attempt == 4:
                raise
            sleep(0.015 * (2 ** attempt))


def save(folder, project):
    project["updated_at"] = datetime.now(UTC).isoformat()
    _journal_io(lambda: atomic_json(folder / "project.json", project, folder))


class PauseRequested(Exception):
    """Pause between paid operations in the same worker step."""


class Journal:
    def __init__(self, folder, project, sessions=None):
        self.folder, self.project = folder, project
        self.sessions = sessions

    def paid(self, key, estimate, execute):
        project = self.project
        ledger = project["ledger"]
        if key in ledger:
            item = ledger[key]
            if item["status"] == "received":
                return item["result"]
            if item["status"] not in {"not_sent","invalid_response"}:
                raise StudioError("접수 결과를 확인해야 하는 요청이 있습니다. 같은 요청을 다시 보내지 않습니다.")
        if project.get("config",{}).get("image_review_version") == 1 and (self.folder/"pause").exists():
            raise PauseRequested
        bound = money(estimate)
        from .studio_costs import project_costs
        exposure = project_costs(project,self.sessions)["exposure"]
        ceiling = money(project["approval"]["max_cost_usd"])
        if exposure + bound > ceiling:
            remaining = max(Decimal(0), ceiling - exposure)
            raise QuoteOverLimit(
                f"이번 작품의 남은 한도는 US${remaining:.4f}입니다. "
                f"다음 요청의 최대 견적이 US${bound:.4f}여서 전송 전에 멈췄습니다. "
                f"작품 승인액 US${ceiling:.2f} 중 사용량·미확정 견적 합계는 US${exposure:.4f}입니다."
            )
        if key in ledger:
            attempt = 1
            while f"{key}:prior:{attempt}" in ledger:
                attempt += 1
            ledger[f"{key}:prior:{attempt}"] = ledger[key]
        item = ledger[key] = {"status":"sending", "bound_usd":str(bound), "actual_usd":None,
                              "started_at":datetime.now(UTC).isoformat()}
        save(self.folder, project)
        # Record intent before dispatch and receipt before advancing the stage.
        try:
            result, actual = execute()
        except ClaudeOutcomeUnknown as exc:
            item["outcome_diagnostic"] = {"reason":exc.reason,"http_status":exc.http_status}
            if exc.fields:
                item["outcome_diagnostic"]["request_fields"] = exc.fields
            save(self.folder, project)
            raise
        except (NotDispatched, ResponseRejected) as exc:
            item.update(status="not_sent" if isinstance(exc, NotDispatched) else "invalid_response",
                        finished_at=datetime.now(UTC).isoformat())
            if isinstance(exc, NotDispatched):
                item["actual_usd"] = "0"
            save(self.folder, project)
            raise
        item.update(status="received", result=result,
                    finished_at=datetime.now(UTC).isoformat(),
                    actual_usd=None if actual is None else str(money(actual)))
        save(self.folder, project)
        return result


class StudioProjects:
    def __init__(self, data_dir, runtime, *, poll_seconds=8):
        self.root = Path(data_dir).absolute() / "character-studio"
        self.runtime = runtime
        self.poll_seconds = poll_seconds
        self._stop = Event()
        self._pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="character-studio")
        self._mutex = Lock()
        self._futures = {}
        self._finished_cards = {}
        self._cover_jobs = {}

    @contextmanager
    def cover_work(self, project):
        """Only after the movie is committed, and while the caller owns worker.lock."""
        job = (project["id"], studio_covers.version(project))
        gate = Lock()
        with self._mutex:
            self._cover_jobs[job] = gate
        try:
            yield
        finally:
            # Finish any concurrent visibility transaction before giving up worker.lock.
            with gate, self._mutex:
                del self._cover_jobs[job]
                self._finished_cards.pop(project["id"], None)

    @contextmanager
    def library_access(self, identifier):
        """Guard reversible visibility only. Never use this for purge or project writes."""
        folder = self.folder(identifier)
        lock = FileLock(safe_path(folder / "worker.lock", folder), timeout=0)
        with self._mutex:
            job = next((key for key in self._cover_jobs if key[0] == identifier), None)
            gate = self._cover_jobs.get(job)
        if gate is not None:
            with gate:
                with self._mutex:
                    active = self._cover_jobs.get(job) is gate
                if active:
                    # The thumbnail worker owns worker.lock until we leave this gate.
                    current = self.read(identifier)
                    if current.get("status") != "complete" or studio_covers.version(current) != job[1]:
                        raise Timeout(str(lock.lock_file))
                    yield
                    return
        # Foreign workers and actual edits keep their original exclusion.
        with lock:
            yield

    def _save_movie(self, folder, p, *, recovery=False):
        """Under worker.lock, commit the movie before doing interruptible local cover work."""
        target = studio_covers.version(p)
        if not target or p.get("status") != "complete":
            if not recovery:
                save(folder, p)
            return
        if not recovery:
            p["auto_cover_version"] = target
            save(folder, p)
        with self.cover_work(p):
            studio_covers.on_finish(self, folder, p)

    def recover_covers(self):
        """One local startup sweep. Never submit or resume project work here."""
        return self._pool.submit(self._repair_missing_covers)

    def _repair_missing_covers(self):
        for path in self.root.glob("*/project.json"):
            if self._stop.is_set():
                break
            try:
                key = path.parent.name
                p = self.read(key)
                folder = self.folder(key)
                target = studio_covers.version(p)
                if (not target or p.get("id") != key or p.get("status") != "complete"
                        or p.get("deleted") or p.get("trashed")):
                    continue
                if p.get("auto_cover_version") != target and not studio_covers.record(folder, p).exists():
                    continue  # Unrelated older projects still opt in through the manual button.
                if studio_covers.read(folder, p):
                    continue
                with FileLock(safe_path(folder / "worker.lock", folder), timeout=0):
                    latest = self.read(key)
                    if (latest.get("id") == key and studio_covers.version(latest) == target
                            and not latest.get("deleted") and not latest.get("trashed")):
                        self._save_movie(folder, latest, recovery=True)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, Timeout):
                continue

    def close(self):
        self._stop.set()
        self._pool.shutdown(wait=True)

    def has_active_work(self):
        with self._mutex:
            return bool(self._cover_jobs) or any(not task.done() for task in self._futures.values())

    def folder(self, identifier):
        if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier):
            raise StudioError("작품을 찾을 수 없습니다.")
        return safe_path(self.root / identifier, self.root)

    def read(self, identifier):
        folder = self.folder(identifier)
        from .studio_delete import RECEIPT
        if safe_path(folder / RECEIPT, folder).exists():
            raise StudioError("삭제된 작품입니다.")
        try:
            path = safe_path(folder / "project.json", self.root)
            return json.loads(_journal_io(path.read_bytes))
        except FileNotFoundError:
            raise StudioError("작품을 찾을 수 없습니다.") from None

    def _bind_series_style(self, brief):
        """Resolve once, before quoting the director. Never switch style at image approval."""
        from .studio_director import RENDER_STYLES
        name = brief.get("series_name")
        chosen = brief.get("style", "auto").strip()
        if name and chosen in ("auto", "자동", ""):
            from .registry import CharacterRegistry
            chosen = CharacterRegistry(self.root.parent, None).series_styles().get(name)
            if chosen:
                brief["series_style"] = chosen
        if chosen in RENDER_STYLES:
            # Pin the exact direction with the episode, including across restarts.
            brief.update(style=chosen, render_style=RENDER_STYLES[chosen])

    def create(self, values):
        brief = Brief.model_validate(values).model_dump()
        self._bind_series_style(brief)
        mode = brief["casting_mode"]
        if mode == "random":
            # A random category chosen before reading a species request could contradict it.
            brief["new_character_kind"] = "auto" if brief["new_character_description"] else secrets.choice(("human","animal","plant"))
        else:
            brief["new_character_kind"] = mode
        brief["story_direction_version"] = 1
        brief["script_evidence_version"] = 1
        brief["staging_version"] = 1
        brief["performance_version"] = 1
        brief["publishing_copy_version"] = 1
        from .studio_kling45 import K45
        if brief["model"] == K45 and (brief.get("duration_seconds") or 45) <= 45:
            brief["kling_timeline_version"] = 1
        config = self.runtime.settings(brief)
        config["audio_policy_version"] = 2
        config["image_review_version"] = 1
        config["board_review_version"] = 1
        config["shot_preflight_version"] = 1
        config["closing_review_version"] = 1
        config["fixed_top_title"] = brief["top_title_enabled"]
        config["safe_title_layout"] = True
        identifier = uuid4().hex
        config["caption_design_seed"] = identifier
        config["reaction_library_version"] = 4
        config["native_marks_version"] = 1
        from .studio_title_styles import assign_title_design
        config.update(assign_title_design(identifier))
        folder = self.folder(identifier)
        folder.mkdir(parents=True)
        project = {"version":1, "id":identifier, "brief":brief, "config":config,
                   "title":(brief["topic"] or brief["synopsis"])[:60], "status":"draft", "stage":"plan",
                   "message":"제작 시작 전 비용을 확인하세요.", "scenes":[], "cast_assets":{},
                   "ledger":{}, "history":[], "generation":1, "operator_events":[],
                   "created_at":datetime.now(UTC).isoformat()}
        save(folder, project)
        return self.view(identifier)

    def listing(self):
        safe_path(self.root, self.root)
        entries = []
        for path in self.root.glob("*/project.json"):
            identifier = path.parent.name
            if not re.fullmatch(r"[0-9a-f]{32}", identifier):
                continue
            try:
                entries.append(self._listing_card(identifier,path))
            except (OSError, ValueError, KeyError, TypeError):
                entries.append({"id":identifier, "title":"저장 파일 확인 필요", "updated_at":"",
                                "status":"needs_confirmation", "stage":"recovery","scenes":[],
                                "message":"이 작품의 저장 기록을 열지 못했습니다.","available_actions":[]})
        return sorted(entries,key=lambda p:p["updated_at"],reverse=True)

    def _listing_card(self, identifier, path):
        # Cache only display data. All commands and detail reads use fresh ledger and project state.
        from .studio_delete import RECEIPT
        from copy import deepcopy
        folder = self.folder(identifier)
        meta = safe_path(path, self.root).stat()
        title = safe_path(folder/"title-preference.json",folder)
        key = (meta.st_mtime_ns,meta.st_size,meta.st_ino,title.stat().st_mtime_ns if title.exists() else 0)
        if safe_path(folder/RECEIPT,folder).exists():
            return self.view(identifier,include_script=False)
        with self._mutex:
            cached = self._finished_cards.get(identifier)
        if cached and cached[0] == key:
            card = cached[1]
            # Choices and repairs can change in another process without a journal write.
            version = card.get("cover_version")
            if not version:
                return deepcopy(card)
            pair = studio_covers.read(folder, {"output": card["output_url"].rsplit("/",1)[-1],
                                                "output_sha256": version})
            if pair and pair["selected"] == card.get("cover_selected") and all(
                card["cover_urls"][k].endswith("/" + pair["files"][k]) for k in studio_covers.SLOTS
            ):
                return deepcopy(card)
            if not pair and not card.get("cover_urls") and not card.get("cover_pending"):
                with self._mutex:
                    if (identifier, version) not in self._cover_jobs:
                        return deepcopy(card)
        item = self.view(identifier,include_script=False)
        if item["status"]=="complete":
            with self._mutex:
                if len(self._finished_cards)>=128:
                    self._finished_cards.pop(next(iter(self._finished_cards)))
                self._finished_cards[identifier] = (key,deepcopy(item))
        return item

    def _cover_view(self, folder, p):
        with self._mutex:
            pending = (p["id"], p.get("output_sha256")) in self._cover_jobs
        data = studio_covers.public(folder, p)
        target = data.get("cover_version")
        if target and "cover_urls" not in data:
            if pending:
                data["cover_pending"] = True
            elif p.get("auto_cover_version") == target:
                data["cover_failed"] = True
        return data

    def view(self, identifier, *, include_script=True):
        folder = self.folder(identifier)
        from .studio_delete import BUSY, RECEIPT
        receipt = safe_path(folder / RECEIPT, folder)
        if receipt.exists() and safe_path(folder / "project.json", folder).is_file():
            record = json.loads(receipt.read_bytes())
            return {"id":identifier, "title":"삭제 중인 작품", "status":"delete_pending",
                    "updated_at":record["updated_at"], "stage":"delete", "scenes":[],
                    "can_delete":True,"delete_block_reason":"","available_actions":[],
                    "message":"열려 있는 파일을 닫은 뒤 완전 삭제를 다시 누르면 마무리됩니다."}
        p = self.read(identifier)
        status, message = p["status"], p["message"]
        if status in {"running","collecting"}:
            try:
                with FileLock(folder / "worker.lock", timeout=0):
                    if status == "collecting":
                        status, message = p.get("collection_return",["paused","영상 수신을 계속할 수 있습니다."])
                    else:
                        status, message = "paused", "프로그램이 중단됐습니다. 저장된 단계부터 재개할 수 있습니다."
            except Timeout:
                pass
        base = f"/api/character-studio/projects/{identifier}/assets/"
        scenes = []
        for index, row in enumerate(p["scenes"]):
            scenes.append({k:row.get(k) for k in ("id","status","caption","seconds","attempt","quality_message","quality_verdict")})
            if row.get("quality_verdict") == "PASS_WITH_WARNING":
                scenes[-1]["quality_message"] = " · ".join((row.get("review") or {}).get("warnings", []))
            scenes[-1]["can_reference_previous"] = can_reference_previous(p, index, folder)
            from .studio_endpoint import shared_setup
            linked = bool(p.get("plan") and p["config"].get("shot_preflight_version") and shared_setup(p["plan"],index))
            scenes[-1]["reference_recommended"] = bool(row.get("reference_previous") or linked)
            continuity = (row.get("request") or {}).get("continuity_input")
            scenes[-1]["video_phase"] = row.get("video_phase")
            stem = f"s{index+1}-t{row['attempt']}"
            video_request = p["ledger"].get(stem+":video",{})
            draft_request = p["ledger"].get(stem+":draft:video",{})
            if draft_request:
                video_request = {**(video_request or draft_request), "bound_usd":str(
                    money(draft_request["bound_usd"])+money(video_request.get("bound_usd","0")))}
            if continuity and video_request.get("status") == "received":
                scenes[-1]["continuity_role"] = continuity["role"]
            price = video_request.get("bound_usd")
            if price:
                scenes[-1]["previous_video_quote"] = price
            if p.get("plan"):
                from .studio_film import dependent_scenes
                refs = {r["id"] for r in p["scenes"] if r.get("reference_previous") or r.get("compare_previous")}
                scenes[-1]["regeneration_scope"] = [row["id"], *dependent_scenes(p["plan"],row["id"],include_match_reviews=True,referenced=refs)]
            if row.get("clip"):
                scenes[-1]["video_url"] = base + Path(row["clip"]).name
            scenes[-1]["audio_mode"] = row.get("audio_mode")
            scenes[-1]["speech_status"] = (row.get("speech_review") or {}).get("status")
            from .studio_speech_evidence import speech_segments
            segments = speech_segments(row.get("speech_review"), (p.get("plan") or {}).get("cast") or [])
            if segments:
                scenes[-1]["speech_segments"] = segments
            scenes[-1]["voice_continuity_status"] = (row.get("voice_continuity") or {}).get("status")
            scenes[-1]["lip_timing_status"] = (row.get("lip_timing") or {}).get("status")
            preview_asset = row.get("inspection_asset") or row.get("preview_asset")
            if preview_asset:
                scenes[-1]["preview_url"] = "/image-studio/assets/" + preview_asset
        ledger = p["ledger"].values()
        from .studio_costs import project_costs
        sessions = getattr(getattr(self.runtime,"state",None),"sessions",None)
        costs = project_costs(p,sessions)
        from .studio_costs import moderated, terminal_message
        for i, row in enumerate(p["scenes"],1):
            if moderated(row):
                key = f"s{i}-t{row['attempt']}"+(":draft:video" if row.get("video_phase")=="draft" else ":video")
                from .studio_moderation import analyze, notice
                report = analyze(p, i-1)
                reason = terminal_message("nsfw", auto=bool(report))
                if key in costs["uncharged_videos"]:
                    reason += " 영상비는 무과금 처리되어 한도에서 차감하지 않습니다."
                else:
                    reason += " 접수 기록과 청구 여부를 확인하세요. 견적은 한도에 포함돼 있습니다."
                reason += notice(report)
                scenes[i-1]["quality_message"] = reason
                if status=="needs_review" and p.get("stage")=="video":
                    message = reason
        actual = None if any(i["actual_usd"] is None for i in ledger) else str(sum(money(i["actual_usd"]) for i in ledger))
        from . import studio_schema_recovery as recovery
        rejection = recovery.evidence(p,sessions)
        pending = {k:v for k,v in p["ledger"].items() if v["status"] == "sending" and not (rejection and k=="director")}
        unknown = bool(pending)
        stage = p["stage"]
        if status not in {"running","collecting"} and needs_script_approval(p):
            status, stage, message = "awaiting_script_approval", "script_review", SCRIPT_REVIEW_MESSAGE
            if p["brief"].get("review_mode") in {"image","manual"}:
                message = "대본을 확인하면 이미지를 준비합니다. 촬영 전에 시작 화면을 확인할 수 있습니다."
        actions = {"draft":["start"], "paused":["resume"], "running":["pause"],
                   "awaiting_script_approval":["approve-script"],
                   "complete":["regenerate"], "needs_review":["regenerate"], "error":["resume"]}.get(status,[])
        if status == "error" and p.get("held_portrait") and not unknown:
            from .studio_image_review import legacy_panel_error, inspection_key, portrait_detail, repair_limit
            source = "portrait:"+p["held_portrait"]
            final = "fix:"*repair_limit(p)+source
            if portrait_detail(p,final) and inspection_key(p,final) not in p["ledger"]:
                message = "대표 이미지의 전신과 확대 화면을 한 번 더 검수합니다. 캐릭터를 다시 만들지 않습니다."
            elif legacy_panel_error(p,source) and inspection_key(p,source) not in p["ledger"]:
                message = "검수용 표식이 지적됐습니다. 이어서 제작하면 표시 없는 원본을 한 번 검수합니다. 캐릭터를 다시 만들지 않습니다."
            else:
                actions = []
        if status == "error" and not p.get("plan") and not unknown:
            last = p["ledger"].get(recovery.KEY) or p["ledger"].get("director") or {}
            if last.get("status") == "invalid_response":
                from .studio_director import director_diagnostic_message, truncated_director_limit
                repair = p.get("director_repair") or {}
                if repair.get("state")=="pending" and "남은 한도" in message:
                    message = director_diagnostic_message(last)+" "+message
                    if repair.get('kind')=='library_translation':
                        message += " 보관함에 필요한 영어 묘사만 번역합니다."
                elif repair.get("state") != "pending":
                    diagnostic = last.get("response_diagnostic") or {}
                    if truncated_director_limit(p):
                        if "남은 한도" not in message:
                            message = director_diagnostic_message(last)
                        message += " 재개하면 기존 사용액을 포함한 승인 한도 안에서 더 긴 대본을 한 번 요청합니다."
                    else:
                        message = director_diagnostic_message(last)
                        if not diagnostic.get("file") or diagnostic.get("reason") in ("refusal","output_limit"):
                            actions = []
                        if repair.get('kind')=='library_translation' and repair.get('state')=='attempted':
                            actions = []
        from .studio_reviewed_output import held_video_reviews, reviewed_final, reviewable, suggested_edit
        local_review = (unknown and status in {"error","needs_review","needs_confirmation","complete"}
                        and held_video_reviews(p))
        if local_review and reviewed_final(p,folder):
            # Completion is independent from settlement. Preserve every reservation
            # and allow only local edits while any QC request remains unresolved.
            actions = []
            from .studio_marks import completion_message
            message = completion_message(
                "직접 검토한 편집본이 저장됐습니다. 자동 검수 비용은 미확정이며 요청은 재전송하지 않습니다.",
                p.get("edit") or {},
            )
        elif unknown and status not in {"running","collecting"}:
            recovering = {**p,"ledger":pending} if rejection else p
            actions = ["resume"] if self.runtime.recoverable(recovering) else []
            status = "needs_confirmation"
            key,item = next(iter(pending.items()))
            message = unresolved_message(key,item)
            if local_review:
                message += " 받은 영상과 소리를 직접 확인한 뒤 아래에서 추가 비용 없이 편집본을 저장할 수 있습니다."
        elif rejection and not p.get("plan") and status not in {"running","collecting"}:
            if p["ledger"].get(recovery.KEY,{}).get("status") == "invalid_response":
                actions = []
                message = "수정한 형식의 응답을 보관했습니다. 자동 형식 보정 한 회를 사용했습니다."
            elif recovery.KEY not in p["ledger"]:
                status, actions = "paused", ["resume"]
                message = "Claude가 기존 대본 형식을 거절했습니다(HTTP 400). 재개하면 기존 비용 기록을 보존하고 수정한 형식으로 한 번 요청합니다."
        if status == "error" and not pending and any(
                p["ledger"].get(r.get("visual_recheck"),{}).get("status") == "invalid_response"
                for r in p["scenes"] if r.get("visual_recheck")):
            actions = []
            message = "고해상도 재검수 응답의 형식을 읽을 수 없습니다. 촬영본과 받은 응답의 사용 내역을 보관했습니다."
        from .studio_image_review import held_board, compact_board_retry
        board = held_board(p) if status == "needs_review" else None
        listen = None
        if board and compact_board_retry(p):
            board = None
            message = "배역을 모두 유지하고 참조표를 한 장 줄여 시작 이미지만 보정합니다. 촬영 전 멈춥니다."
            actions.append("resume")
        elif board:
            actions.append("resume")
        elif status == "needs_review":
            from .studio_visual_recheck import candidate, wordless_candidate
            if wordless_candidate(p):
                actions.append("resume")
                message = "저장된 음성과 발화 시간을 다시 대조할 수 있습니다. 이어서 제작하면 기존 촬영본과 검수 결과를 사용합니다. 이 재검수에는 비용이 들지 않습니다."
            elif (choice := wordless_candidate(p,listening=True)):
                listen = choice[1]
                actions.append("resume")
                message = f"{listen['number']}번 장면에서 대사와 효과음을 구분하지 못했습니다. 원본을 듣고 대사가 없을 때만 계속하세요."
            elif candidate(p):
                actions.append("resume")
                message = "고해상도 장면 재검수가 가능합니다. 이어서 제작을 누르면 보관한 영상과 음성을 그대로 사용해 한 번 검수합니다."
        if status not in {"running","collecting"} and any(r["status"]=="submitted" and r.get("receipt") for r in p["scenes"]):
            actions.append("collect")
        edit_suggestion = None
        if (local_review or status not in {"running","collecting","needs_confirmation"}) and reviewable(p):
            actions.append("save-edit")
            edit_suggestion = suggested_edit(p)
        blocked = storyboard_rejection(p)
        revision = {}
        if blocked and status not in {"running","collecting","needs_confirmation"}:
            revision = {"rejected_draft_id":blocked[3], "rejected_frame":blocked[1],
                        "revision_scenes":[{k:s.get(k,"") for k in ("id","start","action","end","positions")}
                                           for s in editable_scenes(p,blocked[0])]}
        captions = self.caption_assets(p)
        from .studio_caption_revision import editable
        caption_editor = {}
        if status == "complete" and editable(p) and captions:
            actions.append("save-captions")
            caption_editor = {"caption_version":p["output_sha256"],"caption_lines":p["edit"]["caption_cues"]}
        from .studio_image_review import editable_start
        opening = editable_start(p) if status in ("paused","needs_review") and not unknown else None
        if opening:
            actions.append("edit-start")
            if board and board["asset"] == opening:
                actions.append("confirm-start")
        prior_review = None
        if any(action in actions for action in ("start","resume","approve-script")):
            from .studio_prior_review import preview, token
            grant = preview(self,p,sessions)
            if grant and p.get("prior_claude_grant") != grant:
                prior_review = {"token":token(grant),"held_usd":grant["held_usd"],"count":len(grant["receipts"])}
        # Brief defaults only apply to creation. Opening a legacy journal must
        # not change its paid plan, approval fingerprint or directing policy.
        production_mode = p["brief"].get("production_mode", "precise")
        story = {}
        if include_script:
            plan = p.get("plan") or {}
            names = {member["id"]: member["name"] for member in plan.get("cast", [])}
            story = {"topic":p["brief"].get("topic",""), "synopsis": p["brief"].get("synopsis", ""),
                "script_cast": [{"name":member["name"], "role":member.get("role","")} for member in plan.get("cast", [])],
                "script_scenes": [
                {"id": scene["id"], "place": scene.get("place",""), "seconds": scene.get("seconds"),
                 **{key:scene[key] for key in ("transition","sound","audio_cue","music","directed_effect") if scene.get(key)},
                 "action": scene.get("action",""), "dialogue": [
                     {"speaker": names.get(line["speaker"], "내레이터" if line["speaker"] == "narrator" else line["speaker"]),
                      **{key:line[key] for key in ("emotion","pace") if line.get(key)},
                      "kind": line.get("kind"), "text": line["text"]}
                     for line in (*scene.get("dialogue", []), *scene.get("vocal_reactions", []))]}
                for scene in plan.get("source_scenes") or plan.get("scenes", [])
            ]}
            if production_mode != "precise":
                for key in ("story_summary", "key_events"):
                    if plan.get(key):
                        story[key] = plan[key]
                if production_mode == "storyboard" and plan.get("boards"):
                    story["boards"] = [
                        {**{key:board[key] for key in ("seconds", "location", "start", "action", "end",
                                                      "camera", "sound", "transition") if key in board},
                         "characters":[names.get(char, char) for char in board.get("characters", [])]}
                        for board in plan["boards"]
                    ]
            if plan.get("publishing_copy"):
                story["publishing_copy"] = plan["publishing_copy"]
            if plan.get("story"):
                story["story_cast"] = list(names.values())
                story["story_outline"] = plan["story"]
            if plan.get("story_review") and not plan.get("editorial_revision"):
                review = dict(plan["story_review"])
                audit = p.get("continuity_audit")
                if audit:
                    checks = p["ledger"][audit.get("key","continuity-audit")]["result"]["checks"]
                    review["notes"] = [*review.get("notes",[]),
                        f"Claude 별도 검토 완료 · {len(checks)}장면 · {audit['edit_count']}곳 보완",
                        *(f"{i}번 · {c['wardrobe']} / {c['props']}" +
                          (f" / {c['rhythm']}" if c.get('rhythm') else "") for i,c in enumerate(checks,1))]
                story["story_review"] = review
            if edit_suggestion:
                latest = suggested_edit(p, latest=True)
                if latest:
                    takes = {r["clip"]: r for r in [*p.get("history", []), *p["scenes"]] if r.get("clip")}
                    story["latest_edit"] = latest
                    story["latest_edit_unreviewed"] = [cut["id"] for cut in latest["scenes"]
                                                       if takes[cut["audio_file"]]["status"] != "approved"]
        from .studio_title_preference import preference
        title_choice=preference(folder,p)
        from .studio_single_video import public_timeline
        direction = p.get("plan") or {}
        if include_script and p["config"].get("native_marks_version") == 1:
            from .studio_marks import filming_policy
            if filming_policy(p):
                takes = p.get("scenes") or []
                story["native_marks"] = {
                    "requested": sum(bool((r.get("request") or {}).get("native_marks")) for r in takes),
                    "detected": any(b["status"] == "present" for r in takes
                                    for b in ((r.get("review") or {}).get("effect_audit") or {}).get("observed", [])),
                }
        if "directing_style" in p["brief"]:
            story.update(directing_style=p["brief"]["directing_style"],
                         resolved_directing_style=direction.get("resolved_directing_style"),
                         direction_notes=direction.get("direction_notes",[]))
        return {**revision,**story,**public_timeline(p,include_script and production_mode == "precise"),
                **self._cover_view(folder,p), "production_mode":production_mode,
                "id":identifier, "title":p["title"], "updated_at":p["updated_at"], "status":status,
                **workflow_view(p, sessions, include_script),
                "reaction_design":p["brief"].get("reaction_design","auto"),
                "reaction_style":p["brief"].get("reaction_style","off"),
                "reaction_check":(p.get("edit") or {}).get("reaction_check") if include_script else None,
                "reaction_marks":(p.get("edit") or {}).get("reaction_marks",[]) if include_script else [],
                "held_board":board, "editable_start":opening,
                "model":p["config"].get("model"), "kling_mode":p["config"].get("kling_mode"),
                "listen_clip":listen,
                "script_review_required":p["brief"].get("script_review_required",False),
                "prior_claude_review":prior_review,
                "can_delete":status not in {"running","collecting"},
                "delete_block_reason":BUSY if status in {"running","collecting"} else "",
                **caption_editor,
                "caption_urls":{name.rsplit(".",1)[-1]:base+name for name in captions},
                "edit_suggestion":edit_suggestion,
                "casting_mode":p["brief"].get("casting_mode","auto"),
                "new_character_description":p["brief"].get("new_character_description",""),
                "expression_tone":p["brief"].get("expression_tone","auto"),
                "genre":p["brief"].get("genre","auto"),
                "secondary_genre":p["brief"].get("secondary_genre"),
                "applied_genre":(p.get("plan") or {}).get("genre"),
                "applied_secondary_genre":(p.get("plan") or {}).get("secondary_genre"),
                "dialogue_enabled":p["brief"].get("dialogue_enabled",True),
                "subtitles_enabled":p["brief"].get("subtitles_enabled",True),
                "top_title_enabled":title_choice["enabled"],"title_preference_revision":title_choice["revision"],
                "title_for_next_edit":p["stage"]=="editing" or bool(p.get("output")),
                "output_has_top_title":bool((p.get("edit") or {}).get("top_title")) if p.get("output") else None,
                "music_enabled":p["brief"].get("music_enabled"),
                "music_source":p["brief"].get("music_source"),
                "music_remix_available":bool(status == "complete" and p.get("output")
                    and (p.get("plan") or {}).get("dialogue_enabled") is False
                    and ((p.get("edit") or {}).get("music") or {}).get("source") == "original_procedural"
                    and p["edit"]["music"].get("mix") != "audible-v2"),
                "new_character_kind":p["brief"].get("new_character_kind","auto"),
                "stage":stage, "message":message, "collection_notice":p.get("collection_notice"), "scenes":scenes,
                "current_scene_id":p.get("current_scene_id"), "available_actions":actions,
                "manual_interventions":sum(not event.get("action","").startswith("approve-") for event in p["operator_events"])
                    if "operator_events" in p else None,
                "estimate_usd":p["config"].get("estimate_usd"), "actual_usd":actual,
                "estimate_note":p["config"].get("estimate_note",""),
                "previous_outputs":[{"url":base+name,"generation":int(name[6:-4])}
                                    for name in p.get("prior_outputs",[]) if re.fullmatch(r"final-[0-9]+\.mp4",name)],
                "approved_usd":p.get("approval",{}).get("max_cost_usd"),
                "project_exposure_usd":str(costs["exposure"]), "usage_calculated_usd":str(costs["usage_usd"]),
                "usage_calculated_count":costs["settled_count"], "invoice_verified":False,
                "cost_categories":costs["categories"], "retake_exposure_usd":str(costs["retake_exposure"]),
                "quoted_usd":str(sum(money(i["bound_usd"]) for i in ledger if i["status"] != "not_sent")),
                "output_url":base + p["output"] if p.get("output") else None}

    def command(self, identifier, action, data):
        if action == "set-cover":
            return studio_covers.change(self,identifier,data)
        if action == "set-title":
            from .studio_title_preference import change_preference
            return change_preference(self,identifier,data)
        if action == "delete":
            from .studio_delete import remove_project
            return remove_project(self, identifier, data)
        if "top_title_enabled" in data and (action not in {"save-edit","regenerate"} or type(data["top_title_enabled"]) is not bool):
            raise StudioError("장면 재생성 또는 편집본 저장에서 상단 제목 표시 여부를 선택하세요.")
        if action != "regenerate" and ("retake_direction" in data or "reference_previous" in data):
            raise StudioError("장면 재생성에서 수정 지시와 참조 화면을 선택하세요.")
        folder = self.folder(identifier)
        current = self.view(identifier)
        if action not in current["available_actions"]:
            raise StudioError("현재 작품 상태에서 실행할 수 없는 작업입니다.")
        if action == "pause":
            safe_path(folder / "pause", folder).touch()
            return self.view(identifier)
        if action not in {"collect","save-edit","save-captions","confirm-start"}:
            if data.get("consent") is not True or data.get("external_references") is not True:
                raise StudioError("이번 작품의 API 비용과 참조 자료 전송 동의가 필요합니다.")
            limit = money(data.get("max_cost_usd"))
            if limit <= 0:
                raise StudioError("이번 작품의 최대 승인액을 확인하세요.")
        elif action=="collect" and data:
            raise StudioError("접수된 장면은 저장된 기록으로만 수신할 수 있습니다.")
        lock = FileLock(folder / "worker.lock", timeout=0, thread_local=False)
        try:
            lock.acquire()
        except Timeout:
            raise StudioError("이 작품을 이미 처리하고 있습니다.") from None
        try:
            p = self.read(identifier)
            if p["updated_at"] != current["updated_at"]:
                raise StudioError("작품 상태가 변경됐습니다. 현재 상태를 확인하세요.")
            checkpoint = p.get("approval_step")
            if action == "resume" and (checkpoint or "step_token" in data):
                if limit < money(current["project_exposure_usd"]):
                    raise StudioError("현재 사용액과 미확정 비용을 포함한 한도를 입력해 주세요.")
                if not approve_step(p, data):
                    raise StudioError("확인 중인 단계가 바뀌었습니다. 최신 화면을 확인하세요.")
            if action == "approve-script":
                if not needs_script_approval(p):
                    raise StudioError("승인을 기다리는 대본이 없습니다.")
                if limit < money(current["project_exposure_usd"]):
                    raise StudioError("작품의 최대 승인액은 이미 사용했거나 미확정인 비용 이상이어야 합니다.")
                p["script_approved_at"] = datetime.now(UTC).isoformat()
            if action != "start" and "operator_events" in p:
                p["operator_events"].append({"action":("approve-"+checkpoint["kind"] if checkpoint and action=="resume" else action),"stage":p["stage"],"scene_id":checkpoint["scene_id"] if checkpoint else data.get("scene_id"),
                                             "reason":current.get("message"),"at":datetime.now(UTC).isoformat()})
            if action == "confirm-start":
                from .studio_image_review import confirm_start
                confirm_start(p,data,self.runtime.images(p))
                save(folder,p)
                lock.release()
                return self.view(identifier)
            if action == "save-captions":
                from .studio_caption_revision import save_caption_revision
                save_caption_revision(self,folder,p,data)
                self._save_movie(folder, p)
                lock.release()
                return self.view(identifier)
            if action == "save-edit":
                from .studio_reviewed_output import save_reviewed
                from .studio_title_preference import preference
                preferred=preference(folder,p)
                if preferred["revision"] and not data.get("music_only"):
                    if "top_title_enabled" in data and data["top_title_enabled"] != preferred["enabled"]:
                        raise StudioError("다른 화면에서 제목 설정을 바꿨습니다. 최신 설정을 확인하세요.")
                    data={**data,"top_title_enabled":preferred["enabled"]}
                save_reviewed(self,folder,p,data)
                self._save_movie(folder, p)
                lock.release()
                return self.view(identifier)
            if action == "collect":
                p.setdefault("collection_return",[current["status"],p["message"]])
                p.update(status="collecting",message="접수된 장면 영상을 받아오고 있습니다.",collection_notice="")
                save(folder,p)
                with self._mutex:
                    self._futures[identifier] = self._pool.submit(copy_context().run,self._collect,folder,p,lock)
                return self.view(identifier)
            if "listened_clip" in data and (action != "resume" or not current.get("listen_clip")):
                raise StudioError("다시 들을 장면을 확인하세요.")
            from .studio_image_review import compact_board_retry
            if action == "edit-start":
                from .studio_image_review import queue_start_edit
                if limit < money(current["project_exposure_usd"]) or limit > money(p["approval"]["max_cost_usd"]):
                    raise StudioError("이미지 수정은 기존 작품 승인액 안에서만 가능합니다.")
                queue_start_edit(p,data)
            elif action == "resume" and (retry := compact_board_retry(p)):
                if "reviewed_board" in data or limit < money(current["project_exposure_usd"]):
                    raise StudioError("이미지 수정 상태와 사용액을 다시 확인하세요.")
                p["compact_board_source"]=retry["source"]
                row = p["scenes"][retry["number"]-1]
                row.update(status="planned")
                row.pop("quality_verdict",None)
                row.pop("quality_message",None)
                p["operator_events"][-1].update(action="repair-board",stage="storyboard",**retry)
            elif action == "resume" and current.get("held_board"):
                from .studio_image_review import accept_board
                if limit < money(current["project_exposure_usd"]):
                    raise StudioError("기존 사용액과 미확정 비용을 확인하세요.")
                accept_board(p,data)
            elif "reviewed_board" in data:
                raise StudioError("현재 보류된 이미지가 아닙니다.")
            elif action == "resume" and p["status"] == "needs_review":
                from .studio_visual_recheck import candidate, matches_clip, wordless_candidate
                ambient = wordless_candidate(p)
                if current.get("listen_clip"):
                    idx,expected = wordless_candidate(p,listening=True)
                    if (data.get('listened_clip') != expected or data.get('expected_updated_at') != p['updated_at']
                            or limit < money(current['project_exposure_usd'])):
                        raise StudioError("현재 장면의 원본 음향과 승인 금액을 확인하세요.")
                    p['operator_events'][-1].update(action='confirm-wordless',**expected)
                    original = p['scenes'][idx]['speech_review']
                    ambient = idx,dict(status='pass',reason='원본 청취 후 대사 없음 확인',cues=[],
                                       evidence={**original['evidence'],'operator_confirmed_wordless':True})
                selected = ambient or candidate(p)
                if not selected:
                    raise StudioError("보관한 촬영본을 다시 검수할 수 없습니다.")
                idx,rid = selected
                row = p["scenes"][idx]
                if not matches_clip(folder,row):
                    raise StudioError("촬영 원본의 해시가 달라 재검수할 수 없습니다.")
                if ambient:
                    row['ambient_reassessment'] = {'pending':True, 'original':row['speech_review'], 'sha256':row['sha256'],
                                                   'review_receipt':f"s{idx+1}-t{row['attempt']}:qc"}
                    row.update(status='downloaded', speech_review=rid)
                else:
                    row.update(status="downloaded",visual_recheck=rid)
            if action == "regenerate":
                index, settings = retake_settings(p, folder, data)
                self.runtime.invalidate(p, data.get("scene_id"))
                if "top_title_enabled" in data or "fixed_top_title" in p["config"]:
                    from .studio_title_layout import set_project_title_option
                    set_project_title_option(p, data.get("top_title_enabled",p["config"].get("fixed_top_title",False)))
                target = p["scenes"][index]
                target.pop("auto_reference",None)
                target.pop("compare_previous",None)
                if "reference_previous" in data and not data["reference_previous"]:
                    target.pop("reference_previous", None)
                    target.pop("reference_previous_sha256", None)
                target.update(settings)
            if "scene_revisions" in data:
                if action != "resume":
                    raise StudioError("저장한 작품의 재개 단계에서 장면 연출을 수정하세요.")
                revise_storyboard(p,data["scene_revisions"],data.get("rejected_draft_id"))
            if data.get("prior_claude_review_token"):
                from .studio_prior_review import preview, token
                sessions = getattr(getattr(self.runtime,"state",None),"sessions",None)
                grant = preview(self,p,sessions)
                if (action not in {"start","resume","approve-script","edit-start"} or not grant or token(grant) != data["prior_claude_review_token"]):
                    raise StudioError("이전 Claude 요청 기록이 변경됐습니다. 현재 작품의 미확정 금액을 다시 확인하세요.")
                p["prior_claude_grant"] = grant
            p["approval"] = {"max_cost_usd":str(limit),"external_references":True,"at":datetime.now(UTC).isoformat()}
            if action == "approve-script":
                p["stage"] = "casting"
            p.update(status="running",message="저장된 제작 단계를 확인하고 있습니다.")
            safe_path(folder / "pause", folder).unlink(missing_ok=True)
            save(folder, p)
            with self._mutex:
                self._futures = {k:v for k,v in self._futures.items() if not v.done()}
                self._futures[identifier] = self._pool.submit(copy_context().run, self._run, folder, p, lock)
        except BaseException:
            lock.release()
            raise
        return self.view(identifier)

    def _collect_received(self,folder,p):
        before = sum(bool(s.get('clip')) for s in p['scenes'])
        try:
            while not self._stop.is_set():
                if not self.runtime.collect(folder,p):
                    break
                self._stop.wait(self.poll_seconds)
            count = sum(bool(s.get('clip')) for s in p['scenes'])-before
            p['collection_notice'] = f"접수된 영상 {count}개를 새로 받았습니다."
        except Exception:
            p['collection_notice'] = "영상 수신을 완료하지 못했습니다. 저장된 접수 기록으로 다시 확인할 수 있습니다."
        finally:
            p['status'],p['message'] = p.pop('collection_return')

    def _collect(self,folder,p,lock):
        try:
            self._collect_received(folder,p)
            save(folder,p)
        finally:
            lock.release()

    def _run(self, folder, p, lock):
        committed = False
        try:
            while not self._stop.is_set() and not (folder / "pause").exists():
                sessions = getattr(getattr(self.runtime,"state",None),"sessions",None)
                try:
                    still_only = bool(p.get("still_edit"))
                    wait = self.runtime.advance(folder, p, Journal(folder,p,sessions))
                    if still_only and p["status"] not in {"paused","needs_review"}:
                        raise StudioError("시작 이미지 확인을 위해 중단했습니다.")
                except PauseRequested:
                    break
                if p["status"]=="complete":
                    self._save_movie(folder, p)
                    committed = True
                    return
                if p["status"] == "needs_review" and any(r["status"] == "submitted" and r.get("receipt") for r in p["scenes"]):
                    p["collection_return"] = [p["status"],p["message"]]
                    p.update(status="collecting",message="검수 중단 전에 이미 접수한 나머지 장면을 받고 있습니다.")
                    save(folder,p)
                    self._collect_received(folder,p)
                if p["status"] != "running":
                    # The finally block publishes this checkpoint once, before unlocking.
                    # A second save would invalidate the version already shown by polling.
                    return
                save(folder,p)
                if wait:
                    self._stop.wait(self.poll_seconds)
            if (folder/"pause").exists() and "operator_events" in p:
                p["operator_events"].append({"action":"pause","stage":p["stage"],
                                             "scene_id":p.get("current_scene_id"),"at":datetime.now(UTC).isoformat()})
            p.update(status="paused",message="완료된 결과와 공급사 접수 기록을 보관했습니다.")
        except Exception as exc:
            p.update(status="error",message=str(exc) if isinstance(exc, StudioError)
                     else "이 단계를 완료하지 못했습니다. 접수 기록과 저장된 결과를 확인하세요.")
        finally:
            try:
                if not committed:
                    save(folder,p)
            finally:
                lock.release()

    @staticmethod
    def caption_assets(p):
        if p.get("brief", {}).get("dialogue_enabled", True) is False:
            return {}
        directory = p.get("caption_directory", "")
        from .studio_caption_revision import EDIT_DIRECTORY
        if not p.get("output") or not EDIT_DIRECTORY.fullmatch(directory or ""):
            return {}
        return {f"final-{p['generation']}.{kind}": Path(directory)/name
                for kind,name in (p.get("edit",{}).get("sidecars") or {}).items()
                if kind in {"srt","ass","json"} and name == "captions."+kind}

    def media(self, identifier, filename):
        p = self.read(identifier)
        if match := studio_covers.COVER.fullmatch(filename):
            folder = self.folder(identifier)
            info = studio_covers.read(folder,p)
            if info and filename in (info["files"][k] for k in studio_covers.SLOTS):
                path = safe_path(folder/filename,folder)
                if studio_covers.digest(path)==match[1]:
                    return path
            raise StudioError("저장된 썸네일이 없습니다.")
        if filename in self.caption_assets(p):
            folder = self.folder(identifier)
            return safe_path(folder/self.caption_assets(p)[filename],folder)
        names = {x["clip"] for x in p["scenes"] if x.get("clip")}
        names.update(p.get("prior_outputs",[]))
        if p.get("output"):
            names.add(p["output"])
        if filename not in names or Path(filename).name != filename:
            raise StudioError("저장된 영상이 없습니다.")
        return safe_path(self.folder(identifier) / filename, self.root)
