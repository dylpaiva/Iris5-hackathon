// Braille participant screen: the virtual braille board (or a mirror of the physical display),
// reply status, device status, conversation.
import {
  api, qs, el, pill, params, connectSocket, announce, speak, brailleStatus, fmtTime, tactile, LOGO,
} from "/static/js/common.js";
import { renderConversation, setupPrivacy, setupLeave, rejoin } from "/static/js/conversation.js";
import { createBoard } from "/static/js/board.js";
import { HidBrailleDisplay, webHidAvailable } from "/static/js/hid-braille.js";

qs("#brand").insertAdjacentHTML("afterbegin", LOGO);
const { room: roomId, pid } = params();
if (!pid) location.replace("/");

let me, room, station;
let renderPrivacy = null;
let lastNotice = "";

const status = (t) => { qs("#compose-status").textContent = t; };
async function sendEvent(type, value) {
  try {
    station = await api("/api/braille/input", { method: "POST", json: { type, value } });
    renderStation();
    status("");
  } catch (err) {
    status(`Couldn't use that key: ${err.message}`);
  }
}
async function setSize(columns) {
  try {
    station = await api("/api/braille/board", { method: "POST", json: { columns } });
    renderStation();
    announce(`Board is now ${columns} cells.`);
  } catch (err) {
    status(`Couldn't resize the board: ${err.message}`);
  }
}
const board = createBoard(qs("#board"), { sendEvent, setSize });

// ---------- a display plugged into this computer, driven through WebHID ----------
let hidWasConnected = false;
window.addEventListener("pagehide", () => { if (hid.connected) hid.disconnect(); });
const usbStatus = (t) => { qs("#usb-status").textContent = t; };
const hid = new HidBrailleDisplay({
  onEvent: (type, value) => sendEvent(type, value),
  onChange: async (reason) => {
    renderUsb();
    if (hid.connected) {
      const fresh = !hidWasConnected;
      hidWasConnected = true;
      try {
        station = await api("/api/braille/web-device", { method: "POST", json: { label: hid.label, columns: hid.columns } });
        renderStation();
        if (fresh) announce(`${hid.label} connected. Messages now appear on it.`, true);
      } catch (err) { usbStatus(`Connected, but couldn't tell BRIDGE its size: ${err.message}`); }
    } else {
      hidWasConnected = false;
      if (reason) { usbStatus(reason); announce(reason, true); }
      try { station = await api("/api/braille/web-device", { method: "DELETE" }); renderStation(); } catch { /* left the room */ }
    }
  },
});
function renderUsb() {
  const ok = webHidAvailable();
  qs("#usb-supported").hidden = !ok;
  qs("#usb-unsupported").hidden = ok;
  qs("#usb-connect").hidden = hid.connected;
  qs("#usb-disconnect").hidden = !hid.connected;
  qs("#usb-pill").replaceChildren(hid.connected ? pill("ok", `${hid.label}, ${hid.columns} cells`) : ok ? pill("idle", "Not connected") : pill("idle", "Not available in this browser"));
  if (hid.connected) usbStatus(`Connected: ${hid.label}, ${hid.columns} cells${hid.layout.routerCount ? `, ${hid.layout.routerCount} routing keys` : ""}.`);
}
qs("#usb-connect").addEventListener("click", async () => {
  usbStatus("Choose your display in the browser's list…");
  try {
    if (!(await hid.choose())) usbStatus("No display chosen.");
  } catch (err) {
    usbStatus(err.name === "NotFoundError" ? "No display chosen." : err.message);
  }
});
qs("#usb-disconnect").addEventListener("click", () => hid.disconnect().then(() => usbStatus("Display disconnected.")));
renderUsb();

async function join() {
  let res;
  try {
    res = await rejoin(roomId, pid, "braille", "/braille");
  } catch (err) {
    document.body.prepend(el("p", { class: "banner bad", role: "alert" }, `Couldn't join: ${err.message} `, el("a", { href: "/" }, "Back to start")));
    throw err;
  }
  me = res.participant;
  room = res.room;
  station = res.station;
  if (!station) {
    document.body.prepend(el("p", { class: "banner bad", role: "alert" },
      "This profile doesn't receive braille, so the braille station isn't yours. ", el("a", { href: "/" }, "Back to start")));
    throw new Error("not the braille participant");
  }
  qs("#who").textContent = `${me.name}, braille`;
  qs("#speak").checked = me.outputs.includes("speech");
  const sel = qs("#table");
  sel.replaceChildren(...station.tables.map((t) => el("option", { value: t.id }, t.label)));
  renderAll();
}
await join();
renderPrivacy = setupPrivacy(roomId, () => room, () => me.id);
// a display allowed on an earlier visit reconnects without asking again
hid.reconnect().catch((err) => usbStatus(err.message));
setupLeave(roomId);
renderPrivacy();

connectSocket(roomId, onEvent, (s) => {
  qs("#conn-pill").replaceChildren(
    s === "open" ? pill("ok", "Live") : s === "expired" ? pill("bad", "Session expired. Rejoin from the start page") : pill("bad", "Reconnecting…"));
});

function onEvent(evt) {
  if (evt.type === "room") { room = evt.room; renderConvo(); }
  if (evt.type === "message") {
    const i = room.messages.findIndex((m) => m.id === evt.message.id);
    if (i >= 0) room.messages[i] = evt.message; else room.messages.push(evt.message);
    renderConvo();
    const m = evt.message;
    if (m.author_id !== me.id) {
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
  if (renderPrivacy) renderPrivacy();
  const last = [...room.messages].reverse().find((m) => m.author_id !== me.id);
  if (last) {
    const notes = [last.translation?.mode === "mock" && "mock translation",
      last.translation?.assessment?.uncertain && !last.edited && "translation may be incomplete"].filter(Boolean);
    const line = `${last.author_name}: ${last.text}${notes.length ? ` (${notes.join("; ")})` : ""}`;
    if (qs("#latest").textContent !== line) qs("#latest").textContent = line;   // same text again would be re-announced
    qs("#latest-meta").textContent = fmtTime(last.created_at);
    const cells = last.delivered_to?.[me.id]?.braille?.cells;
    qs("#latest-braille").replaceChildren(cells ? tactile(cells) : "");
  } else if (!room.messages.length) {
    qs("#latest").textContent = "No messages yet.";
    qs("#latest-meta").textContent = "";
    qs("#latest-braille").replaceChildren();
  }
}

function renderStation() {
  const s = station;
  const bs = brailleStatus(s);
  const virtual = !!bs.hw?.extra?.virtual;
  qs("#hw-pill").replaceChildren(pill(bs.kind, virtual ? bs.detail : bs.hw ? `${bs.text}, ${bs.detail}` : bs.text));
  const sim = !bs.hw;
  qs("#sim-banner").hidden = !sim;
  qs("#board").classList.toggle("virtual", sim || virtual);
  qs("#display-kind").replaceChildren(sim ? pill("sim", "Virtual board") : virtual ? pill("sim", "Mirroring BRLTTY test display") : pill("ok", "Mirroring hardware"));
  board.update(s);
  if (hid.connected) hid.write(s.window);
  qs("#display-label").textContent = sim ? `Virtual braille board, ${s.columns} cells` : `Mirror of ${bs.hw.label}, ${s.columns} cells`;
  qs("#display-pos").textContent = s.mode === "compose" ? "Writing reply" + (s.unread ? ", new message waiting" : "")
    : s.count ? `Message ${s.index} of ${s.count}, page ${s.page} of ${s.pages}` : "Idle";
  qs("#dots-readout").textContent = s.window_dots ? `Dots: ${s.window_dots.split(" ").map((d) => (d === "0" ? "/" : d)).join(" ")}` : "";
  qs("#table").value = s.table;

  // reply
  const reads = s.compose_cells ? `Reads as: ${s.compose_text || "(not a complete word yet)"}` : "Nothing typed yet.";
  if (qs("#compose-text").textContent !== reads) qs("#compose-text").textContent = reads;   // live region: no repeats
  qs("#send-braille").disabled = !s.compose_cells;
  if (s.notice && s.notice !== lastNotice) announce(s.notice, true);
  lastNotice = s.notice;
  qs("#compose-status").textContent = s.notice || "";
  qs("#discard-braille").disabled = !s.compose_cells;

  // devices
  qs("#devices").replaceChildren(...s.devices.map((d) => {
    const kind = d.kind === "simulator" ? "sim" : d.connected ? "ok" : "idle";
    const word = d.kind === "simulator" ? "Simulator" : d.connected ? "Connected" : "Not connected";
    return el("li", { class: "device" },
      el("div", { class: "top" }, el("span", { class: "name" }, d.label), pill(kind, word)),
      el("div", { class: "detail" },
        [d.driver && `Driver: ${d.driver}`, d.model && `Model: ${d.model}`, d.columns ? `${d.columns}×${d.rows} cells` : null,
         d.can_input ? "Braille keys: yes" : null].filter(Boolean).join(", ")),
      d.detail ? el("div", { class: "detail" }, d.detail) : null);
  }));
  const eng = s.translator;
  qs("#engine").replaceChildren(
    el("dt", {}, "Translator"), el("dd", {}, `${eng.engine} ${eng.version}${eng.limited ? " (limited fallback)" : ""}`),
    el("dt", {}, "Braille code"), el("dd", {}, (s.tables.find((t) => t.id === s.table) || {}).label || s.table),
    el("dt", {}, "Last key"), el("dd", {}, s.last_event ? `${s.last_event.type}${s.last_event.value != null ? ` ${s.last_event.value}` : ""} from ${s.last_event.source}` : "—"),
  );
}

// ---------- controls ----------
qs("#table").addEventListener("change", (e) => api("/api/braille/table", { method: "POST", json: { table: e.target.value } })
  .then(() => announce("Braille code changed.")).catch((err) => status(`Couldn't change the braille code: ${err.message}`)));
qs("#send-braille").addEventListener("click", () => sendEvent("enter"));
qs("#discard-braille").addEventListener("click", () => api("/api/braille/mode", { method: "POST", json: { mode: "discard" } })
  .then(() => announce("Reply discarded.")).catch((err) => status(err.message)));
// A second window (e.g. on a tablet or the projector) showing only the board. Opened without
// noopener on purpose: the new window gets a copy of this tab's session, so the token never
// goes in a URL.
qs("#popout").addEventListener("click", () => {
  const w = window.open(`/board?room=${encodeURIComponent(roomId)}`, "bridge-board", "popup,width=1280,height=640");
  if (!w) status("Your browser blocked the new window. Allow pop-ups for BRIDGE and try again.");
});

// ---------- screen-reader reply ----------
qs("#reply-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = qs("#reply").value.trim();
  if (!text) return;
  try {
    await api("/api/braille/reply-text", { method: "POST", json: { text } });
    qs("#reply").value = "";
  } catch (err) {
    announce(`Couldn't send: ${err.message}`, true);
  }
});
qs("#reply").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); qs("#reply-form").requestSubmit(); } });
