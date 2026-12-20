"""Real-hardware adapter: BRLTTY via BrlAPI.

BRLTTY (https://brltty.app) is the mature open-source braille driver daemon for Linux
(also macOS/Windows builds; it's what ChromeOS ships). It already speaks the USB,
Bluetooth, serial and HID protocols of 50+ display families (Freedom Scientific Focus,
HumanWare Brailliant, APH Mantis/Chameleon, Orbit Reader, HIMS, Papenmeier, Baum,
Handy Tech, ...). BrlAPI is its documented client API: an application can take over the
display, write dot patterns, and receive the display's keys (braille keyboard dots,
panning keys, routing keys).

So instead of re-implementing any vendor protocol, BRIDGE talks to BrlAPI:

* ``enterTtyModeWithPath()`` - claim the display for BRIDGE.
* ``writeDots(bytes)``       - one byte per cell; bit0 = dot 1 ... bit7 = dot 8.
* ``readKeyWithTimeout(ms)``  - keys. Braille-keyboard typing arrives as
  ``KEY_CMD_PASSDOTS | dots`` (``DOTC`` = space bar) or as a keysym.

All BrlAPI calls happen on one worker thread (the C library is blocking).

Known quirk (Ubuntu 24.04, python3-brlapi 6.6): passing ``host=`` to
``brlapi.Connection`` segfaults. Use the ``BRLAPI_HOST`` env var instead; libbrlapi
reads it itself.
"""

from __future__ import annotations

import asyncio
import logging
import queue
import threading
import time

from .base import BrailleAdapter, DeviceStatus, InputEvent

log = logging.getLogger(__name__)

try:  # pragma: no cover
    import brlapi  # type: ignore
except Exception as _exc:  # noqa: BLE001
    brlapi = None
    _IMPORT_ERROR = str(_exc)
else:
    _IMPORT_ERROR = None


# BRLTTY drivers that render to software instead of pins. Reported honestly in the UI.
VIRTUAL_DRIVERS = {"TTY", "XWindow", "Virtual", "No Braille"}


def decode_key(code: int) -> InputEvent | None:
    """Translate a BrlAPI key code into a BRIDGE InputEvent (pure function, unit-tested)."""
    if brlapi is None:
        return None
    k = brlapi.expandKeyCode(code)
    ktype, cmd, arg = k["type"], k["command"], k["argument"]
    if ktype == brlapi.KEY_TYPE_CMD:
        if cmd == brlapi.KEY_CMD_PASSDOTS:
            dots = arg & 0xFF
            chord = bool(arg & brlapi.DOTC)
            if chord and dots == 0:
                return InputEvent("space")
            if chord:
                # space + dots chords: a few editing commands common on notetakers
                if dots == brlapi.DOT7 or dots == (brlapi.DOT1 | brlapi.DOT2):  # space+7 / space+b
                    return InputEvent("backspace")
                if dots == brlapi.DOT8 or dots == (brlapi.DOT1 | brlapi.DOT5):  # space+8 / space+e
                    return InputEvent("enter")
                return None
            if dots == brlapi.DOT7:
                return InputEvent("backspace")
            if dots == brlapi.DOT8:
                return InputEvent("enter")
            return InputEvent("dots", dots)
        if cmd in (brlapi.KEY_CMD_FWINLT, getattr(brlapi, "KEY_CMD_FWINLTSKIP", -1)):
            return InputEvent("pan_left")
        if cmd in (brlapi.KEY_CMD_FWINRT, getattr(brlapi, "KEY_CMD_FWINRTSKIP", -1)):
            return InputEvent("pan_right")
        if cmd in (brlapi.KEY_CMD_LNUP, brlapi.KEY_CMD_PRDIFLN):
            return InputEvent("prev_message")
        if cmd in (brlapi.KEY_CMD_LNDN, brlapi.KEY_CMD_NXDIFLN):
            return InputEvent("next_message")
        if cmd in (brlapi.KEY_CMD_HOME, getattr(brlapi, "KEY_CMD_TOP", -1)):
            return InputEvent("top")
        if cmd == brlapi.KEY_CMD_ROUTE:
            return InputEvent("route", arg)
        return None
    if ktype == brlapi.KEY_TYPE_SYM:
        sym = cmd | arg
        if sym == brlapi.KEY_SYM_BACKSPACE:
            return InputEvent("backspace")
        if sym in (brlapi.KEY_SYM_LINEFEED, getattr(brlapi, "KEY_SYM_RETURN", -1), 0xFF0D):
            return InputEvent("enter")
        if sym == brlapi.KEY_SYM_LEFT:
            return InputEvent("pan_left")
        if sym == brlapi.KEY_SYM_RIGHT:
            return InputEvent("pan_right")
        if sym & 0xFF000000 == brlapi.KEY_SYM_UNICODE:
            ch = chr(sym & 0x00FFFFFF)
        elif sym < 0x100:
            ch = chr(sym)
        else:
            return None
        if ch == " ":
            return InputEvent("space")
        if 0x2800 <= ord(ch) <= 0x28FF:
            return InputEvent("dots", ord(ch) - 0x2800)
        return InputEvent("char", ch)
    return None


class BrlapiAdapter(BrailleAdapter):
    name = "brlapi"
    kind = "hardware"
    wants_cells = True

    def __init__(self, retry_s: float = 3.0) -> None:
        super().__init__()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._writes: queue.Queue[bytes] = queue.Queue()
        self._retry_s = retry_s
        self._status = DeviceStatus(
            adapter=self.name, kind="hardware", connected=False, label="BRLTTY (BrlAPI)",
            detail="Starting…" if brlapi else f"python BrlAPI bindings not installed ({_IMPORT_ERROR}).",
        )

    def status(self) -> DeviceStatus:
        return self._status

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        if brlapi is None:
            self._status.detail = ("BrlAPI Python bindings not found. On Debian/Ubuntu/Raspberry Pi OS: "
                                   "sudo apt install brltty python3-brlapi")
            return
        self._thread = threading.Thread(target=self._run, name="brlapi", daemon=True)
        self._thread.start()

    async def stop(self) -> None:
        self._stop.set()
        if self._thread:
            await asyncio.to_thread(self._thread.join, 2.0)

    async def show(self, cells: str, text: str) -> None:
        if not self._status.connected:
            return
        self._writes.put(bytes((ord(c) - 0x2800) & 0xFF if "\u2800" <= c <= "\u28ff" else 0 for c in cells))

    # -- worker thread ------------------------------------------------------
    def _set_status(self, **kw) -> None:
        changed = any(getattr(self._status, k) != v for k, v in kw.items())
        for k, v in kw.items():
            setattr(self._status, k, v)
        if changed and self._loop:  # retries every few seconds shouldn't spam every screen
            asyncio.run_coroutine_threadsafe(self.status_changed(), self._loop)

    def _emit_threadsafe(self, ev: InputEvent) -> None:
        if self._loop:
            asyncio.run_coroutine_threadsafe(self.emit(ev), self._loop)

    def _run(self) -> None:
        while not self._stop.is_set():
            conn = None
            try:
                conn = brlapi.Connection()
                cols, rows = conn.displaySize
                driver = conn.driverName.decode() if isinstance(conn.driverName, bytes) else str(conn.driverName)
                try:
                    model = conn.modelIdentifier
                    model = model.decode() if isinstance(model, bytes) else str(model)
                except Exception:  # noqa: BLE001
                    model = None
                if cols == 0:
                    raise RuntimeError("BRLTTY is running but reports no display (is the display plugged in and powered on?)")
                conn.enterTtyModeWithPath()
                virtual = driver in VIRTUAL_DRIVERS
                label = (f"BRLTTY virtual display ({driver} driver)" if virtual
                         else f"{driver} via BRLTTY" if driver else "BRLTTY display")
                detail = f"{cols}×{rows} cells. BRIDGE owns the display while connected."
                if virtual:
                    detail += " This is BRLTTY's software display for testing, not a physical device."
                self._set_status(connected=True, driver=driver, model=model, columns=cols, rows=rows,
                                 can_display=True, can_input=True, error=None, label=label, detail=detail,
                                 extra={"virtual": virtual})
                log.info("BrlAPI connected: driver=%s model=%s size=%sx%s", driver, model, cols, rows)
                last_frame = b""
                while not self._stop.is_set():
                    # Only the newest frame matters; drop stale ones.
                    frame = None
                    while True:
                        try:
                            frame = self._writes.get_nowait()
                        except queue.Empty:
                            break
                    if frame is not None and frame != last_frame:
                        size = cols * rows
                        conn.writeDots(frame[:size].ljust(size, b"\0"))
                        last_frame = frame
                    key = conn.readKeyWithTimeout(100)
                    if key is not None and key is not False:
                        ev = decode_key(int(key))
                        if ev:
                            self._emit_threadsafe(ev)
            except Exception as exc:  # noqa: BLE001
                msg = str(exc).splitlines()[0] if str(exc) else exc.__class__.__name__
                if "No such file" in str(exc) or "Is BRLTTY really running" in str(exc):
                    detail = "BRLTTY isn't running. Start it (sudo systemctl start brltty) and connect the display."
                elif "ermission" in str(exc) or "uthentication" in str(exc):
                    detail = "BRLTTY refused the connection. Add your user to the brlapi group (see docs/HARDWARE.md)."
                else:
                    detail = msg
                was = self._status.connected
                self._set_status(connected=False, can_display=False, can_input=False, error=msg, detail=detail,
                                 columns=0, rows=0)
                if was:
                    log.warning("BrlAPI disconnected: %s", msg)
            finally:
                if conn is not None:
                    try:
                        conn.leaveTtyMode()
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        conn.closeConnection()
                    except Exception:  # noqa: BLE001
                        pass
            self._stop.wait(self._retry_s)
