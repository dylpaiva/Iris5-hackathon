// Start page: choose a communication profile and join a room.
import { api, qs, qsa, el, pill, signspeakPill, brailleStatus, saveSession, tactile, LOGO } from "/static/js/common.js";
qs("#brand").insertAdjacentHTML("afterbegin", LOGO);

const cfg = await api("/api/config");
qs("#sys-signspeak").replaceChildren(signspeakPill(cfg));
const bs = brailleStatus((await api("/api/health")).braille);
qs("#sys-braille").replaceChildren(pill(bs.kind, bs.hw ? `${bs.text}: ${bs.detail}` : "Braille: your own display or the virtual board"));

const mk = (box, name, entries, type) => {
  for (const [key, v] of Object.entries(entries)) {
    const planned = v.status !== "available";
    box.append(el("label", {}, el("input", { type, name, value: key, disabled: planned }),
      v.label + (planned ? " (planned)" : "")));
  }
};
mk(qs("#inputs"), "input", cfg.inputs, "radio");
mk(qs("#outputs"), "outputs", cfg.outputs, "checkbox");

const applyPreset = () => {
  const role = qs("input[name=role]:checked").value;
  const p = cfg.presets[role];
  qsa("input[name=input]").forEach((i) => (i.checked = i.value === p.input));
  qsa("input[name=outputs]").forEach((i) => (i.checked = p.outputs.includes(i.value)));
};
qsa("input[name=role]").forEach((r) => r.addEventListener("change", applyPreset));
applyPreset();

const saved = JSON.parse(localStorage.getItem("bridge.profile") || "{}");
if (saved.name) qs("#name").value = saved.name;
if (saved.room) qs("#room").value = saved.room;
if (saved.role && cfg.presets[saved.role]) {
  qs(`input[name=role][value=${saved.role}]`).checked = true;
  applyPreset();
}

qs("#access-wrap").hidden = !cfg.access_code_required;
qs("#join-fields").classList.toggle("with-code", !!cfg.access_code_required);
// the headline in contracted UEB, drawn as a tactile sign would show it
qs("#hero-braille").replaceChildren(tactile("⠠⠞⠁⠇⠅⠀⠁⠉⠗⠀⠎⠊⠛⠝⠀⠯⠀⠃⠗⠇⠲", { size: "lg" }));

qs("#join").addEventListener("submit", async (e) => {
  e.preventDefault();
  const errBox = qs("#join-error");
  errBox.hidden = true;
  const name = qs("#name").value.trim();
  const room = qs("#room").value.trim().toLowerCase();
  if (!name) { errBox.textContent = "Add your name so the other person knows who's talking."; errBox.hidden = false; qs("#name").focus(); return; }
  if (!/^[a-z0-9-]{1,32}$/.test(room)) { errBox.textContent = "Room codes use lowercase letters, numbers and dashes."; errBox.hidden = false; qs("#room").focus(); return; }
  const role = qs("input[name=role]:checked").value;
  const input = qs("input[name=input]:checked")?.value;
  const outputs = qsa("input[name=outputs]:checked").map((i) => i.value);
  try {
    const access_code = qs("#access").value.trim();
    const res = await api(`/api/rooms/${room}/join`, { method: "POST", json: { name, role, input, outputs, access_code } });
    localStorage.setItem("bridge.profile", JSON.stringify({ name, room, role, input, outputs }));
    saveSession(room, res.participant, res.token);
    const pid = res.participant.id;
    const page = res.participant.outputs.includes("braille_display") || res.participant.input === "braille_keys" ? "/braille" : "/signer";
    location.href = `${page}?room=${room}&pid=${pid}`;
  } catch (err) {
    errBox.textContent = `Couldn't join: ${err.message}`;
    errBox.hidden = false;
  }
});
