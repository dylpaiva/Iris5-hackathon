// The virtual braille board: an on-screen stand-in for a refreshable braille display.
//
// It draws exactly the cells the server sends to a physical display (raised pins, 8 dots
// per cell), and its keys send exactly the events a physical display's keys send through
// BrlAPI: 8 Perkins dot keys plus space (as chords), cursor routing keys over every cell,
// thumb keys to pan, and line keys to move between messages.
//
// Ways to press the keys:
//  * Computer keyboard, with the keyboard area focused: F D S J K L = dots 1 2 3 4 5 6,
//    A = dot 7, ; = dot 8, Space = space. Hold the keys of a cell together, release to type.
//  * Touch screen: put fingers on several keys at once, lift to type (true chords).
//  * Mouse: turn on "Sticky dots", click dots to latch them, then press "Type cell".
// Space chords (like a notetaker): Space+dot 7 or Space+B = backspace, Space+dot 8 or Space+E = send.
import { el, qs, qsa } from "/static/js/common.js";

const DOT_KEYS = { KeyF: 1, KeyD: 2, KeyS: 3, KeyJ: 4, KeyK: 5, KeyL: 6, KeyA: 7, Semicolon: 8 };
const KEY_LETTER = { 1: "F", 2: "D", 3: "S", 4: "J", 5: "K", 6: "L", 7: "A", 8: ";" };
// Pin order inside a cell's 2x4 grid, row by row: dots 1 4 / 2 5 / 3 6 / 7 8 (bit = dot - 1)
const PIN_ORDER = [1, 4, 2, 5, 3, 6, 7, 8];
const NAV_KEYS = { Backspace: "backspace", Enter: "enter", ArrowLeft: "pan_left", ArrowRight: "pan_right",
  ArrowUp: "prev_message", ArrowDown: "next_message", Home: "top" };
const PREFS = "bridge.board";

const prefs = () => { try { return JSON.parse(localStorage.getItem(PREFS) || "{}"); } catch { return {}; } };
const savePrefs = (p) => localStorage.setItem(PREFS, JSON.stringify({ ...prefs(), ...p }));
const maskOf = (ch) => (ch ? ch.codePointAt(0) - 0x2800 : 0);
const dotList = (mask) => [1, 2, 3, 4, 5, 6, 7, 8].filter((d) => mask & (1 << (d - 1)));

/** Turn a finished chord into the event a braille display would send. */
export function chordEvent(mask, space) {
  if (mask && space) {
    if (mask === 0b1000000 || mask === 0b11) return ["backspace"];      // space+7, space+b
    if (mask === 0b10000000 || mask === 0b10001) return ["enter"];      // space+8, space+e
    return null;
  }
  if (mask) return ["dots", mask];
  if (space) return ["space"];
  return null;
}

/**
 * Build a board inside `root`.
 *   sendEvent(type, value)  -> posts a display key event to the server
 *   setSize(columns)        -> resizes the virtual board on the server
 * Returns { update(stationSnapshot), focusKeys() }.
 */
export function createBoard(root, { sendEvent, setSize }) {
  const p = prefs();
  let station = null;
  let columns = 0;
  let sticky = !!p.sticky;
  let latched = 0;

  // ---------- markup ----------
  const label = el("span", { class: "board-label", id: "display-label" }, "Braille display");
  const pos = el("span", { class: "board-pos", id: "display-pos" });
  const size = el("select", { class: "field w-auto", id: "board-size", "aria-describedby": "board-size-note" });
  const sizeNote = el("span", { class: "small muted", id: "board-size-note" });
  const showPrint = el("input", { type: "checkbox", id: "board-print-toggle" });
  showPrint.checked = p.print !== false;

  const routing = el("div", { class: "routing", role: "toolbar", "aria-label": "Cursor routing keys, one above each cell" });
  const pins = el("div", { class: "pins", id: "cells", role: "img", "aria-label": "Braille display" });
  const thumb = (dir, ev, text, title) => el("button", {
    class: `thumb thumb-${dir}`, type: "button", "data-ev": ev, title, "aria-label": title,
  }, text);
  const strip = el("div", { class: "strip" }, routing, pins);
  const body = el("div", { class: "board-body" },
    thumb("left", "pan_left", "◀", "Pan left (Left arrow)"), strip, thumb("right", "pan_right", "▶", "Pan right (Right arrow)"));
  const print = el("div", { class: "board-print", id: "display-text", "aria-live": "off" });

  // Perkins deck: dot keys 7 3 2 1 | 4 5 6 8, space bar underneath (the layout of most 8-dot displays)
  const key = (dot) => el("div", { class: `pk pk-${dot}`, "data-dot": String(dot) },
    el("b", {}, String(dot)), el("span", {}, KEY_LETTER[dot]));
  const deckKeys = el("div", { class: "deck-keys", "aria-hidden": "true" },
    el("div", { class: "deck-hand" }, key(7), key(3), key(2), key(1)),
    el("div", { class: "deck-hand" }, key(4), key(5), key(6), key(8)),
    el("div", { class: "pk pk-space", "data-dot": "0" }, el("b", {}, "Space"), el("span", {}, "space bar")));
  const latchView = el("div", { class: "latch small", id: "latch", "aria-live": "polite" });
  const deck = el("div", {
    class: "deck", id: "perkins", tabindex: "0", role: "application", "aria-roledescription": "braille keyboard",
    "aria-label": "Braille keyboard. F D S J K L are dots 1 to 6, A is dot 7, semicolon is dot 8. " +
      "Press the keys of a cell together and release to type. Space types a space. Enter sends, Backspace deletes. " +
      "Arrow keys pan and move between messages.",
  }, deckKeys, latchView);
  const navBtn = (ev, text, title) => el("button", { class: "btn btn-icon", type: "button", "data-ev": ev, title }, text);
  const stickyBox = el("input", { type: "checkbox", id: "board-sticky" });
  stickyBox.checked = sticky;
  const typeCell = el("button", { class: "btn btn-secondary", type: "button", id: "board-type-cell", hidden: "" }, "Type cell");

  root.classList.add("board");
  root.replaceChildren(
    el("div", { class: "board-head" }, label, pos),
    body,
    print,
    deck,
    el("div", { class: "board-controls" },
      navBtn("prev_message", "↑ Previous message", "Previous message (Up arrow)"),
      navBtn("next_message", "↓ Next message", "Next message (Down arrow)"),
      navBtn("top", "Newest", "Jump to the newest message (Home)"),
      el("span", { class: "spacer" }),
      el("label", { class: "check small" }, stickyBox, " Sticky dots (for a mouse)"),
      typeCell),
    el("div", { class: "board-settings small" },
      el("label", { for: "board-size" }, "Board size "), size, sizeNote,
      el("label", { class: "check" }, showPrint, " Show print under the cells")),
  );
  root.classList.toggle("no-print", !showPrint.checked);

  // ---------- cells ----------
  function build(n) {
    columns = n;
    pins.style.setProperty("--cols", n);
    routing.style.setProperty("--cols", n);
    pins.replaceChildren(...Array.from({ length: n }, () =>
      el("span", { class: "cell" }, ...PIN_ORDER.map((d) => el("i", { class: `pin d${d}` })))));
    routing.replaceChildren(...Array.from({ length: n }, (_, i) => el("button", {
      class: "rk", type: "button", tabindex: i === 0 ? "0" : "-1", "data-cell": String(i),
      "aria-label": `Routing key ${i + 1}`, title: `Routing key ${i + 1}: move the cursor here`,
    })));
  }

  function paint() {
    const s = station;
    const cells = [...(s.window || "")];
    if (cells.length !== columns) build(Math.max(cells.length, s.columns || 40));
    const cursorAt = s.mode === "compose" ? s.compose_cursor - s.compose_start : -1;
    qsa(".cell", pins).forEach((c, i) => {
      const mask = maskOf(cells[i]);
      qsa(".pin", c).forEach((pin) => {
        const d = Number(pin.classList[1].slice(1));
        pin.classList.toggle("up", !!(mask & (1 << (d - 1))));
      });
      c.classList.toggle("cur", i === cursorAt);
      c.title = mask ? `Cell ${i + 1}: dots ${dotList(mask).join(" ")}` : `Cell ${i + 1}: blank`;
    });
    pins.setAttribute("aria-label", `Braille display: ${s.window_text || "blank"}`);
    print.textContent = s.mode === "compose" ? (s.compose_text ? `Writing: ${s.compose_text}` : "Writing…") : (s.window_text || "");
  }

  function update(s) {
    station = s;
    const hwConnected = !!s.hardware_connected || !!s.web_device;
    if (!size.options.length) {
      size.replaceChildren(...s.board_sizes.map((n) => el("option", { value: String(n) }, `${n} cells`)));
    }
    size.value = String(s.board_columns);
    size.disabled = hwConnected;
    sizeNote.textContent = hwConnected ? "Set by the connected display." : "";
    root.classList.toggle("composing", s.mode === "compose");
    paint();
  }

  // ---------- input: chords ----------
  const held = new Map();   // id (key code or pointer) -> dot (0 = space)
  let chord = 0;
  let chordSpace = false;

  function lightKeys() {
    const down = new Set(held.values());
    qsa(".pk", deckKeys).forEach((k) => {
      const d = Number(k.dataset.dot);
      k.classList.toggle("down", down.has(d));
      k.classList.toggle("latched", d > 0 && !!(latched & (1 << (d - 1))));
    });
    latchView.textContent = sticky && latched ? `Latched: dots ${dotList(latched).join(" ")}. Press Type cell.` : "";
    typeCell.hidden = !sticky;
    typeCell.disabled = !latched;
  }
  function press(id, dot) {
    if (held.has(id)) return;
    held.set(id, dot);
    if (dot === 0) chordSpace = true; else chord |= 1 << (dot - 1);
    lightKeys();
  }
  function release(id) {
    if (!held.delete(id)) return;
    lightKeys();
    if (held.size) return;                       // wait until every key of the chord is up
    const ev = chordEvent(chord, chordSpace);
    chord = 0; chordSpace = false;
    if (ev) sendEvent(...ev);
  }
  function resetChord() { held.clear(); chord = 0; chordSpace = false; lightKeys(); }

  deck.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.code in DOT_KEYS || e.code === "Space") {
      e.preventDefault();
      if (!e.repeat) press(e.code, e.code === "Space" ? 0 : DOT_KEYS[e.code]);
      return;
    }
    if (NAV_KEYS[e.key]) { e.preventDefault(); sendEvent(NAV_KEYS[e.key]); }
  });
  deck.addEventListener("keyup", (e) => {
    if (!(e.code in DOT_KEYS || e.code === "Space")) return;
    e.preventDefault();
    release(e.code);
  });
  deck.addEventListener("blur", resetChord);

  // touch / pen / mouse on the on-screen keys: each pointer is one finger of the chord
  deckKeys.addEventListener("pointerdown", (e) => {
    const k = e.target.closest(".pk");
    if (!k) return;
    e.preventDefault();
    deck.focus({ preventScroll: true });
    const dot = Number(k.dataset.dot);
    if (sticky && dot > 0) { latched ^= 1 << (dot - 1); lightKeys(); return; }
    if (sticky && dot === 0) {                    // space with latched dots = space chord
      const ev = chordEvent(latched, true);
      latched = 0; lightKeys();
      if (ev) sendEvent(...ev);
      return;
    }
    try { k.setPointerCapture(e.pointerId); } catch { /* pointer already gone */ }
    press(`p${e.pointerId}`, dot);
  });
  const lift = (e) => release(`p${e.pointerId}`);
  deckKeys.addEventListener("pointerup", lift);
  deckKeys.addEventListener("pointercancel", lift);

  stickyBox.addEventListener("change", () => { sticky = stickyBox.checked; latched = 0; savePrefs({ sticky }); lightKeys(); });
  typeCell.addEventListener("click", () => {
    const ev = chordEvent(latched, false);
    latched = 0; lightKeys();
    if (ev) sendEvent(...ev);
  });

  // A mouse or touch press on a board button hands the typing focus straight back to the
  // braille keys, so the next chord types instead of silently going nowhere. Keyboard
  // presses (detail 0) leave focus where it is.
  function backToKeys(e) { if (e.detail > 0) deck.focus({ preventScroll: true }); }

  // ---------- routing keys (roving tabindex: one tab stop, arrows move along) ----------
  routing.addEventListener("click", (e) => {
    const b = e.target.closest(".rk");
    if (b) sendEvent("route", Number(b.dataset.cell));
    backToKeys(e);
  });
  routing.addEventListener("keydown", (e) => {
    const b = e.target.closest(".rk");
    if (!b) return;
    const all = qsa(".rk", routing);
    const i = Number(b.dataset.cell);
    const to = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: all.length - 1 }[e.key];
    if (to === undefined) return;
    e.preventDefault();
    const next = all[Math.max(0, Math.min(all.length - 1, to))];
    all.forEach((x) => x.setAttribute("tabindex", "-1"));
    next.setAttribute("tabindex", "0");
    next.focus();
  });

  qsa("[data-ev]", root).forEach((b) => b.addEventListener("click", (e) => { sendEvent(b.dataset.ev); backToKeys(e); }));
  size.addEventListener("change", () => setSize(Number(size.value)));
  showPrint.addEventListener("change", () => {
    root.classList.toggle("no-print", !showPrint.checked);
    savePrefs({ print: showPrint.checked });
  });
  lightKeys();

  return { update, focusKeys: () => deck.focus() };
}
