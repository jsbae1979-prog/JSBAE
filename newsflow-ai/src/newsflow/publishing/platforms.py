"""Official platform contracts. New production connections remain explicitly blocked.

No HTTP client is constructed here. Test transports are injected, never selected by
an environment variable or a browser flag. Public documentation checked 2026-10-19.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import BinaryIO, Protocol
from urllib.parse import urlsplit

from .service import PublishingError

LABELS = {
    "youtube": "YouTube Shorts",
    "instagram": "Instagram Reels",
    "tiktok": "TikTok",
    "facebook": "Facebook Reels",
}
REQUIREMENTS = {
    "tiktok": {
        "scopes": ["video.publish"],
        "account": "TikTok creator",
        "reason": "공개 게시 앱 심사 필요. 개인·팀 전용 업로드 도구는 심사 대상에 맞지 않을 수 있습니다.",
        "url": "https://developers.tiktok.com/doc/content-sharing-guidelines",
    },
    "facebook": {
        "scopes": ["pages_show_list", "pages_read_engagement", "pages_manage_posts"],
        "account": "Facebook Page / CREATE_CONTENT",
        "reason": "Page 권한·앱 검수와 공개 게시 승인이 필요합니다. 개인 프로필은 지원하지 않습니다.",
        "url": "https://developers.facebook.com/documentation/video-api/guides/reels-publishing",
    },
}


class PlatformBlocked(PublishingError):
    pass


class PlatformTransport(Protocol):
    def request(
        self,
        method: str,
        url: str,
        *,
        payload: dict | None = None,
        stream: BinaryIO | None = None,
        headers: dict | None = None,
    ) -> dict: ...


class BlockedTransport:
    """Only a subsequent reviewed production activation may replace this boundary."""

    def request(self, *args, **kwargs) -> dict:
        raise PlatformBlocked("실계정 연결·외부 전송은 아직 활성화되지 않았습니다.")


@dataclass(frozen=True)
class UploadSession:
    reference: str
    upload_url: str

    def __repr__(self) -> str:
        return "UploadSession(<redacted>)"


def identifier(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.~-]{0,159}", value):
        raise PublishingError("플랫폼 응답 식별자를 확인하지 못했습니다.")
    return value


def upload_url(value: object, host: str) -> str:
    if not isinstance(value, str) or len(value) > 4096:
        raise PublishingError("업로드 주소를 확인하지 못했습니다.")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise PublishingError("업로드 주소 형식이 올바르지 않습니다.") from None
    if (
        parsed.scheme != "https"
        or parsed.hostname != host
        or parsed.username
        or parsed.password
        or port not in (None, 443)
        or parsed.fragment
        or not parsed.path.startswith("/")
    ):
        raise PublishingError("허용하지 않은 업로드 주소입니다.")
    return value


TIKTOK_UPLOAD_HOSTS = {"open-upload.tiktokapis.com", "upload.us.tiktokapis.com"}


def tiktok_upload_url(value):
    host = urlsplit(value).hostname if isinstance(value,str) else None
    if host not in TIKTOK_UPLOAD_HOSTS:
        raise PublishingError("TikTok 업로드 주소를 확인할 수 없습니다.")
    return upload_url(value,host)


class TikTokPublisher:
    platform = "tiktok"
    base = "https://open.tiktokapis.com/v2/post/publish"

    def __init__(self, transport: PlatformTransport | None = None):
        self.transport = transport or BlockedTransport()

    def creator(self) -> dict:
        data = self.transport.request("POST", self.base + "/creator_info/query/", payload={})
        self._ok(data)
        creator = data.get("data", {})
        if (
            not isinstance(creator.get("creator_nickname"), str)
            or not isinstance(creator.get("privacy_level_options"), list)
            or type(creator.get("max_video_post_duration_sec")) is not int
        ):
            raise PublishingError("TikTok 계정의 최신 게시 조건을 확인하지 못했습니다.")
        return creator

    @staticmethod
    def _ok(data: dict) -> None:
        if not isinstance(data, dict) or data.get("error", {}).get("code") != "ok":
            code = data.get("error", {}).get("code") if isinstance(data,dict) else None
            raise PublishingError({
                "unaudited_client_can_only_post_to_private_accounts":"TikTok 앱 심사 전에는 비공개 계정의 나만 보기 게시만 가능합니다.",
                "scope_not_authorized":"TikTok의 video.publish 권한으로 다시 연결하세요.",
                "access_token_invalid":"TikTok 계정을 다시 연결하세요.",
                "privacy_level_option_mismatch":"TikTok 공개 범위가 변경되었습니다. 계정 상태를 다시 확인하세요.",
                "rate_limit_exceeded":"TikTok 요청 한도에 도달했습니다. 잠시 후 다시 확인하세요.",
                "spam_risk_too_many_posts":"TikTok 계정의 게시 한도에 도달했습니다.",
            }.get(code, "TikTok 요청이 거절됐습니다. 계정 상태와 게시 조건을 확인하세요."))

    def initialize(
        self, *, account: str, caption: str, size: int, duration: int, options: dict, ai_generated: bool, creator_info: dict | None = None
    ) -> UploadSession:
        creator = self.creator() if creator_info is None else creator_info
        if (
            options.get("privacy") not in creator["privacy_level_options"]
            or options.get("music_consent") is not True
            or duration > creator["max_video_post_duration_sec"]
            or len(caption.encode("utf-16-le")) // 2 > 2200
            or not 0 < size <= 100 * 1024 * 1024
        ):
            raise PublishingError("TikTok 공개 범위·음악 동의·길이·100MB 전송 프로파일을 확인하세요.")
        if options.get("branded") and (
            options["privacy"] == "SELF_ONLY" or options.get("brand_consent") is not True
        ):
            raise PublishingError("유료 파트너십의 공개 범위와 정책 동의를 확인하세요.")
        chunk = size if size <= 64 * 1024**2 else 16 * 1024**2
        post = {
            "title": caption,
            "privacy_level": options["privacy"],
            "is_aigc": ai_generated,
            "brand_content_toggle": options.get("branded") is True,
            "brand_organic_toggle": options.get("own_brand") is True,
        }
        for name in ("comment", "duet", "stitch"):
            enabled = options.get("allow_" + name) is True
            if enabled and creator.get(name + "_disabled") is not False:
                raise PublishingError("계정에서 허용하지 않은 상호작용입니다.")
            post["disable_" + name] = not enabled
        result = self.transport.request(
            "POST",
            self.base + "/video/init/",
            payload={
                "post_info": post,
                "source_info": {
                    "source": "FILE_UPLOAD",
                    "video_size": size,
                    "chunk_size": chunk,
                    "total_chunk_count": size // chunk,
                },
            },
        )
        self._ok(result)
        data = result.get("data", {})
        try:
            return UploadSession(identifier(data.get("publish_id")), tiktok_upload_url(data.get("upload_url")))
        except (PublishingError, AttributeError, ValueError):
            from .official_transport import TransportOutcomeUnknown
            raise TransportOutcomeUnknown("TikTok 접수 식별자를 확인하지 못했습니다.") from None


    def upload(self, upload: UploadSession, stream: BinaryIO, size: int) -> None:
        chunk = size if size <= 64 * 1024**2 else 16 * 1024**2
        count = size // chunk
        for idx in range(count):
            start = idx * chunk
            end = size if idx == count-1 else start + chunk
            self.transport.request("PUT", tiktok_upload_url(upload.upload_url), stream=stream,
                headers={"Content-Type":"video/mp4", "Content-Length":str(end-start),
                         "Content-Range":f"bytes {start}-{end-1}/{size}"})


    def check(self, reference: str) -> dict:
        result = self.transport.request(
            "POST", self.base + "/status/fetch/", payload={"publish_id": identifier(reference)}
        )
        self._ok(result)
        data = result.get("data", {})
        status = data.get("status")
        public_ids = data.get("publicaly_available_post_id", [])
        remote_id = None
        if status == "PUBLISH_COMPLETE" and isinstance(public_ids, list) and len(public_ids) == 1:
            remote_id = identifier(str(public_ids[0]))
        return {
            "status": "complete"
            if status == "PUBLISH_COMPLETE"
            else "failed"
            if status == "FAILED"
            else "waiting"
            if status in {"PROCESSING_UPLOAD", "PROCESSING_DOWNLOAD", "SEND_TO_USER_INBOX"}
            else "unknown",
            "remote_id": remote_id,
        }  # publish_id is a request ID, never pretend it is a video ID.


class FacebookPublisher:
    platform = "facebook"
    base = "https://graph.facebook.com/v26.0"

    def __init__(self, transport: PlatformTransport | None = None):
        self.transport = transport or BlockedTransport()

    def initialize(
        self, *, account: str, caption: str, size: int, duration: int, options: dict, ai_generated: bool
    ) -> UploadSession:
        if not re.fullmatch(r"[0-9]{1,40}", account) or options.get("public_consent") is not True:
            raise PublishingError("Facebook Page와 공개 게시 동의를 확인하세요.")
        if not 3 <= duration <= 90:
            raise PublishingError("Facebook Reels 길이를 확인하세요.")
        result = self.transport.request(
            "POST", f"{self.base}/{account}/video_reels", payload={"upload_phase": "start"}
        )
        reference = identifier(result.get("video_id"))
        if not reference.isdigit():
            raise PublishingError("Facebook 영상 식별자가 올바르지 않습니다.")
        url = upload_url(result.get("upload_url"), "rupload.facebook.com")
        if not urlsplit(url).path.endswith("/" + reference):
            raise PublishingError("Facebook 업로드 대상이 일치하지 않습니다.")
        return UploadSession(reference, url)

    def upload(self, upload: UploadSession, stream: BinaryIO, size: int) -> None:
        response = self.transport.request(
            "POST",
            upload_url(upload.upload_url, "rupload.facebook.com"),
            stream=stream,
            headers={"offset": "0", "file_size": str(size), "Content-Type": "application/octet-stream"},
        )
        if response.get("success") is not True:
            raise PublishingError("Facebook 파일 전송 결과를 확인하지 못했습니다.")

    def finish(self, account: str, reference: str, caption: str, ai_generated: bool) -> None:
        response = self.transport.request(
            "POST",
            f"{self.base}/{identifier(account)}/video_reels",
            payload={
                "upload_phase": "finish",
                "video_id": identifier(reference),
                "video_state": "PUBLISHED",
                "description": caption,
                "is_ai_generated": ai_generated,
            },
        )
        if response.get("success") is not True:
            raise PublishingError("Facebook 게시 접수 결과를 확인하지 못했습니다.")

    def check(self, reference: str) -> dict:
        response = self.transport.request("GET", f"{self.base}/{identifier(reference)}?fields=status")
        state = response.get("status", {})
        phase = state.get("publishing_phase", {})
        complete = phase.get("status") == "completed" and phase.get("publish_status") == "published"
        return {
            "status": "complete"
            if complete
            else "failed"
            if state.get("video_status") in {"error", "expired", "upload_failed"}
            else "waiting"
            if state.get("video_status") in {"processing", "ready", "uploading", "upload_complete"}
            else "unknown",
            "remote_id": identifier(reference) if complete else None,
        }
