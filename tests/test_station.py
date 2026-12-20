import pytest

from bridge.braille import BrailleTranslator
from bridge.braille.cells import BLANK, dots_to_mask
from bridge.braille.devices import InputEvent
from bridge.braille.station import CURSOR, BrailleStation

pytest.importorskip("louis")


def station(cols=20):
    s = BrailleStation(BrailleTranslator("en-ueb-g1.ctb"), ("simulator",), sim_columns=cols)
    return s


def type_word(st, word):
    letters = {"h": "125", "i": "24", "o": "135", "k": "13", "y": "13456", "e": "15", "s": "234"}
    evs = []
    for ch in word:
        if ch == " ":
            evs.append(InputEvent("space"))
        elif ch.isupper():
            evs += [InputEvent("dots", dots_to_mask("6")), InputEvent("dots", dots_to_mask(letters[ch.lower()]))]
        else:
            evs.append(InputEvent("dots", dots_to_mask(letters[ch])))
    return evs


async def test_compose_and_send_back_translates():
    st = station()
    sent = []

    async def on_send(text, cells):
        sent.append((text, cells))

    st.on_send = on_send
    await st.start()
    for ev in type_word(st, "Hi yes"):
        await st.handle_event(ev)
    snap = st.snapshot()
    assert snap["mode"] == "compose" and snap["compose_text"] == "Hi yes"
    assert snap["window"].rstrip(BLANK).endswith(CURSOR)
    await st.handle_event(InputEvent("backspace"))
    await st.handle_event(InputEvent("dots", dots_to_mask("234")))
    await st.handle_event(InputEvent("enter"))
    assert sent and sent[0][0] == "Hi yes"
    assert st.snapshot()["mode"] == "read"


async def test_paging_and_message_navigation():
    st = station(cols=12)
    await st.start()
    await st.deliver("m1", "Ana", "Hello there friend, how are you doing today?")
    await st.deliver("m2", "Ana", "Second")
    snap = st.snapshot()
    assert snap["index"] == 2 and snap["count"] == 2
    await st.handle_event(InputEvent("prev_message"))
    snap = st.snapshot()
    assert snap["index"] == 1 and snap["pages"] > 2
    first = snap["window"]
    await st.handle_event(InputEvent("pan_right"))
    assert st.snapshot()["window"] != first and st.snapshot()["page"] == 2
    for _ in range(10):
        await st.handle_event(InputEvent("pan_right"))
    assert st.snapshot()["index"] == 2  # panned off the end into the next message
    assert all(len(st.snapshot()["window"]) == 12 for _ in range(1))


async def test_new_message_while_composing_sets_indicator():
    st = station()
    await st.start()
    await st.handle_event(InputEvent("dots", dots_to_mask("125")))
    await st.deliver("m1", "Ana", "Hey")
    snap = st.snapshot()
    assert snap["mode"] == "compose" and snap["unread"]
    assert snap["window"][-1] == CURSOR


async def test_char_events_from_keysyms():
    st = station()
    await st.start()
    for ch in "ok":
        await st.handle_event(InputEvent("char", ch))
    assert st.snapshot()["compose_text"] == "ok"


async def test_untranslatable_braille_is_not_sent():
    st = station()
    sent = []

    async def on_send(text, cells):
        sent.append(text)

    st.on_send = on_send
    await st.start()
    await st.handle_event(InputEvent("dots", dots_to_mask("6")))  # a lone capital sign has no English
    await st.handle_event(InputEvent("enter"))
    assert not sent and st.snapshot()["notice"] and st.snapshot()["mode"] == "compose"


async def test_compose_is_capped():
    from bridge.braille.station import MAX_COMPOSE

    st = station()
    await st.start()
    for _ in range(MAX_COMPOSE + 5):
        await st.handle_event(InputEvent("dots", dots_to_mask("1")))
    assert len(st.compose) == MAX_COMPOSE and "limit" in st.snapshot()["notice"]
