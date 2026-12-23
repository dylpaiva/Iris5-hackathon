#!/usr/bin/env python3
"""Drive two real Chrome windows through a full BRIDGE conversation.

Window A (signer) uses Chrome's fake camera; window B (braille reader) types with the
Perkins keyboard emulation. Screenshots land in tmp/shots/.
Run against a server started in mock mode:  python scripts/e2e_browser.py http://127.0.0.1:8000
"""
import os
import re
import sys
import time

from playwright.sync_api import expect, sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
OUT = os.path.join(os.path.dirname(__file__), "..", "tmp", "shots")
os.makedirs(OUT, exist_ok=True)
CHROME = os.environ.get("CHROME", "/usr/bin/google-chrome")
ACCESS = os.environ.get("BRIDGE_ACCESS_CODE", "")  # set when the server requires an access code


def shot(page, name):
    page.screenshot(path=os.path.join(OUT, f"{name}.png"), full_page=False)


def type_cell(page, keys):
    for k in keys:
        page.keyboard.down(k)
    for k in keys:
        page.keyboard.up(k)


ROOM = f"e2e-{int(time.time())}"  # fresh room every run

with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=CHROME, args=[
        "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--no-sandbox"])
    ctx_a = browser.new_context(viewport={"width": 1400, "height": 1000}, permissions=["camera"])
    ctx_b = browser.new_context(viewport={"width": 1400, "height": 1000})
    a, b = ctx_a.new_page(), ctx_b.new_page()
    errors = []
    for pg in (a, b):
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("console", lambda m: m.type == "error" and errors.append(m.text))

    # --- braille reader joins
    b.goto(BASE + "/")
    b.get_by_label("Your name").fill("Sam")
    b.get_by_label("Room code").fill(ROOM)
    if ACCESS: b.get_by_label("Access code").fill(ACCESS)
    b.locator("label.role", has_text="I read braille").click()
    shot(b, "01-home")
    b.get_by_role("button", name="Join conversation").click()
    b.wait_for_url("**/braille?*")
    expect(b.locator("#devices")).to_contain_text("Virtual braille board")  # always listed

    # --- signer joins
    a.goto(BASE + "/")
    a.get_by_label("Your name").fill("Dylan")
    a.get_by_label("Room code").fill(ROOM)
    if ACCESS: a.get_by_label("Access code").fill(ACCESS)
    a.locator("label.role", has_text="I sign").click()
    a.get_by_role("button", name="Join conversation").click()
    a.wait_for_url("**/signer?*")
    time.sleep(1)
    if a.locator("#enable-cam").is_visible():  # auto-enables when permission is already granted
        a.locator("#enable-cam").click()
    expect(a.locator("#record")).to_be_enabled()
    expect(a.locator("#partner-detail")).to_contain_text("Sam reads braille")
    a.locator("#countdown").uncheck()
    a.select_option("#autostop", "0")
    shot(a, "02-signer-ready")

    # --- record 3 s of (fake) video, translate (mock), review, correct, send
    a.locator("#record").click()
    time.sleep(3)
    shot(a, "03-recording")
    a.locator("#record").click()
    expect(a.locator("#review")).to_be_visible(timeout=30000)
    shot(a, "04-review")
    draft = a.locator("#draft")
    machine = draft.input_value()
    assert machine, "no translation text"
    draft.fill(machine.rstrip() + " Really nice to meet you.")  # a correction, whatever the mock said
    a.keyboard.press("Control+Enter")
    expect(a.locator("#convo .msg")).to_have_count(1)
    # "braille display (X)", "virtual display (TTY driver)", or "(screen reader or virtual braille board)"
    expect(a.locator("#convo")).to_contain_text(re.compile(r"display \(|virtual braille board\)"))

    # --- braille side shows it
    expect(b.locator("#latest")).to_contain_text("Dylan:")
    expect(b.locator("#display-text")).to_contain_text("Dylan:")
    shot(b, "05-braille-received")

    # --- braille reader replies "yes" in UEB grade 2 via Perkins keys, then Enter
    b.locator("#perkins").focus()
    type_cell(b, ["l"])          # dot 6: capital
    type_cell(b, ["f", "s", "j", "k", "l"])  # y = 1-3-4-5-6
    type_cell(b, ["f", "k"])     # e = 1-5
    type_cell(b, ["d", "s", "j"])  # s = 2-3-4
    expect(b.locator("#compose-text")).to_contain_text("Yes")
    shot(b, "06-braille-composing")
    b.keyboard.press("Enter")
    expect(a.locator("#convo")).to_contain_text("Yes")
    expect(a.locator("#convo")).to_contain_text("Braille keyboard")
    shot(a, "07-signer-got-reply")

    # --- the screen-reader path: VoiceOver/JAWS/NVDA braille input types text into the reply box
    b.locator("#reply").fill("Thanks, see you there.")
    b.locator("#reply").press("Enter")
    expect(a.locator("#convo")).to_contain_text("Thanks, see you there.")
    shot(b, "08-braille-after-send")

    # --- privacy: transcript needs both people to agree
    a.locator("summary", has_text="Transcript and privacy").click()   # folded away until needed
    a.locator("#keep").check()
    expect(a.locator("#consent-status")).to_contain_text("Waiting for: Sam")
    expect(a.locator("#download")).to_be_disabled()
    b.locator("summary", has_text="Transcript and privacy").click()
    b.locator("#keep").check()
    expect(a.locator("#download")).to_be_enabled()
    with a.expect_download() as dl:
        a.locator("#download").click()
    assert "Really nice to meet you." in open(dl.value.path()).read()

    # --- reload keeps the same identity (token in sessionStorage), conversation intact
    a.reload()
    expect(a.locator("#convo .msg")).to_have_count(3)

    # --- leave
    b.locator("#leave").click()
    b.wait_for_url(BASE + "/")

    print("JS errors:", errors)
    print("OK: full two-way conversation in real Chrome")
    browser.close()
