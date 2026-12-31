"""The braille station: one braille reader's display + keyboard, whatever the hardware.

Owns the reading position (which message, which 40-cell "page"), the compose buffer
for replies, and fans each rendered window out to every connected adapter
(hardware first, simulator mirror always).

Display conventions (borrowed from notetakers / screen readers):
* Reading: ``<sender>: <message>`` in the chosen table, word-wrapped into pages.
  Pan right/left moves through pages; line up/down moves between messages.
* Composing: a window onto what you've typed. The editing cursor is dots 7-8 added to the
  cell it sits on (a blank cell with dots 7-8 when it is at the end), like a notetaker.
* Cursor routing keys move the editing cursor to that cell; typing inserts there and
  backspace deletes the cell before it.
* Dots 7-8 added to the last cell while composing = a new message is waiting.
* Keys: dots = type a cell, space = space, dot 7 = backspace, dot 8 = send.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from .cells import BLANK, char_to_mask, describe, mask_to_char, window, word_wrap_offsets
from .devices import REGISTRY, BrailleAdapter, InputEvent
from .translator import BrailleTranslator

log = logging.getLogger(__name__)

CURSOR = mask_to_char(0b11000000)  # dots 7-8
MAX_COMPOSE = 1000                  # cells; a reply longer than this is almost certainly a stuck key
#: sizes the virtual board can take: common refreshable display lengths (Focus 14/40/80, Brailliant 20/40, ...)
BOARD_SIZES = (14, 20, 32, 40, 80)


def overlay(cell: str, mask: int) -> str:
    return mask_to_char(char_to_mask(cell) | mask)


@dataclass
class IncomingItem:
    message_id: str
    author: str
    text: str
    note: str = ""          # e.g. "translation may be incomplete", shown in braille after the text
    cells: str = ""
    received_at: float = field(default_factory=time.time)


SendCallback = Callable[[str, str], Awaitable[None]]  # (english_text, cells)
StateCallback = Callable[[dict], Awaitable[None]]


class BrailleStation:
    def __init__(self, translator: BrailleTranslator, adapter_names: tuple[str, ...], sim_columns: int = 40):
        self.translator = translator
        self.table = translator.default_table
        self.adapters: list[BrailleAdapter] = []
        for name in adapter_names:
            cls = REGISTRY.get(name)
            if not cls:
                log.warning("unknown braille adapter %s", name)
                continue
            self.adapters.append(cls(columns=sim_columns) if name == "simulator" else cls())
        if not any(a.name == "simulator" for a in self.adapters):
            from .devices import SimulatorAdapter
            self.adapters.append(SimulatorAdapter(columns=sim_columns))
        self.sim_columns = sim_columns
        self.items: list[IncomingItem] = []
        self.index = -1
        self.page = 0
        self.mode = "read"  # read | compose
        self.compose: list[str] = []
        self.cursor = 0          # insertion point in self.compose (0..len)
        self.compose_start = 0   # first compose cell shown in the window
        self.unread = False
        self.on_send: SendCallback | None = None
        self.on_state: StateCallback | None = None
        self.last_event: dict | None = None
        self.notice = ""  # short status for the braille reader's helpers (shown on screen, announced)
        # A display the reader plugged into their own computer and connected to the web page
        # (WebHID). The browser writes the cells and sends the keys; the station only needs its size.
        self.web_device: dict | None = None
        self._board_columns = sim_columns
        self._lock = asyncio.Lock()

    # -- lifecycle ------------------------------------------------------------
    async def start(self) -> None:
        for a in self.adapters:
            a.bind(self.handle_event, self._adapter_status_changed)
            try:
                await a.start()
            except Exception:  # noqa: BLE001
                log.exception("adapter %s failed to start", a.name)
        await self.render()

    async def stop(self) -> None:
        for a in self.adapters:
            await a.stop()

    async def _adapter_status_changed(self) -> None:
        await self.render()

    # -- geometry ---------------------------------------------------------------
    def hardware(self) -> list[BrailleAdapter]:
        return [a for a in self.adapters if a.kind != "simulator" and a.status().connected]

    @property
    def columns(self) -> int:
        for a in self.hardware():
            st = a.status()
            if a.wants_cells and st.columns:
                return st.columns * max(1, st.rows)
        return self.sim_columns

    # -- content ----------------------------------------------------------------
    def set_table(self, table: str) -> None:
        self.translator._table(table)  # validates
        self.table = table
        for it in self.items:
            it.cells = self.translator.to_braille(self._line(it), table)

    def _line(self, it: IncomingItem) -> str:
        return f"{it.author}: {it.text}" + (f" ({it.note})" if it.note else "")

    async def deliver(self, message_id: str, author: str, text: str, note: str = "") -> IncomingItem:
        async with self._lock:
            it = IncomingItem(message_id, author, text, note)
            it.cells = self.translator.to_braille(self._line(it), self.table)
            self.items.append(it)
            if self.mode == "read":
                self.index = len(self.items) - 1
                self.page = 0
            else:
                self.unread = True
        await self.render()
        return it

    def reset(self) -> None:
        self.notice = ""
        self.items.clear()
        self.index = -1
        self.page = 0
        self.compose.clear()
        self.cursor = self.compose_start = 0
        self.mode = "read"
        self.unread = False

    def set_web_device(self, label: str, columns: int) -> None:
        """A display connected through the reader's browser: lay pages out for its real size."""
        if not 1 <= columns <= 160:
            raise ValueError("a braille display has between 1 and 160 cells")
        if not self.web_device:
            self._board_columns = self.sim_columns
        self.web_device = {"label": label, "columns": columns}
        self.sim_columns = columns
        for a in self.adapters:
            if a.kind == "simulator" and hasattr(a, "columns"):
                a.columns = columns
        self.page = 0

    def clear_web_device(self) -> None:
        if self.web_device:
            self.web_device = None
            self.set_columns(self._board_columns)

    def set_columns(self, columns: int) -> None:
        """Resize the virtual board. Real hardware always reports its own size and wins."""
        if columns not in BOARD_SIZES:
            raise ValueError(f"board size must be one of {', '.join(map(str, BOARD_SIZES))}")
        if self.web_device:
            raise ValueError("the connected display sets the size")
        self.sim_columns = columns
        for a in self.adapters:
            if a.kind == "simulator" and hasattr(a, "columns"):
                a.columns = columns
        self.page = 0

    def _insert(self, cells: str) -> None:
        if self.mode != "compose":
            self.mode = "compose"
            self.cursor = len(self.compose)
        for c in cells:
            self.compose.insert(self.cursor, c)
            self.cursor += 1

    # -- input ------------------------------------------------------------------
    async def handle_event(self, ev: InputEvent) -> None:
        send: tuple[str, str] | None = None
        async with self._lock:
            self.last_event = {"type": ev.type, "value": ev.value, "source": ev.source, "at": time.time()}
            self.notice = ""
            cols = self.columns
            if ev.type in ("dots", "char", "space") and len(self.compose) >= MAX_COMPOSE:
                self.notice = f"Reply is at the {MAX_COMPOSE}-cell limit. Send it or delete some."
            elif ev.type == "dots" and isinstance(ev.value, int):
                self._insert(mask_to_char(ev.value))
            elif ev.type == "char" and isinstance(ev.value, str):
                self._insert(self.translator.to_braille(ev.value, self.table) or BLANK)
            elif ev.type == "space":
                if self.mode == "compose":
                    self._insert(BLANK)
                else:
                    self._pan(+1, cols)
            elif ev.type == "backspace":
                if self.mode == "compose" and self.cursor > 0:
                    self.cursor -= 1
                    del self.compose[self.cursor]
                if not self.compose:
                    self.mode = "read"
                    self.cursor = self.compose_start = 0
            elif ev.type == "enter":
                if self.mode == "compose" and "".join(self.compose).strip(BLANK):
                    cells = "".join(self.compose).strip(BLANK)
                    text = " ".join(self.translator.to_text(cells, self.table).split())
                    if text:
                        send = (text, cells)
                        self.compose.clear()
                        self.cursor = self.compose_start = 0
                        self.mode = "read"
                        if self.unread and self.items:  # show what arrived while they were writing
                            self.index, self.page = len(self.items) - 1, 0
                        self.unread = False
                    else:
                        self.notice = "That braille didn't translate to any English. Check it, or change the braille code."
                elif self.mode == "compose":
                    self.notice = "Nothing to send yet."
            elif ev.type == "pan_right":
                self._pan(+1, cols)
            elif ev.type == "pan_left":
                self._pan(-1, cols)
            elif ev.type == "prev_message":
                self._goto(self.index - 1)
            elif ev.type == "next_message":
                self._goto(self.index + 1)
            elif ev.type == "top":
                self._goto(len(self.items) - 1)
            elif ev.type == "route" and isinstance(ev.value, int):
                if self.mode == "compose":
                    # routing key over a cell: put the editing cursor there
                    self.cursor = max(0, min(len(self.compose), self.compose_start + ev.value))
                # while reading, routing keys do nothing (no stray beeps or mode changes)
        if send and self.on_send:
            await self.on_send(*send)
        await self.render()

    async def set_mode(self, mode: str) -> None:
        if mode in ("read", "compose"):
            self.mode = mode
            if mode == "read":
                self.unread = False
                if self.items and self.index < 0:
                    self.index = len(self.items) - 1
            await self.render()

    async def discard_compose(self) -> None:
        self.compose.clear()
        self.cursor = self.compose_start = 0
        self.notice = ""
        self.mode = "read"
        if self.unread and self.items:   # like sending: show what arrived while they were writing
            self.index, self.page = len(self.items) - 1, 0
        self.unread = False
        await self.render()

    def _goto(self, idx: int) -> None:
        self.mode = "read"
        self.unread = False
        if self.items:
            self.index = max(0, min(len(self.items) - 1, idx))
            self.page = 0

    def _pan(self, step: int, cols: int) -> None:
        if self.mode == "compose":
            return
        if not self.items:
            return
        offsets = word_wrap_offsets(self.items[self.index].cells, cols)
        new = self.page + step
        if new >= len(offsets):
            # past the end of this message -> next message (like panning a document)
            if self.index < len(self.items) - 1:
                self.index += 1
                self.page = 0
            return
        if new < 0:
            if self.index > 0:
                self.index -= 1
                self.page = len(word_wrap_offsets(self.items[self.index].cells, cols)) - 1
            return
        self.page = new

    # -- rendering -----------------------------------------------------------------
    def frame(self) -> tuple[str, str]:
        """(cells for the current window, matching print text)."""
        cols = self.columns
        if self.mode == "compose":
            self.cursor = max(0, min(self.cursor, len(self.compose)))
            body = self.compose + [BLANK]          # one spare cell so the cursor can sit after the end
            # scroll only as far as needed to keep the cursor in view (like a notetaker)
            if self.cursor < self.compose_start:
                self.compose_start = self.cursor
            elif self.cursor >= self.compose_start + cols:
                self.compose_start = self.cursor - cols + 1
            self.compose_start = max(0, min(self.compose_start, max(0, len(body) - cols)))
            shown = body[self.compose_start:self.compose_start + cols]
            shown[self.cursor - self.compose_start] = overlay(shown[self.cursor - self.compose_start], 0b11000000)
            cells = window("".join(shown), cols, 0)
            if self.unread:
                cells = cells[:-1] + overlay(cells[-1], 0b11000000)
            return cells, self.translator.to_text("".join(self.compose), self.table)
        if not self.items or self.index < 0:
            idle = self.translator.to_braille("BRIDGE ready", self.table)
            return window(idle, cols, 0), "BRIDGE ready"
        it = self.items[self.index]
        offsets = word_wrap_offsets(it.cells, cols)
        self.page = min(self.page, len(offsets) - 1)
        start = offsets[self.page]
        end = offsets[self.page + 1] if self.page + 1 < len(offsets) else len(it.cells)
        cells = it.cells[start:end].rstrip(BLANK)[:cols]
        return cells + BLANK * (cols - len(cells)), self._line(it)

    def snapshot(self) -> dict:
        cells, text = self.frame()
        cols = self.columns
        cur = self.items[self.index] if self.items and self.index >= 0 else None
        pages = len(word_wrap_offsets(cur.cells, cols)) if cur else 1
        compose_cells = "".join(self.compose)
        return {
            "mode": self.mode,
            "table": self.table,
            "columns": cols,
            "window": cells,
            "window_dots": describe(cells.rstrip(BLANK)) if cells.strip(BLANK) else "",
            "window_text": text,
            "page": self.page + 1,
            "pages": pages,
            "index": self.index + 1,
            "count": len(self.items),
            "unread": self.unread,
            "compose_cells": compose_cells,
            "compose_cursor": self.cursor,
            "compose_start": self.compose_start,
            "board_sizes": list(BOARD_SIZES),
            "board_columns": self.sim_columns,
            "web_device": self.web_device,
            "compose_text": self.translator.to_text(compose_cells, self.table) if compose_cells else "",
            "current": {"message_id": cur.message_id, "author": cur.author, "text": cur.text, "note": cur.note,
                        "cells": cur.cells}
            if cur else None,
            "devices": [a.status().public() for a in self.adapters],
            "hardware_connected": bool(self.hardware()),
            "translator": self.translator.engine_info(),
            "tables": self.translator.tables(),
            "last_event": self.last_event,
            "notice": self.notice,
        }

    async def render(self) -> None:
        cells, text = self.frame()
        for a in self.adapters:
            st = a.status()
            if not st.connected:
                continue
            try:
                if a.wants_cells:
                    width = st.columns * max(1, st.rows) if st.columns else len(cells)
                    await a.show(window(cells, width, 0), text)
                elif self.mode == "read":
                    # screen-reader adapters translate themselves and pan the full message
                    cur = self.items[self.index] if self.items and self.index >= 0 else None
                    await a.show("", self._line(cur) if cur else "BRIDGE ready")
            except Exception:  # noqa: BLE001
                log.exception("adapter %s show failed", a.name)
        if self.on_state:
            await self.on_state(self.snapshot())
