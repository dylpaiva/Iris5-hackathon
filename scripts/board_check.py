#!/usr/bin/env python3
"""Browser check for the virtual braille board (run against a server with only the simulator).

Checks: raised pins match the cells, board resizing, multi-finger chords on the on-screen
keys, sticky dots with a mouse, cursor routing keys, space chords, and the pop-out window.
    python scripts/board_check.py http://127.0.0.1:8001
"""
import os
import sys
import time

from playwright.sync_api import expect, sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8001"
OUT = os.path.join(os.path.dirname(__file__), "..", "tmp", "shots")
os.makedirs(OUT, exist_ok=True)
CHROME = os.environ.get("CHROME", "/usr/bin/google-chrome")
ACCESS = os.environ.get("BRIDGE_ACCESS_CODE", "")  # set when the server requires an access code
ROOM = f"board-{int(time.time())}"


def chord(page, dots):
    """Press several on-screen keys at once with separate pointers (like fingers), then lift."""
    page.evaluate("""(dots) => {
      const keys = dots.map((d) => document.querySelector(`#board .pk[data-dot="${d}"]`));
      keys.forEach((k, i) => k.dispatchEvent(new PointerEvent("pointerdown", {bubbles: true, pointerId: 10 + i, pointerType: "touch", isPrimary: i === 0})));
      keys.forEach((k, i) => k.dispatchEvent(new PointerEvent("pointerup", {bubbles: true, pointerId: 10 + i, pointerType: "touch"})));
    }""", dots)


def wait_raised(page, cell, dots):
    page.wait_for_function("""([i, want]) => {
        const c = document.querySelectorAll('#cells .cell')[i];
        return c && JSON.stringify([...c.querySelectorAll('.pin.up')].map((p) => Number(p.classList[1].slice(1))).sort()) === JSON.stringify(want);
    }""", arg=[cell, dots], timeout=5000)


def raised(page, cell):
    return page.evaluate("""(i) => [...document.querySelectorAll('#cells .cell')[i].querySelectorAll('.pin.up')]
        .map((p) => Number(p.classList[1].slice(1))).sort()""", cell)


with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
    errors = []
    for scheme in ("light", "dark"):
        ctx = browser.new_context(viewport={"width": 1400, "height": 1100}, color_scheme=scheme)
        b = ctx.new_page()
        b.on("pageerror", lambda e: errors.append(str(e)))
        b.on("console", lambda m: m.type == "error" and errors.append(m.text))
        b.goto(BASE + "/")
        b.get_by_label("Your name").fill("Maria")
        b.get_by_label("Room code").fill(f"{ROOM}-{scheme}")
        if ACCESS: b.get_by_label("Access code").fill(ACCESS)
        b.locator("label.role", has_text="I read braille").click()
        b.get_by_role("button", name="Join conversation").click()
        b.wait_for_url("**/braille**")
        expect(b.locator("#display-kind")).to_contain_text("Virtual board")
        expect(b.locator("#sim-banner")).to_be_visible()
        expect(b.locator("#board")).to_have_class(__import__("re").compile("virtual"))
        expect(b.locator("#cells .cell")).to_have_count(40)
        expect(b.locator("#cells")).to_have_attribute("aria-label", "Braille display: BRIDGE ready")
        if scheme == "dark":
            b.screenshot(path=os.path.join(OUT, "board-dark.png"))
            ctx.close()
            continue

        # resize
        b.select_option("#board-size", "20")
        expect(b.locator("#cells .cell")).to_have_count(20)
        expect(b.locator("#display-label")).to_contain_text("20 cells")
        b.select_option("#board-size", "40")
        expect(b.locator("#cells .cell")).to_have_count(40)

        # multi-finger chords: "h" (125) "i" (24) -> "hi"
        chord(b, [1, 2, 5])
        chord(b, [2, 4])
        expect(b.locator("#compose-text")).to_contain_text("Reads as: hi")
        wait_raised(b, 0, [1, 2, 5])
        wait_raised(b, 2, [7, 8])                          # cursor after the last cell
        expect(b.locator("#cells .cell").nth(2)).to_have_class(__import__("re").compile("cur"))

        # routing key over the first cell, then insert "c" (14) there with sticky dots + mouse
        b.locator("#board .rk").nth(0).click()
        wait_raised(b, 0, [1, 2, 5, 7, 8])
        b.check("#board-sticky")
        b.locator('#board .pk[data-dot="1"]').click()
        b.locator('#board .pk[data-dot="4"]').click()
        expect(b.locator("#latch")).to_contain_text("dots 1 4")
        b.locator("#board-type-cell").click()
        expect(b.locator("#compose-text")).to_contain_text("Reads as: chi")
        b.uncheck("#board-sticky")

        # space+dot 7 chord = backspace (deletes the "c" before the cursor)
        chord(b, [0, 7])
        expect(b.locator("#compose-text")).to_contain_text("Reads as: hi")

        # physical keyboard on the deck still works: route to end, type space + "yes"? keep simple: Enter sends
        b.locator("#board .rk").nth(5).click()             # past the end clamps to the end
        b.locator("#perkins").focus()
        b.keyboard.press("Enter")
        expect(b.locator("#convo")).to_contain_text("hi")
        expect(b.locator("#compose-text")).to_contain_text("Nothing typed yet")

        # routing-key toolbar has a single tab stop and arrows move along it
        b.locator("#board .rk").nth(0).focus()
        b.keyboard.press("ArrowRight")
        assert b.evaluate("document.activeElement.dataset.cell") == "1"

        b.screenshot(path=os.path.join(OUT, "board-light.png"))

        # pop-out window shares the session and mirrors the station
        with b.expect_popup() as pop:
            b.locator("#popout").click()
        w = pop.value
        w.on("pageerror", lambda e: errors.append(str(e)))
        w.set_viewport_size({"width": 1280, "height": 640})
        expect(w.locator("#cells .cell")).to_have_count(40)
        expect(w.locator("#problem")).to_be_hidden()
        chord(w, [1, 3, 5])                                # "o" typed in the pop-out...
        expect(b.locator("#compose-text")).to_contain_text("Reads as: o")   # ...shows on the station page
        w.wait_for_timeout(300)
        w.screenshot(path=os.path.join(OUT, "board-popout.png"))
        # a pop-out opened without the station's session refuses politely
        stranger = ctx.browser.new_context().new_page()
        stranger.goto(BASE + f"/board?room={ROOM}-light")
        expect(stranger.locator("#problem")).to_be_visible()
        ctx.close()

    browser.close()
    print("JS errors:", errors)
    assert not errors, errors
    print("OK: virtual braille board")
