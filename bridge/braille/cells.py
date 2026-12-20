"""Helpers for braille cells.

A cell is represented three interchangeable ways in BRIDGE:

* Unicode braille character (U+2800..U+28FF), what the UI and liblouis ``ucBrl`` use.
* An 8-bit dot mask, bit 0 = dot 1 ... bit 7 = dot 8. This is exactly the
  Unicode offset *and* the BrlAPI ``writeDots`` / ``BRLAPI_DOT*`` layout.
* A human string like ``"125"`` (dots 1, 2, 5) for logs and tests.
"""

from __future__ import annotations

BLANK = "\u2800"


def mask_to_char(mask: int) -> str:
    return chr(0x2800 + (mask & 0xFF))


def char_to_mask(ch: str) -> int:
    code = ord(ch)
    if 0x2800 <= code <= 0x28FF:
        return code - 0x2800
    if ch == " ":
        return 0
    raise ValueError(f"not a braille cell: {ch!r}")


def dots_to_mask(dots: str) -> int:
    mask = 0
    for d in dots:
        if d.isdigit() and 1 <= int(d) <= 8:
            mask |= 1 << (int(d) - 1)
    return mask


def mask_to_dots(mask: int) -> str:
    return "".join(str(i + 1) for i in range(8) if mask & (1 << i)) or "0"


def cells_to_masks(cells: str) -> bytes:
    return bytes(char_to_mask(c) for c in cells)


def describe(cells: str) -> str:
    """'⠓⠊' -> '125 24' (screen-reader friendly dot listing)."""
    return " ".join(mask_to_dots(char_to_mask(c)) for c in cells)


def window(cells: str, width: int, offset: int) -> str:
    """Slice ``cells`` to a display window, padded with blank cells."""
    chunk = cells[offset : offset + width]
    return chunk + BLANK * (width - len(chunk))


def word_wrap_offsets(cells: str, width: int) -> list[int]:
    """Start offsets for each display "page", breaking at blank cells when possible.

    Braille readers strongly prefer not to have words split across a pan.
    """
    if width <= 0:
        return [0]
    offsets = [0]
    pos = 0
    n = len(cells)
    while pos + width < n:
        end = pos + width
        # look back for a blank cell to break on
        brk = cells.rfind(BLANK, pos + 1, end + 1)
        nxt = brk + 1 if brk > pos else end
        offsets.append(nxt)
        pos = nxt
    return offsets
