"""BRIDGE server: FastAPI app wiring Sign-Speak, the braille station and the rooms together."""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .braille import BrailleTranslator
from .braille.devices import InputEvent
from .braille.station import BrailleStation
from .config import Settings, load_settings
from .conversation import INPUTS, OUTPUTS, PRESETS, Room
from .media import FFMPEG, normalise_video
from .signspeak import (
    LiveSignSpeak, MockSignSpeak, SignSpeakError, TranslationJob, assess, poll_until_done,
)

log = logging.getLogger("bridge")
MAX_UPLOAD = 100 * 1024 * 1024
ROOM_RE = re.compile(r"^[a-z0-9-]{1,32}$")


class JoinBody(BaseModel):
    name: str = ""
    role: str = "hearing"
    input: str | None = None
    outputs: list[str] | None = None
    participant_id: str | None = None


class MessageBody(BaseModel):
    participant_id: str
    text: str = Field(min_length=1, max_length=2000)
    job_id: str | None = None
    source: str | None = None
    share_correction: bool = False  # opt-in: send the signer's correction to Sign-Speak /feedback


class RetentionBody(BaseModel):
    keep: bool


class InputBody(BaseModel):
    type: str
    value: int | str | None = None


class TextReplyBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class TableBody(BaseModel):
    table: str


class ModeBody(BaseModel):
    mode: str


class TranslateBody(BaseModel):
    text: str = Field(max_length=4000)
    table: str | None = None


class Hub:
    """Shared state for one BRIDGE server process."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.rooms: dict[str, Room] = {}
        self.sockets: dict[str, dict[WebSocket, str | None]] = {}
        self.jobs: dict[str, TranslationJob] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.translator = BrailleTranslator(settings.braille_table)
        self.station = BrailleStation(self.translator, settings.braille_adapters)
        self.station_room: str | None = None
        self.station_participant: str | None = None
        self.backend = (LiveSignSpeak(settings.signspeak_api_key, settings.signspeak_base_url)
                        if settings.effective_signspeak_mode == "live" else MockSignSpeak())

    # -- rooms / sockets --------------------------------------------------------
    def room(self, room_id: str, create: bool = True) -> Room:
        room_id = room_id.lower()
        if not ROOM_RE.match(room_id):
            raise HTTPException(400, "Room codes use lowercase letters, numbers and dashes.")
        if room_id not in self.rooms:
            if not create:
                raise HTTPException(404, "No such room")
            self.rooms[room_id] = Room(room_id)
        return self.rooms[room_id]

    async def broadcast(self, room_id: str, payload: dict) -> None:
        dead = []
        for ws in list(self.sockets.get(room_id, ())):
            try:
                await ws.send_json(payload)
            except Exception:  # noqa: BLE001
                dead.append(ws)
        for ws in dead:
            self.sockets.get(room_id, {}).pop(ws, None)

    async def broadcast_all(self, payload: dict) -> None:
        for rid in list(self.sockets):
            await self.broadcast(rid, payload)

    # -- delivery -----------------------------------------------------------------
    async def deliver(self, room: Room, msg) -> None:
        for p in room.participants.values():
            is_station = room.id == self.station_room and p.id == self.station_participant
            if p.id == msg.author_id or not (p.online or is_station):
                continue
            record: dict[str, Any] = {"outputs": list(p.outputs)}
            if "braille_display" in p.outputs and is_station:
                notes = []
                tr = msg.translation or {}
                if tr.get("mode") == "mock":
                    notes.append("mock translation")
                if (tr.get("assessment") or {}).get("uncertain") and not msg.edited:
                    notes.append("translation may be incomplete")
                await self.station.deliver(msg.id, msg.author_name, msg.text, "; ".join(notes))
                hw = self.station.hardware()
                record["braille"] = ({"kind": "virtual" if hw[0].status().extra.get("virtual") else "hardware",
                                      "label": hw[0].status().label} if hw
                                     else {"kind": "simulator", "label": "Simulated display"})
            msg.delivered_to[p.id] = record
        await self.broadcast(room.id, {"type": "message", "message": msg.public()})

    async def on_station_send(self, text: str, cells: str) -> None:
        if not self.station_room or not self.station_participant:
            log.warning("braille input with no braille participant joined; dropped")
            return
        room = self.room(self.station_room)
        author = room.participants.get(self.station_participant)
        if not author:
            return
        msg = room.add_message(author, text, "braille_keys", braille_cells=cells)
        await self.deliver(room, msg)

    async def on_station_state(self, snap: dict) -> None:
        await self.broadcast_all({"type": "braille", "station": snap, "room": self.station_room,
                                  "participant_id": self.station_participant})

    # -- translation jobs ------------------------------------------------------------
    async def job_update(self, job: TranslationJob) -> None:
        await self.broadcast(job.room_id, {"type": "job", "job": job.public()})

    async def run_job(self, job: TranslationJob, raw: bytes) -> None:
        try:
            job.status = "transcoding"
            await self.job_update(job)
            video, mime, seconds = await normalise_video(raw)
            del raw
            job.video_seconds = seconds
            job.status = "uploading"
            await self.job_update(job)
            room = self.rooms.get(job.room_id)
            # Names help IRIS with fingerspelled names (Sign-Speak "hint": names or topic).
            hint = ("Participants: " + ", ".join(p.name for p in room.participants.values())) if room else None
            created = await self.backend.create(video, mime, self.settings.signspeak_model,
                                                idempotency_key=job.id, hint=hint)
            del video  # the only copy of the recording is gone from BRIDGE now
            job.remote_id = created.get("id")
            job.status = created.get("status", "queued")
            await self.job_update(job)

            async def on_status(remote: dict) -> None:
                job.status = remote.get("status", job.status)
                await self.job_update(job)

            result = await poll_until_done(self.backend, job.remote_id, self.settings.translation_timeout_s,
                                           on_status=on_status)
            job.status = result.get("status", "failed")
            if job.status == "completed":
                job.text = (result.get("text") or "").strip()
                job.segments = result.get("segments") or []
                job.assessment = assess(result, seconds)
                job.model = result.get("model", job.model)
            elif job.status == "failed":
                err = result.get("error") or {}
                job.error_code = err.get("code", "processing_failed") if isinstance(err, dict) else "processing_failed"
                job.error = SignSpeakError("", code=job.error_code).user_message()
        except SignSpeakError as e:
            job.status = "timeout" if e.code == "timeout" else "failed"
            job.error_code, job.error = e.code, e.user_message()
            log.warning("translation %s failed: %s (%s)", job.id, e.code, e)
        except asyncio.CancelledError:
            job.status = "canceled"
            if job.remote_id:
                try:
                    await self.backend.cancel(job.remote_id)
                except Exception:  # noqa: BLE001
                    pass
        except Exception as e:  # noqa: BLE001
            log.exception("translation %s crashed", job.id)
            job.status, job.error_code, job.error = "failed", "internal_error", f"Unexpected error: {e}"
        finally:
            job.finished_at = time.time()
            self.tasks.pop(job.id, None)
            await self.job_update(job)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    hub = Hub(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        hub.station.on_send = hub.on_station_send
        hub.station.on_state = hub.on_station_state
        await hub.station.start()
        log.info("Sign-Speak mode: %s (model %s)", settings.effective_signspeak_mode, settings.signspeak_model)
        yield
        for t in list(hub.tasks.values()):
            t.cancel()
        await hub.station.stop()
        await hub.backend.aclose()

    app = FastAPI(title="BRIDGE", lifespan=lifespan)
    app.state.hub = hub
    static = settings.static_dir

    # -- pages -----------------------------------------------------------------
    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(static / "index.html")

    @app.get("/signer", include_in_schema=False)
    async def signer():
        return FileResponse(static / "signer.html")

    @app.get("/braille", include_in_schema=False)
    async def braille_page():
        return FileResponse(static / "braille.html")

    app.mount("/static", StaticFiles(directory=static), name="static")

    # -- api: config ---------------------------------------------------------------
    @app.get("/api/config")
    async def config():
        return {**settings.public_view(), "inputs": INPUTS, "outputs": OUTPUTS, "presets": PRESETS,
                "ffmpeg": bool(FFMPEG), "translator": hub.translator.engine_info(),
                "tables": hub.translator.tables()}

    @app.get("/api/health")
    async def health():
        return {"ok": True, "signspeak_mode": settings.effective_signspeak_mode,
                "braille": [a.status().public() for a in hub.station.adapters]}

    # -- api: rooms ----------------------------------------------------------------

    @app.post("/api/rooms/{room_id}/join")
    async def join(room_id: str, body: JoinBody):
        room = hub.room(room_id)
        p = room.participants.get(body.participant_id or "")
        if p:  # rejoin (page reload): update profile
            p.name = (body.name or p.name)[:40]
            if body.input in INPUTS:
                p.input = body.input
            if body.outputs:
                p.outputs = [o for o in body.outputs if o in OUTPUTS] or p.outputs
        else:
            # Same person coming back without their id (new tab, cleared storage): reuse their seat.
            p = next((q for q in room.participants.values() if not q.online and q.role == body.role
                      and q.name.lower() == (body.name or "").strip().lower()), None)
            if p:
                if body.input in INPUTS:
                    p.input = body.input
                if body.outputs:
                    p.outputs = [o for o in body.outputs if o in OUTPUTS] or p.outputs
            else:
                p = room.add_participant(body.name, body.role, body.input, body.outputs)
        if "braille_display" in p.outputs:
            if hub.station_room != room.id or hub.station_participant != p.id:
                hub.station.reset()
            hub.station_room, hub.station_participant = room.id, p.id
            await hub.station.render()
        await hub.broadcast(room.id, {"type": "room", "room": room.snapshot()})
        return {"participant": p.public(), "room": room.snapshot(), "station": hub.station.snapshot(),
                "station_room": hub.station_room, "station_participant": hub.station_participant}

    @app.get("/api/rooms/{room_id}")
    async def get_room(room_id: str):
        return hub.room(room_id).snapshot()


    @app.post("/api/rooms/{room_id}/messages")
    async def send_message(room_id: str, body: MessageBody):
        room = hub.room(room_id, create=False)
        author = room.participants.get(body.participant_id)
        if not author:
            raise HTTPException(403, "Join the room first.")
        translation, original, source = None, None, body.source or author.input
        if body.job_id:
            job = hub.jobs.get(body.job_id)
            if not job or job.participant_id != author.id:
                raise HTTPException(404, "Unknown translation")
            if job.status != "completed":
                raise HTTPException(409, "That translation isn't finished.")
            original, source = job.text, "asl_video"
            translation = {"job_id": job.id, "remote_id": job.remote_id, "model": job.model, "mode": job.mode,
                           "assessment": job.assessment}
            hub.jobs.pop(job.id, None)  # consumed
            edited = original.strip() != " ".join(body.text.split())
            segs = [x for x in job.segments if isinstance(x, dict) and x.get("id")]
            if body.share_correction and edited and len(segs) == 1:
                try:
                    await hub.backend.feedback(segs[0]["id"], "bad", body.text)
                    translation["feedback"] = "sent"
                except SignSpeakError as e:
                    log.warning("feedback failed: %s", e.code)
                    translation["feedback"] = "failed"
        if source not in INPUTS:
            source = "typed_text"
        msg = room.add_message(author, body.text, source, original_text=original, translation=translation)
        await hub.deliver(room, msg)
        return msg.public()

    @app.post("/api/rooms/{room_id}/clear")
    async def clear_room(room_id: str):
        room = hub.room(room_id, create=False)
        room.clear()
        if hub.station_room == room.id:
            hub.station.reset()
            await hub.station.render()
        await hub.broadcast(room.id, {"type": "room", "room": room.snapshot()})
        return {"ok": True}


    @app.post("/api/rooms/{room_id}/retention")
    async def retention(room_id: str, body: RetentionBody):
        room = hub.room(room_id, create=False)
        room.keep_transcript = body.keep
        await hub.broadcast(room.id, {"type": "room", "room": room.snapshot()})
        return {"keep_transcript": room.keep_transcript}

    @app.get("/api/rooms/{room_id}/transcript.txt")
    async def transcript(room_id: str):
        room = hub.room(room_id, create=False)
        if not room.keep_transcript:
            raise HTTPException(403, "Turn on 'Keep transcript' first. BRIDGE doesn't keep conversations by default.")
        return PlainTextResponse(room.transcript_text(), headers={
            "Content-Disposition": f'attachment; filename="bridge-{room.id}-transcript.txt"'})

    # -- api: translation -------------------------------------------------------------
    @app.post("/api/rooms/{room_id}/translations", status_code=202)
    async def start_translation(room_id: str, participant_id: str = Form(...), video: UploadFile = File(...)):
        room = hub.room(room_id, create=False)
        if participant_id not in room.participants:
            raise HTTPException(403, "Join the room first.")
        raw = await video.read(MAX_UPLOAD + 1)
        if len(raw) > MAX_UPLOAD:
            raise HTTPException(413, "Recording is over 100 MB. Keep messages short.")
        if len(raw) < 1000:
            raise HTTPException(400, "The recording is empty. Check the camera and try again.")
        job = TranslationJob(id="job_" + uuid.uuid4().hex[:12], room_id=room.id, participant_id=participant_id,
                             mode=hub.backend.mode, model=settings.signspeak_model)
        hub.jobs[job.id] = job
        hub.tasks[job.id] = asyncio.create_task(hub.run_job(job, raw))
        return job.public()

    @app.get("/api/jobs/{job_id}")
    async def get_job(job_id: str):
        job = hub.jobs.get(job_id)
        if not job:
            raise HTTPException(404, "Unknown job")
        return job.public()

    @app.post("/api/jobs/{job_id}/cancel")
    async def cancel_job(job_id: str):
        job = hub.jobs.get(job_id)
        if not job:
            raise HTTPException(404, "Unknown job")
        task = hub.tasks.get(job_id)
        if task:
            task.cancel()
        else:
            job.status = "canceled"
            await hub.job_update(job)
        hub.jobs.pop(job_id, None)
        return {"ok": True}

    # -- api: braille ---------------------------------------------------------------
    @app.get("/api/braille")
    async def braille_state():
        return {"station": hub.station.snapshot(), "room": hub.station_room,
                "participant_id": hub.station_participant}


    @app.post("/api/braille/input")
    async def braille_input(body: InputBody):
        allowed = {"dots", "space", "backspace", "enter", "char", "pan_left", "pan_right",
                   "prev_message", "next_message", "top"}
        if body.type not in allowed:
            raise HTTPException(400, "unknown input event")
        if body.type == "dots" and not (isinstance(body.value, int) and 0 < body.value < 256):
            raise HTTPException(400, "dots must be a 1-255 mask")
        await hub.station.handle_event(InputEvent(body.type, body.value, source="web"))  # type: ignore[arg-type]
        return hub.station.snapshot()


    @app.post("/api/braille/reply-text")
    async def braille_reply_text(body: TextReplyBody):
        """Reply typed through a screen reader (NVDA/JAWS/VoiceOver braille input types print text)."""
        if not hub.station_room:
            raise HTTPException(409, "No braille participant has joined.")
        await hub.station.discard_compose()
        cells = hub.translator.to_braille(body.text, hub.station.table)
        await hub.on_station_send(body.text, cells)
        return {"ok": True}


    @app.post("/api/braille/table")
    async def braille_table(body: TableBody):
        try:
            hub.station.set_table(body.table)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        await hub.station.render()
        return hub.station.snapshot()


    @app.post("/api/braille/mode")
    async def braille_mode(body: ModeBody):
        if body.mode == "discard":
            await hub.station.discard_compose()
        else:
            await hub.station.set_mode(body.mode)
        return hub.station.snapshot()


    @app.post("/api/braille/translate")
    async def braille_translate(body: TranslateBody):
        try:
            cells = hub.translator.to_braille(body.text, body.table)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"cells": cells, "back": hub.translator.to_text(cells, body.table)}

    # -- websocket ---------------------------------------------------------------------
    @app.websocket("/ws/{room_id}")
    async def ws(websocket: WebSocket, room_id: str):
        await websocket.accept()
        try:
            room = hub.room(room_id)
        except HTTPException:
            await websocket.close(code=4400)
            return
        pid = websocket.query_params.get("participant_id")
        hub.sockets.setdefault(room.id, {})[websocket] = pid
        if pid and pid in room.participants:
            room.participants[pid].online = True
        await hub.broadcast(room.id, {"type": "room", "room": room.snapshot()})
        await websocket.send_json({"type": "braille", "station": hub.station.snapshot(), "room": hub.station_room,
                                   "participant_id": hub.station_participant})
        try:
            while True:
                data = await websocket.receive_json()
                if data.get("type") == "ping":
                    await websocket.send_json({"type": "pong", "t": data.get("t")})
                elif data.get("type") == "typing" and pid:
                    await hub.broadcast(room.id, {"type": "typing", "participant_id": pid,
                                                  "active": bool(data.get("active"))})
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            hub.sockets.get(room.id, {}).pop(websocket, None)
            if pid and pid in room.participants:
                room.participants[pid].online = pid in hub.sockets.get(room.id, {}).values()
            await hub.broadcast(room.id, {"type": "room", "room": room.snapshot()})

    @app.exception_handler(SignSpeakError)
    async def ss_error(_, exc: SignSpeakError):
        return JSONResponse({"detail": exc.user_message(), "code": exc.code}, status_code=502)

    return app


def run() -> None:
    import argparse

    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = load_settings()
    ap = argparse.ArgumentParser(description="Run the BRIDGE server")
    ap.add_argument("--host", default=settings.host)
    ap.add_argument("--port", type=int, default=settings.port)
    ap.add_argument("--https", action="store_true",
                    help="Serve HTTPS with certs/bridge.key + certs/bridge.crt (needed for cameras on other devices)")
    args = ap.parse_args()
    ssl = {}
    if args.https:
        ssl = {"ssl_keyfile": "certs/bridge.key", "ssl_certfile": "certs/bridge.crt"}
    uvicorn.run(create_app(settings), host=args.host, port=args.port, **ssl)


if __name__ == "__main__":
    run()
