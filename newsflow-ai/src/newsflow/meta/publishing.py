"""Durable per-account publications. Only confirmed empty Reel transfers may be repaired."""

import json

from uuid import uuid4

from sqlalchemy import select

from newsflow.db.models import AppSetting, utcnow

from .contracts import MetaError, fingerprint
from .models import MetaPublication
from .permalinks import receipt_links, save_link


def _empty_reel(status, container):
    """IN_PROGRESS alone (even with zero bytes) is not proof of a failed upload."""
    if status.get("id") != container or status.get("status_code") != "IN_PROGRESS":
        return False
    video = status.get("video_status")
    if not isinstance(video, dict):
        return False
    upload = video.get("uploading_phase")
    processing = video.get("processing_phase")
    if not isinstance(upload, dict) or not isinstance(processing, dict):
        return False
    errors = upload.get("errors")
    return (
        upload.get("status") == processing.get("status") == "error"
        and all(type(upload.get(k)) is int and upload[k] == 0 for k in ("bytes_transferred", "source_file_size"))
        and isinstance(errors, list) and bool(errors)
        and all(isinstance(e, dict) and e.get("code") == 1363008 for e in errors)
    )


class MetaPublishing:
    def __init__(self, connections, graph, resolver, delivery, *, ffmpeg=None):
        self.accounts, self.graph, self.resolve, self.delivery = connections, graph, resolver, delivery
        self.ffmpeg = ffmpeg
        self.sessions, self.owner = connections.sessions, connections.owner

    def owned(self, db, identifier):
        row = db.scalar(
            select(MetaPublication).where(
                MetaPublication.id == identifier, MetaPublication.owner == self.owner
            )
        )
        if row is None:
            raise MetaError("not_found")
        return row

    @staticmethod
    def can_retry(r):
        if r.platform != "instagram" or r.remote_id:
            return False
        if r.state == "upload_failed" and r.error_code == "rejected":
            return r.media_kind == "video" and bool(r.container_id)
        return r.state == "failed" and r.error_code == "media" and not r.container_id

    @staticmethod
    def view(r):
        return {
            "id": r.id,
            "connectionId": r.connection_id,
            "platform": r.platform,
            "targetId": r.target_id,
            "contentId": r.content_id,
            "state": r.state,
            "caption": r.caption,
            "remoteId": r.remote_id,
            "errorCode": r.error_code,
            "canRetry": MetaPublishing.can_retry(r),
            "canCheck": bool(
                r.container_id
                and r.platform == "instagram"
                and r.state in {"upload_unknown", "upload_failed"}
            ),
            "createdAt": r.created_at.isoformat(),
            "publishedAt": r.published_at.isoformat() if r.published_at else None,
        }

    def list(self):
        with self.sessions() as db:
            rows = [
                self.view(r)
                for r in db.scalars(
                    select(MetaPublication)
                    .where(MetaPublication.owner == self.owner)
                    .order_by(MetaPublication.created_at.desc())
                    .limit(100)
                )
            ]
            links = receipt_links(db, [r["id"] for r in rows if r["state"] == "published" and r["platform"] == "instagram"])
            return [{**r, "permalink": links.get(r["id"])} for r in rows]

    def prepare(self, content_id, targets, caption, *, reviewed=False):
        if reviewed is not True:
            raise MetaError("consent")
        if (
            not isinstance(targets, list)
            or not 1 <= len(targets) <= 20
            or not all(isinstance(t, dict) for t in targets)
            or len({(t.get("connectionId"), t.get("platform")) for t in targets}) != len(targets)
        ):
            raise MetaError("invalid")
        if not isinstance(caption, str) or not caption.strip() or len(caption) > 2200:
            raise MetaError("invalid")
        media = self.resolve(content_id)
        prepared = []
        # Preflight every target before saving any; no token read or network.
        with self.sessions() as db:
            for t in targets:
                if set(t) != {"connectionId", "platform"} or t["platform"] not in {"facebook", "instagram"}:
                    raise MetaError("invalid")
                account = self.accounts.owned(db, t["connectionId"])
                ready = self.accounts.readiness(account, t["platform"])
                if ready != "connected":
                    raise MetaError(ready)
                prepared.append(
                    (
                        account.id,
                        account.revision,
                        t["platform"],
                        account.page_id if t["platform"] == "facebook" else account.instagram_id,
                    )
                )
        result = []
        with self.sessions() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            for account, revision, platform, target in prepared:
                digest = fingerprint([content_id, media["sha256"], caption, platform, target])
                row = db.scalar(
                    select(MetaPublication).where(
                        MetaPublication.owner == self.owner,
                        MetaPublication.connection_id == account,
                        MetaPublication.platform == platform,
                        MetaPublication.fingerprint == digest,
                    )
                )
                if row is None:
                    row = MetaPublication(
                        id=uuid4().hex,
                        owner=self.owner,
                        connection_id=account,
                        connection_revision=revision,
                        target_id=target,
                        platform=platform,
                        content_id=content_id,
                        media_sha256=media["sha256"],
                        media_kind=media["kind"],
                        caption=caption,
                        fingerprint=digest,
                        state="draft",
                    )
                    db.add(row)
                    db.flush()
                result.append(self.view(row))
            db.commit()
        if content_id.startswith('export:') and media['kind'] == 'video':
            from newsflow.meta.export_preview import retain_preview
            from newsflow.video.engine import RenderError
            try:
                retain_preview(self.sessions, self.owner, media)
            except (OSError, ValueError, RenderError):
                pass  # Poster extraction is optional; the publication draft is already saved.
        return result

    def configure_storage(self, identifier, put_url, get_url, expires):
        with self.accounts.lock, self.sessions() as db:
            row = self.owned(db, identifier)
            if row.state != "draft":
                raise MetaError("pending")
            media = self.resolve(row.content_id)
            if media["sha256"] != row.media_sha256 or media["kind"] != row.media_kind:
                raise MetaError("media")
            self.delivery.links.configure(row.media_sha256, put_url, get_url, expires)

    def direct(self, platform, kind):
        return bool(hasattr(self.graph, "supports_direct") and self.graph.supports_direct(platform, kind))

    def transfer_modes(self):
        with self.sessions() as db:
            return {
                r.id: "direct" if self.direct(r.platform, r.media_kind) else (
                    "local" if getattr(self.delivery, "local", None) and self.delivery.local.enabled() else "storage"
                )
                for r in db.scalars(select(MetaPublication).where(MetaPublication.owner == self.owner))
            }

    def storage_states(self):
        if not hasattr(self.delivery, "available"):
            return {r["id"]: self.delivery.ready() for r in self.list()}
        with self.sessions() as db:
            return {
                r.id: self.direct(r.platform, r.media_kind) or self.delivery.available(r.media_sha256)
                for r in db.scalars(select(MetaPublication).where(MetaPublication.owner == self.owner)).all()
            }

    def _claim(self, identifier, allowed, next_state):
        with self.sessions() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = self.owned(db, identifier)
            if row.state not in allowed:
                raise MetaError("unknown" if "unknown" in row.state else "pending")
            snapshot = {c.name: getattr(row, c.name) for c in row.__table__.columns}
            if self.can_retry(row):
                key = "meta.publication.attempts." + row.id
                record = db.get(AppSetting, key)
                attempts = json.loads(record.value) if record else []
                attempts.append({"state": row.state, "errorCode": row.error_code,
                                 "containerId": row.container_id, "updatedAt": row.updated_at.isoformat()})
                value = json.dumps(attempts)
                if record:
                    record.value = value
                else:
                    db.add(AppSetting(key=key, value=value))
                row.error_code = None
                row.container_id = None
            row.state = next_state
            row.updated_at = utcnow()
            db.commit()
            return snapshot

    def _set(self, identifier, state, *, expected=None, container=None, permalink=None, diagnostics=None,
             track_reel=False, **changes):
        with self.sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = self.owned(db, identifier)
            if expected is not None and row.state != expected:
                return self.view(row)
            if container is not None and row.container_id != container:
                return self.view(row)
            row.state = state
            row.updated_at = utcnow()
            for k, v in changes.items():
                setattr(row, k, v)
            if track_reel and row.container_id and row.platform == "instagram" and row.media_kind == "video":
                key = "ig.transfer." + identifier
                record = db.get(AppSetting, key)
                if not record:
                    db.add(AppSetting(key=key, value=row.container_id))
                elif not record.value.startswith("used:"):
                    record.value = row.container_id
            if permalink and state == "published" and row.platform == "instagram":
                save_link(db, identifier, permalink)
            if diagnostics:
                db.merge(AppSetting(key="meta.publication.error." + identifier,
                                    value=json.dumps(diagnostics)))
            return self.view(row)

    def _error(self, identifier, row, error):
        code = error.code if isinstance(error, MetaError) else "unknown"
        self.accounts.invalidate(row["connection_id"], code)
        with self.sessions() as db:
            upload_only = self.owned(db, identifier).state == "uploading"
        state = "unknown" if code == "unknown" else "failed"
        return self._set(identifier, "upload_" + state if upload_only else state, error_code=code,
                         track_reel=upload_only and code == "rejected",
                         diagnostics=error.diagnostics if isinstance(error, MetaError) else None)

    def _token(self, row):
        token, target, _revision = self.accounts.credential(
            row["connection_id"], row["platform"], row["connection_revision"]
        )
        if target != row["target_id"]:
            raise MetaError("identity")
        return token

    def send(self, identifier, *, consent=False, retry=False):
        with self.accounts.lock:
            if consent is not True:
                raise MetaError("consent")
            # Check local availability before claiming an external operation.
            with self.sessions() as db:
                current = self.owned(db, identifier)
                if current.state != "draft" and not (retry is True and self.can_retry(current)):
                    raise MetaError("pending")
                media = self.resolve(current.content_id)
                if media["sha256"] != current.media_sha256 or media["kind"] != current.media_kind:
                    raise MetaError("media")
            direct = self.direct(current.platform, current.media_kind)
            if current.state == "upload_failed":
                # Only the binary transfer was rejected. An uploaded IG container
                # never publishes itself. Reuse it if it has since finished.
                token = self._token({c.name: getattr(current, c.name) for c in current.__table__.columns})
                status = self._container_status(current.container_id, token, direct)
                if status.get("status_code") == "FINISHED":
                    return self._set(identifier, "ready", expected="upload_failed", container=current.container_id, error_code=None)
                if status.get("status_code") == "IN_PROGRESS":
                    if _empty_reel(status, current.container_id):
                        return self.check(identifier, recover_empty=True)
                    return self._pending_upload(identifier, current.container_id)
                if status.get("status_code") not in {"EXPIRED", "ERROR"}:
                    raise MetaError("unknown")
            if not direct and not (
                self.delivery.available(media["sha256"])
                if hasattr(self.delivery, "available")
                else self.delivery.ready()
            ):
                raise MetaError("configuration")
            row = self._claim(identifier, {current.state}, "sending")
            try:
                token = self._token(row)
                if direct:
                    from .direct_upload import read_media

                    raw = read_media(media["path"], row["media_sha256"], row["media_kind"])
                    if row["platform"] == "facebook":
                        data = self.graph.upload_file(
                            row["target_id"], token, raw, row["media_kind"], row["caption"]
                        )
                        return self._set(
                            identifier, "published_unverified", remote_id=self._id(data, prefer="post_id")
                        )
                    if row["state"] == "upload_failed":
                        from .reel_media import upload_copy

                        raw = upload_copy(raw, ffmpeg=self.ffmpeg)
                    data = self.graph.call(
                        "POST",
                        row["target_id"] + "/media",
                        token,
                        {"caption": row["caption"], "media_type": "REELS", "upload_type": "resumable"},
                    )
                    container = self._id(data)
                    self._set(identifier, "uploading", container_id=container)
                    self.graph.upload_reel(container, token, raw)
                    return self._set(identifier, "processing", expected="uploading", container=container,
                                     track_reel=True)
                url = self.delivery.upload(media["path"], row["media_sha256"], row["media_kind"])
                if row["platform"] == "instagram":
                    payload = {"caption": row["caption"]}
                    payload.update(
                        {"image_url": url}
                        if row["media_kind"] == "image"
                        else {"video_url": url, "media_type": "REELS"}
                    )
                    data = self.graph.call("POST", row["target_id"] + "/media", token, payload)
                    return self._set(identifier, "processing", container_id=self._id(data))
                suffix = "photos" if row["media_kind"] == "image" else "videos"
                payload = (
                    {"url": url, "message": row["caption"], "published": "true"}
                    if suffix == "photos"
                    else {"file_url": url, "description": row["caption"], "published": "true"}
                )
                data = self.graph.call("POST", row["target_id"] + "/" + suffix, token, payload)
                return self._set(
                    identifier, "published_unverified", remote_id=self._id(data, prefer="post_id")
                )
            except Exception as error:  # noqa: BLE001 - never expose provider, credential or native exception details
                result = self._error(identifier, row, error)
                if result["state"] == "upload_failed" and result["errorCode"] == "rejected":
                    return self.check(identifier, recover_empty=True)
                return result

    def _pending_upload(self, identifier, container):
        # A binary upload error and an active Instagram container conflict.
        # Keep that container checkable, without permitting another upload.
        return self._set(identifier, "upload_unknown", expected="upload_failed",
                         container=container, error_code=None)

    @staticmethod
    def _id(data, prefer="id"):
        import re

        value = data.get(prefer) or data.get("id")
        if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9_]{0,80}", value):
            raise MetaError("unknown")
        return value

    def _container_status(self, container, token, detailed):
        if detailed:
            try:
                data = self.graph.call("GET", container, token, {"fields": "status_code,video_status"})
            except MetaError as exc:
                if exc.code != "rejected":
                    raise
                # Older API versions may only expose the overall status.
            else:
                if "id" in data and data["id"] != container:
                    raise MetaError("identity")
                return data
        return self.graph.call("GET", container, token, {"fields": "status_code"})

    def _repair_empty(self, row):
        """Only within an approved send/dispatch. Never create or publish a container here."""
        from .direct_upload import read_media

        identifier, container = row["id"], row["container_id"]
        key = "ig.transfer." + identifier
        with self.accounts.lock:
            with self.sessions() as db:
                record = db.get(AppSetting, key)
                eligible = record is not None and record.value == container
            if row["remote_id"] or row["published_at"]:
                return self.list_one(identifier)
            if not eligible:
                return self._set(identifier, "upload_unknown", expected=row["state"], container=container,
                                 error_code="unknown")
            try:
                media = self.resolve(row["content_id"])
                if media["kind"] != "video" or media["sha256"] != row["media_sha256"]:
                    raise MetaError("media")
                raw = read_media(media["path"], row["media_sha256"], "video")
            except Exception:
                return self._set(identifier, "upload_unknown", expected=row["state"], container=container,
                                 error_code="media")
            token = self._token(row)
            # Recheck after reading the file and waiting for any concurrent sender.
            fresh = self._container_status(container, token, True)
            if not _empty_reel(fresh, container):
                if fresh.get("status_code") == "FINISHED":
                    return self._set(identifier, "ready", expected=row["state"], container=container, error_code=None)
                return self._set(identifier, "upload_unknown", expected=row["state"], container=container,
                                 error_code="unknown")
            with self.sessions.begin() as db:
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                current = self.owned(db, identifier)
                marker = db.get(AppSetting, key)
                if (not marker or marker.value != container or current.remote_id or current.published_at
                        or any(getattr(current, k) != row[k] for k in (
                            "state", "container_id", "target_id", "connection_id", "connection_revision",
                            "media_sha256", "fingerprint", "updated_at"))):
                    return self.view(current)
                duplicate = db.scalar(select(MetaPublication.id).where(
                    MetaPublication.id != identifier, MetaPublication.owner == self.owner,
                    MetaPublication.platform == "instagram", MetaPublication.target_id == current.target_id,
                    MetaPublication.media_sha256 == current.media_sha256,
                    MetaPublication.state.not_in(("draft", "failed", "upload_failed")),
                ))
                if duplicate:
                    current.state, current.error_code = "upload_unknown", "unknown"
                    current.updated_at = utcnow()
                    return self.view(current)
                # Commit before network I/O. A crash or lost response cannot grant a second repair.
                marker.value = "used:" + container
                current.state, current.error_code = "uploading", None
                current.updated_at = utcnow()
            try:
                self.graph.upload_reel(container, token, raw)
            except Exception:
                return self._set(identifier, "upload_unknown", expected="uploading", container=container,
                                 error_code="unknown")
            result = self._set(identifier, "processing", expected="uploading", container=container,
                               error_code=None)
            return dict(result, emptyRecovery="sent")

    def check(self, identifier, *, recover_empty=False):
        with self.sessions() as db:
            entity = self.owned(db, identifier)
            row = {c.name: getattr(entity, c.name) for c in entity.__table__.columns}
        if row["state"] == "published":
            return self.list_one(identifier)
        if row["state"] not in {"processing", "published_unverified", "ready"} and not (
            row["state"] in {"upload_unknown", "upload_failed"}
            and row["container_id"]
            and row["platform"] == "instagram"
        ):
            raise MetaError("unknown")
        try:
            token = self._token(row)
            if row["platform"] == "instagram" and row["state"] != "published_unverified":
                detailed = (recover_empty is True and row["media_kind"] == "video"
                            and row["state"] in {"processing", "upload_failed", "upload_unknown"}
                            and self.direct("instagram", "video"))
                data = self._container_status(row["container_id"], token, detailed)
                state = data.get("status_code")
                if detailed and _empty_reel(data, row["container_id"]):
                    return self._repair_empty(row)
                if state == "FINISHED":
                    return self._set(identifier, "ready", expected=row["state"], container=row["container_id"], error_code=None)
                if state in {"ERROR", "EXPIRED"}:
                    failed = "upload_failed" if row["media_kind"] == "video" else "failed"
                    return self._set(identifier, failed, expected=row["state"], container=row["container_id"], error_code="rejected")
                if state != "IN_PROGRESS":
                    raise MetaError("unknown")
                if row["state"] == "upload_failed":
                    return self._pending_upload(identifier, row["container_id"])
                return self.list_one(identifier)
            fields = (
                "id,permalink"
                if row["platform"] == "instagram"
                else "id,status,published"
                if row["media_kind"] == "video"
                else "id,is_published"
            )
            data = self.graph.call("GET", row["remote_id"], token, {"fields": fields})
            if data.get("id") != row["remote_id"]:
                raise MetaError("identity")
            if row["platform"] == "facebook":
                confirmed = (
                    (data.get("published") is True and data.get("status", {}).get("video_status") == "ready")
                    if row["media_kind"] == "video"
                    else data.get("is_published") is True
                )
                if not confirmed:
                    return self._set(
                        identifier, "published_unverified", expected=row["state"], error_code=None
                    )
            return self._set(
                identifier, "published", error_code=None, published_at=utcnow(), expected=row["state"], permalink=data.get("permalink")
            )
        except MetaError as error:
            # A failed GET never discards IDs or permits another POST.
            self.accounts.invalidate(row["connection_id"], error.code)
            if row["state"] == "upload_failed":
                return self.list_one(identifier)
            return self._set(identifier, row["state"], error_code=error.code, expected=row["state"], container=row["container_id"])

    def publish(self, identifier, *, consent=False):
        with self.accounts.lock:
            if consent is not True:
                raise MetaError("consent")
            row = self._claim(identifier, {"ready"}, "publishing")
            try:
                if row["platform"] != "instagram":
                    raise MetaError("invalid")
                token = self._token(row)
                data = self.graph.call(
                    "POST", row["target_id"] + "/media_publish", token, {"creation_id": row["container_id"]}
                )
                return self._set(identifier, "published_unverified", remote_id=self._id(data))
            except Exception as error:  # noqa: BLE001 - never expose provider, credential or native exception details
                return self._error(identifier, row, error)

    def list_one(self, identifier):
        with self.sessions() as db:
            return self.view(self.owned(db, identifier))

    def recover(self):
        with self.sessions.begin() as db:
            rows = db.scalars(
                select(MetaPublication).where(
                    MetaPublication.owner == self.owner,
                    MetaPublication.state.in_(("sending", "uploading", "publishing")),
                )
            ).all()
            for r in rows:
                r.state = "upload_unknown" if r.state == "uploading" else "unknown"
                r.error_code = "unknown"
                r.updated_at = utcnow()
            return len(rows)
