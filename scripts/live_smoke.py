#!/usr/bin/env python3
"""Check the real Sign-Speak integration with your key, outside the app.

    SIGN_SPEAK_API_KEY=s8k_sk_... python scripts/live_smoke.py                 # list models (no credit used)
    SIGN_SPEAK_API_KEY=s8k_sk_... python scripts/live_smoke.py my-signing.mp4  # translate one clip
"""
import asyncio
import json
import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge.media import normalise_video  # noqa: E402
from bridge.signspeak import LiveSignSpeak, SignSpeakError, assess, poll_until_done  # noqa: E402


async def main() -> int:
    key = os.environ.get("SIGN_SPEAK_API_KEY", "")
    model = os.environ.get("BRIDGE_SIGNSPEAK_MODEL", "iris.5.glance")
    c = LiveSignSpeak(key)
    try:
        models = await c.list_models()
        names = [m.get("id") for m in models.get("data", [])] if isinstance(models, dict) else models
        print("Models available to this key:", names)
        if len(sys.argv) < 2:
            return 0
        video, mime, secs = await normalise_video(Path(sys.argv[1]).read_bytes())
        print(f"Uploading {len(video)/1e6:.1f} MB ({mime}, {secs or '?'} s) to {model}…")
        job = await c.create(video, mime, model, idempotency_key=str(uuid.uuid4()))
        print("Job:", job.get("id"), job.get("status"))

        async def on_status(j):
            print("  status:", j.get("status"))

        done = await poll_until_done(c, job["id"], timeout_s=300, on_status=on_status)
        print(json.dumps({k: done.get(k) for k in ("status", "model", "text", "confidence", "segments", "error")}, indent=2))
        print("BRIDGE assessment:", assess(done, secs))
        return 0 if done.get("status") == "completed" else 1
    except SignSpeakError as e:
        print(f"Sign-Speak error {e.status} {e.code}: {e} (request {e.request_id})")
        return 2
    finally:
        await c.aclose()


sys.exit(asyncio.run(main()))
