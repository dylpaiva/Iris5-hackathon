"""Windows adapter: NVDA screen reader via its documented Controller Client API.

NVDA (https://www.nvaccess.org) already drives most refreshable braille displays on
Windows with its own drivers (and liblouis tables). Its *Controller Client* DLL
(``nvdaControllerClient.dll``, distributed by NV Access for exactly this purpose) lets
another program ask the running NVDA to put a message on the braille display:

    nvdaController_testIfRunning()          -> 0 when NVDA is running
    nvdaController_brailleMessage(wchar_t*) -> show text on the braille display
    nvdaController_speakText(wchar_t*)      -> speak text

Braille *input* on this path doesn't need an API: NVDA's own braille input
(Preferences > Settings > Braille > Input table) types characters into whatever has
focus, i.e. BRIDGE's reply box in the browser.

Status: written against the published API, **not yet tested on Windows hardware**.
Set NVDA's braille "Show messages" option to "Show indefinitely" so messages stay up.
"""

from __future__ import annotations

import asyncio
import ctypes
import logging
import os
import sys
from pathlib import Path

from .base import BrailleAdapter, DeviceStatus

log = logging.getLogger(__name__)


def _dll_candidates() -> list[Path]:
    env = os.environ.get("NVDA_CONTROLLER_DLL")
    here = Path(__file__).resolve().parents[3] / "vendor"
    arch = "x64" if sys.maxsize > 2**32 else "x86"
    cands = [Path(env)] if env else []
    cands += [here / arch / "nvdaControllerClient.dll", here / "nvdaControllerClient.dll"]
    return cands


class NvdaAdapter(BrailleAdapter):
    name = "nvda"
    kind = "screenreader"
    wants_cells = False  # NVDA translates with the user's own braille table

    def __init__(self, poll_s: float = 3.0) -> None:
        super().__init__()
        self._dll = None
        self._task: asyncio.Task | None = None
        self._poll_s = poll_s
        self._last_text = ""
        self._status = DeviceStatus(adapter=self.name, kind="screenreader", connected=False,
                                    label="NVDA screen reader", detail="Windows only.")

    def status(self) -> DeviceStatus:
        return self._status

    async def start(self) -> None:
        if sys.platform != "win32":
            self._status.detail = "NVDA is Windows-only; not used on this OS."
            return
        for p in _dll_candidates():
            if p.is_file():
                try:
                    self._dll = ctypes.windll.LoadLibrary(str(p))  # type: ignore[attr-defined]
                    self._dll.nvdaController_brailleMessage.argtypes = [ctypes.c_wchar_p]
                    self._dll.nvdaController_speakText.argtypes = [ctypes.c_wchar_p]
                    break
                except OSError as exc:
                    log.warning("could not load %s: %s", p, exc)
        if not self._dll:
            self._status.detail = ("nvdaControllerClient.dll not found. Download the NVDA Controller Client from "
                                   "NV Access and put it in vendor/x64/ (see docs/HARDWARE.md).")
            return
        self._task = asyncio.create_task(self._poll())

    async def _poll(self) -> None:
        while True:
            running = self._dll.nvdaController_testIfRunning() == 0
            if running != self._status.connected:
                self._status.connected = running
                self._status.can_display = running
                self._status.can_input = running
                self._status.detail = ("NVDA is running. Messages go to whatever display NVDA is driving; "
                                       "braille typing goes into the focused reply box." if running
                                       else "NVDA isn't running.")
                await self.status_changed()
            await asyncio.sleep(self._poll_s)

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def show(self, cells: str, text: str) -> None:
        if self._dll and self._status.connected and text and text != self._last_text:
            self._last_text = text
            rc = self._dll.nvdaController_brailleMessage(text)
            if rc != 0:
                log.warning("nvdaController_brailleMessage returned %s", rc)
