"""End-to-end through the HTTP API in mock Sign-Speak mode with the simulator display."""
import shutil
import subprocess
import time

import pytest
from fastapi.testclient import TestClient

from bridge.config import Settings
from bridge.main import create_app
from bridge.signspeak import MockSignSpeak

pytest.importorskip("louis")


@pytest.fixture(scope="module")
def sample_video(tmp_path_factory):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg missing")
    p = tmp_path_factory.mktemp("v") / "clip.webm"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=15",
                    "-t", "2", "-c:v", "libvpx", str(p)], check=True)
    return p.read_bytes()


@pytest.fixture
def client():
    app = create_app(Settings(signspeak_mode="mock", braille_adapters=("simulator",), braille_table="en-ueb-g2.ctb"))
    app.state.hub.backend = MockSignSpeak(latency_s=0.3)
    with TestClient(app) as c:
        yield c


def join(client, room, name, role):
    r = client.post(f"/api/rooms/{room}/join", json={"name": name, "role": role})
    assert r.status_code == 200, r.text
    d = r.json()
    return d["participant"], {"X-Bridge-Token": d["token"]}, d["token"]


def wait_job(client, job_id, h, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{job_id}", headers=h).json()
        if j["status"] in ("completed", "failed", "canceled", "timeout"):
            return j
        time.sleep(0.1)
    raise AssertionError("job never finished")


def test_full_two_way_conversation(client, sample_video):
    cfg = client.get("/api/config").json()
    assert cfg["signspeak_mode"] == "mock" and "s8k_" not in str(cfg)

    signer, hs, ts = join(client, "demo", "Dylan", "signer")
    reader, hb, tb = join(client, "demo", "Sam", "braille")
    assert reader["outputs"] == ["braille_display"] and "token" not in reader

    with client.websocket_connect(f"/ws/demo?token={ts}") as ws_signer, \
         client.websocket_connect(f"/ws/demo?token={tb}") as ws_reader:
        r = client.post("/api/rooms/demo/translations", headers=hs,
                        files={"video": ("clip.webm", sample_video, "video/webm")})
        assert r.status_code == 202, r.text
        job = wait_job(client, r.json()["id"], hs)
        assert job["status"] == "completed" and job["mode"] == "mock" and job["text"]
        assert job["video_seconds"] and 1.5 < job["video_seconds"] < 2.5  # transcoded by ffmpeg

        # the braille reader can't see or touch the signer's draft
        assert client.get(f"/api/jobs/{job['id']}", headers=hb).status_code == 404

        corrected = job["text"].replace("nice", "great")
        msg = client.post("/api/rooms/demo/messages", headers=hs, json={
            "text": corrected, "job_id": job["id"], "share_correction": True}).json()
        assert msg["source"] == "asl_video" and msg["original_text"] == job["text"] and msg["edited"]
        assert msg["translation"]["feedback"] == "sent"
        assert client.app.state.hub.backend.feedback_log[-1][1:] == ("bad", corrected)
        assert msg["delivered_to"][reader["id"]]["braille"]["kind"] == "simulator"

        st = client.get("/api/braille", headers=hb).json()["station"]
        assert st["current"]["text"] == corrected and st["window"].strip("\u2800")
        assert "mock translation" in st["window_text"]  # the braille reader is told it's a mock too

        # braille reader types "yes" in UEB grade 2: y=13456 e=15 s=234, then send
        for mask in (0b111101, 0b10001, 0b1110):
            client.post("/api/braille/input", headers=hb, json={"type": "dots", "value": mask})
        assert client.get("/api/braille", headers=hb).json()["station"]["compose_text"] == "yes"
        client.post("/api/braille/input", headers=hb, json={"type": "enter"})

        last = client.get("/api/rooms/demo", headers=hs).json()["messages"][-1]
        assert last["author_id"] == reader["id"] and last["text"] == "yes" and last["source"] == "braille_keys"

        def drain(ws, stop):
            seen = []
            for _ in range(60):
                evt = ws.receive_json()
                seen.append(evt)
                if stop(evt):
                    break
            return seen

        sig = drain(ws_signer, lambda e: e["type"] == "message" and e["message"]["author_id"] == reader["id"])
        done = [e["job"] for e in sig if e["type"] == "job" and e["job"]["status"] == "completed"]
        assert len(done) == 1 and done[0]["text"], "the single 'completed' event must carry the text"
        rdr = drain(ws_reader, lambda e: e["type"] == "message" and e["message"]["author_id"] == reader["id"])
        assert not any(e["type"] == "job" for e in rdr), "drafts must not reach other participants"


def test_auth_is_required_and_scoped(client):
    a, ha, _ = join(client, "r1", "A", "signer")
    b, hb, _ = join(client, "r1", "B", "braille")
    x, hx, tx = join(client, "other", "X", "signer")
    assert client.get("/api/rooms/r1").status_code == 401
    assert client.post("/api/rooms/r1/messages", json={"text": "hi"}).status_code == 401
    assert client.get("/api/rooms/r1", headers=hx).status_code == 403
    assert client.post("/api/rooms/r1/messages", headers=hx, json={"text": "hi"}).status_code == 403
    assert client.post("/api/braille/input", headers=ha, json={"type": "enter"}).status_code == 403
    assert client.post("/api/braille/input", headers=hx, json={"type": "enter"}).status_code == 403
    # an id alone doesn't let you take over someone's seat
    r = client.post("/api/rooms/r1/join", json={"participant_id": a["id"], "name": "Mallory", "role": "signer"}).json()
    assert r["participant"]["id"] != a["id"]
    # websocket without a valid token is refused
    with client.websocket_connect("/ws/r1?token=nope") as ws:
        assert ws.receive_json()["type"] == "error"
    # a socket in another room never receives this room's braille display
    with client.websocket_connect(f"/ws/other?token={tx}") as ws:
        client.post("/api/rooms/r1/messages", headers=ha, json={"text": "secret plans"})
        client.post("/api/rooms/other/messages", headers=hx, json={"text": "marker"})
        for _ in range(20):
            evt = ws.receive_json()
            assert "secret plans" not in str(evt)
            if evt["type"] == "message" and evt["message"]["text"] == "marker":
                break
    # public status endpoints carry no conversation content
    assert "secret plans" not in client.get("/api/health").text
    # the start page can't read the braille display without being the braille participant
    assert client.get("/api/braille").status_code == 401


def test_transcript_needs_everyones_consent_and_clear_wipes(client):
    a, ha, ta = join(client, "r2", "A", "hearing")
    b, hb, tb = join(client, "r2", "B", "hearing")
    client.post("/api/rooms/r2/messages", headers=ha, json={"text": "hello"})
    client.post("/api/rooms/r2/messages", headers=hb, json={"text": "hi back"})
    assert client.get("/api/rooms/r2/transcript.txt", headers=ha).status_code == 403
    client.post("/api/rooms/r2/consent", headers=ha, json={"keep": True})
    snap = client.get("/api/rooms/r2", headers=ha).json()
    assert not snap["keep_transcript"] and snap["consent_waiting_for"] == ["B"]
    assert client.get("/api/rooms/r2/transcript.txt", headers=ha).status_code == 403
    client.post("/api/rooms/r2/consent", headers=hb, json={"keep": True})
    t = client.get("/api/rooms/r2/transcript.txt", headers=ha)
    assert t.status_code == 200 and "hello" in t.text and "hi back" in t.text
    client.post("/api/rooms/r2/clear", headers=hb)
    assert client.get("/api/rooms/r2", headers=ha).json()["messages"] == []


def test_upload_validation_and_one_job_at_a_time(client, sample_video):
    p, h, _ = join(client, "r3", "B", "signer")
    r = client.post("/api/rooms/r3/translations", headers=h, files={"video": ("x.webm", b"", "video/webm")})
    assert r.status_code == 400
    r = client.post("/api/rooms/r3/translations", headers=h,
                    files={"video": ("x.m3u8", b"#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:0\nfile:///etc/passwd\n" * 50, "video/webm")})
    assert r.status_code == 415
    first = client.post("/api/rooms/r3/translations", headers=h, files={"video": ("c.webm", sample_video, "video/webm")})
    assert first.status_code == 202
    second = client.post("/api/rooms/r3/translations", headers=h, files={"video": ("c.webm", sample_video, "video/webm")})
    assert second.status_code == 429
    assert client.post(f"/api/jobs/{first.json()['id']}/cancel", headers=h).status_code == 200
    # a typed message can't pretend to be signed
    m = client.post("/api/rooms/r3/messages", headers=h, json={"text": "hi", "source": "asl_video"}).json()
    assert m["source"] == "typed_text"


def test_screenreader_reply_and_empty_braille(client):
    s, hs, _ = join(client, "r4", "S", "signer")
    b, hb, _ = join(client, "r4", "B", "braille")
    assert client.post("/api/braille/reply-text", headers=hb, json={"text": "See you at 3."}).status_code == 200
    msgs = client.get("/api/rooms/r4", headers=hs).json()["messages"]
    assert msgs[-1]["text"] == "See you at 3." and msgs[-1]["source"] == "braille_keys"
    assert client.post("/api/braille/reply-text", headers=hb, json={"text": "   "}).status_code in (400, 422)
    # enter with nothing typed: nothing sent, helpful notice
    snap = client.post("/api/braille/input", headers=hb, json={"type": "enter"}).json()
    assert len(client.get("/api/rooms/r4", headers=hs).json()["messages"]) == 1


def test_emoji_and_foreign_text_become_readable_braille(client):
    s, hs, _ = join(client, "r5", "S", "hearing")
    b, hb, _ = join(client, "r5", "B", "braille")
    client.post("/api/rooms/r5/messages", headers=hs, json={"text": "See you 👍 at 日本 café"})
    st = client.get("/api/braille", headers=hb).json()["station"]
    assert all("\u2800" <= c <= "\u28ff" for c in st["current"]["cells"])
    back = client.app.state.hub.translator.to_text(st["current"]["cells"])
    assert "(thumbs up)" in back and "(non-English text)" in back and "café" in back


def test_security_headers(client):
    r = client.get("/")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert client.get("/api/config").headers["cache-control"] == "no-store"


def test_one_braille_reader_per_room_but_every_room_gets_a_station(client):
    _, hb, tb = join(client, "r6", "Reader", "braille")
    with client.websocket_connect(f"/ws/r6?token={tb}"):
        r = client.post("/api/rooms/r6/join", json={"name": "Other", "role": "braille"})
        assert r.status_code == 409 and "Reader" in r.json()["detail"]
        # a braille reader in another room gets their own station at the same time
        _, ha7, _ = join(client, "r7", "Signer7", "signer")
        _, hb7, _ = join(client, "r7", "Reader7", "braille")
        client.post("/api/rooms/r7/messages", json={"text": "Only for room seven."}, headers=ha7)
        st7 = client.get("/api/braille", headers=hb7).json()["station"]
        st6 = client.get("/api/braille", headers=hb).json()["station"]
        assert "seven" in st7["current"]["text"] and st6["current"] is None
        assert st7["devices"][0]["kind"] == "simulator" and not st7["hardware_connected"]
    # once the owner is gone, someone else in the room can take over
    assert client.post("/api/rooms/r6/join", json={"name": "Other", "role": "braille"}).status_code == 200


def test_virtual_board_routing_keys_and_size(client):
    _, ha, _ = join(client, "board", "Sam", "signer")
    _, hb, _ = join(client, "board", "Maria", "braille")
    # only the braille station can resize or press keys
    assert client.post("/api/braille/board", json={"columns": 20}, headers=ha).status_code == 403
    r = client.post("/api/braille/board", json={"columns": 20}, headers=hb)
    assert r.status_code == 200 and r.json()["columns"] == 20 and len(r.json()["window"]) == 20
    assert client.post("/api/braille/board", json={"columns": 17}, headers=hb).status_code == 400
    # type "ab" on the Perkins keys, route to the first cell, insert "c" before it
    for mask in (0b1, 0b11):
        client.post("/api/braille/input", json={"type": "dots", "value": mask}, headers=hb)
    st = client.post("/api/braille/input", json={"type": "route", "value": 0}, headers=hb).json()
    assert st["compose_cursor"] == 0
    st = client.post("/api/braille/input", json={"type": "dots", "value": 0b1001}, headers=hb).json()
    assert st["compose_cells"] == "\u2809\u2801\u2803"
    # routing outside the display is refused
    assert client.post("/api/braille/input", json={"type": "route", "value": 20}, headers=hb).status_code == 400
    assert client.get("/board").status_code == 200


def test_server_display_belongs_to_one_room_at_a_time():
    """A display attached to the server (kiosk) goes to the first braille reader; others get virtual stations."""
    from bridge.braille.devices import REGISTRY, BrailleAdapter, DeviceStatus

    class FakeDisplay(BrailleAdapter):
        name, kind = "fake", "hardware"
        shown: list = []

        def status(self):
            return DeviceStatus(adapter="fake", kind="hardware", connected=True, label="Fake 40", columns=40, rows=1,
                                can_display=True, can_input=True)

        async def start(self): ...
        async def stop(self): ...

        async def show(self, cells, text):
            FakeDisplay.shown.append(text)

    REGISTRY["fake"] = FakeDisplay
    try:
        app = create_app(Settings(signspeak_mode="mock", braille_adapters=("fake", "simulator")))
        with TestClient(app) as c:
            _, h1, t1 = join(c, "k1", "Kiosk", "braille")
            _, hs, _ = join(c, "k1", "Sig", "signer")
            with c.websocket_connect(f"/ws/k1?token={t1}"):
                _, h2, _ = join(c, "k2", "Remote", "braille")
                assert c.get("/api/braille", headers=h1).json()["station"]["hardware_connected"]
                assert not c.get("/api/braille", headers=h2).json()["station"]["hardware_connected"]
                c.post("/api/rooms/k1/messages", json={"text": "To the kiosk."}, headers=hs)
                assert any("To the kiosk." in t for t in FakeDisplay.shown)
            c.post("/api/rooms/k1/leave", headers=h1)
            assert FakeDisplay.shown[-1] == "BRIDGE ready"   # display cleared when its reader leaves
    finally:
        REGISTRY.pop("fake", None)


def test_access_code_and_translation_cap(sample_video):
    app = create_app(Settings(signspeak_mode="mock", braille_adapters=("simulator",), access_code="sven-demo",
                              max_translations_per_hour=1))
    app.state.hub.backend = MockSignSpeak(latency_s=0.1)
    with TestClient(app) as c:
        assert c.get("/api/config").json()["access_code_required"] is True
        assert c.post("/api/rooms/ac/join", json={"name": "X", "role": "signer"}).status_code == 403
        assert c.post("/api/rooms/ac/join", json={"name": "X", "role": "signer", "access_code": "nope"}).status_code == 403
        r = c.post("/api/rooms/ac/join", json={"name": "X", "role": "signer", "access_code": "sven-demo"})
        assert r.status_code == 200
        d = r.json()
        h = {"X-Bridge-Token": d["token"]}
        # a page reload rejoins with the token, no code needed
        again = c.post("/api/rooms/ac/join", json={"name": "X", "role": "signer", "participant_id": d["participant"]["id"],
                                                    "token": d["token"]})
        assert again.status_code == 200
        files = {"video": ("clip.webm", sample_video, "video/webm")}
        job = c.post("/api/rooms/ac/translations", files=files, headers=h).json()
        wait_job(c, job["id"], h)
        r = c.post("/api/rooms/ac/translations", files=files, headers=h)
        assert r.status_code == 429 and "limit" in r.json()["detail"]


def test_long_recordings_are_refused_before_sign_speak(sample_video):
    app = create_app(Settings(signspeak_mode="mock", braille_adapters=("simulator",), max_clip_seconds=1))
    backend = app.state.hub.backend = MockSignSpeak(latency_s=0.1)
    with TestClient(app) as c:
        _, h, _ = join(c, "long", "X", "signer")
        job = c.post("/api/rooms/long/translations", files={"video": ("clip.webm", sample_video, "video/webm")}, headers=h).json()
        done = wait_job(c, job["id"], h)
        assert done["status"] == "failed" and "seconds" in done["error"]
        assert not backend._jobs  # nothing was sent for translation


def test_display_connected_in_the_browser_sets_the_size(client):
    _, ha, _ = join(client, "hidr", "Sam", "signer")
    _, hb, _ = join(client, "hidr", "Maria", "braille")
    assert client.post("/api/braille/web-device", json={"label": "Focus 14", "columns": 14}, headers=ha).status_code == 403
    st = client.post("/api/braille/web-device", json={"label": "Focus 14", "columns": 14}, headers=hb).json()
    assert st["columns"] == 14 and len(st["window"]) == 14 and st["web_device"] == {"label": "Focus 14", "columns": 14}
    # the board size can't be changed under a real display
    assert client.post("/api/braille/board", json={"columns": 40}, headers=hb).status_code == 400
    assert client.post("/api/braille/web-device", json={"label": "x", "columns": 0}, headers=hb).status_code == 400
    st = client.request("DELETE", "/api/braille/web-device", headers=hb).json()
    assert st["web_device"] is None and st["columns"] == 40   # back to the board's own size


def test_usage_meter_is_off_in_mock_mode(client):
    r = client.get("/api/usage")
    assert r.status_code == 200
    assert r.json() == {"mode": "mock", "available": False}
