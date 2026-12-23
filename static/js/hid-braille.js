// Drive a refreshable braille display straight from the web page, over USB or Bluetooth,
// using WebHID and the standard HID braille usage page (0x41, USB-IF HUTRR78, 2018).
//
// Why this works without an install: displays that speak "HID braille" describe their own
// layout (number of cells, which bits are dot keys, routing keys, pan keys) in their HID
// report descriptor. The browser hands that description to us, so one small parser covers
// every compliant model. No vendor protocol is reverse-engineered.
//
// Limits, said plainly in the UI too:
//  * Chrome and Edge only (WebHID). Not Safari, iPhone or Firefox.
//  * Only displays in HID braille mode. Many newer models support it, some behind a setting.
//  * Turn the screen reader's own braille output off while BRIDGE drives the display,
//    otherwise both write cells and they fight.

export const PAGE = 0x41;
const U = (id) => (PAGE << 16) | id;
export const USAGE = {
  // HUT and NVDA's hidBrailleStandard driver: 0x03 is an 8-dot cell, 0x04 a 6-dot cell. Some
  // published example descriptors label 8-bit cells 0x04, so both are accepted and the field's
  // logical maximum decides whether dots 7 and 8 exist.
  display: U(0x01), row: U(0x02), cellA: U(0x03), cellB: U(0x04), cellCount: U(0x05),
  router: U(0x100), rowRouter: U(0x101),
  dot1: U(0x201), dot8: U(0x208), space: U(0x209), leftSpace: U(0x20a), rightSpace: U(0x20b),
  joyCenter: U(0x210), joyUp: U(0x211), joyDown: U(0x212), joyLeft: U(0x213), joyRight: U(0x214),
  padCenter: U(0x215), padUp: U(0x216), padDown: U(0x217), padLeft: U(0x218), padRight: U(0x219),
  panLeft: U(0x21a), panRight: U(0x21b), rockerUp: U(0x21c), rockerDown: U(0x21d), rockerPress: U(0x21e),
};

// Navigation keys -> the same events a display's keys produce through BRLTTY
const COMMANDS = new Map([
  [USAGE.panLeft, "pan_left"], [USAGE.panRight, "pan_right"],
  [USAGE.rockerUp, "prev_message"], [USAGE.rockerDown, "next_message"], [USAGE.rockerPress, "top"],
  [USAGE.joyUp, "prev_message"], [USAGE.joyDown, "next_message"], [USAGE.joyLeft, "pan_left"], [USAGE.joyRight, "pan_right"], [USAGE.joyCenter, "top"],
  [USAGE.padUp, "prev_message"], [USAGE.padDown, "next_message"], [USAGE.padLeft, "pan_left"], [USAGE.padRight, "pan_right"], [USAGE.padCenter, "top"],
]);

export function webHidAvailable() {
  return typeof navigator !== "undefined" && "hid" in navigator && window.isSecureContext;
}

// ---------- descriptor parsing ----------

function reportsOf(collection, kind) {
  // Chrome lists a top-level collection's report items on that collection; fall back to children.
  if (collection[kind] && collection[kind].length) return collection[kind];
  return (collection.children || []).flatMap((c) => reportsOf(c, kind));
}

function usageAt(item, i) {
  if (item.isRange) return item.usageMinimum + i;
  const u = item.usages || [];
  return u.length ? u[Math.min(i, u.length - 1)] : 0;
}

/** Turn a HIDDevice's collections into a layout: where the cells go and what each input bit means. */
export function parseLayout(device) {
  const top = (device.collections || []).filter((c) => c.usagePage === PAGE);
  if (!top.length) return null;
  const cellFields = [];    // one row can be split over several fields or reports (NVDA does the same)
  const reportBits = new Map();
  const inputs = new Map();   // reportId -> [{usage, routeIndex, bit, size, isArray, item}]
  for (const col of top) {
    for (const rep of reportsOf(col, "outputReports")) {
      let bit = 0;
      for (const item of rep.items) {
        const u = usageAt(item, 0);
        if ((u === USAGE.cellA || u === USAGE.cellB) && item.reportSize >= 6 && item.reportCount > 0) {
          const max = item.logicalMaximum ?? 255;
          cellFields.push({ reportId: rep.reportId, bit, size: item.reportSize, count: item.reportCount, sixDot: max > 0 && max <= 63 });
        }
        bit += item.reportSize * item.reportCount;
      }
      reportBits.set(rep.reportId, Math.max(reportBits.get(rep.reportId) || 0, bit));
    }
    for (const rep of reportsOf(col, "inputReports")) {
      const fields = inputs.get(rep.reportId) || [];
      let bit = fields.length ? fields[fields.length - 1].end : 0;
      let routeIndex = fields.filter((f) => f.usage === USAGE.router || f.usage === USAGE.rowRouter).length;
      for (const item of rep.items) {
        for (let i = 0; i < item.reportCount; i++) {
          const usage = item.isArray ? 0 : usageAt(item, i);
          const f = { usage, bit, size: item.reportSize, isArray: !!item.isArray, item, end: bit + item.reportSize };
          if (!item.isConstant) {
            if (usage === USAGE.cellCount) f.cellCount = true;   // the display says how many cells are in use now
            else if (usage === USAGE.router || usage === USAGE.rowRouter) f.routeIndex = routeIndex++;
            fields.push(f);
          }
          bit += item.reportSize;
        }
      }
      if (fields.length) fields[fields.length - 1].end = Math.max(fields[fields.length - 1].end, bit);
      inputs.set(rep.reportId, fields);
    }
  }
  let cells = null;
  if (cellFields.length) {
    for (const f of cellFields) f.reportBits = reportBits.get(f.reportId);
    const first = cellFields[0];
    cells = { ...first, count: cellFields.reduce((n, f) => n + f.count, 0), fields: cellFields, sixDot: cellFields.every((f) => f.sixDot) };
  }
  return { cells, inputs, routerCount: [...inputs.values()].flat().filter((f) => f.routeIndex !== undefined).length };
}

/** Cells in use, when the display reports it (some reserve status cells). 0 if not reported. */
export function activeCells(layout, reportId, view) {
  const f = (layout.inputs.get(reportId) || []).find((x) => x.cellCount);
  return f ? readBits(view, f.bit, f.size) : 0;
}

function readBits(view, bit, size) {
  let v = 0;
  for (let i = 0; i < size; i++) {
    const b = bit + i;
    const byte = b >> 3;
    if (byte >= view.byteLength) break;
    if (view.getUint8(byte) & (1 << (b & 7))) v |= 1 << i;
  }
  return v >>> 0;
}

function writeBits(buf, bit, size, value) {
  for (let i = 0; i < size; i++) {
    const b = bit + i;
    if (value & (1 << i)) buf[b >> 3] |= 1 << (b & 7);
  }
}

/** Build the output reports for one line of cells (Unicode braille string or masks). Cells
 *  fill the display's cell fields in order, report by report, padded with blanks. */
export function encodeReports(layout, cells) {
  const masks = typeof cells === "string" ? [...cells].map((ch) => ch.codePointAt(0) - 0x2800) : cells;
  const fields = layout.cells.fields || [layout.cells];
  const out = new Map();     // reportId -> buffer, in the order first seen
  let at = 0;
  for (const f of fields) {
    if (!out.has(f.reportId)) out.set(f.reportId, new Uint8Array(Math.ceil((f.reportBits ?? f.bit + f.size * f.count) / 8)));
    const buf = out.get(f.reportId);
    for (let i = 0; i < f.count; i++, at++) {
      let m = masks[at] || 0;
      if (f.sixDot) m &= 0x3f;
      writeBits(buf, f.bit + i * f.size, f.size, m);
    }
  }
  return [...out].map(([reportId, data]) => ({ reportId, data }));
}

/** The first output report (enough for the usual one-report display). */
export function encodeCells(layout, cells) { return encodeReports(layout, cells)[0]; }

/** Which keys are down in an input report: a Set of "dot1".."dot8", "space", "route:N", or command names. */
export function decodeKeys(layout, reportId, view) {
  const down = new Set();
  for (const f of layout.inputs.get(reportId) || []) {
    if (f.cellCount) continue;
    const v = readBits(view, f.bit, f.size);
    if (!v) continue;
    let usage = f.usage;
    if (f.isArray) {
      const it = f.item;
      const idx = v - (it.logicalMinimum || 0);
      usage = it.isRange ? it.usageMinimum + idx : (it.usages || [])[idx];
      if (usage === undefined) continue;
    }
    if (usage >= USAGE.dot1 && usage <= USAGE.dot8) down.add(`dot${usage - USAGE.dot1 + 1}`);
    else if (usage === USAGE.space || usage === USAGE.leftSpace || usage === USAGE.rightSpace) down.add("space");
    else if (f.routeIndex !== undefined) down.add(`route:${f.routeIndex}`);
    else if (COMMANDS.has(usage)) down.add(COMMANDS.get(usage));
    else down.add(`other:${usage.toString(16)}`);
  }
  return down;
}

/**
 * Turns key states into BRIDGE events, like a display driver would:
 * dot and space keys form a chord that's typed when they're all released; dot 7 alone is
 * backspace, dot 8 alone sends, space+dot 7 / space+dot 8 too; routing and navigation keys
 * fire when pressed.
 */
export class ChordReader {
  constructor(emit) { this.emit = emit; this.prev = new Set(); this.mask = 0; this.space = false; }

  update(down) {
    for (const k of down) {
      if (this.prev.has(k)) continue;
      if (k.startsWith("dot")) this.mask |= 1 << (Number(k.slice(3)) - 1);
      else if (k === "space") this.space = true;
      else if (k.startsWith("route:")) this.emit("route", Number(k.slice(6)));
      else if (!k.startsWith("other:")) this.emit(k);
    }
    const chordKeysDown = [...down].some((k) => k.startsWith("dot") || k === "space");
    if (!chordKeysDown && (this.mask || this.space)) {
      const m = this.mask, sp = this.space;
      this.mask = 0; this.space = false;
      if (sp && !m) this.emit("space");
      else if (sp) {
        if (m === 0x40 || m === 0x03) this.emit("backspace");
        else if (m === 0x80 || m === 0x11) this.emit("enter");
      } else if (m === 0x40) this.emit("backspace");
      else if (m === 0x80) this.emit("enter");
      else this.emit("dots", m);
    }
    this.prev = down;
  }
}

/** One display connected to this page. */
export class HidBrailleDisplay {
  constructor({ onEvent, onChange }) {
    this.onEvent = onEvent;
    this.onChange = onChange || (() => {});
    this.device = null;
    this.layout = null;
    this.lastWritten = null;
    this.chords = new ChordReader((type, value) => this.onEvent(type, value));
    this._onReport = (e) => {
      if (!this.layout) return;
      const n = activeCells(this.layout, e.reportId, e.data);
      if (n && n !== this.active) { this.active = n; this.lastWritten = null; this.onChange(); }
      this.chords.update(decodeKeys(this.layout, e.reportId, e.data));
    };
    if (webHidAvailable()) {
      navigator.hid.addEventListener("disconnect", (e) => {
        if (e.device === this.device) this._drop("Display unplugged.");
      });
    }
  }

  get connected() { return !!this.device; }
  get columns() { return Math.min(this.active || Infinity, this.layout?.cells?.count || 0); }
  get label() { return this.device ? (this.device.productName || "Braille display").trim() : ""; }

  /** Ask the user to pick a display (needs a click). */
  async choose() {
    const [device] = await navigator.hid.requestDevice({ filters: [{ usagePage: PAGE }] });
    if (!device) return false;
    await this.use(device);
    return true;
  }

  /** Reopen a display the user already allowed on an earlier visit (no prompt). */
  async reconnect() {
    if (!webHidAvailable()) return false;
    const known = (await navigator.hid.getDevices()).filter((d) => (d.collections || []).some((c) => c.usagePage === PAGE));
    if (!known.length) return false;
    await this.use(known[0]);
    return true;
  }

  async use(device) {
    const layout = parseLayout(device);
    if (!layout || !layout.cells) {
      throw new Error("That device doesn't describe any braille cells. Check that the display is in HID braille mode.");
    }
    if (!device.opened) {
      try {
        await device.open();
      } catch (err) {
        throw new Error(`Couldn't open the display (${err.message}). Another program may be using it: close it or turn off its braille output, then try again.`);
      }
    }
    if (this.device && this.device !== device) await this.disconnect();
    this.device = device;
    this.layout = layout;
    this.active = 0;
    this.lastWritten = null;
    device.addEventListener("inputreport", this._onReport);
    this.onChange();
  }

  async write(cells) {
    if (!this.device || !this.layout) return;
    const line = [...(cells || "")].slice(0, this.columns).join("");
    if (line === this.lastWritten) return;
    try {
      for (const { reportId, data } of encodeReports(this.layout, line)) await this.device.sendReport(reportId, data);
      this.lastWritten = line;
    } catch (err) {
      this._drop(`Lost the display (${err.message}).`);
    }
  }

  async disconnect() {
    const d = this.device;
    if (!d) return;
    try { await this.write(""); } catch { /* best effort: blank the pins */ }
    d.removeEventListener("inputreport", this._onReport);
    try { await d.close(); } catch { /* already gone */ }
    this._drop("");
  }

  _drop(reason) {
    if (this.device) this.device.removeEventListener("inputreport", this._onReport);
    this.device = null;
    this.layout = null;
    this.lastWritten = null;
    this.onChange(reason);
  }
}
