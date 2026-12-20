import pytest

from bridge.braille import BrailleTranslator
from bridge.braille.cells import BLANK, describe, dots_to_mask, mask_to_char, word_wrap_offsets

louis = pytest.importorskip("louis")

T = BrailleTranslator("en-ueb-g2.ctb")

CASES = [
    "Hello, how are you today?",
    "I have 3 dogs and 25 cats.",
    "Meet me at 10:30 AM. OK?",
    "BRIDGE is GREAT!",
    "Don't forget: it's 5 o'clock.",
    "Call 806-555-0142 (my cell).",
    "Yes; no; maybe...",
]


@pytest.mark.parametrize("table", ["en-ueb-g2.ctb", "en-ueb-g1.ctb"])
@pytest.mark.parametrize("text", CASES)
def test_round_trip(table, text):
    cells = T.to_braille(text, table)
    assert all("\u2800" <= c <= "\u28ff" for c in cells)
    assert T.to_text(cells, table).replace("\u2026", "...") == text


def test_contracted_is_shorter():
    s = "Do you want to get coffee tomorrow with the people from work?"
    assert len(T.to_braille(s, "en-ueb-g2.ctb")) < len(T.to_braille(s, "en-ueb-g1.ctb"))


def test_known_cells_capital_number_punct():
    # capital sign (dot 6) + h ; number sign (3456) + a ; period (256)
    assert T.to_braille("Hi", "en-ueb-g1.ctb") == mask_to_char(dots_to_mask("6")) + mask_to_char(dots_to_mask("125")) + mask_to_char(dots_to_mask("24"))
    assert T.to_braille("1.", "en-ueb-g1.ctb").startswith(mask_to_char(dots_to_mask("3456")) + mask_to_char(dots_to_mask("1")))
    assert describe(T.to_braille("hi", "en-ueb-g1.ctb")) == "125 24"


def test_smart_quotes_normalised():
    assert T.to_text(T.to_braille("It\u2019s fine", "en-ueb-g2.ctb"), "en-ueb-g2.ctb") == "It's fine"


def test_unknown_table_rejected():
    with pytest.raises(ValueError):
        T.to_braille("x", "nope.ctb")


def test_word_wrap_never_splits_words():
    cells = T.to_braille("the quick brown fox jumps over the lazy dog " * 3, "en-ueb-g1.ctb")
    offs = word_wrap_offsets(cells, 20)
    for i, o in enumerate(offs):
        end = offs[i + 1] if i + 1 < len(offs) else len(cells)
        assert len(cells[o:end].rstrip(BLANK)) <= 20
        if o > 0:
            assert cells[o - 1] == BLANK  # each page starts right after a space


def test_fallback_round_trip():
    fb = BrailleTranslator(force_fallback=True)
    assert fb.engine_info()["limited"] is True
    for s in ["Hello, how are you?", "I have 3 dogs.", "BRIDGE works!"]:
        assert fb.to_text(fb.to_braille(s)) == s
    # fallback output matches liblouis grade 1 for simple sentences
    assert fb.to_braille("Hello, how are you?") == T.to_braille("Hello, how are you?", "en-ueb-g1.ctb")
