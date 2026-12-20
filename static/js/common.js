// Shared helpers for BRIDGE pages. Plain ES modules, no build step.

export const qs = (sel, el = document) => el.querySelector(sel);
export const qsa = (sel, el = document) => [...el.querySelectorAll(sel)];

export function params() {
  const p = new URLSearchParams(location.search);
  return { room: (p.get("room") || "demo").toLowerCase(), pid: p.get("pid") || "" };
}

// The participant token proves who we are to the server. It lives in sessionStorage
// (this tab only) and is never put in a URL.
export function session() {
  try { return JSON.parse(sessionStorage.getItem("bridge.session") || "{}"); } catch { return {}; }
}
export function saveSession(room, participant, token) {
  sessionStorage.setItem("bridge.session", JSON.stringify({ room, pid: participant.id, token }));
}

export async function api(path, { method = "GET", json, form } = {}) {
  const opts = { method, headers: {} };
  const { token } = session();
  if (token) opts.headers["X-Bridge-Token"] = token;
  if (json !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(json);
  } else if (form) {
    opts.body = form;
  }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch { /* non-JSON */ }
  if (!res.ok) {
    const detail = data && (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail));
    const err = new Error(detail || `${res.status} ${res.statusText}`);
    err.status = res.status;
    throw err;
  }
  return data;
}

/** WebSocket with automatic reconnect. onEvent(evt) gets every server message. */
export function connectSocket(room, onEvent, onState) {
  let ws, timer, closed = false, tries = 0;
  const open = () => {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(`${proto}://${location.host}/ws/${encodeURIComponent(room)}?token=${encodeURIComponent(session().token || "")}`);
    ws.onopen = () => { tries = 0; onState && onState("open"); };
    ws.onmessage = (e) => { try { onEvent(JSON.parse(e.data)); } catch (err) { console.error(err); } };
    ws.onclose = (e) => {
      if (e.code === 4401) { closed = true; onState && onState("expired"); return; }
      onState && onState("closed");
      if (!closed) timer = setTimeout(open, Math.min(5000, 500 * 2 ** tries++));
    };
  };
  open();
  return {
    send: (obj) => ws && ws.readyState === 1 && ws.send(JSON.stringify(obj)),
    close: () => { closed = true; clearTimeout(timer); ws && ws.close(); },
  };
}

export function fmtTime(ts) {
  return new Date(ts * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

export function el(tag, attrs = {}, ...children) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    n.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return n;
}

export function pill(kind, text) {
  return el("span", { class: `pill ${kind}` }, text);
}

/** Polite announcements for screen readers (separate from the visible UI). */
export function announce(text, assertive = false) {
  const id = assertive ? "sr-assertive" : "sr-polite";
  let region = document.getElementById(id);
  if (!region) {
    region = el("div", { id, class: "visually-hidden", "aria-live": assertive ? "assertive" : "polite", "aria-atomic": "true" });
    document.body.append(region);
  }
  region.textContent = "";
  setTimeout(() => { region.textContent = text; }, 50);
}

export function speak(text) {
  if (!("speechSynthesis" in window) || !text) return;
  const u = new SpeechSynthesisUtterance(text);
  u.rate = 1;
  speechSynthesis.cancel();
  speechSynthesis.speak(u);
}

export const SOURCE_LABEL = { asl_video: "Signed (ASL)", braille_keys: "Braille keyboard", typed_text: "Typed" };

/** Summarise braille hardware state for a status pill. Accepts a station snapshot or a device list. */
export function brailleStatus(station) {
  if (!station) return { kind: "idle", text: "Braille: unknown", detail: "" };
  const devs = Array.isArray(station) ? station : station.devices || [];
  const hw = devs.find((d) => d.kind !== "simulator" && d.connected);
  if (hw) {
    const size = hw.columns ? ` · ${hw.columns} cells` : "";
    if (hw.extra && hw.extra.virtual) return { kind: "sim", text: "BRLTTY virtual display", detail: `${hw.label}${size}`, hw };
    return { kind: "ok", text: `Braille display connected`, detail: `${hw.label}${size}`, hw };
  }
  return { kind: "sim", text: "Braille: simulator only", detail: "No physical display connected" };
}

export function signspeakPill(cfg) {
  if (cfg.signspeak_mode === "live") return pill("ok", `Sign-Speak live · ${cfg.signspeak_model}`);
  return pill("warn", "Sign-Speak MOCK mode");
}

export function renderCells(container, cells, { columns, cursorChar = "\u28C0" } = {}) {
  // Draw an 8-dot cell grid per character. Dot order in the grid (row-major, 2 cols):
  // 1 4 / 2 5 / 3 6 / 7 8
  const order = [0, 3, 1, 4, 2, 5, 6, 7];
  const chars = [...(cells || "")];
  const n = columns || chars.length;
  const frag = document.createDocumentFragment();
  for (let i = 0; i < n; i++) {
    const ch = chars[i] || "\u2800";
    const mask = ch.codePointAt(0) - 0x2800;
    const cell = el("span", { class: "cell" + (ch === cursorChar && i === chars.lastIndexOf(cursorChar) ? " cursor" : "") });
    for (const bit of order) cell.append(el("i", { class: mask & (1 << bit) ? "on" : "" }));
    frag.append(cell);
  }
  container.replaceChildren(frag);
}

export const LOGO = `<svg class="brand-mark" viewBox="0 0 32 32" aria-hidden="true">
  <rect x="1" y="1" width="30" height="30" rx="8" fill="currentColor" opacity=".08"/>
  <path d="M5 21c4-8 18-8 22 0" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/>
  <circle cx="11" cy="10" r="2.2" fill="currentColor"/><circle cx="16" cy="10" r="2.2" fill="currentColor"/>
  <circle cx="21" cy="10" r="2.2" fill="currentColor" opacity=".35"/>
  <path d="M5 21v5M27 21v5" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/>
</svg>`;
