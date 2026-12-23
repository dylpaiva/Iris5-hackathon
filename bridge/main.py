"""BRIDGE server: FastAPI app wiring Sign-Speak, the braille station and the rooms together.

Access model (prototype, LAN use):
* Joining a room returns a participant ``token``. Every call that reads the conversation
  or acts as someone needs it in the ``X-Bridge-Token`` header (``?token=`` for the
  WebSocket). Participant ids are public (other people see them); tokens never are.
* The custom header also blocks cross-site request forgery: a hostile web page can't
  make a browser send it.
* Braille controls only work for the participant who owns that room's braille station.
* Every room gets its own braille station (display state + reply buffer), so one hosted
  server can carry many conversations. A braille display attached to the server itself
  (BRLTTY/NVDA, the kiosk setup) belongs to one room at a time: the first braille reader
  to join while it is free. Everyone else gets their room's own virtual station, and
  reads with their own screen reader and display or the virtual board.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import re
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .braille import BrailleTranslator
from .braille.devices import InputEvent
from .braille.station import BrailleStation
from .config import Settings, load_settings
from .conversation import INPUTS, OUTPUTS, PRESETS, Participant, Room
from .media import FFMPEG, UnsupportedVideo, normalise_video, sniff_mime
from .signspeak import (
    FINAL_STATUSES, LiveSignSpeak, MockSignSpeak, SignSpeakError, TranslationJob, assess, poll_until_done,
)

log = logging.getLogger("bridge")
MAX_UPLOAD = 100 * 1024 * 1024
ROOM_RE = re.compile(r"^[a-z0-9-]{1,32}$")
JOB_TTL_S = 15 * 60          # unclaimed finished drafts are dropped after this
ROOM_IDLE_TTL_S = 12 * 3600  # empty, idle rooms are deleted after this
JOB_END = FINAL_STATUSES | {"timeout"}


class JoinBody(BaseModel):
    name: str = Field("", max_length=40)
    role: str = "hearing"
    input: str | None = None
    outputs: list[str] | None = None
    participant_id: str | None = None
    token: str | None = None
    access_code: str = Field("", max_length=200)


class MessageBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    job_id: str | None = None
    source: str | None = None
    share_correction: bool = False  # opt-in: send the signer's correction to Sign-Speak /feedback


class ConsentBody(BaseModel):
    keep: bool


class InputBody(BaseModel):
    type: str
    value: int | str | None = None


class BoardBody(BaseModel):
    columns: int


class WebDeviceBody(BaseModel):
    label: str = Field("Braille display", max_length=80)
    columns: int


class TextReplyBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class TableBody(BaseModel):
    table: str


class ModeBody(BaseModel):
    mode: str


class TranslateBody(BaseModel):
    text: str = Field(max_length=4000)
    table: str | None = None


@dataclass
class StationSlot:
    station: BrailleStation
    participant_id: str
    shared: bool  # True for the server's hardware station, which outlives the room


class Hub:
    """Shared state for one BRIDGE server process."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.rooms: dict[str, Room] = {}
        self.sockets: dict[str, dict[WebSocket, str]] = {}
        self.jobs: dict[str, TranslationJob] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.translator = BrailleTranslator(settings.braille_table)
        # The station that owns any braille hardware attached to this server (kiosk mode).
        # None when only the virtual board is configured, e.g. on a hosted server.
        local = tuple(a for a in settings.braille_adapters if a != "simulator")
        self.hw_station: BrailleStation | None = (
            BrailleStation(self.translator, settings.braille_adapters) if local else None)
        self.stations: dict[str, StationSlot] = {}
        self.recent_translations: list[float] = []  # start times, for the hourly cap
        self.usage_cache: tuple[float, dict] | None = None   # (fetched_at, Sign-Speak quota)
        self.backend = (LiveSignSpeak(settings.signspeak_api_key, settings.signspeak_base_url)
                        if settings.effective_signspeak_mode == "live" else MockSignSpeak())

    # -- rooms / identity ------------------------------------------------------------
    def room(self, room_id: str, create: bool = False) -> Room:
        room_id = room_id.lower()
        if not ROOM_RE.match(room_id):
            raise HTTPException(400, "Room codes use lowercase letters, numbers and dashes.")
        if room_id not in self.rooms:
            if not create:
                raise HTTPException(404, "No such room. Join it from the start page first.")
            self.rooms[room_id] = Room(room_id)
        return self.rooms[room_id]

    def who(self, token: str | None) -> tuple[Room, Participant]:
        if token:
            for room in self.rooms.values():
                for p in room.participants.values():
                    if p.token == token:
                        return room, p
        raise HTTPException(401, "Your session has expired. Rejoin from the start page.")

    def slot(self, room_id: str) -> StationSlot | None:
        return self.stations.get(room_id)

    def is_station(self, room: Room, p: Participant) -> bool:
        slot = self.stations.get(room.id)
        return bool(slot and slot.participant_id == p.id)

    def hw_owner(self) -> tuple[str, StationSlot] | None:
        for rid, slot in self.stations.items():
            if slot.shared:
                return rid, slot
        return None

    def _bind(self, room_id: str, station: BrailleStation) -> None:
        async def on_send(text: str, cells: str) -> None:
            await self.on_station_send(room_id, text, cells)

        async def on_state(snap: dict) -> None:
            await self.on_station_state(room_id, snap)

        station.on_send, station.on_state = on_send, on_state

    async def claim_station(self, room: Room, p: Participant) -> StationSlot:
        """Give this braille reader their room's station (hardware if it's free, else virtual)."""
        slot = self.stations.get(room.id)
        if slot and slot.participant_id == p.id:
            return slot
        if slot:
            await self.release_station(room.id)
        owner = self.hw_owner()
        if self.hw_station and (owner is None or not self._online(*owner)):
            if owner:
                await self.release_station(owner[0])
            station, shared = self.hw_station, True
            station.reset()
        else:
            station, shared = BrailleStation(self.translator, ("simulator",)), False
            await station.start()
        self._bind(room.id, station)
        slot = self.stations[room.id] = StationSlot(station, p.id, shared)
        await station.render()
        return slot

    async def release_station(self, room_id: str) -> None:
        slot = self.stations.pop(room_id, None)
        if not slot:
            return
        slot.station.reset()
        slot.station.clear_web_device()
        if slot.shared:
            slot.station.on_send = slot.station.on_state = None
            await slot.station.render()  # the physical display goes back to "BRIDGE ready"
        else:
            await slot.station.stop()

    def _online(self, room_id: str, slot: StationSlot) -> bool:
        room = self.rooms.get(room_id)
        p = room.participants.get(slot.participant_id) if room else None
        return bool(p and p.online)

    # -- sockets -------------------------------------------------------------------------
    async def _send(self, room_id: str, payload: dict, only: str | None = None) -> None:
        dead = []
        for ws, pid in list(self.sockets.get(room_id, {}).items()):
            if only and pid != only:
                continue
            try:
                await ws.send_json(payload)
            except Exception:  # noqa: BLE001
                dead.append(ws)
        for ws in dead:
            self.sockets.get(room_id, {}).pop(ws, None)

    async def broadcast(self, room_id: str, payload: dict) -> None:
        await self._send(room_id, payload)

    async def send_to(self, room_id: str, pid: str, payload: dict) -> None:
        await self._send(room_id, payload, only=pid)

    async def room_changed(self, room: Room) -> None:
        await self.broadcast(room.id, {"type": "room", "room": room.snapshot()})

    # -- delivery ----------------------------------------------------------------------
    async def deliver(self, room: Room, msg) -> None:
        slot = self.stations.get(room.id)
        for p in room.participants.values():
            station = self.is_station(room, p)
            if p.id == msg.author_id or not (p.online or station):
                continue
            record: dict[str, Any] = {"outputs": list(p.outputs)}
            if "braille_display" in p.outputs and station and slot:
                notes = []
                tr = msg.translation or {}
                if tr.get("mode") == "mock":
                    notes.append("mock translation")
                if (tr.get("assessment") or {}).get("uncertain") and not msg.edited:
                    notes.append("translation may be incomplete")
                item = await slot.station.deliver(msg.id, msg.author_name, msg.text, "; ".join(notes))
                hw = slot.station.hardware()
                web = slot.station.web_device
                if web:
                    record["braille"] = {"kind": "hardware", "label": f"{web['label']}, connected in the browser"}
                elif hw:
                    st0 = hw[0].status()
                    record["braille"] = {"kind": "virtual" if st0.extra.get("virtual") else "hardware", "label": st0.label}
                else:
                    record["braille"] = {"kind": "simulator", "label": "Virtual braille board"}
                # the exact cells that went out, so the sender can see what the reader got
                record["braille"]["cells"] = item.cells
                record["braille"]["table"] = slot.station.table
            msg.delivered_to[p.id] = record
        await self.broadcast(room.id, {"type": "message", "message": msg.public()})

    async def on_station_send(self, room_id: str, text: str, cells: str) -> None:
        slot = self.stations.get(room_id)
        room = self.rooms.get(room_id)
        author = room.participants.get(slot.participant_id) if room and slot else None
        if not author:
            log.warning("braille input with no braille participant in room; dropped")
            return
        msg = room.add_message(author, text, "braille_keys", braille_cells=cells)
        await self.deliver(room, msg)

    async def on_station_state(self, room_id: str, snap: dict) -> None:
        # Only the room that owns the station sees what's on its display.
        slot = self.stations.get(room_id)
        if slot:
            await self.broadcast(room_id, {"type": "braille", "station": snap, "participant_id": slot.participant_id})

    def hardware_summary(self) -> list[dict]:
        """Device status without any conversation content (safe for the start page)."""
        if self.hw_station:
            return [a.status().public() for a in self.hw_station.adapters]
        from .braille.devices import SimulatorAdapter
        return [SimulatorAdapter().status().public()]

    # -- translation jobs ------------------------------------------------------------------
    async def job_update(self, job: TranslationJob) -> None:
        # Drafts are private to the signer until they choose to send.
        await self.send_to(job.room_id, job.participant_id, {"type": "job", "job": job.public()})

    async def run_job(self, job: TranslationJob, raw: bytes) -> None:
        try:
            job.status = "transcoding"
            await self.job_update(job)
            video, mime, seconds = await normalise_video(raw)
            del raw
            job.video_seconds = seconds
            limit = self.settings.max_clip_seconds
            if limit and seconds and seconds > limit + 0.5:
                # refuse before anything is sent, so a long recording never costs credit
                raise UnsupportedVideo(f"This recording is {seconds:.0f} seconds. Keep each message under "
                                       f"{limit:.0f} seconds and send longer things in parts.")
            job.status = "uploading"
            await self.job_update(job)
            room = self.rooms.get(job.room_id)
            # Names help IRIS with fingerspelled names (Sign-Speak "hint": names or topic).
            hint = ("Participants: " + ", ".join(p.name for p in room.participants.values())) if room else None
            created = await self.backend.create(video, mime, self.settings.signspeak_model,
                                                idempotency_key=job.id, hint=hint)
            del video  # BRIDGE's last copy of the recording
            job.remote_id = created.get("id")
            job.status = created.get("status", "queued")
            await self.job_update(job)

            async def on_status(remote: dict) -> None:
                # Final statuses are reported once, below, after the result is filled in.
                if remote.get("status") not in FINAL_STATUSES:
                    job.status = remote.get("status", job.status)
                    await self.job_update(job)

            result = await poll_until_done(self.backend, job.remote_id, self.settings.translation_timeout_s,
                                           on_status=on_status)
            job.status = result.get("status", "failed")
            if job.status == "completed":
                job.text = " ".join((result.get("text") or "").split())
                job.segments = result.get("segments") or []
                job.assessment = assess(result, seconds)
                job.model = result.get("model", job.model)
                billed = (result.get("usage") or {}).get("input_seconds")
                job.billed_seconds = float(billed) if isinstance(billed, (int, float)) else None
                self.usage_cache = None    # the credit meter is out of date now
            elif job.status == "failed":
                err = result.get("error") or {}
                code = err.get("code") if isinstance(err, dict) else None
                job.error_code = code or "processing_failed"
                job.error = SignSpeakError(
                    (err.get("message") if isinstance(err, dict) else None) or "Sign-Speak couldn't translate this recording.",
                    code=job.error_code).user_message()
        except UnsupportedVideo as e:
            job.status, job.error_code, job.error = "failed", "unsupported_media", str(e)
        except SignSpeakError as e:
            job.status = "timeout" if e.code == "timeout" else "failed"
            job.error_code, job.error = e.code, e.user_message()
            log.warning("translation %s failed: %s", job.id, e.code)
        except asyncio.CancelledError:
            job.status = "canceled"
            if job.remote_id:
                try:
                    await self.backend.cancel(job.remote_id)
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            log.exception("translation %s crashed", job.id)
            job.status, job.error_code, job.error = "failed", "internal_error", "Something went wrong on the BRIDGE server."
        finally:
            job.finished_at = time.time()
            self.tasks.pop(job.id, None)
            await self.job_update(job)

    # -- housekeeping -------------------------------------------------------------------------
    async def janitor(self) -> None:
        while True:
            await asyncio.sleep(60)
            now = time.time()
            for jid, job in list(self.jobs.items()):
                if job.status in JOB_END and job.finished_at and now - job.finished_at > JOB_TTL_S:
                    self.jobs.pop(jid, None)
            for rid, room in list(self.rooms.items()):
                if not self.sockets.get(rid) and now - room.last_activity > ROOM_IDLE_TTL_S:
                    await self.release_station(rid)
                    self.rooms.pop(rid, None)
                    self.sockets.pop(rid, None)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    hub = Hub(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if hub.hw_station:
            await hub.hw_station.start()
        janitor = asyncio.create_task(hub.janitor())
        log.info("Sign-Speak mode: %s (model %s)", settings.effective_signspeak_mode, settings.signspeak_model)
        yield
        janitor.cancel()
        pending = list(hub.tasks.values())
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for rid in list(hub.stations):
            await hub.release_station(rid)
        if hub.hw_station:
            await hub.hw_station.stop()
        await hub.backend.aclose()

    app = FastAPI(title="BRIDGE", lifespan=lifespan)
    app.state.hub = hub
    static = settings.static_dir

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; media-src 'self' blob:; connect-src 'self' ws: wss:; "
            "style-src 'self'; script-src 'self'; font-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        if request.url.path.startswith("/api/"):
            resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    def me(x_bridge_token: str | None = Header(default=None)) -> tuple[Room, Participant]:
        return hub.who(x_bridge_token)

    def station_owner(who: tuple[Room, Participant] = Depends(me)) -> BrailleStation:
        room, p = who
        if not hub.is_station(room, p):
            raise HTTPException(403, "Only the braille participant can use the braille controls.")
        return hub.stations[room.id].station

    def own_room(room_id: str, who: tuple[Room, Participant]) -> Room:
        room, _ = who
        if room.id != room_id.lower():
            raise HTTPException(403, "You're not in that room.")
        return room

    # -- pages -----------------------------------------------------------------------------
    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(static / "index.html")

    @app.get("/signer", include_in_schema=False)
    async def signer():
        return FileResponse(static / "signer.html")

    @app.get("/braille", include_in_schema=False)
    async def braille_page():
        return FileResponse(static / "braille.html")

    @app.get("/board", include_in_schema=False)
    async def board_page():
        return FileResponse(static / "board.html")

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        return FileResponse(static / "favicon.svg", media_type="image/svg+xml")

    app.mount("/static", StaticFiles(directory=static), name="static")

    # -- api: public status (no conversation content) ----------------------------------------
    @app.get("/api/config")
    async def config():
        return {**settings.public_view(), "inputs": INPUTS, "outputs": OUTPUTS, "presets": PRESETS,
                "ffmpeg": bool(FFMPEG), "translator": hub.translator.engine_info(),
                "tables": hub.translator.tables()}

    @app.get("/api/usage")
    async def usage():
        # How much of the Sign-Speak quota is used, so nobody burns free credits by surprise.
        # Numbers only, no conversation content; cached for a minute.
        if hub.backend.mode != "live":
            return {"mode": hub.backend.mode, "available": False}
        now = time.time()
        if not hub.usage_cache or now - hub.usage_cache[0] > 60:
            try:
                hub.usage_cache = (now, await hub.backend.usage())
            except SignSpeakError as e:
                return {"mode": "live", "available": False, "error": e.user_message()}
        return {"mode": "live", "available": True, **hub.usage_cache[1]}

    @app.get("/api/health")
    async def health():
        return {"ok": True, "signspeak_mode": settings.effective_signspeak_mode, "braille": hub.hardware_summary()}

    # -- api: rooms --------------------------------------------------------------------------
    @app.post("/api/rooms/{room_id}/join")
    async def join(room_id: str, body: JoinBody):
        existing = hub.rooms.get(room_id.lower())
        known = existing.participants.get(body.participant_id or "") if existing else None
        rejoining = bool(known and body.token and hmac.compare_digest(known.token, body.token))
        if settings.access_code and not rejoining and not hmac.compare_digest(
                body.access_code.strip().encode(), settings.access_code.encode()):
            raise HTTPException(403, "That access code isn't right. Ask the person who set up this BRIDGE for it.")
        room = hub.room(room_id, create=True)
        wants_braille = "braille_display" in (body.outputs or PRESETS.get(body.role, {}).get("outputs", []))
        slot = hub.stations.get(room.id)
        if wants_braille and slot:
            owner = room.participants.get(slot.participant_id)
            is_owner = owner and body.participant_id == owner.id and body.token == owner.token
            if owner and owner.online and not is_owner:
                raise HTTPException(409, f"{owner.name} is already the braille reader in this room. "
                                         "BRIDGE supports one braille reader per conversation for now.")
        p = room.participants.get(body.participant_id or "")
        if p and body.token != p.token:
            p = None  # an id alone never lets you become someone
        if p:  # rejoin (page reload): update profile
            p.name = (body.name.strip() or p.name)[:40]
            if body.input in INPUTS:
                p.input = body.input
            if body.outputs:
                p.outputs = [o for o in body.outputs if o in OUTPUTS] or p.outputs
        else:
            p = room.add_participant(body.name, body.role, body.input, body.outputs)
        slot = await hub.claim_station(room, p) if "braille_display" in p.outputs else None
        room.last_activity = time.time()
        await hub.room_changed(room)
        return {"participant": p.public(), "token": p.token, "room": room.snapshot(),
                "station": slot.station.snapshot() if slot else None,
                "station_participant": slot.participant_id if slot else None}

    @app.get("/api/rooms/{room_id}")
    async def get_room(room_id: str, who=Depends(me)):
        return own_room(room_id, who).snapshot()

    @app.post("/api/rooms/{room_id}/leave")
    async def leave(room_id: str, who=Depends(me)):
        room = own_room(room_id, who)
        _, p = who
        if hub.is_station(room, p):
            await hub.release_station(room.id)
        if not any(m.author_id == p.id for m in room.messages):
            room.participants.pop(p.id, None)
        else:
            p.online = False
            p.token = ""  # invalidate
        await hub.room_changed(room)
        return {"ok": True}

    @app.post("/api/rooms/{room_id}/messages")
    async def send_message(room_id: str, body: MessageBody, who=Depends(me)):
        room = own_room(room_id, who)
        _, author = who
        translation, original, source = None, None, body.source or author.input
        if body.job_id:
            job = hub.jobs.get(body.job_id)
            if not job or job.participant_id != author.id:
                raise HTTPException(404, "That translation is no longer available. Sign it again.")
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
        if source not in INPUTS or source == "asl_video" and not body.job_id:
            source = "typed_text"  # only a real translation can be labelled as signed
        if not " ".join(body.text.split()):
            raise HTTPException(400, "The message is empty.")
        msg = room.add_message(author, body.text, source, original_text=original, translation=translation)
        await hub.deliver(room, msg)
        return msg.public()

    @app.post("/api/rooms/{room_id}/clear")
    async def clear_room(room_id: str, who=Depends(me)):
        room = own_room(room_id, who)
        room.clear()
        slot = hub.stations.get(room.id)
        if slot:
            slot.station.reset()
            await slot.station.render()
        await hub.room_changed(room)
        return {"ok": True}

    @app.post("/api/rooms/{room_id}/consent")
    async def consent(room_id: str, body: ConsentBody, who=Depends(me)):
        room = own_room(room_id, who)
        who[1].consent_transcript = body.keep
        await hub.room_changed(room)
        return {"keep_transcript": room.keep_transcript, "waiting_for": room.snapshot()["consent_waiting_for"]}

    @app.get("/api/rooms/{room_id}/transcript.txt")
    async def transcript(room_id: str, who=Depends(me)):
        room = own_room(room_id, who)
        if not room.keep_transcript:
            raise HTTPException(403, "Everyone in the conversation has to agree to keep a transcript first.")
        return PlainTextResponse(room.transcript_text(), headers={
            "Content-Disposition": f'attachment; filename="bridge-{room.id}-transcript.txt"'})

    # -- api: translation -------------------------------------------------------------------
    @app.post("/api/rooms/{room_id}/translations", status_code=202)
    async def start_translation(room_id: str, video: UploadFile = File(...), who=Depends(me)):
        room = own_room(room_id, who)
        _, p = who
        if any(j.participant_id == p.id and j.status not in JOB_END for j in hub.jobs.values()):
            raise HTTPException(429, "You already have a translation in progress. Wait for it or cancel it.")
        cap = settings.max_translations_per_hour
        now = time.time()
        hub.recent_translations = [t for t in hub.recent_translations if now - t < 3600]
        if cap and len(hub.recent_translations) >= cap:
            raise HTTPException(429, "This BRIDGE server has reached its translation limit for the hour. "
                                     "Type your message for now, or try again later.")
        try:
            raw = await video.read(MAX_UPLOAD + 1)
        finally:
            await video.close()  # removes the spooled temp file, if the upload was big enough to need one
        if len(raw) > MAX_UPLOAD:
            raise HTTPException(413, "Recording is over 100 MB. Keep messages short.")
        if len(raw) < 1000:
            raise HTTPException(400, "The recording is empty. Check the camera and try again.")
        if sniff_mime(raw) not in ("video/mp4", "video/webm"):
            raise HTTPException(415, "Only MP4 or WebM recordings are accepted.")
        # A participant keeps at most one unclaimed draft: starting a new one replaces it.
        for jid, j in list(hub.jobs.items()):
            if j.participant_id == p.id:
                hub.jobs.pop(jid, None)
        job = TranslationJob(id="job_" + uuid.uuid4().hex[:12], room_id=room.id, participant_id=p.id,
                             mode=hub.backend.mode, model=settings.signspeak_model)
        hub.jobs[job.id] = job
        hub.recent_translations.append(now)
        hub.tasks[job.id] = asyncio.create_task(hub.run_job(job, raw))
        return job.public()

    def own_job(job_id: str, who) -> TranslationJob:
        job = hub.jobs.get(job_id)
        if not job or job.participant_id != who[1].id:
            raise HTTPException(404, "Unknown translation")
        return job

    @app.get("/api/jobs/{job_id}")
    async def get_job(job_id: str, who=Depends(me)):
        return own_job(job_id, who).public()

    @app.post("/api/jobs/{job_id}/cancel")
    async def cancel_job(job_id: str, who=Depends(me)):
        """Cancel a running translation, or throw away a finished draft."""
        job = own_job(job_id, who)
        task = hub.tasks.get(job_id)
        if task:
            task.cancel()
        hub.jobs.pop(job_id, None)
        return {"ok": True}

    # -- api: braille --------------------------------------------------------------------------
    @app.get("/api/braille")
    async def braille_state(st: BrailleStation = Depends(station_owner), who=Depends(me)):
        return {"station": st.snapshot(), "participant_id": who[1].id}

    @app.post("/api/braille/input")
    async def braille_input(body: InputBody, st: BrailleStation = Depends(station_owner)):
        allowed = {"dots", "space", "backspace", "enter", "char", "pan_left", "pan_right",
                   "prev_message", "next_message", "top", "route"}
        if body.type not in allowed:
            raise HTTPException(400, "unknown input event")
        if body.type == "dots" and not (isinstance(body.value, int) and 0 < body.value < 256):
            raise HTTPException(400, "dots must be a 1-255 mask")
        if body.type == "route" and not (isinstance(body.value, int) and 0 <= body.value < st.columns):
            raise HTTPException(400, "route must be a cell index on the display")
        if body.type == "char" and not (isinstance(body.value, str) and len(body.value) == 1):
            raise HTTPException(400, "char must be one character")
        await st.handle_event(InputEvent(body.type, body.value, source="web"))  # type: ignore[arg-type]
        return st.snapshot()

    @app.post("/api/braille/reply-text")
    async def braille_reply_text(body: TextReplyBody, st: BrailleStation = Depends(station_owner), who=Depends(me)):
        """Reply typed through a screen reader (NVDA/JAWS/VoiceOver braille input types print text)."""
        text = " ".join(body.text.split())
        if not text:
            raise HTTPException(400, "The reply is empty.")
        await st.discard_compose()
        cells = hub.translator.to_braille(text, st.table)
        await hub.on_station_send(who[0].id, text, cells)
        return {"ok": True}

    @app.post("/api/braille/table")
    async def braille_table(body: TableBody, st: BrailleStation = Depends(station_owner)):
        try:
            st.set_table(body.table)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        await st.render()
        return st.snapshot()

    @app.post("/api/braille/board")
    async def braille_board(body: BoardBody, st: BrailleStation = Depends(station_owner)):
        """Resize the virtual braille board (ignored for layout while real hardware is connected)."""
        try:
            st.set_columns(body.columns)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        await st.render()
        return st.snapshot()

    @app.post("/api/braille/web-device")
    async def braille_web_device(body: WebDeviceBody, st: BrailleStation = Depends(station_owner)):
        """The reader connected a display to their own browser (WebHID). The browser drives it."""
        try:
            st.set_web_device(" ".join(body.label.split()) or "Braille display", body.columns)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        await st.render()
        return st.snapshot()

    @app.delete("/api/braille/web-device")
    async def braille_web_device_gone(st: BrailleStation = Depends(station_owner)):
        st.clear_web_device()
        await st.render()
        return st.snapshot()

    @app.post("/api/braille/mode")
    async def braille_mode(body: ModeBody, st: BrailleStation = Depends(station_owner)):
        if body.mode == "discard":
            await st.discard_compose()
        elif body.mode in ("read", "compose"):
            await st.set_mode(body.mode)
        else:
            raise HTTPException(400, "unknown mode")
        return st.snapshot()

    @app.post("/api/braille/translate")
    async def braille_translate(body: TranslateBody):
        """Stateless helper: English -> cells -> English (no conversation data involved)."""
        try:
            cells = hub.translator.to_braille(body.text, body.table)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"cells": cells, "back": hub.translator.to_text(cells, body.table)}

    # -- websocket -------------------------------------------------------------------------------
    @app.websocket("/ws/{room_id}")
    async def ws(websocket: WebSocket, room_id: str):
        await websocket.accept()
        try:
            room, p = hub.who(websocket.query_params.get("token"))
            if room.id != room_id.lower():
                raise HTTPException(403)
        except HTTPException:
            await websocket.send_json({"type": "error", "detail": "Your session has expired. Rejoin from the start page."})
            await websocket.close(code=4401)
            return
        hub.sockets.setdefault(room.id, {})[websocket] = p.id
        p.online = True
        room.last_activity = time.time()
        await hub.room_changed(room)
        slot = hub.stations.get(room.id)
        if slot:
            await websocket.send_json({"type": "braille", "station": slot.station.snapshot(),
                                       "participant_id": slot.participant_id})
        try:
            while True:
                data = await websocket.receive_json()
                if data.get("type") == "ping":
                    await websocket.send_json({"type": "pong", "t": data.get("t")})
        except (WebSocketDisconnect, RuntimeError, ValueError):
            pass
        finally:
            hub.sockets.get(room.id, {}).pop(websocket, None)
            p.online = p.id in hub.sockets.get(room.id, {}).values()
            await hub.room_changed(room)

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
    # proxy_headers: behind a host's HTTPS proxy (Render, Fly), see the real scheme so wss:// works
    uvicorn.run(create_app(settings), host=args.host, port=args.port, proxy_headers=True, **ssl)


if __name__ == "__main__":
    run()
