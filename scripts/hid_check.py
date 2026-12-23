#!/usr/bin/env python3
"""Browser check for driving a braille display from the page (WebHID), with a fake HID braille display.

There's no way to plug a real USB display into this test, so the script gives Chrome a fake
`navigator.hid` whose device describes itself exactly like Apple's published example of a
HID braille display (20 eight-dot cells, 8 Perkins keys, 20 routing keys), plus space and pan
keys. Everything above that (descriptor parsing, cell output, chords, routing, panning, the
server round trip) is real.
    python scripts/hid_check.py http://127.0.0.1:8001
"""
import json
import os
import sys
import time
import urllib.request

from playwright.sync_api import expect, sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8001"
CHROME = os.environ.get("CHROME", "/usr/bin/google-chrome")
ACCESS = os.environ.get("BRIDGE_ACCESS_CODE", "")
ROOM = f"hid-{int(time.time())}"

FAKE_HID = r"""
(() => {
  const P = 0x41 << 16;
  const item = (o) => Object.assign({isRange: false, usages: [], usageMinimum: 0, usageMaximum: 0, reportSize: 1, reportCount: 1,
                                     logicalMinimum: 0, logicalMaximum: 1, isArray: false, isConstant: false}, o);
  // Input report, no report ID: dots 1-8 (bits 0-7), 20 routing keys (8-27), pan left (28), pan right (29), space (30), pad (31)
  const inputItems = [
    item({isRange: true, usageMinimum: P | 0x201, usageMaximum: P | 0x208, reportCount: 8}),
    item({usages: [P | 0x100], reportCount: 20}),
    item({usages: [P | 0x21a]}), item({usages: [P | 0x21b]}), item({usages: [P | 0x209]}),
    item({isConstant: true}),
  ];
  const outputItems = [item({usages: [P | 0x04], reportSize: 8, reportCount: 20, logicalMaximum: 255})];
  class FakeDevice extends EventTarget {
    constructor() { super(); this.productName = "Fake HID Braille 20"; this.opened = false;
      this.collections = [{usagePage: 0x41, usage: 1, type: 1, children: [],
        inputReports: [{reportId: 0, items: inputItems}], outputReports: [{reportId: 0, items: outputItems}], featureReports: []}]; }
    async open() { this.opened = true; }
    async close() { this.opened = false; }
    async sendReport(id, data) { window.__hidWrites.push({id, bytes: [...new Uint8Array(data.buffer || data)]}); }
  }
  const dev = new FakeDevice();
  window.__hidWrites = [];
  window.__hidDevice = dev;
  window.__press = (bits) => {          // bits: list of input bit numbers held down
    const b = new Uint8Array(4);
    for (const n of bits) b[n >> 3] |= 1 << (n & 7);
    const e = new Event("inputreport"); e.reportId = 0; e.data = new DataView(b.buffer); e.device = dev;
    dev.dispatchEvent(e);
  };
  // Chrome remembers a granted device across reloads; the fake keeps that in sessionStorage
  const hid = new EventTarget();
  hid.requestDevice = async ({filters}) => {
    if (!filters.some((f) => f.usagePage === 0x41)) return [];
    sessionStorage.setItem("__hidGranted", "1");
    return [dev];
  };
  hid.getDevices = async () => (sessionStorage.getItem("__hidGranted") ? [dev] : []);
  Object.defineProperty(Navigator.prototype, "hid", {get: () => hid, configurable: true});
})();
"""

NO_HID = 'delete Navigator.prototype.hid;'


def join(role, name):
    req = urllib.request.Request(f"{BASE}/api/rooms/{ROOM}/join", method="POST", headers={"Content-Type": "application/json"},
                                 data=json.dumps({"name": name, "role": role, "access_code": ACCESS}).encode())
    d = json.load(urllib.request.urlopen(req))
    return d["participant"]["id"], d["token"]


def post(path, token, body):
    req = urllib.request.Request(BASE + path, method="POST", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "X-Bridge-Token": token})
    return json.load(urllib.request.urlopen(req))


def station(token):
    req = urllib.request.Request(BASE + "/api/braille", headers={"X-Bridge-Token": token})
    return json.load(urllib.request.urlopen(req))["station"]


def wait(fn, what, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {what}")


DOT = {1: 0, 2: 1, 3: 2, 4: 3, 5: 4, 6: 5, 7: 6, 8: 7}
ROUTER0, PAN_LEFT, PAN_RIGHT, SPACE = 8, 28, 29, 30

bid, btok = join("braille", "Sven")
sid, stok = join("signer", "Dylan")
with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
    errors = []
    ctx = browser.new_context(viewport={"width": 1400, "height": 1000})
    ctx.add_init_script(FAKE_HID)
    ctx.add_init_script(f"sessionStorage.setItem('bridge.session', JSON.stringify({{room: '{ROOM}', pid: '{bid}', token: '{btok}'}}))")
    b = ctx.new_page()
    b.on("pageerror", lambda e: errors.append(str(e)))
    b.on("console", lambda m: m.type == "error" and errors.append(m.text))
    b.goto(f"{BASE}/braille?room={ROOM}&pid={bid}")
    expect(b.locator("#usb-supported")).to_be_visible()
    expect(b.locator("#usb-unsupported")).to_be_hidden()

    # --- connect: the page reads the descriptor and tells the server the display's real size
    b.locator("#usb-connect").click()
    expect(b.locator("#usb-pill")).to_contain_text("Fake HID Braille 20, 20 cells")
    expect(b.locator("#usb-status")).to_contain_text("20 routing keys")
    expect(b.locator("#hw-pill")).to_contain_text("Braille display connected")
    expect(b.locator("#display-kind")).to_contain_text("Mirroring hardware")
    expect(b.locator("#cells .cell")).to_have_count(20)
    expect(b.locator("#board-size")).to_be_disabled()
    st = station(btok)
    assert st["web_device"] == {"label": "Fake HID Braille 20", "columns": 20} and st["columns"] == 20, st

    def last_write():
        return b.evaluate("window.__hidWrites.length ? window.__hidWrites[window.__hidWrites.length - 1].bytes : null")

    def window_masks():
        return [ord(c) - 0x2800 for c in station(btok)["window"]]

    # --- output: a message from the signer lands on the display's pins, page by page
    post(f"/api/rooms/{ROOM}/messages", stok, {"text": "The pharmacy says your refill needs a call from Dr. Lee tomorrow."})
    wait(lambda: last_write() == window_masks() and any(window_masks()), "message cells on the display")
    first_page = last_write()
    os.makedirs("tmp/shots", exist_ok=True)
    b.locator("#usb-card").scroll_into_view_if_needed()
    b.screenshot(path="tmp/shots/hid-connected.png")
    assert len(first_page) == 20

    # --- pan right key scrolls the 20-cell display to page 2
    b.evaluate(f"__press([{PAN_RIGHT}])"); b.evaluate("__press([])")
    wait(lambda: station(btok)["page"] == 2, "page 2")
    wait(lambda: last_write() == window_masks() and last_write() != first_page, "page 2 on the display")
    b.evaluate(f"__press([{PAN_LEFT}])"); b.evaluate("__press([])")
    wait(lambda: station(btok)["page"] == 1, "back to page 1")

    # --- dot keys: chords typed on release. "h" = 1-2-5, "i" = 2-4
    for dots in ([1, 2, 5], [2, 4]):
        b.evaluate(f"__press({[DOT[d] for d in dots[:1]]})")      # keys go down one after another...
        b.evaluate(f"__press({[DOT[d] for d in dots]})")
        b.evaluate("__press([])")                                  # ...and the cell is typed when all are up
    wait(lambda: station(btok)["compose_text"] == "hi", "'hi' in the reply")
    # cursor (dots 7-8) shows on the physical display after the last cell
    wait(lambda: (last_write() or [0] * 3)[2] == 0xC0, "cursor on the display")

    # --- routing key over the first cell moves the cursor there
    b.evaluate(f"__press([{ROUTER0}])"); b.evaluate("__press([])")
    wait(lambda: station(btok)["compose_cursor"] == 0, "cursor at cell 1")
    b.evaluate(f"__press([{ROUTER0 + 5}])"); b.evaluate("__press([])")   # past the end: clamps to the end
    wait(lambda: station(btok)["compose_cursor"] == 2, "cursor back at the end")

    # --- space chord and dot 8 alone: space then send
    b.evaluate(f"__press([{SPACE}])"); b.evaluate("__press([])")
    b.evaluate(f"__press([{DOT[8]}])"); b.evaluate("__press([])")
    wait(lambda: station(btok)["compose_cells"] == "", "reply sent")
    req = urllib.request.Request(f"{BASE}/api/rooms/{ROOM}", headers={"X-Bridge-Token": stok})
    d = json.load(urllib.request.urlopen(req))
    msgs = d.get("room", d)["messages"]
    assert msgs[-1]["text"] == "hi" and msgs[-1]["source"] == "braille_keys", msgs[-1]

    # --- disconnect blanks the pins and the server goes back to the virtual board
    b.locator("#usb-disconnect").click()
    expect(b.locator("#usb-connect")).to_be_visible()
    assert last_write() == [0] * 20, last_write()
    wait(lambda: station(btok)["web_device"] is None, "server forgets the display")
    expect(b.locator("#display-kind")).to_contain_text("Virtual board")

    # --- a reload reconnects the display that was allowed before, without asking
    b.reload()
    expect(b.locator("#usb-pill")).to_contain_text("Fake HID Braille 20")

    # --- descriptor details: a 6-dot display never gets dots 7-8; a display with no cells is refused
    res = b.evaluate("""async () => {
      const m = await import('/static/js/hid-braille.js');
      const P = 0x41 << 16;
      const dev = (max) => ({collections: [{usagePage: 0x41, children: [], inputReports: [], outputReports: [{reportId: 3, items: [
        {usages: [P | 0x03], reportSize: 8, reportCount: 4, logicalMaximum: max, isRange: false}]}]}]});
      const six = m.parseLayout(dev(63)), eight = m.parseLayout(dev(255));
      const none = m.parseLayout({collections: [{usagePage: 0x41, children: [], inputReports: [], outputReports: []}]});
      return {six: [...m.encodeCells(six, '\\u28ff\\u2801').data], sixId: m.encodeCells(six, '').reportId,
              eight: [...m.encodeCells(eight, '\\u28ff').data], noneCells: none.cells};
    }""")
    assert res == {"six": [0x3F, 0x01, 0, 0], "sixId": 3, "eight": [0xFF, 0, 0, 0], "noneCells": None}, res

    # --- a 40-cell row split over two reports (as NVDA's driver allows), and a display that
    #     reports how many cells are in use: cells fill the fields in order, and the count is read
    res = b.evaluate("""async () => {
      const m = await import('/static/js/hid-braille.js');
      const P = 0x41 << 16;
      const it = (o) => Object.assign({isRange: false, usages: [], reportSize: 8, reportCount: 1, logicalMaximum: 255}, o);
      const dev = {collections: [{usagePage: 0x41, children: [],
        inputReports: [{reportId: 1, items: [it({usages: [P | 0x05]}), it({usages: [P | 0x201], reportSize: 1, logicalMaximum: 1})]}],
        outputReports: [{reportId: 5, items: [it({usages: [P | 0x03], reportCount: 20})]},
                        {reportId: 6, items: [it({usages: [P | 0x03], reportCount: 20})]}]}]};
      const L = m.parseLayout(dev);
      const line = '\u2801'.repeat(20) + '\u2803' + '\u2809';
      const reps = m.encodeReports(L, line);
      const view = new DataView(new Uint8Array([32, 0b1]).buffer);
      return {count: L.cells.count, ids: reps.map((r) => r.reportId), first: reps[0].data[19], second: [...reps[1].data.slice(0, 3)],
              active: m.activeCells(L, 1, view), keys: [...m.decodeKeys(L, 1, view)]};
    }""")
    assert res == {"count": 40, "ids": [5, 6], "first": 1, "second": [3, 9, 0], "active": 32, "keys": ["dot1"]}, res
    ctx.close()

    # --- browsers without WebHID (Safari, Firefox, iPhone) get the screen-reader path instead
    ctx2 = browser.new_context()
    ctx2.add_init_script(NO_HID)
    ctx2.add_init_script(f"sessionStorage.setItem('bridge.session', JSON.stringify({{room: '{ROOM}', pid: '{bid}', token: '{btok}'}}))")
    c = ctx2.new_page()
    c.on("pageerror", lambda e: errors.append(str(e)))
    c.goto(f"{BASE}/braille?room={ROOM}&pid={bid}")
    expect(c.locator("#usb-unsupported")).to_be_visible()
    expect(c.locator("#usb-connect")).to_be_hidden()
    expect(c.locator("#reply")).to_be_visible()
    browser.close()

print("JS errors:", errors)
assert not errors, errors
print("OK: braille display over WebHID (fake HID braille device)")
