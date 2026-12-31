"""Sign-Speak IRIS 5 client (ASL video -> English text).

Built against the public docs at https://docs.sign-speak.com (checked Dec 2026):

* Base URL ``https://api.sign-speak.com/v1``; auth ``Authorization: Bearer s8k_sk_...``.
* ``POST /sign/translations`` -> ``202`` with the job object (``id`` = ``slrtx_...``).
  Body: ``{"model": "iris.5.glance", "input": {...}}`` where input is exactly one of
  ``{"data": <base64>, "mime_type": "video/mp4"}`` (<= 100 MB decoded),
  ``{"file_id": "file_..."}`` (after ``POST /files``), or ``{"url": "https://..."}``.
* ``GET /sign/translations/{id}``; ``status`` in queued | in_progress | completed |
  failed | canceled. Completed jobs carry ``text`` and timed ``segments``; failed jobs
  carry ``error``.
* ``POST /sign/translations/{id}/cancel``.
* Errors: ``{"error": {"type", "code", "message", "param"}, "request_id"}``. Retry
  429 ``rate_limited`` / 500 / 503 with backoff honouring ``Retry-After``.
* ``Idempotency-Key`` header on create so a retried POST never makes two jobs.

The secret key never leaves this process. The browser only ever talks to BRIDGE.
"""

from __future__ import annotations

import asyncio
import base64
import itertools
import logging
import random
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

log = logging.getLogger(__name__)

FINAL_STATUSES = {"completed", "failed", "canceled"}
BASE64_LIMIT = 20 * 1024 * 1024  # docs: inline base64 is for "small inputs only"; bigger goes via /files


class SignSpeakError(Exception):
    def __init__(self, message: str, *, code: str = "unknown", status: int | None = None,
                 retryable: bool = False, retry_after: float | None = None, request_id: str | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after
        self.request_id = request_id

    def user_message(self) -> str:
        friendly = {
            "missing_api_key": "The server has no Sign-Speak API key configured.",
            "invalid_api_key": "The Sign-Speak API key was rejected. Check SIGN_SPEAK_API_KEY.",
            "wrong_key_type": "This Sign-Speak key type can't create translations (use an s8k_sk_ secret key).",
            "insufficient_credits": "The Sign-Speak account is out of credit.",
            "quota_exceeded": "The Sign-Speak usage quota is used up.",
            "rate_limited": "Sign-Speak is rate limiting requests. Try again in a moment.",
            "overloaded": "Sign-Speak is busy right now. Try again in a moment.",
            "unsupported_media": "Sign-Speak couldn't read this video format.",
            "payload_too_large": "The recording is too large. Try a shorter message.",
            "input_fetch_failed": "Sign-Speak couldn't fetch the video.",
            "processing_failed": "Sign-Speak couldn't process this recording.",
            "invalid_model": "The configured IRIS model name isn't valid.",
            "model_not_available": "The configured IRIS model isn't available on this key.",
            "network_error": "Couldn't reach Sign-Speak. Check the internet connection.",
            "timeout": "Translation took too long and was stopped.",
        }
        return friendly.get(self.code) or str(self) or "Sign-Speak returned an error."


# ---------------------------------------------------------------------------
# Transport-level clients (live + mock share one interface)
# ---------------------------------------------------------------------------
class TranslationBackend(Protocol):
    mode: str

    async def create(self, video: bytes, mime_type: str, model: str, idempotency_key: str,
                     hint: str | None = None) -> dict: ...
    async def feedback(self, segment_id: str, rating: str, correction: str | None = None) -> dict: ...
    async def get(self, job_id: str) -> dict: ...
    async def cancel(self, job_id: str) -> dict: ...
    async def aclose(self) -> None: ...


class LiveSignSpeak:
    mode = "live"

    def __init__(self, api_key: str, base_url: str = "https://api.sign-speak.com/v1",
                 transport: httpx.AsyncBaseTransport | None = None, max_retries: int = 4):
        if not api_key:
            raise SignSpeakError("SIGN_SPEAK_API_KEY is not set", code="missing_api_key")
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}", "User-Agent": "BRIDGE-prototype/0.1"},
            timeout=httpx.Timeout(60.0, connect=10.0, write=300.0),
            transport=transport,
        )
        self._max_retries = max_retries

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(self, method: str, url: str, **kw: Any) -> dict:
        attempt = 0
        while True:
            try:
                resp = await self._client.request(method, url, **kw)
            except httpx.TransportError as exc:
                err = SignSpeakError(f"network error: {exc}", code="network_error", retryable=True)
            else:
                if resp.status_code < 400:
                    return resp.json() if resp.content else {}
                err = _error_from_response(resp)
            attempt += 1
            if not err.retryable or attempt > self._max_retries:
                raise err
            delay = err.retry_after if err.retry_after is not None else min(8.0, 0.5 * 2 ** attempt)
            delay += random.uniform(0, 0.25)
            log.warning("Sign-Speak %s %s failed (%s); retry %d in %.1fs", method, url, err.code, attempt, delay)
            await asyncio.sleep(delay)

    async def upload_file(self, video: bytes, mime_type: str, filename: str = "message.mp4") -> dict:
        # Docs: multipart, and `purpose` must come before `file`.
        files = [("purpose", (None, "input")), ("file", (filename, video, mime_type))]
        return await self._request("POST", "/files", files=files)

    async def wait_file_ready(self, file_id: str, timeout_s: float = 60) -> dict:
        deadline = time.monotonic() + timeout_s
        while True:
            f = await self._request("GET", f"/files/{file_id}")
            status = f.get("status")
            if status == "ready":
                return f
            if status in ("rejected", "failed", "error"):
                raise SignSpeakError(f"file {file_id} was {status}", code="unsupported_media")
            if time.monotonic() > deadline:
                raise SignSpeakError("file never became ready", code="timeout")
            await asyncio.sleep(1.0)

    async def create(self, video: bytes, mime_type: str, model: str, idempotency_key: str,
                     hint: str | None = None) -> dict:
        if len(video) <= BASE64_LIMIT:
            payload_input = {"data": base64.b64encode(video).decode("ascii"), "mime_type": mime_type}
        else:
            f = await self.upload_file(video, mime_type)
            await self.wait_file_ready(f["id"])
            payload_input = {"file_id": f["id"]}
        body: dict[str, Any] = {"model": model, "input": payload_input}
        if hint:
            body["hint"] = hint[:500]  # docs: "Context such as names or topic"
        return await self._request(
            "POST", "/sign/translations", json=body, headers={"Idempotency-Key": idempotency_key}
        )

    async def get(self, job_id: str) -> dict:
        return await self._request("GET", f"/sign/translations/{job_id}")

    async def cancel(self, job_id: str) -> dict:
        try:
            return await self._request("POST", f"/sign/translations/{job_id}/cancel")
        except SignSpeakError as e:
            if e.code == "not_cancelable":
                return {"id": job_id, "status": "not_cancelable"}
            raise

    async def feedback(self, segment_id: str, rating: str, correction: str | None = None) -> dict:
        """POST /feedback: rate or correct one segment (only sent when the signer opts in)."""
        body: dict[str, Any] = {"segment_id": segment_id, "rating": rating}
        if correction:
            body["correction"] = correction
        return await self._request("POST", "/feedback", json=body)

    async def list_models(self) -> dict:
        return await self._request("GET", "/models")

    async def usage(self) -> dict | None:
        """Seconds of video used against the key's quota, over Sign-Speak's rolling 30 days."""
        data = await self._request("GET", "/usage", params={"start_time": int(time.time()) - 30 * 86400})
        meter = ((data.get("quota") or {}).get("input_seconds")) or {}
        used = sum(float(r.get("input_seconds") or 0) for r in data.get("data") or [])
        return {"used_seconds": float(meter.get("used_seconds", used)), "limit_seconds": meter.get("limit_seconds"),
                "period": "rolling_30d"}


def _error_from_response(resp: httpx.Response) -> SignSpeakError:
    code, message, request_id = "http_" + str(resp.status_code), resp.reason_phrase, resp.headers.get("request-id")
    try:
        data = resp.json()
        err = data.get("error") or {}
        if isinstance(err, dict):
            code = err.get("code") or code
            message = err.get("message") or message
        request_id = data.get("request_id") or request_id
    except ValueError:
        pass
    retry_after = None
    if "retry-after" in resp.headers:
        try:
            retry_after = float(resp.headers["retry-after"])
        except ValueError:
            retry_after = None
    retryable = resp.status_code in (500, 502, 503, 504) or (resp.status_code == 429 and code != "quota_exceeded")
    return SignSpeakError(message, code=code, status=resp.status_code, retryable=retryable,
                          retry_after=retry_after, request_id=request_id)


class MockSignSpeak:
    """Clearly-labelled stand-in that follows the same job lifecycle as the real API.

    Used when no API key is configured (or BRIDGE_SIGNSPEAK_MODE=mock). Every result
    it returns is marked ``"mock": true`` and the UI badges it as MOCK.
    """

    mode = "mock"
    SCRIPT = [
        ("Hello, nice to meet you.", 0.94),
        ("My name is Dylan. What is your name?", 0.91),
        ("Do you want to get coffee tomorrow?", 0.88),
        ("I will meet you at 10:30 by the library.", 0.52),  # deliberately low confidence
        ("Thank you. See you soon!", 0.95),
    ]

    def __init__(self, latency_s: float = 2.5):
        self._jobs: dict[str, dict] = {}
        self._script = itertools.cycle(self.SCRIPT)
        self._latency = latency_s

    async def aclose(self) -> None:
        return None

    async def create(self, video: bytes, mime_type: str, model: str, idempotency_key: str,
                     hint: str | None = None) -> dict:
        if not video:
            raise SignSpeakError("empty video", code="invalid_parameter", status=400)
        job_id = "mock_slrtx_" + uuid.uuid4().hex[:12]
        text, conf = next(self._script)
        self._jobs[job_id] = {
            "id": job_id, "object": "sign.translation", "model": model + "-mock", "status": "queued",
            "created": time.time(), "_text": text, "_conf": conf, "mock": True,
        }
        return self._public(job_id)

    def _public(self, job_id: str) -> dict:
        job = self._jobs[job_id]
        elapsed = time.time() - job["created"]
        if job["status"] not in FINAL_STATUSES:
            if elapsed > self._latency:
                job["status"] = "completed"
                words = job["_text"].split()
                job["text"] = job["_text"]
                job["segments"] = [{"id": "mock_seg_" + job_id[-6:], "start": 0.0,
                                    "end": round(0.6 * len(words), 2), "text": job["_text"]}]
                job["confidence"] = job["_conf"]
            elif elapsed > self._latency * 0.3:
                job["status"] = "in_progress"
        return {k: v for k, v in job.items() if not k.startswith("_")}

    async def feedback(self, segment_id: str, rating: str, correction: str | None = None) -> dict:
        self.feedback_log = getattr(self, "feedback_log", []) + [(segment_id, rating, correction)]
        return {"id": "mock_fb", "object": "feedback", "segment_id": segment_id}

    async def get(self, job_id: str) -> dict:
        if job_id not in self._jobs:
            raise SignSpeakError("not found", code="not_found", status=404)
        return self._public(job_id)

    async def cancel(self, job_id: str) -> dict:
        job = self._jobs.get(job_id)
        if not job:
            raise SignSpeakError("not found", code="not_found", status=404)
        if job["status"] in ("completed", "failed"):
            return {"id": job_id, "status": "not_cancelable"}
        job["status"] = "canceled"
        return self._public(job_id)


# ---------------------------------------------------------------------------
# Result assessment: is this translation complete / trustworthy enough?
# ---------------------------------------------------------------------------
LOW_CONFIDENCE = 0.65


def assess(job: dict, video_seconds: float | None) -> dict:
    """Return {"uncertain": bool, "reasons": [...], "min_confidence": float|None}.

    Sign-Speak returns one request-level ``confidence`` (0-1, the geometric mean of
    per-segment scores; docs say it's relative, not a calibrated probability). We
    combine it with coverage heuristics.
    """
    reasons: list[str] = []
    text = (job.get("text") or "").strip()
    segments = job.get("segments") or []
    confs: list[float] = []
    for s in segments if isinstance(segments, list) else []:
        if not isinstance(s, dict):
            continue
        for key in ("confidence", "score", "probability", "avg_confidence"):
            v = s.get(key)
            if isinstance(v, (int, float)):
                confs.append(float(v))
                break
    top = job.get("confidence")
    if isinstance(top, (int, float)):
        confs.append(float(top))
    min_conf = min(confs) if confs else None
    if not text:
        reasons.append("No English text came back. The signing may not have been recognised.")
    if min_conf is not None and min_conf < LOW_CONFIDENCE:
        reasons.append(f"Sign-Speak's confidence score is low ({min_conf:.0%}).")
    if video_seconds and video_seconds >= 6 and text:
        words_per_sec = len(text.split()) / video_seconds
        if words_per_sec < 0.25:
            reasons.append("The English is short for the length of the recording. Some signs may be missing.")
    return {"uncertain": bool(reasons), "reasons": reasons, "min_confidence": min_conf}


@dataclass
class TranslationJob:
    id: str
    room_id: str
    participant_id: str
    mode: str
    model: str
    status: str = "uploading"  # uploading|transcoding|queued|in_progress|completed|failed|canceled|timeout
    remote_id: str | None = None
    text: str = ""
    segments: list = field(default_factory=list)
    error: str | None = None
    error_code: str | None = None
    video_seconds: float | None = None
    billed_seconds: float | None = None   # what Sign-Speak charged for this clip, when it says
    assessment: dict = field(default_factory=lambda: {"uncertain": False, "reasons": []})
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None

    def public(self) -> dict:
        return {
            "id": self.id, "room_id": self.room_id, "participant_id": self.participant_id,
            "mode": self.mode, "model": self.model, "status": self.status, "remote_id": self.remote_id,
            "text": self.text, "segments": self.segments, "error": self.error, "error_code": self.error_code,
            "video_seconds": self.video_seconds, "billed_seconds": self.billed_seconds, "assessment": self.assessment,
            "created_at": self.created_at, "finished_at": self.finished_at,
        }


async def poll_until_done(backend: TranslationBackend, remote_id: str, timeout_s: float,
                          on_status=None, first_delay: float = 0.5, max_delay: float = 1.5) -> dict:
    """Poll a job with gentle backoff, capped at 1.5 s so a finished job is noticed quickly.
    Cancels the remote job on timeout."""
    deadline = time.monotonic() + timeout_s
    delay = first_delay
    last_status = None
    while True:
        job = await backend.get(remote_id)
        status = job.get("status")
        if status != last_status and on_status:
            await on_status(job)
        last_status = status
        if status in FINAL_STATUSES:
            return job
        if time.monotonic() + delay > deadline:
            try:
                await backend.cancel(remote_id)
            except SignSpeakError:
                log.exception("cancel after timeout failed")
            raise SignSpeakError("translation timed out", code="timeout")
        await asyncio.sleep(delay)
        delay = min(max_delay, delay * 1.5)
