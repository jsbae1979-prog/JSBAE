"""Kling 4.5 Preview studio adapter, with synthetic transport and no network."""
import json

import pytest

from newsflow.character.higgsfield_client import SceneNotSent
from newsflow.character.kling import QuoteFormatError
from newsflow.character.schema import CharacterError
from newsflow.character.studio_kling45 import FINALIZE, K45, Kling45Client, valid_draft_id
from newsflow.video.ai.contracts import (
    ClipDownloadError, ProviderAmbiguousSubmit, ProviderRateLimited, ProviderResponseError,
)

IMAGE_PRICE = (
    "Rates in USD per video second: 480p draft: $0.049; 1080p: $0.197. "
    "Total price = selected rate × output duration in seconds. A draft and its finalization are "
    "billed separately: the 480p draft at $0.049 per second, then Finalize Draft at $0.197 per "
    "second of the draft. Generating at 1080p directly costs $0.197 per second with no draft charge."
)
FINAL_PRICE = (
    "Rate in USD per second of the draft: $0.197 (1080p). Total price = $0.197 × draft duration "
    "in seconds. The 480p draft is billed separately, at $0.049 per second, when it is generated."
)
BODY = dict(prompt="A cat blinks.", image_url="https://example.com/first.png", duration=5,
            resolution="480p", draft=True)
DIRECT = dict(BODY, resolution="1080p", draft=False)
DRAFT = {"draft_id": "bc1b5870-d66a-47ac-8ddb-964248ecc921"}
KEY = "a" * 32 + "-s2-t1"
STATUS_PATH = "/requests/" + DRAFT["draft_id"] + "/status"
RECEIPT = dict(request_id=DRAFT["draft_id"], status_url="https://api.higgsfield.ai" + STATUS_PATH)
CLIP = {"url": "https://example.com/clip.mp4?signature=temporary"}


def client_for(*replies, status=200):
    calls = []

    def request(host, method, path, raw, headers, timeout):
        assert host == "api.higgsfield.ai"
        calls.append((method, path, json.loads(raw) if raw else None, headers.get("Idempotency-Key")))
        reply = replies[len(calls) - 1]
        if isinstance(reply, Exception):
            raise reply
        return status, json.dumps(reply).encode()

    return Kling45Client(lambda: "fixture-key:fixture-secret", requester=request), calls


def description(text):
    return {"type": "description", "pricing_description": text}


def test_independent_draft_direct_and_final_quotes_and_wire_bodies():
    client, calls = client_for(description(IMAGE_PRICE), description(IMAGE_PRICE),
                               description(FINAL_PRICE), {"usd": "0.35"})
    draft = dict(BODY, duration=3, end_image_url="https://example.com/end.png")
    direct = dict(DIRECT, duration=45)
    assert client.estimate(draft) == "0.147"
    assert client.estimate(direct) == "8.865"
    assert client.estimate_final(DRAFT["draft_id"], 3) == "0.591"
    assert client.estimate_final(DRAFT["draft_id"], 3) == "0.35"
    assert calls == [
        ("POST", "/estimate/kling-video/v4.5-preview/image-to-video", draft, None),
        ("POST", "/estimate/" + K45, direct, None),
        ("POST", "/estimate/kling-video/v4.5-preview/finalize-draft", DRAFT, None),
        ("POST", "/estimate/" + FINALIZE, DRAFT, None),
    ]


@pytest.mark.parametrize("reply", [
    description(IMAGE_PRICE.replace("0.049", "0.01", 1)),
    description(IMAGE_PRICE.replace("0.197", "0.30", 1)),
    description(IMAGE_PRICE + " Plus tax."), description(FINAL_PRICE),
    dict(description(IMAGE_PRICE), currency="EUR"), dict(description(IMAGE_PRICE), usd="1"),
    {"usd": 0}, {"usd": True}, {"usd": "1", "currency": "KRW"},
    {"usd": "1", "type": "per_second"}, {"usd": "1", "additional_fee": 2},
])
def test_invalid_quote_stops(reply):
    client, calls = client_for(reply)
    with pytest.raises(QuoteFormatError):
        client.estimate(BODY)
    assert len(calls) == 1


def test_finalize_formula_must_agree():
    client, _ = client_for(description(FINAL_PRICE.replace("0.197", "0.049", 1)))
    with pytest.raises(QuoteFormatError):
        client.estimate_final(DRAFT["draft_id"], 5)


@pytest.mark.parametrize("seconds", [True, 2, "5", 5.0, 46])
def test_finalize_needs_an_exact_duration(seconds):
    client = Kling45Client(lambda: pytest.fail("credential"), requester=lambda *a: pytest.fail("network"))
    with pytest.raises(CharacterError):
        client.estimate_final(DRAFT["draft_id"], seconds)


@pytest.mark.parametrize("change", [
    dict(draft=1), dict(draft=None), dict(duration=2), dict(duration=46), dict(duration=3.0),
    dict(resolution="1080p"), dict(draft=False), dict(prompt=" "), dict(prompt="a" * 52001), dict(sound="on"),
    dict(image_url="http://example.com/b.png"), dict(end_image_url="https://127.0.0.1/b.png"),
    dict(last_image_url="https://example.com/end.png"),
    DRAFT,
])
def test_invalid_generation_never_reads_credentials(change):
    client = Kling45Client(lambda: pytest.fail("credential"), requester=lambda *a: pytest.fail("network"))
    with pytest.raises((CharacterError, ClipDownloadError)):
        client.estimate(dict(BODY, **change))
    with pytest.raises(SceneNotSent):
        client.submit_scene(dict(BODY, **change), KEY)


@pytest.mark.parametrize("draft_id", [
    None, 123, "", "../id", "a\r\nb", "a" * 129, "https://example.com", "Draft_A-123",
    DRAFT["draft_id"].replace("-", ""), "{" + DRAFT["draft_id"] + "}", DRAFT["draft_id"] + " ",
    DRAFT["draft_id"].replace("b", "z"),
])
def test_invalid_draft_id_blocks_before_access(draft_id):
    assert not valid_draft_id(draft_id)
    client = Kling45Client(lambda: pytest.fail("credential"), requester=lambda *a: pytest.fail("network"))
    with pytest.raises(CharacterError):
        client.estimate_final(draft_id, 5)
    with pytest.raises(SceneNotSent):
        client.submit_scene({"draft_id": draft_id}, KEY + "-final")


@pytest.mark.parametrize("key,body", [
    (KEY + "-final", BODY), (KEY + "-final-final", DRAFT), (KEY + "\n", BODY),
    ("a" * 64 + "-final", DRAFT), (None, DRAFT), (KEY, DRAFT),
])
def test_bad_key_is_local(key, body):
    client = Kling45Client(lambda: pytest.fail("credential"), requester=lambda *a: pytest.fail("network"))
    with pytest.raises(SceneNotSent):
        client.submit_scene(body, key)


def test_receipts_and_distinct_paid_requests():
    queued = dict(RECEIPT, status="queued")
    client, calls = client_for(dict(queued, **DRAFT), queued, queued)
    assert client.submit_scene(BODY, KEY) == RECEIPT
    assert client.submit_scene(DRAFT, KEY + "-final") == RECEIPT
    assert client.submit_scene(DIRECT, "b" * 32) == RECEIPT
    assert calls == [("POST", "/" + K45, BODY, KEY), ("POST", "/" + FINALIZE, DRAFT, KEY + "-final"),
                     ("POST", "/" + K45, DIRECT, "b" * 32)]


def test_unsafe_optional_metadata_preserves_paid_receipt_without_leaking():
    client, calls = client_for(dict(RECEIPT, status="queued", draft_id="fixture-secret"))
    assert client.submit_scene(BODY, KEY) == RECEIPT
    assert len(calls) == 1


@pytest.mark.parametrize("status,reply", [(408, {}), (429, {}), (503, {}), (200, {}),
                                           (200, TimeoutError()), (200, dict(RECEIPT, status="bad"))])
@pytest.mark.parametrize("body,key", [(BODY, KEY), (DRAFT, KEY + "-final")])
def test_uncertain_submission_never_replayed(status, reply, body, key):
    client, calls = client_for(reply, status=status)
    with pytest.raises(ProviderAmbiguousSubmit):
        client.submit_scene(body, key)
    assert len(calls) == 1


def test_estimate_error_remains_distinct_from_paid_submit():
    client, calls = client_for({}, status=429)
    with pytest.raises(ProviderRateLimited):
        client.estimate_final(DRAFT["draft_id"], 5)
    assert len(calls) == 1


@pytest.mark.parametrize("fields", [
    dict(video=CLIP, **DRAFT), dict(video=dict(CLIP, **DRAFT)),
    dict(videos=[dict(CLIP, **DRAFT)]), dict(video=CLIP, result=DRAFT),
])
def test_resume_uses_original_request_uuid_and_ignores_other_fields(fields):
    client, calls = client_for(dict(status="completed", request_id=RECEIPT["request_id"], **fields))
    result = client.check(RECEIPT)
    assert result.video_url == CLIP["url"]
    assert "draft_id" not in result.facts
    assert "signature" not in str(result.facts)
    assert calls == [("GET", STATUS_PATH, None, None)]


def test_never_derive_draft_id_from_other_fields():
    client, _ = client_for(dict(status="in_progress", **DRAFT),
                           dict(status="completed", video=CLIP, id="synthetic-id", **RECEIPT))
    assert "draft_id" not in client.check(RECEIPT).facts
    assert "draft_id" not in client.check(RECEIPT).facts


def test_status_rejects_untrusted_receipt_before_request_and_unsafe_media_before_download():
    client, calls = client_for(dict(status="completed", video={"url": "https://127.0.0.1/clip.mp4"}))
    with pytest.raises(ProviderAmbiguousSubmit):
        client.check(dict(RECEIPT, status_url="https://example.com" + STATUS_PATH))
    assert calls == []
    with pytest.raises(ClipDownloadError):
        client.check(RECEIPT)
    assert calls == [("GET", STATUS_PATH, None, None)]


@pytest.mark.parametrize("rid", [None, 123, "c71990d9-1b8f-48bb-a272-92ac25c51ae2"])
def test_status_for_a_different_request_stops(rid):
    client, calls = client_for(dict(status="completed", video=CLIP, request_id=rid))
    with pytest.raises(ProviderResponseError):
        client.check(RECEIPT)
    assert len(calls) == 1
