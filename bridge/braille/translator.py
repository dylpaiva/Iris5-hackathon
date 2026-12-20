"""English <-> braille translation.

Primary engine: **liblouis** (the open-source translator used by NVDA, JAWS-adjacent
tools, BRLTTY, ChromeVox, Orca and most embossers). We call it through its official
Python bindings (``import louis``).

Fallback engine: a small built-in *uncontracted* UEB translator so the app still runs
on a machine without liblouis. It is deliberately labelled as limited in the UI and
in ``engine_info()``; use liblouis for anything a real braille reader will see.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from .cells import BLANK

log = logging.getLogger(__name__)

try:  # pragma: no cover - import guard
    import louis  # type: ignore

    _LOUIS_VERSION = louis.version()
except Exception:  # noqa: BLE001
    louis = None
    _LOUIS_VERSION = None


@dataclass(frozen=True)
class Table:
    id: str
    label: str
    contracted: bool
    eight_dot: bool = False


TABLES: dict[str, Table] = {
    t.id: t
    for t in (
        Table("en-ueb-g2.ctb", "UEB contracted (Grade 2)", contracted=True),
        Table("en-ueb-g1.ctb", "UEB uncontracted (Grade 1)", contracted=False),
        Table("en-us-g2.ctb", "EBAE contracted (legacy US)", contracted=True),
        Table("en-us-comp8.ctb", "US computer braille (8-dot)", contracted=False, eight_dot=True),
    )
}


class BrailleTranslator:
    def __init__(self, default_table: str = "en-ueb-g2.ctb", force_fallback: bool = False):
        self.use_louis = louis is not None and not force_fallback
        if default_table not in TABLES:
            log.warning("Unknown braille table %s, using en-ueb-g2.ctb", default_table)
            default_table = "en-ueb-g2.ctb"
        self.default_table = default_table

    # -- info ---------------------------------------------------------------
    def engine_info(self) -> dict:
        if self.use_louis:
            return {"engine": "liblouis", "version": _LOUIS_VERSION, "limited": False}
        return {
            "engine": "builtin-fallback",
            "version": "0.1",
            "limited": True,
            "note": "liblouis not installed: uncontracted braille only, basic punctuation.",
        }

    def tables(self) -> list[dict]:
        if self.use_louis:
            return [t.__dict__ for t in TABLES.values()]
        return [TABLES["en-ueb-g1.ctb"].__dict__]

    def _table(self, table: str | None) -> str:
        t = table or self.default_table
        if t not in TABLES:
            raise ValueError(f"unsupported braille table: {t}")
        if not self.use_louis:
            return "en-ueb-g1.ctb"
        return t

    # -- forward ------------------------------------------------------------
    def to_braille(self, text: str, table: str | None = None) -> str:
        """English text -> Unicode braille cells (one char per cell)."""
        t = self._table(table)
        text = _normalise(text)
        if not text:
            return ""
        if self.use_louis:
            out = louis.translateString([t], text, mode=louis.dotsIO | louis.ucBrl)
            out = out.replace(" ", BLANK)
            # Safety net: anything that isn't a braille cell becomes a full cell rather than garbage.
            return "".join(c if "\u2800" <= c <= "\u28ff" else "\u283f" for c in out)
        return _fallback_forward(text)

    # -- backward -----------------------------------------------------------
    def to_text(self, cells: str, table: str | None = None) -> str:
        """Unicode braille cells -> English text."""
        t = self._table(table)
        cells = cells.replace(" ", BLANK)
        if not cells.strip(BLANK):
            return ""
        if self.use_louis:
            return louis.backTranslateString([t], cells)
        return _fallback_backward(cells)


_EMOJI_WORDS = {
    "\u2764": "heart", "\U0001F600": "smile", "\U0001F642": "smile", "\U0001F603": "smile", "\U0001F604": "smile",
    "\U0001F60A": "smile", "\U0001F602": "laughing", "\U0001F923": "laughing", "\U0001F44D": "thumbs up",
    "\U0001F44E": "thumbs down", "\U0001F44B": "wave", "\U0001F64F": "thank you", "\U0001F622": "sad",
    "\U0001F62D": "crying", "\U0001F44F": "clapping", "\U0001F389": "celebrate", "\u2705": "check mark",
    "\u274C": "cross mark", "\U0001F914": "thinking", "\U0001F60D": "heart eyes", "\U0001F525": "fire",
}
_KEEP_SYMBOLS = set("$%&@#*+=/\\<>^_|~`€£¥¢°©®™×÷§¶•")


def _normalise(text: str) -> str:
    """Make text safe for every braille table.

    * Typographic quotes/dashes/ellipsis -> plain forms.
    * Emoji -> a word in parentheses (liblouis would otherwise emit hex-escape gibberish).
    * Letters from scripts English braille tables can't show -> "(non-English text)".
    """
    import unicodedata

    repl = {"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2014": "-", "\u2013": "-",
            "\u2026": "...", "\u00a0": " "}
    out: list[str] = []
    foreign = False
    for ch in text:
        ch = repl.get(ch, ch)
        if ch in ("\ufe0f", "\ufe0e", "\u200d") or unicodedata.category(ch) in ("Mn", "Cf") and ord(ch) > 0x2FF:
            continue  # variation selectors, zero-width joiners, combining marks outside Latin
        code = ord(ch)
        if code < 0x250 or ch in repl.values() or ch in _KEEP_SYMBOLS:
            foreign = False
            out.append(ch)
            continue
        cat = unicodedata.category(ch)
        if cat.startswith("L"):
            if "LATIN" in unicodedata.name(ch, ""):
                out.append(ch)
                foreign = False
            elif not foreign:
                out.append(" (non-English text) ")
                foreign = True
            continue
        foreign = False
        if ch in _EMOJI_WORDS:
            out.append(f" ({_EMOJI_WORDS[ch]}) ")
        elif cat in ("So", "Sk", "Sm", "Sc"):
            name = unicodedata.name(ch, "symbol").lower()
            out.append(f" ({name}) ")
        elif cat.startswith("P"):
            out.append(ch if cat in ("Pd",) else " ")
        elif cat.startswith("N"):
            out.append(str(unicodedata.digit(ch, "")) if unicodedata.digit(ch, None) is not None else " ")
        else:
            out.append(" ")
    return " ".join("".join(out).split())


# ---------------------------------------------------------------------------
# Built-in uncontracted UEB fallback (letters, capitals, numbers, punctuation)
# ---------------------------------------------------------------------------
_LETTERS = {
    "a": "1", "b": "12", "c": "14", "d": "145", "e": "15", "f": "124", "g": "1245", "h": "125",
    "i": "24", "j": "245", "k": "13", "l": "123", "m": "134", "n": "1345", "o": "135", "p": "1234",
    "q": "12345", "r": "1235", "s": "234", "t": "2345", "u": "136", "v": "1236", "w": "2456",
    "x": "1346", "y": "13456", "z": "1356",
}
_DIGITS = {"1": "a", "2": "b", "3": "c", "4": "d", "5": "e", "6": "f", "7": "g", "8": "h", "9": "i", "0": "j"}
_PUNCT = {
    ",": "2", ";": "23", ":": "25", ".": "256", "!": "235", "?": "236", "'": "3", "-": "36",
    '"': "236",  # UEB nonspecific opening double quote; closing handled below
    "(": "5,126", ")": "5,345", "/": "456,34", "@": "4,1", "&": "4,12346", "#": "456,1456",
}
_NUM_SIGN = "3456"
_CAP = "6"
_GRADE1 = "56"


def _c(dots: str) -> str:
    from .cells import dots_to_mask, mask_to_char

    return "".join(mask_to_char(dots_to_mask(d)) for d in dots.split(","))


def _fallback_forward(text: str) -> str:
    out: list[str] = []
    for word in text.split(" "):
        out.append(_fallback_word(word))
    return BLANK.join(out)


def _fallback_word(word: str) -> str:
    letters = [ch for ch in word if ch.isalpha()]
    all_caps = len(letters) >= 2 and all(ch.isupper() for ch in letters)
    res = ""
    if all_caps:
        res += _c(_CAP) * 2
    in_number = False
    open_quote = True
    for ch in word:
        if ch.isdigit():
            if not in_number:
                res += _c(_NUM_SIGN)
                in_number = True
            res += _c(_LETTERS[_DIGITS[ch]])
            continue
        if ch in ".," and in_number:
            res += _c("256" if ch == "." else "2")
            continue
        if ch.isalpha():
            low = ch.lower()
            if in_number and low in "abcdefghij":
                res += _c(_GRADE1)
            in_number = False
            if ch.isupper() and not all_caps:
                res += _c(_CAP)
            res += _c(_LETTERS.get(low, "123456"))
            continue
        in_number = False
        if ch == '"':
            res += _c("236" if open_quote else "356")
            open_quote = not open_quote
        elif ch in _PUNCT:
            res += _c(_PUNCT[ch])
        else:
            res += _c("123456")  # unknown symbol marker
    return res


def _fallback_backward(cells: str) -> str:
    from .cells import char_to_mask, mask_to_dots

    rev_letters = {v: k for k, v in _LETTERS.items()}
    rev_punct = {"2": ",", "23": ";", "25": ":", "256": ".", "235": "!", "236": "?", "3": "'", "36": "-", "356": '"'}
    words = cells.split(BLANK)
    out_words = []
    for w in words:
        dots = [mask_to_dots(char_to_mask(c)) for c in w]
        text = ""
        caps_word = False
        cap_next = False
        number = False
        i = 0
        while i < len(dots):
            d = dots[i]
            if d == _CAP and i + 1 < len(dots) and dots[i + 1] == _CAP:
                caps_word = True
                i += 2
                continue
            if d == _CAP:
                cap_next = True
            elif d == _NUM_SIGN:
                number = True
            elif d == _GRADE1:
                number = False
            elif number and d in rev_letters and rev_letters[d] in "abcdefghij":
                text += {v: k for k, v in _DIGITS.items()}[rev_letters[d]]
            elif d in rev_letters:
                number = False
                ch = rev_letters[d]
                text += ch.upper() if (cap_next or caps_word) else ch
                cap_next = False
            elif d in rev_punct:
                if not (number and d in ("256", "2")):
                    number = False
                text += rev_punct[d]
            i += 1
        out_words.append(text)
    return " ".join(out_words)
