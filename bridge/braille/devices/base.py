"""Braille device abstraction.

How the pieces fit (and why they're separate):

  English text --(liblouis: translator)--> braille cells --(adapter)--> hardware driver --> pins
  pins/keys    --(driver)--> key events --(adapter)--> dot patterns --(liblouis back-translate)--> English

* The *translator* (liblouis) turns print into braille and back. It knows nothing about devices.
* The *driver* (BRLTTY, or the screen reader's own drivers in NVDA/JAWS/VoiceOver) speaks
  each manufacturer's USB/Bluetooth/serial/HID protocol.
* An *adapter* (this package) connects BRIDGE to one driver stack through its documented API.

Adding a new device family means writing one ``BrailleAdapter`` subclass and registering it.
"""

from __future__ import annotations

import abc
from dataclasses import asdict, dataclass, field
from typing import Awaitable, Callable, Literal

EventType = Literal["dots", "space", "backspace", "enter", "char", "pan_left", "pan_right",
                    "prev_message", "next_message", "route", "top"]


@dataclass
class InputEvent:
    type: EventType
    value: int | str | None = None  # dot mask for "dots", char for "char", cell index for "route"
    source: str = ""


@dataclass
class DeviceStatus:
    adapter: str                     # "brlapi" | "nvda" | "simulator" | ...
    kind: Literal["hardware", "screenreader", "simulator"]
    connected: bool
    label: str                       # short human label for the UI
    driver: str | None = None        # e.g. BRLTTY driver name "Freedom Scientific"
    model: str | None = None
    columns: int = 0
    rows: int = 0
    can_display: bool = False
    can_input: bool = False
    detail: str = ""                 # why it's (not) connected, what to do next
    error: str | None = None
    extra: dict = field(default_factory=dict)

    def public(self) -> dict:
        return asdict(self)


EventCallback = Callable[[InputEvent], Awaitable[None]]


class BrailleAdapter(abc.ABC):
    name: str = "base"
    kind: Literal["hardware", "screenreader", "simulator"] = "hardware"
    #: whether show() takes braille cells (True) or wants print text and does its own translation
    wants_cells: bool = True

    def __init__(self) -> None:
        self._on_event: EventCallback | None = None
        self._on_status: Callable[[], Awaitable[None]] | None = None

    def bind(self, on_event: EventCallback, on_status: Callable[[], Awaitable[None]]) -> None:
        self._on_event = on_event
        self._on_status = on_status

    async def emit(self, ev: InputEvent) -> None:
        ev.source = ev.source or self.name
        if self._on_event:
            await self._on_event(ev)

    async def status_changed(self) -> None:
        if self._on_status:
            await self._on_status()

    @abc.abstractmethod
    async def start(self) -> None: ...

    @abc.abstractmethod
    async def stop(self) -> None: ...

    @abc.abstractmethod
    def status(self) -> DeviceStatus: ...

    @abc.abstractmethod
    async def show(self, cells: str, text: str) -> None:
        """Put one display window on the device. ``cells`` is already sized to the window."""
