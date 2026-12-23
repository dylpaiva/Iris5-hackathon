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
  if (!Array.isArray(station) && station.web_device) {
    const w = station.web_device;
    return { kind: "ok", text: "Braille display connected", detail: `${w.label}, ${w.columns} cells, in this browser`, hw: { label: w.label, extra: {}, web: true } };
  }
  const devs = Array.isArray(station) ? station : station.devices || [];
  const hw = devs.find((d) => d.kind !== "simulator" && d.connected);
  if (hw) {
    const size = hw.columns ? `, ${hw.columns} cells` : "";
    if (hw.extra && hw.extra.virtual) return { kind: "sim", text: "BRLTTY virtual display", detail: `${hw.label}${size}`, hw };
    return { kind: "ok", text: `Braille display connected`, detail: `${hw.label}${size}`, hw };
  }
  return { kind: "sim", text: "Braille: your screen reader or the virtual board", detail: "No display plugged into this server" };
}

export function signspeakPill(cfg) {
  if (cfg.signspeak_mode === "live") return pill("ok", `Sign-Speak IRIS 5 live (${cfg.signspeak_model})`);
  return pill("warn", "Mock translations: no Sign-Speak key set");
}

// The mark: braille letter B (dots 1 and 2) on a navy tile, over a red band, the stripe a
// DeafBlind person's white cane carries.
export const LOGO = `<svg class="brand-mark" viewBox="0 0 32 32" aria-hidden="true">
  <rect width="32" height="32" rx="7" class="m-bg"/>
  <path d="M0 24h32v1a7 7 0 0 1-7 7H7a7 7 0 0 1-7-7z" class="m-cane"/>
  <circle cx="12" cy="8" r="3" class="m-dot"/><circle cx="12" cy="16.5" r="3" class="m-dot"/>
  <circle cx="20.5" cy="8" r="1.4" class="m-dot" opacity=".35"/><circle cx="20.5" cy="16.5" r="1.4" class="m-dot" opacity=".35"/>
</svg>`;

/** Draw Unicode braille as raised dots, the way a tactile sign shows braille under print.
 *  Purely visual (aria-hidden): screen readers get the print text, and braille readers get
 *  real braille on their display. Words wrap at blank cells. */
export function tactile(cells, { size = "" } = {}) {
  const root = el("span", { class: `tactile ${size}`.trim(), "aria-hidden": "true" });
  const eight = [...(cells || "")].some((ch) => (ch.codePointAt(0) - 0x2800) & 0xc0);
  let word = el("span", { class: "tw" });
  for (const ch of cells || "") {
    const mask = ch.codePointAt(0) - 0x2800;
    if (mask < 0 || mask > 255) continue;
    if (mask === 0) { if (word.childNodes.length) root.append(word); word = el("span", { class: "tw" }); continue; }
    const c = el("span", { class: eight ? "tc eight" : "tc" });
    for (const d of eight ? [1, 4, 2, 5, 3, 6, 7, 8] : [1, 4, 2, 5, 3, 6]) c.append(el("i", { class: mask & (1 << (d - 1)) ? "on" : "" }));
    word.append(c);
  }
  if (word.childNodes.length) root.append(word);
  return root;
}
