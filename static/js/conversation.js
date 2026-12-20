// Conversation list rendering shared by the signer and braille pages.
import { el, fmtTime, SOURCE_LABEL } from "/static/js/common.js";

export function messageItem(m, me, room) {
  const mine = m.author_id === me;
  const tags = [];
  tags.push(el("span", { class: "tag" }, SOURCE_LABEL[m.source] || m.source));
  if (m.translation?.mode === "mock") tags.push(el("span", { class: "tag mock", title: "Produced by the mock translator, not Sign-Speak" }, "MOCK translation"));
  if (m.translation?.assessment?.uncertain) tags.push(el("span", { class: "tag warn" }, "Uncertain translation"));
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
        : `◌ On ${who}'s simulated braille display (no hardware)`));
    } else {
      foot.push(el("span", {}, `✓ Shown to ${who}`));
    }
  }

  return el("li", { class: "msg" + (mine ? " mine" : ""), "data-id": m.id },
    el("div", { class: "meta" },
      el("span", { class: "author" }, mine ? `${m.author_name} (you)` : m.author_name),
      el("time", { datetime: new Date(m.created_at * 1000).toISOString() }, fmtTime(m.created_at)),
      ...tags),
    el("div", { class: "text", lang: "en" }, m.text),
    m.braille_cells ? el("div", { class: "cells", "aria-hidden": "true", title: "As typed in braille" }, m.braille_cells) : null,
    foot.length ? el("div", { class: "foot" }, ...foot) : null,
  );
}

export function renderConversation(list, room, me) {
  if (!room.messages.length) {
    list.replaceChildren(el("li", { class: "empty" }, "No messages yet. Messages appear here with the time they were sent."));
    return;
  }
  list.replaceChildren(...room.messages.map((m) => messageItem(m, me, room)));
  list.scrollTop = list.scrollHeight;
}
