// Conversation list, privacy controls and leaving, shared by the signer and braille pages.
import { api, qs, el, fmtTime, announce, session, tactile, SOURCE_LABEL } from "/static/js/common.js";

export function messageItem(m, me, room) {
  const mine = m.author_id === me;
  const tags = [];
  tags.push(el("span", { class: "tag" }, SOURCE_LABEL[m.source] || m.source));
  if (m.translation?.mode === "mock") tags.push(el("span", { class: "tag mock", title: "Produced by the mock translator, not Sign-Speak" }, "MOCK translation"));
  if (m.translation?.assessment?.uncertain && !m.edited) tags.push(el("span", { class: "tag warn" }, "Uncertain translation"));
  if (m.edited) tags.push(el("span", { class: "tag" }, "Corrected by signer"));

  const foot = [];
  if (m.edited && m.original_text) foot.push(el("span", {}, "Machine translation was: ", el("q", {}, m.original_text)));
  for (const [pid, rec] of Object.entries(m.delivered_to || {})) {
    const p = room?.participants?.find((x) => x.id === pid);
    const who = p ? p.name : "participant";
    if (rec.braille) {
      foot.push(el("span", {}, rec.braille.kind === "hardware"
        ? `✓ On ${who}'s braille display (${rec.braille.label})`
        : rec.braille.kind === "virtual" ? `◌ On ${who}'s ${rec.braille.label}`
        : `✓ Sent to ${who} (screen reader or virtual braille board)`));
    } else {
      foot.push(el("span", {}, `✓ Shown to ${who}`));
    }
  }
  if (!Object.keys(m.delivered_to || {}).length && mine) foot.push(el("span", {}, "Nobody else was connected when this was sent."));

  return el("li", { class: "msg" + (mine ? " mine" : ""), "data-id": m.id },
    el("div", { class: "meta" },
      el("span", { class: "author" }, mine ? `${m.author_name} (you)` : m.author_name),
      el("time", { datetime: new Date(m.created_at * 1000).toISOString() }, fmtTime(m.created_at)),
      ...tags),
    el("div", { class: "text", lang: "en" }, m.text),
    brailleOf(m) ? el("div", { title: m.braille_cells ? "As typed in braille" : "As it went to the braille display" }, tactile(brailleOf(m), { size: "sm" })) : null,
    foot.length ? el("div", { class: "foot" }, ...foot) : null,
  );
}

// The braille behind a message: what a braille author typed, or the cells sent to a display.
function brailleOf(m) {
  if (m.braille_cells) return m.braille_cells;
  for (const rec of Object.values(m.delivered_to || {})) if (rec.braille?.cells) return rec.braille.cells;
  return "";
}

/** Render incrementally: existing items stay in place, so assistive tech isn't
 *  handed the whole history again every time something changes. */
export function renderConversation(list, room, me) {
  if (!room.messages.length) {
    list.replaceChildren(el("li", { class: "empty" }, "No messages yet. Messages appear here with the time they were sent."));
    return;
  }
  list.querySelector(".empty")?.remove();
  const wanted = new Set(room.messages.map((m) => m.id));
  for (const li of [...list.children]) if (!wanted.has(li.dataset.id)) li.remove();
  const atBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
  let added = false;
  room.messages.forEach((m, i) => {
    const existing = list.querySelector(`li[data-id="${CSS.escape(m.id)}"]`);
    const sig = JSON.stringify([m.text, m.delivered_to, m.edited, room.participants.map((p) => p.name)]);
    if (existing && existing.dataset.sig === sig) return;
    const li = messageItem(m, me, room);
    li.dataset.sig = sig;
    if (existing) existing.replaceWith(li);
    else { list.insertBefore(li, list.children[i] || null); added = true; }
  });
  if (added && atBottom) list.scrollTop = list.scrollHeight;
}

/** Transcript consent, download and clear. getRoom()/getMe() return the latest state. */
export function setupPrivacy(roomId, getRoom, getMe) {
  qs("#keep").addEventListener("change", (e) =>
    api(`/api/rooms/${roomId}/consent`, { method: "POST", json: { keep: e.target.checked } })
      .catch((err) => announce(err.message, true)));
  qs("#download").addEventListener("click", async () => {
    try {
      const res = await fetch(`/api/rooms/${roomId}/transcript.txt`, { headers: { "X-Bridge-Token": session().token || "" } });
      if (!res.ok) throw new Error((await res.json()).detail);
      const url = URL.createObjectURL(await res.blob());
      const a = el("a", { href: url, download: `bridge-${roomId}-transcript.txt` });
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (err) { announce(`Couldn't download: ${err.message}`, true); }
  });
  let armed = false;
  qs("#clear").addEventListener("click", async (e) => {
    if (!armed) {
      armed = true;
      e.target.textContent = "Press again to clear for everyone";
      setTimeout(() => { armed = false; e.target.textContent = "Clear conversation"; }, 4000);
      return;
    }
    armed = false;
    e.target.textContent = "Clear conversation";
    try {
      await api(`/api/rooms/${roomId}/clear`, { method: "POST" });
      announce("Conversation cleared.");
    } catch (err) { announce(`Couldn't clear: ${err.message}`, true); }
  });
  return function renderPrivacy() {
    const room = getRoom();
    const me = room.participants.find((p) => p.id === getMe());
    qs("#keep").checked = !!me?.consent_transcript;
    qs("#download").disabled = !room.keep_transcript;
    const waiting = room.consent_waiting_for || [];
    const line = room.keep_transcript
      ? "Everyone agreed. You can download the transcript. BRIDGE still only holds it in memory."
      : waiting.length ? `Transcript off. Waiting for: ${waiting.join(", ")}.` : "Transcript off.";
    // a live region: rewriting the same words would make screen readers repeat them
    if (qs("#consent-status").textContent !== line) qs("#consent-status").textContent = line;
  };
}

export function setupLeave(roomId) {
  qs("#leave").addEventListener("click", async () => {
    try { await api(`/api/rooms/${roomId}/leave`, { method: "POST" }); } catch { /* already gone */ }
    sessionStorage.removeItem("bridge.session");
    location.href = "/";
  });
}

/** Join (or rejoin after a reload) using the token saved for this tab. */
export async function rejoin(roomId, pid, role, page) {
  const saved = JSON.parse(localStorage.getItem("bridge.profile") || "{}");
  const s = session();
  const res = await api(`/api/rooms/${roomId}/join`, {
    method: "POST",
    json: { participant_id: pid, token: s.pid === pid ? s.token : null, name: saved.name || "",
            role: saved.role || role, input: saved.input, outputs: saved.outputs },
  });
  sessionStorage.setItem("bridge.session", JSON.stringify({ room: roomId, pid: res.participant.id, token: res.token }));
  if (res.participant.id !== pid) history.replaceState(null, "", `${page}?room=${roomId}&pid=${res.participant.id}`);
  return res;
}
