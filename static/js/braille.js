// Braille participant screen: display mirror/simulator, Perkins input, device status.
import {
  api, qs, qsa, el, pill, params, connectSocket, announce, speak, brailleStatus, renderCells, fmtTime, LOGO,
} from "/static/js/common.js";
import { renderConversation } from "/static/js/conversation.js";

qs("#brand").insertAdjacentHTML("afterbegin", LOGO);
const { room: roomId, pid } = params();
if (!pid) location.href = "/";

let me, room, station;

async function join() {
  const saved = JSON.parse(localStorage.getItem("bridge.profile") || "{}");
  const res = await api(`/api/rooms/${roomId}/join`, { method: "POST", json: { participant_id: pid, name: saved.name || "", role: "braille" } });
  if (res.participant.id !== pid) history.replaceState(null, "", `/braille?room=${roomId}&pid=${res.participant.id}`);
  me = res.participant;
  room = res.room;
  station = res.station;
  qs("#who").textContent = `${me.name} · braille`;
  qs("#speak").checked = me.outputs.includes("speech");
  const sel = qs("#table");
  sel.replaceChildren(...station.tables.map((t) => el("option", { value: t.id }, t.label)));
  renderAll();
}
await join();

connectSocket(roomId, me.id, onEvent, (s) => {
  qs("#conn-pill").replaceChildren(s === "open" ? pill("ok", "Live") : pill("bad", "Reconnecting…"));
});

function onEvent(evt) {
  if (evt.type === "room") { room = evt.room; renderConvo(); }
  if (evt.type === "message") {
    const i = room.messages.findIndex((m) => m.id === evt.message.id);
    if (i >= 0) room.messages[i] = evt.message; else room.messages.push(evt.message);
    renderConvo();
    const m = evt.message;
    if (m.author_id !== me.id) {
      qs("#latest").textContent = `${m.author_name}: ${m.text}`;
      qs("#latest-meta").textContent = fmtTime(m.created_at);
      if (qs("#speak").checked) speak(`${m.author_name} says ${m.text}`);
    } else {
      announce("Reply sent.");
    }
  }
  if (evt.type === "braille") { station = evt.station; renderStation(); }
}

function renderAll() { renderConvo(); renderStation(); }

function renderConvo() {
  renderConversation(qs("#convo"), room, me.id);
  const last = [...room.messages].reverse().find((m) => m.author_id !== me.id);
  if (last) {
    qs("#latest").textContent = `${last.author_name}: ${last.text}`;
    qs("#latest-meta").textContent = fmtTime(last.created_at);
  } else if (!room.messages.length) {
    qs("#latest").textContent = "No messages yet.";
    qs("#latest-meta").textContent = "";
  }
}

function renderStation() {
  const s = station;
  const bs = brailleStatus(s);
  qs("#hw-pill").replaceChildren(pill(bs.kind, bs.detail && bs.hw ? `${bs.text} · ${bs.detail}` : bs.text));
  const sim = !bs.hw;
  qs("#sim-banner").hidden = !sim;
  qs("#shell").classList.toggle("sim", sim);
  qs("#display-kind").replaceChildren(sim ? pill("sim", "Simulated") : pill("ok", "Mirroring hardware"));
  qs("#display-label").textContent = sim ? `Simulated ${s.columns}-cell display` : `Mirror of ${bs.hw.label} · ${s.columns} cells`;
  qs("#display-pos").textContent = s.mode === "compose" ? "Writing reply" + (s.unread ? " · new message waiting" : "")
    : s.count ? `Message ${s.index} of ${s.count} · page ${s.page} of ${s.pages}` : "Idle";
  renderCells(qs("#cells"), s.window, { columns: s.columns });
  qs("#display-text").textContent = s.window_text || "";
  qs("#dots-readout").textContent = s.window_dots ? `Dots: ${s.window_dots}` : "";
  qs("#table").value = s.table;

  // compose
  renderCells(qs("#compose-cells"), s.compose_cells || "", { columns: Math.max(12, [...(s.compose_cells || "")].length) });
  qs("#compose-text").textContent = s.compose_cells ? `Reads as: ${s.compose_text || "(not a complete word yet)"}` : "Nothing typed yet.";
  qs("#send-braille").disabled = !s.compose_cells;
  qs("#discard-braille").disabled = !s.compose_cells;

  // devices
  qs("#devices").replaceChildren(...s.devices.map((d) => {
    const kind = d.kind === "simulator" ? "sim" : d.connected ? "ok" : "idle";
    const word = d.kind === "simulator" ? "Simulator" : d.connected ? "Connected" : "Not connected";
    return el("li", { class: "device" },
      el("div", { class: "top" }, el("span", { class: "name" }, d.label), pill(kind, word)),
      el("div", { class: "detail" },
        [d.driver && `Driver: ${d.driver}`, d.model && `Model: ${d.model}`, d.columns ? `${d.columns}×${d.rows} cells` : null,
         d.can_input ? "Braille keys: yes" : null].filter(Boolean).join(" · ")),
      d.detail ? el("div", { class: "detail" }, d.detail) : null);
  }));
  const eng = s.translator;
  qs("#engine").replaceChildren(
    el("dt", {}, "Translator"), el("dd", {}, `${eng.engine} ${eng.version}${eng.limited ? " (limited fallback)" : ""}`),
    el("dt", {}, "Braille code"), el("dd", {}, (s.tables.find((t) => t.id === s.table) || {}).label || s.table),
    el("dt", {}, "Last key"), el("dd", {}, s.last_event ? `${s.last_event.type}${s.last_event.value != null ? ` ${s.last_event.value}` : ""} from ${s.last_event.source}` : "—"),
  );
}

// ---------- display controls ----------
const sendEvent = (type, value) => api("/api/braille/input", { method: "POST", json: { type, value } }).then((snap) => { station = snap; renderStation(); });
qsa("[data-ev]").forEach((b) => b.addEventListener("click", () => sendEvent(b.dataset.ev)));
qs("#table").addEventListener("change", (e) => api("/api/braille/table", { method: "POST", json: { table: e.target.value } }));
qs("#send-braille").addEventListener("click", () => sendEvent("enter"));
qs("#discard-braille").addEventListener("click", () => api("/api/braille/mode", { method: "POST", json: { mode: "discard" } }));

// ---------- Perkins keyboard emulation ----------
const DOT_KEYS = { KeyF: 1, KeyD: 2, KeyS: 3, KeyJ: 4, KeyK: 5, KeyL: 6, KeyA: 7, Semicolon: 8 };
const perkins = qs("#perkins");
const down = new Set();
let chord = 0;
let spaceInChord = false;

const light = () => qsa(".pk", perkins).forEach((k) => {
  const d = Number(k.dataset.dot);
  k.classList.toggle("down", d === 0 ? down.has("Space") : [...down].some((c) => DOT_KEYS[c] === d));
});

perkins.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.code in DOT_KEYS || e.code === "Space") {
    e.preventDefault();
    if (e.repeat) return;
    down.add(e.code);
    if (e.code === "Space") spaceInChord = true; else chord |= 1 << (DOT_KEYS[e.code] - 1);
    light();
    return;
  }
  const map = { Backspace: "backspace", Enter: "enter", ArrowLeft: "pan_left", ArrowRight: "pan_right", ArrowUp: "prev_message", ArrowDown: "next_message", Home: "top" };
  if (map[e.key]) { e.preventDefault(); sendEvent(map[e.key]); }
});
perkins.addEventListener("keyup", (e) => {
  if (!(e.code in DOT_KEYS || e.code === "Space")) return;
  e.preventDefault();
  down.delete(e.code);
  light();
  if (down.size) return;               // wait until every key of the chord is released
  const c = chord, sp = spaceInChord;
  chord = 0; spaceInChord = false;
  if (c && sp) {                        // space + dots chords (like a notetaker)
    if (c === 0b1000000 || c === 0b11) return sendEvent("backspace"); // space+7, space+b
    if (c === 0b10000000 || c === 0b10001) return sendEvent("enter"); // space+8, space+e
    return;
  }
  if (c) return sendEvent("dots", c);
  if (sp) return sendEvent("space");
});
perkins.addEventListener("blur", () => { down.clear(); chord = 0; spaceInChord = false; light(); });

// ---------- screen-reader reply ----------
qs("#reply-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = qs("#reply").value.trim();
  if (!text) return;
  await api("/api/braille/reply-text", { method: "POST", json: { text } });
  qs("#reply").value = "";
});
qs("#reply").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); qs("#reply-form").requestSubmit(); } });
