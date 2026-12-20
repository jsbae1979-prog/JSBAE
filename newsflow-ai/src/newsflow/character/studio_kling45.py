"""Kling 4.5 Preview image-to-video and separately billed draft finalization."""
from __future__ import annotations

from copy import copy
import re

from newsflow.video.ai.contracts import (
    PROVIDER_STATES, ClipDownloadError, ProviderAmbiguousSubmit, ProviderResponseError,
)
from newsflow.video.ai.download import safe_url
from newsflow.video.ai.higgsfield import IDEMPOTENCY_KEY, REQUEST_ID

from .higgsfield_client import (
    HiggsfieldVideoClient, SceneNotSent, amount, described_rates, request_url, validate_scene_key,
)
from .kling import QuoteFormatError
from .schema import CharacterError

K45 = "kling-video/v4.5-preview/image-to-video"
FINALIZE = "kling-video/v4.5-preview/finalize-draft"

_GENERATION_PRICE = (
    "Rates in USD per video second: 480p draft: $RATE; 1080p: $RATE. "
    "Total price = selected rate × output duration in seconds. A draft and its finalization are "
    "billed separately: the 480p draft at $RATE per second, then Finalize Draft at $RATE per second "
    "of the draft. Generating at 1080p directly costs $RATE per second with no draft charge."
)
_FINAL_PRICE = (
    "Rate in USD per second of the draft: $RATE (1080p). Total price = $RATE × draft duration "
    "in seconds. The 480p draft is billed separately, at $RATE per second, when it is generated."
)


def valid_draft_id(value) -> bool:
    """Finalize accepts the completed draft's request UUID, in canonical hyphenated form."""
    return isinstance(value, str) and bool(re.fullmatch(
        r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}", value))


def _duration(seconds):
    if type(seconds) is not int or not 3 <= seconds <= 45:
        raise CharacterError()


def check_prompt(prompt):
    if (not isinstance(prompt,str) or not prompt.strip()
            or re.search(r'https?://|data:[^\s,]+;base64,', prompt, re.I)):
        raise CharacterError()
    if len(prompt) > 52000:
        raise CharacterError('prompt_length')


def _generation(body):
    if (not isinstance(body, dict) or type(body.get("draft")) is not bool
            or body.get("resolution") != ("480p" if body["draft"] else "1080p")
            or set(body) - {"image_url", "end_image_url", "prompt", "duration", "draft", "resolution"}):
        raise CharacterError()
    _duration(body.get("duration"))
    check_prompt(body.get("prompt"))
    checked = dict(body, image_url=safe_url(body.get("image_url")))
    if "end_image_url" in checked:
        checked["end_image_url"] = safe_url(checked["end_image_url"])
    return checked


def _quote(response, seconds, *, draft=False, finalize=False):
    try:
        if response.get("usd") is not None:
            if (response.get("currency", "USD") != "USD"
                    or response.get("type") not in (None, "fixed", "price", "estimate")
                    or response.get("pricing_description") is not None
                    or set(response) - {"type", "currency", "usd", "pricing_description"}):
                raise CharacterError("budget")
            return str(amount(response["usd"]))
        if finalize:
            rate, repeated, _ = described_rates(response, _FINAL_PRICE)
            if repeated != rate:
                raise CharacterError("budget")
        else:
            low, high, preview, finish, direct = described_rates(response, _GENERATION_PRICE)
            if low != preview or high != finish or high != direct:
                raise CharacterError("budget")
            rate = low if draft else high
        return str(amount(rate * seconds))
    except CharacterError:
        raise QuoteFormatError(response) from None


class Kling45Client(HiggsfieldVideoClient):
    model = K45

    def _safe_call(self, method, path, *args, **kwargs):
        data = super()._safe_call(method, path, *args, **kwargs)
        # Keep the parent check/diagnose lifecycle. Reject a status response for
        # another request before attaching any media to this draft's receipt.
        if method == "GET" and "request_id" in data:
            rid = data["request_id"]
            if (not isinstance(rid, str) or not REQUEST_ID.fullmatch(rid)
                    or path != f"/requests/{rid}/status"):
                raise ProviderResponseError()
        return data

    def estimate(self, body) -> str:
        body = _generation(body)
        result = self._safe_call("POST", "/estimate/" + K45, body)
        return _quote(result, body["duration"], draft=body["draft"])

    def estimate_final(self, draft_id, seconds) -> str:
        _duration(seconds)
        if not valid_draft_id(draft_id):
            raise CharacterError()
        result = self._safe_call("POST", "/estimate/" + FINALIZE, {"draft_id": draft_id})
        return _quote(result, seconds, finalize=True)

    def submit_scene(self, body, key):
        finalize = isinstance(body, dict) and set(body) == {"draft_id"}
        if not isinstance(key, str) or not IDEMPOTENCY_KEY.fullmatch(key):
            raise SceneNotSent()
        validate_scene_key(key.removesuffix("-final") if finalize else key)
        if finalize:
            if not key.endswith("-final") or not valid_draft_id(body["draft_id"]):
                raise SceneNotSent()
            body = dict(body)
        else:
            try:
                body = _generation(body)
            except (CharacterError, ClipDownloadError):
                raise SceneNotSent() from None

        # _safe_call classifies 408/429/5xx by the model path. Keep this choice
        # local so concurrent requests cannot change one another's endpoint.
        client = copy(self)
        client.model = FINALIZE if finalize else K45
        diagnostics = {}
        try:
            data = client._safe_call("POST", "/" + client.model, body, {"Idempotency-Key": key},
                                     _diagnostics=diagnostics)
            rid = data.get("request_id")
            url = request_url(data.get("status_url"), rid)
            if data.get("status") not in PROVIDER_STATES:
                raise ProviderAmbiguousSubmit()
        except ProviderAmbiguousSubmit as exc:
            exc.safe_diagnostics = diagnostics or {"error_code": exc.code}
            raise
        except (OSError, ProviderResponseError, TypeError):
            error = ProviderAmbiguousSubmit()
            error.safe_diagnostics = diagnostics or {"error_code": error.code}
            raise error from None

        return {"request_id": rid, "status_url": url}
