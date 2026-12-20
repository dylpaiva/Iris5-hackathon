"""On-screen braille display simulator (development and audience view).

This is *not* hardware. The UI labels it "Simulated display" whenever no real adapter
is connected, and "Mirror of <device>" when it is mirroring a physical display.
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
        return DeviceStatus(adapter=self.name, kind="simulator", connected=True, label="Simulated display",
                            columns=self.columns, rows=1, can_display=True, can_input=True,
                            detail="On-screen simulator for development and for the audience. Not a physical device.")

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def show(self, cells: str, text: str) -> None:
        self.last_frame = cells
