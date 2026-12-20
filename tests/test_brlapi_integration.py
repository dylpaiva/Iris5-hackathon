"""Integration test against a real BRLTTY daemon using its 'tt' (text terminal) braille driver.

This exercises the exact code path used with physical displays: BrlAPI connection,
display size discovery, tty-mode takeover and writeDots. The only difference from a
Focus/Brailliant/Orbit is which BRLTTY driver sits underneath.
Skipped automatically if brltty or the brlapi bindings aren't installed.
"""
import asyncio
import os
import pty
import select
import shutil
import subprocess
import time

import pytest

brlapi = pytest.importorskip("brlapi")
pytest.importorskip("louis")
if not shutil.which("brltty"):
    pytest.skip("brltty not installed", allow_module_level=True)

from bridge.braille import BrailleTranslator  # noqa: E402
from bridge.braille.devices.brlapi_adapter import decode_key  # noqa: E402
from bridge.braille.station import BrailleStation  # noqa: E402

SOCKET = ":19"  # not :0 (system) or :7 (scripts/virtual_display.py)


@pytest.fixture
def brltty_tt():
    master, slave = pty.openpty()
    name = os.ttyname(slave)
    proc = subprocess.Popen(
        ["brltty", "-n", "-q", "-b", "tt", "-d", name, "-B", "lines=1", "-x", "no",
         "-A", f"auth=none,host={SOCKET}", "-e"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.environ["BRLAPI_HOST"] = SOCKET
    time.sleep(2.5)

    def read_tty(wait=1.0):
        out = b""
        end = time.time() + wait
        while time.time() < end:
            if select.select([master], [], [], 0.1)[0]:
                out += os.read(master, 65536)
        return out.decode("utf-8", errors="replace")

    read_tty.master = master
    yield read_tty
    proc.terminate()
    proc.wait(5)
    os.environ.pop("BRLAPI_HOST", None)


async def test_message_reaches_brltty_display(brltty_tt):
    st = BrailleStation(BrailleTranslator("en-ueb-g2.ctb"), ("brlapi",))
    await st.start()
    for _ in range(40):
        if st.hardware():
            break
        await asyncio.sleep(0.1)
    hw = st.hardware()
    assert hw, [a.status().public() for a in st.adapters]
    status = hw[0].status()
    assert status.driver == "TTY" and status.columns == 40
    brltty_tt(0.5)  # drain BRLTTY's own startup screen
    await st.deliver("m1", "Ana", "Hello, how are you today?")
    out = brltty_tt(1.5)
    expected = st.translator.to_braille("Ana: Hello, how are you today?", "en-ueb-g2.ctb")
    assert expected[:40] in out
    await st.stop()


def test_decode_passdots_and_commands():
    c = brlapi.KEY_TYPE_CMD
    ev = decode_key(c | brlapi.KEY_CMD_PASSDOTS | brlapi.DOT1 | brlapi.DOT2 | brlapi.DOT5)
    assert ev.type == "dots" and ev.value == 0b10011
    assert decode_key(c | brlapi.KEY_CMD_PASSDOTS | brlapi.DOTC).type == "space"
    assert decode_key(c | brlapi.KEY_CMD_PASSDOTS | brlapi.DOT7).type == "backspace"
    assert decode_key(c | brlapi.KEY_CMD_PASSDOTS | brlapi.DOT8).type == "enter"
    assert decode_key(c | brlapi.KEY_CMD_FWINRT).type == "pan_right"
    assert decode_key(c | brlapi.KEY_CMD_FWINLT).type == "pan_left"
    assert decode_key(c | brlapi.KEY_CMD_LNUP).type == "prev_message"
    r = decode_key(c | brlapi.KEY_CMD_ROUTE | 5)
    assert r.type == "route" and r.value == 5
    assert decode_key(brlapi.KEY_TYPE_SYM | brlapi.KEY_SYM_BACKSPACE).type == "backspace"
    u = decode_key(brlapi.KEY_TYPE_SYM | brlapi.KEY_SYM_UNICODE | 0x2813)
    assert u.type == "dots" and u.value == 0x13
    a = decode_key(brlapi.KEY_TYPE_SYM | ord("a"))
    assert a.type == "char" and a.value == "a"



async def test_keys_typed_on_display_reach_compose_buffer(brltty_tt):
    """Keys pressed on the 'display' come back through BrlAPI into BRIDGE's reply buffer."""
    st = BrailleStation(BrailleTranslator("en-ueb-g1.ctb"), ("brlapi",))
    await st.start()
    for _ in range(40):
        if st.hardware():
            break
        await asyncio.sleep(0.1)
    assert st.hardware()
    brltty_tt(0.3)
    os.write(brltty_tt.master, b"hi")
    for _ in range(30):
        if st.snapshot()["compose_text"] == "hi":
            break
        await asyncio.sleep(0.1)
    snap = st.snapshot()
    await st.stop()
    if not snap["last_event"]:
        pytest.skip("this BRLTTY build's tt driver doesn't forward typed keys")
    assert snap["compose_text"] == "hi", snap["last_event"]
