"""Contract tests for the live client, against the documented Sign-Speak API shapes."""
import base64
import json

import httpx
import pytest

from bridge.signspeak import LiveSignSpeak, MockSignSpeak, SignSpeakError, assess, poll_until_done


def make_api(script):
    """script: list of (expected_method, path_suffix, response) consumed in order."""
    calls = []

    def handler(request: httpx.Request):
        calls.append(request)
        method, suffix, resp = script.pop(0)
        assert request.method == method
        assert request.url.path.endswith(suffix), request.url.path
        return resp

    return httpx.MockTransport(handler), calls


async def test_create_uses_base64_input_and_idempotency_key():
    transport, calls = make_api([
        ("POST", "/v1/sign/translations", httpx.Response(202, json={"id": "slrtx_1", "object": "sign.translation", "status": "queued"})),
    ])
    c = LiveSignSpeak("s8k_sk_test", "https://api.sign-speak.com/v1", transport=transport)
    job = await c.create(b"\x00\x00\x00\x18ftypmp42" + b"x" * 100, "video/mp4", "iris.5.glance", "idem-1",
                         hint="Participants: Dylan, Sam")
    assert job["id"] == "slrtx_1"
    req = calls[0]
    assert req.headers["authorization"] == "Bearer s8k_sk_test"
    assert req.headers["idempotency-key"] == "idem-1"
    body = json.loads(req.content)
    assert body["model"] == "iris.5.glance"
    assert body["input"]["mime_type"] == "video/mp4"
    assert base64.b64decode(body["input"]["data"]).startswith(b"\x00\x00\x00\x18ftyp")
    assert body["hint"] == "Participants: Dylan, Sam"
    assert set(body["input"]) == {"data", "mime_type"}  # schema: additionalProperties false
    await c.aclose()


async def test_poll_to_completion_and_retry_on_503():
    transport, calls = make_api([
        ("GET", "/sign/translations/slrtx_1", httpx.Response(200, json={"id": "slrtx_1", "status": "in_progress"})),
        ("GET", "/sign/translations/slrtx_1", httpx.Response(503, headers={"retry-after": "0"},
                                                              json={"error": {"type": "api_error", "code": "overloaded", "message": "busy"}})),
        ("GET", "/sign/translations/slrtx_1", httpx.Response(200, json={
            "id": "slrtx_1", "status": "completed", "model": "iris.5.glance-2026", "text": "Hi! Nice to meet you.",
            "segments": [{"start": 0, "end": 1.2, "text": "Hi! Nice to meet you."}]})),
    ])
    c = LiveSignSpeak("s8k_sk_test", "https://api.sign-speak.com/v1", transport=transport)
    seen = []

    async def on_status(j):
        seen.append(j["status"])

    job = await poll_until_done(c, "slrtx_1", timeout_s=10, on_status=on_status, first_delay=0.01)
    assert job["text"] == "Hi! Nice to meet you."
    assert seen == ["in_progress", "completed"]
    await c.aclose()


@pytest.mark.parametrize("status,code,retry", [(401, "invalid_api_key", False), (402, "insufficient_credits", False),
                                               (429, "quota_exceeded", False), (422, "unsupported_media", False)])
async def test_errors_are_mapped_not_retried(status, code, retry):
    transport, calls = make_api([
        ("POST", "/sign/translations", httpx.Response(status, json={"error": {"type": "x", "code": code, "message": "m"},
                                                                    "request_id": "req_1"})),
    ])
    c = LiveSignSpeak("s8k_sk_test", transport=transport)
    with pytest.raises(SignSpeakError) as ei:
        await c.create(b"v" * 2000, "video/mp4", "iris.5.glance", "k")
    assert ei.value.code == code and ei.value.retryable is retry and ei.value.request_id == "req_1"
    assert len(calls) == 1
    assert ei.value.user_message()  # friendly text exists
    await c.aclose()


async def test_timeout_cancels_remote_job():
    transport, calls = make_api([
        ("GET", "/sign/translations/slrtx_9", httpx.Response(200, json={"id": "slrtx_9", "status": "queued"})),
        ("POST", "/sign/translations/slrtx_9/cancel", httpx.Response(200, json={"id": "slrtx_9", "status": "canceled"})),
    ])
    c = LiveSignSpeak("s8k_sk_test", transport=transport)
    with pytest.raises(SignSpeakError) as ei:
        await poll_until_done(c, "slrtx_9", timeout_s=0.05, first_delay=0.1)
    assert ei.value.code == "timeout"
    assert calls[-1].url.path.endswith("/cancel")
    await c.aclose()


def test_missing_key_refuses_live_mode():
    with pytest.raises(SignSpeakError):
        LiveSignSpeak("")


async def test_mock_follows_same_lifecycle():
    m = MockSignSpeak(latency_s=0.05)
    job = await m.create(b"video", "video/mp4", "iris.5.glance", "k")
    assert job["status"] == "queued" and job["mock"] is True
    done = await poll_until_done(m, job["id"], timeout_s=5, first_delay=0.02)
    assert done["status"] == "completed" and done["text"]


def test_assess_flags_uncertainty():
    assert assess({"text": "", "segments": []}, 4)["uncertain"]
    low = assess({"text": "hello there", "confidence": 0.4, "segments": [{"id": "s", "text": "hello there"}]}, 2)
    assert low["uncertain"] and low["min_confidence"] == 0.4
    sparse = assess({"text": "hi", "segments": []}, 20)
    assert sparse["uncertain"]
    ok = assess({"text": "Hi! Nice to meet you.", "segments": [{"text": "x"}]}, 3)
    assert not ok["uncertain"]


def test_assess_reads_request_level_confidence():
    # Real API shape: one top-level confidence, segments carry id/start/end/text only
    job = {"text": "Hi! Nice to meet you.", "confidence": 0.41,
           "segments": [{"id": "seg_1", "start": 0, "end": 1.2, "text": "Hi! Nice to meet you."}]}
    a = assess(job, 3)
    assert a["uncertain"] and a["min_confidence"] == 0.41


async def test_feedback_body():
    transport, calls = make_api([
        ("POST", "/v1/feedback", httpx.Response(200, json={"id": "fb_1", "object": "feedback", "segment_id": "seg_1", "created_at": 1})),
    ])
    c = LiveSignSpeak("s8k_sk_test", transport=transport)
    await c.feedback("seg_1", "bad", "Hi, how are you?")
    assert json.loads(calls[0].content) == {"segment_id": "seg_1", "rating": "bad", "correction": "Hi, how are you?"}
    await c.aclose()


async def test_usage_reads_the_rolling_quota():
    body = {"object": "usage_report", "quota": {"period": "rolling_30d",
            "input_seconds": {"limit_seconds": 6000, "used_seconds": 742.5}}, "data": []}
    transport, calls = make_api([("GET", "/usage", httpx.Response(200, json=body))])
    api = LiveSignSpeak("s8k_sk_test", transport=transport)
    u = await api.usage()
    assert u == {"used_seconds": 742.5, "limit_seconds": 6000, "period": "rolling_30d"}
    assert int(calls[0].url.params["start_time"]) > 0
    await api.aclose()
