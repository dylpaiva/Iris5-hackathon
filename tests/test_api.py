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


def wait_job(client, job_id, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("completed", "failed", "canceled", "timeout"):
            return j
        time.sleep(0.1)
    raise AssertionError("job never finished")


def test_full_two_way_conversation(client, sample_video):
    cfg = client.get("/api/config").json()
    assert cfg["signspeak_mode"] == "mock" and "signspeak_api_key" not in str(cfg)

    signer = client.post("/api/rooms/demo/join", json={"name": "Dylan", "role": "signer"}).json()["participant"]
    reader = client.post("/api/rooms/demo/join", json={"name": "Sam", "role": "braille"}).json()["participant"]
    assert reader["outputs"] == ["braille_display"]

    with client.websocket_connect(f"/ws/demo?participant_id={signer['id']}") as ws:
        r = client.post("/api/rooms/demo/translations", data={"participant_id": signer["id"]},
                        files={"video": ("clip.webm", sample_video, "video/webm")})
        assert r.status_code == 202
        job = wait_job(client, r.json()["id"])
        assert job["status"] == "completed" and job["mode"] == "mock" and job["text"]
        assert job["video_seconds"] and 1.5 < job["video_seconds"] < 2.5  # transcoded by ffmpeg

        # signer corrects the machine translation before sending
        corrected = job["text"].replace("nice", "great")
        msg = client.post("/api/rooms/demo/messages", json={
            "participant_id": signer["id"], "text": corrected, "job_id": job["id"], "share_correction": True}).json()
        assert msg["translation"]["feedback"] == "sent"
        assert client.app.state.hub.backend.feedback_log[-1][1:] == ("bad", corrected)
        assert msg["source"] == "asl_video" and msg["original_text"] == job["text"]
        assert msg["delivered_to"][reader["id"]]["braille"]["kind"] == "simulator"

        st = client.get("/api/braille").json()["station"]
        assert st["current"]["text"] == corrected
        assert st["window"].strip("\u2800")

        # braille reader types "yes" in UEB grade 2 ... y=13456 e=15 s=234, then dot 8 to send
        for mask in (0b111101, 0b10001, 0b1110):
            client.post("/api/braille/input", json={"type": "dots", "value": mask})
        assert client.get("/api/braille").json()["station"]["compose_text"] == "yes"
        client.post("/api/braille/input", json={"type": "enter"})

        room = client.get("/api/rooms/demo").json()
        last = room["messages"][-1]
        assert last["author_id"] == reader["id"] and last["text"] == "yes" and last["source"] == "braille_keys"
        assert last["braille_cells"]

        seen = set()
        for _ in range(30):
            evt = ws.receive_json()
            seen.add(evt["type"])
            if evt["type"] == "message" and evt["message"]["author_id"] == reader["id"]:
                break
        assert {"job", "message", "braille"} <= seen


def test_transcript_requires_consent_and_clear_wipes(client):
    p = client.post("/api/rooms/r2/join", json={"name": "A", "role": "hearing"}).json()["participant"]
    client.post("/api/rooms/r2/messages", json={"participant_id": p["id"], "text": "hello"})
    assert client.get("/api/rooms/r2/transcript.txt").status_code == 403
    client.post("/api/rooms/r2/retention", json={"keep": True})
    t = client.get("/api/rooms/r2/transcript.txt")
    assert t.status_code == 200 and "hello" in t.text
    client.post("/api/rooms/r2/clear")
    assert client.get("/api/rooms/r2").json()["messages"] == []


def test_rejects_unjoined_and_empty_uploads(client):
    client.post("/api/rooms/r3/join", json={"name": "A", "role": "signer"})
    r = client.post("/api/rooms/r3/translations", data={"participant_id": "nobody"},
                    files={"video": ("x.webm", b"x" * 5000, "video/webm")})
    assert r.status_code == 403
    p = client.post("/api/rooms/r3/join", json={"name": "B", "role": "signer"}).json()["participant"]
    r = client.post("/api/rooms/r3/translations", data={"participant_id": p["id"]},
                    files={"video": ("x.webm", b"", "video/webm")})
    assert r.status_code == 400


def test_screenreader_reply_path(client):
    s = client.post("/api/rooms/r4/join", json={"name": "S", "role": "signer"}).json()["participant"]
    client.post("/api/rooms/r4/join", json={"name": "B", "role": "braille"})
    assert client.post("/api/braille/reply-text", json={"text": "See you at 3."}).status_code == 200
    msgs = client.get("/api/rooms/r4").json()["messages"]
    assert msgs[-1]["text"] == "See you at 3." and msgs[-1]["source"] == "braille_keys"
