"""Direct Post for completed local videos, using the connected Windows user's account."""
import hashlib
import re
from datetime import timedelta
from io import BytesIO

from sqlalchemy import select

from newsflow.db.models import IntelligenceRun, utcnow
from newsflow.meta.media import resolve_content
from newsflow.oauth.tiktok_protocol import TikTokError
from .official_transport import OfficialHTTPS, TransportOutcomeUnknown
from .platforms import TikTokPublisher
from .service import PublishingError

KIND = "tiktok_direct_post"
LABELS = {"sending": "전송 중", "processing": "TikTok 처리 중", "published": "게시 완료",
          "failed": "게시 실패", "unknown": "결과 확인 필요"}


class TikTokDirect:
    def __init__(self, state, inspector):
        self.state, self.inspector = state, inspector

    def client(self, account):
        auth = self.state.tiktok
        with auth._lock:
            _, token, identity, _, _ = auth._stored(account)
            if token.expires_at <= utcnow() + timedelta(minutes=1):
                auth.refresh(account, consent=True)
                _, token, identity, _, _ = auth._stored(account)
            return TikTokPublisher(OfficialHTTPS("tiktok", token.access_token, tiktok_direct=True)), identity

    def media(self, project):
        asset = resolve_content(self.state, project)
        if asset["kind"] != "video":
            raise PublishingError("완성된 영상을 선택하세요.")
        return asset

    def creator(self, project, account):
        client, _ = self.client(account)
        creator = client.creator()
        asset = self.media(project)
        length = self.inspector.inspect(asset["path"])["duration"]
        return {"name": creator["creator_nickname"], "choices": creator["privacy_level_options"],
                "disabled": {k:creator.get(k+"_disabled") is not False for k in ("comment","duet","stitch")},
                "maximum": creator["max_video_post_duration_sec"], "duration": length, "sha": asset["sha256"]}

    def jobs(self, project):
        with self.state.sessions() as db:
            rows = db.scalars(select(IntelligenceRun).where(IntelligenceRun.kind == KIND,
                IntelligenceRun.options["project"].as_string() == project).order_by(IntelligenceRun.id.desc()))
            return [self.view(row) for row in rows]

    @staticmethod
    def view(row):
        return {"id":row.id,"state":row.status,"message":row.message,"account":row.options["account"],
                "url":row.result.get("url"),"checkable":bool(row.result.get("reference")) and row.status in {"unknown","processing"}}

    def record(self, job, status, message=None, **values):
        with self.state.sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = db.get(IntelligenceRun, job)
            if row.status not in {"published","failed"}:
                row.result = {**row.result, **values}
                row.status, row.message = status, message or LABELS[status]
                if status in {"published","failed"}:
                    row.finished_at = utcnow()
            return self.view(row)

    def post(self, project, account, sha, caption, options, ai):
        if not caption.strip() or not options.get("music_consent"):
            raise PublishingError("게시 문구와 음악 사용 동의를 확인하세요.")
        client, identity = self.client(account)
        asset = self.media(project)
        if sha != asset["sha256"]:
            raise PublishingError("영상이 변경됐습니다. 다시 선택하세요.")
        duration = self.inspector.inspect(asset["path"])["duration"]
        raw = asset["path"].read_bytes()
        if hashlib.sha256(raw).hexdigest() != sha:
            raise PublishingError("검토한 영상과 파일이 다릅니다.")
        with self.state.sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            prior = db.scalar(select(IntelligenceRun).where(IntelligenceRun.kind == KIND,
                IntelligenceRun.options["identity"].as_string() == identity,
                IntelligenceRun.options["sha"].as_string() == sha,
                IntelligenceRun.status != "failed").order_by(IntelligenceRun.id.desc()))
            if prior:
                return self.view(prior)
            row = IntelligenceRun(kind=KIND, provider="tiktok", status="sending", message=LABELS["sending"],
                options={"project":project,"identity":identity,"sha":sha,"account":account,"caption":caption,
                         "privacy":options["privacy"]}, evidence={"approved":True,"options":options,"ai":ai}, result={})
            db.add(row)
            db.flush()
            job = row.id
        try:
            creator = client.creator()
            upload = client.initialize(account=identity, caption=caption, size=len(raw), duration=duration,
                options=options, ai_generated=ai, creator_info=creator)
        except TransportOutcomeUnknown:
            return self.record(job, "unknown", "접수 결과를 확인할 수 없습니다. TikTok 계정을 확인하세요.")
        except PublishingError as error:
            return self.record(job, "failed", str(error))
        self.record(job, "sending", reference=upload.reference, username=creator.get("creator_username",""))
        try:
            client.upload(upload, BytesIO(raw), len(raw))
        except Exception:
            return self.record(job, "unknown", "전송 결과 확인이 필요합니다. 상태를 조회하세요.")
        self.record(job, "processing")
        try:
            return self.check(project, job)
        except (TikTokError, PublishingError):
            return self.record(job, "processing", "전송 완료 · TikTok 처리 결과를 확인하세요.")

    def check(self, project, job):
        with self.state.sessions() as db:
            row = db.get(IntelligenceRun,job)
            if not row or row.kind != KIND or row.options["project"] != project:
                raise PublishingError("해당 영상의 게시 요청을 찾지 못했습니다.")
            if not self.view(row)["checkable"]:
                return self.view(row)
            account, expected, receipt = row.options["account"], row.options["identity"], dict(row.result)
        client, identity = self.client(account)
        if identity != expected:
            raise TikTokError("identity")
        result = client.check(receipt["reference"])
        status = {"waiting":"processing","complete":"published","failed":"failed"}.get(result["status"], "unknown")
        rid, handle = result.get("remote_id"), receipt.get("username","")
        url = (f"https://www.tiktok.com/@{handle}/video/{rid}" if rid and rid.isdigit()
               and re.fullmatch(r"[A-Za-z0-9._]{1,32}", handle) else None)
        return self.record(job, status, remoteId=rid, url=url)

    def recover(self):
        with self.state.sessions.begin() as db:
            for job in db.scalars(select(IntelligenceRun).where(IntelligenceRun.kind==KIND, IntelligenceRun.status=="sending")):
                job.status, job.message = "unknown", "전송 중 종료됐습니다. 기존 게시 결과를 확인하세요."
