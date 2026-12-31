// The virtual braille board on its own, for a second screen (a tablet in front of the
// braille reader, or the projector during a demo). It uses the braille station's session,
// copied from the window that opened it.
import { api, qs, pill, params, session, connectSocket, announce, brailleStatus, LOGO } from "/static/js/common.js";
import { createBoard } from "/static/js/board.js";

qs("#brand").insertAdjacentHTML("afterbegin", LOGO);
const { room: roomId } = params();
let station;
let lastNotice = "";

const status = (t) => { qs("#compose-status").textContent = t; };
const problem = (t) => { const p = qs("#problem"); p.textContent = t; p.hidden = !t; };

async function sendEvent(type, value) {
  try {
    station = await api("/api/braille/input", { method: "POST", json: { type, value } });
    render();
    status("");
  } catch (err) {
    status(`Couldn't use that key: ${err.message}`);
  }
}
async function setSize(columns) {
  try {
    station = await api("/api/braille/board", { method: "POST", json: { columns } });
    render();
  } catch (err) {
    status(`Couldn't resize the board: ${err.message}`);
  }
}
const board = createBoard(qs("#board"), { sendEvent, setSize });

function render() {
  const s = station;
  const bs = brailleStatus(s);
  const sim = !bs.hw;
  const virtual = sim || !!bs.hw?.extra?.virtual;
  qs("#hw-pill").replaceChildren(pill(bs.kind, sim ? "Virtual board" : `${bs.text}, ${bs.detail}`));
  qs("#sim-banner").hidden = !sim;
  qs("#board").classList.toggle("virtual", virtual);
  board.update(s);
  qs("#display-label").textContent = sim ? `Virtual braille board, ${s.columns} cells` : `Mirror of ${bs.hw.label}, ${s.columns} cells`;
  qs("#display-pos").textContent = s.mode === "compose" ? "Writing reply" + (s.unread ? ", new message waiting" : "")
    : s.count ? `Message ${s.index} of ${s.count}, page ${s.page} of ${s.pages}` : "Idle";
  const reads = s.compose_cells ? `Reads as: ${s.compose_text || "(not a complete word yet)"}` : "Nothing typed yet.";
  if (qs("#compose-text").textContent !== reads) qs("#compose-text").textContent = reads;   // live region: no repeats
  if (s.notice && s.notice !== lastNotice) announce(s.notice, true);
  lastNotice = s.notice;
  qs("#compose-status").textContent = s.notice || "";
}

const { token, room } = session();
if (!token || (room && room !== roomId)) {
  problem("Open this window from the braille station page (\"Open board in its own window\"), so it can use that station's session.");
} else {
  try {
    station = (await api("/api/braille")).station;
    render();
    board.focusKeys();
    connectSocket(roomId, (evt) => { if (evt.type === "braille") { station = evt.station; render(); } }, (s) => {
      qs("#conn-pill").replaceChildren(
        s === "open" ? pill("ok", "Live") : s === "expired" ? pill("bad", "Session expired") : pill("bad", "Reconnecting…"));
    });
  } catch (err) {
    problem(err.status === 403 || err.status === 401
      ? "This session isn't the braille station's. Open the board from the braille station page."
      : `Couldn't load the braille display: ${err.message}`);
  }
}
