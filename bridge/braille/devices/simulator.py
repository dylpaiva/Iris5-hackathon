"""The virtual braille board: an on-screen stand-in for a refreshable braille display.

It takes exactly the cells a physical display would get, and its on-screen keys (8 Perkins
dot keys, space, cursor routing keys, panning keys) send exactly the input events a physical
display's keys produce through BrlAPI. So everything above the adapter layer is exercised
the same way with or without hardware.

This is *not* hardware. The UI labels it "Virtual braille board" with a dashed outline whenever
no real adapter is connected, and "Mirror of <device>" when it is mirroring a physical display.
"""

from __future__ import annotations

from .base import BrailleAdapter, DeviceStatus


class SimulatorAdapter(BrailleAdapter):
    name = "simulator"
    kind = "simulator"
    wants_cells = True

    def __init__(self, columns: int = 40) -> None:
        super().__init__()
        self.columns = columns
        self.last_frame = ""

    def status(self) -> DeviceStatus:
        return DeviceStatus(adapter=self.name, kind="simulator", connected=True, label="Virtual braille board",
                            columns=self.columns, rows=1, can_display=True, can_input=True,
                            detail="On-screen stand-in for a refreshable braille display, for testing and demos. Not a physical device.")

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def show(self, cells: str, text: str) -> None:
        self.last_frame = cells
