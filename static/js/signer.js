// Signer screen (also used by typing participants): camera capture -> Sign-Speak job ->
// review/correct -> send. Drafts are private until Send.
import {
  api, qs, qsa, el, pill, params, connectSocket, announce, speak, signspeakPill, brailleStatus, LOGO,
} from "/static/js/common.js";
import { renderConversation, setupPrivacy, setupLeave, rejoin } from "/static/js/conversation.js";

qs("#brand").insertAdjacentHTML("afterbegin", LOGO);
const { room: roomId, pid } = params();
if (!pid) location.replace("/");

const cfg = await api("/api/config");
qs("#ss-pill").replaceChildren(signspeakPill(cfg));
// In live mode, show how much of the Sign-Speak quota is gone, so credits never run out by surprise.
async function showCredit() {
  if (cfg.signspeak_mode !== "live") return;
  try {
    const u = await api("/api/usage");
    if (!u.available) return;
    const used = Math.round(u.used_seconds / 60);
    const text = u.limit_seconds ? `Sign-Speak: ${used} of ${Math.round(u.limit_seconds / 60)} min used (30 days)` : `Sign-Speak: ${used} min used (30 days)`;
    const low = u.limit_seconds && u.used_seconds / u.limit_seconds > 0.9;
    qs("#ss-pill").replaceChildren(pill(low ? "warn" : "ok", text));
  } catch { /* the plain status stays */ }
}
showCredit();
qs("#room-label").textContent = `Room ${roomId}`;

let me = null;
let room = null;
let station = null;
let stationPid = null;
let currentJob = null;      // job object from the server
let recorder = null;
let chunks = [];
let stream = null;
let recTimer = null;
let recStart = 0;
let autoStopTimer = null;
let pollTimer = null;
let state = "idle";         // idle | countdown | recording | processing | review | error

// ---------- join / rejoin ----------
let res;
try {
  res = await rejoin(roomId, pid, "signer", "/signer");
} catch (err) {
  document.body.prepend(el("p", { class: "banner bad", role: "alert" }, `Couldn't join: ${err.message} `, el("a", { href: "/" }, "Back to start")));
  throw err;
}
me = res.participant;
room = res.room;
station = res.station;
stationPid = res.station_participant;
qs("#who").textContent = `${me.name}, ${me.input_label}`;
if (me.outputs.includes("large_print")) document.documentElement.classList.add("large-print");
const signs = me.input === "asl_video";
if (!signs) {
  // Typing participant: no camera at all.
  qs("#camera-card").hidden = true;
  qs("#typed-card").open = true;
  qs("#typed-summary").textContent = "Type your message";
  qs("#ss-pill").hidden = true;
}

const renderPrivacy = setupPrivacy(roomId, () => room, () => me.id);
setupLeave(roomId);
render();

connectSocket(roomId, onEvent, (s) => {
  qs("#conn-pill").replaceChildren(
    s === "open" ? pill("ok", "Live") : s === "expired" ? pill("bad", "Session expired. Rejoin from the start page") : pill("bad", "Reconnecting…"));
});

function onEvent(evt) {
  if (evt.type === "room") { room = evt.room; render(); }
  if (evt.type === "message") {
    const i = room.messages.findIndex((m) => m.id === evt.message.id);
    if (i >= 0) room.messages[i] = evt.message; else room.messages.push(evt.message);
    render();
    if (evt.message.author_id !== me.id) {
      announce(`${evt.message.author_name} says: ${evt.message.text}`, true);
      if (me.outputs.includes("speech")) speak(evt.message.text);
    }
  }
  if (evt.type === "job" && currentJob && evt.job.id === currentJob.id) onJob(evt.job);
  if (evt.type === "braille") { station = evt.station; stationPid = evt.participant_id; renderPartner(); }
}

// ---------- rendering ----------
function render() {
  renderConversation(qs("#convo"), room, me.id);
  renderPrivacy();
  renderPartner();
}

function renderPartner() {
  const partner = room?.participants.find((p) => p.id === stationPid && p.id !== me.id);
  const others = (room?.participants || []).filter((p) => p.id !== me.id && p.online);
  const bs = brailleStatus(station);
  const box = qs("#partner-detail");
  if (partner) {
    qs("#partner-pill").replaceChildren(pill(bs.kind, bs.text));
    let line;
    if (bs.hw && bs.hw.extra?.virtual) line = `Messages go to ${partner.name}'s ${bs.hw.label}, a software display for testing.`;
    else if (bs.hw) line = `Messages go to ${partner.name}'s ${bs.hw.label}${bs.hw.columns ? ` (${bs.hw.columns} cells)` : ""}.`;
    else line = `Messages reach ${partner.name} through their screen reader and braille display, or BRIDGE's virtual braille board.`;
    box.replaceChildren(el("div", {}, el("strong", {}, `${partner.name} reads braille${partner.online ? "" : " (offline)"}`), el("p", {}, line)));
    const composing = station && station.mode === "compose" && station.compose_cells;
    qs("#typing").textContent = composing ? `${partner.name} is writing in braille…` : "";
  } else {
    qs("#partner-pill").replaceChildren(pill("idle", others.length ? `${others.length} other${others.length > 1 ? "s" : ""} here` : "Waiting for others"));
    box.replaceChildren(el("div", {}, el("strong", {}, others.length ? "Others in this room" : "Nobody else is here yet"),
      el("p", {}, others.length ? others.map((p) => `${p.name} (${p.output_labels.join(", ")})`).join(", ")
        : `Ask your conversation partner to open BRIDGE and join room “${roomId}”.`)));
    qs("#typing").textContent = "";
  }
}

function setSteps(active, errorAt) {
  const order = ["record", "upload", "translate", "review"];
  const ai = order.indexOf(active);
  qsa("#stepper li").forEach((li, i) => {
    li.dataset.state = errorAt && li.dataset.step === errorAt ? "error" : i < ai ? "done" : i === ai ? "active" : "";
    if (li.dataset.state === "active") li.setAttribute("aria-current", "step"); else li.removeAttribute("aria-current");
  });
}

function setState(s) {
  state = s;
  const rec = qs("#record");
  rec.setAttribute("aria-pressed", String(s === "recording"));
  rec.textContent = s === "recording" ? "Stop and translate" : s === "countdown" ? "Starting…" : "Start signing";
  rec.disabled = !stream || s === "processing" || s === "countdown" || s === "review";
  qs("#cancel").hidden = !(s === "processing" || s === "countdown" || s === "recording");
  qs("#review").hidden = s !== "review";
  qs("#error-card").hidden = s !== "error";
  qs("#rec-badge").hidden = s !== "recording";
  qs("#cam-off").hidden = !stream || s === "recording" || s === "countdown";
}

// ---------- camera ----------
qs("#enable-cam").addEventListener("click", enableCamera);
async function enableCamera() {
  const overlayText = qs("#overlay-text");
  if (!navigator.mediaDevices?.getUserMedia) {
    overlayText.textContent = window.isSecureContext ? "This browser can't use a camera." :
      "Cameras only work on https:// or localhost. Start BRIDGE with --https (see README) or open it on this computer.";
    return;
  }
  try {
    stream = await navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { ideal: 30 }, facingMode: "user" }, audio: false });
    qs("#preview").srcObject = stream;
    qs("#overlay").hidden = true;
    const s = stream.getVideoTracks()[0].getSettings();
    qs("#cam-status").textContent = `Camera on, ${s.width || "?"}×${s.height || "?"}`;
    setState("idle");
    setSteps("record");
    qs("#record").focus();
  } catch (err) {
    overlayText.textContent =
      err.name === "NotAllowedError" ? "Camera permission was blocked. Allow it in the browser's address bar, then try again."
      : err.name === "NotFoundError" ? "No camera was found. Plug one in, or type your message instead."
      : err.name === "NotReadableError" ? "Another app is using the camera. Close it and try again."
      : `Couldn't start the camera (${err.name}).`;
    qs("#cam-status").textContent = "Camera off";
  }
}
function disableCamera() {
  stream?.getTracks().forEach((t) => t.stop());
  stream = null;
  qs("#preview").srcObject = null;
  qs("#overlay-text").textContent = "Camera is off.";
  qs("#enable-cam").hidden = false;
  qs("#overlay").hidden = false;
  qs("#cam-status").textContent = "Camera off";
  setState(state === "review" ? "review" : "idle");
}
qs("#cam-off").addEventListener("click", disableCamera);
if (signs && navigator.permissions) {
  navigator.permissions.query({ name: "camera" }).then((p) => { if (p.state === "granted") enableCamera(); }).catch(() => {});
}

function pickMime() {
  const prefs = ["video/mp4;codecs=avc1", "video/mp4", "video/webm;codecs=vp9", "video/webm;codecs=vp8", "video/webm"];
  return prefs.find((t) => window.MediaRecorder && MediaRecorder.isTypeSupported(t)) || "";
}

// ---------- recording ----------
qs("#record").addEventListener("click", toggleRecord);
document.addEventListener("keydown", (e) => {
  if (signs && e.altKey && !e.ctrlKey && !e.metaKey && e.code === "KeyR") { e.preventDefault(); toggleRecord(); }
});

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function toggleRecord() {
  if (!stream) return;
  if (state === "recording") return stopRecording();
  if (state === "processing" || state === "countdown" || state === "review") return;
  if (qs("#countdown").checked) {
    setState("countdown");
    const ov = qs("#overlay");
    qs("#enable-cam").hidden = true;
    ov.hidden = false;
    for (const n of [3, 2, 1]) {
      if (state !== "countdown") break;
      qs("#overlay-text").replaceChildren(el("span", { class: "countdown" }, String(n)));
      await sleep(800);
    }
    ov.hidden = true;
    qs("#overlay-text").textContent = "";
    if (state !== "countdown") return;
  }
  startRecording();
}

function startRecording() {
  chunks = [];
  const mimeType = pickMime();
  try {
    recorder = new MediaRecorder(stream, mimeType ? { mimeType, videoBitsPerSecond: 2_500_000 } : undefined);
  } catch (err) {
    return showError(`This browser can't record video (${err.message}).`, "record");
  }
  recorder.ondataavailable = (e) => e.data.size && chunks.push(e.data);
  recorder.onstop = onRecorded;
  recorder.start(250);
  recStart = Date.now();
  setState("recording");
  setSteps("record");
  // "Off" still stops at the server's limit, so a forgotten recording can't spend credit
  const auto = Number(qs("#autostop").value) || Math.floor(cfg.max_clip_seconds || 0);
  const chosen = Number(qs("#autostop").value);
  qs("#job-status").textContent = chosen ? `Recording. It stops by itself after ${chosen} seconds, or press Stop.`
    : auto ? `Recording. Press Stop when you're done (it stops at ${auto} seconds at the latest).` : "Recording. Press Stop when you're done.";
  recTimer = setInterval(() => {
    const s = Math.floor((Date.now() - recStart) / 1000);
    const left = auto ? `, ${Math.max(0, auto - s)} s left` : "";
    qs("#rec-time").textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}${left}`;
  }, 250);
  if (auto) autoStopTimer = setTimeout(stopRecording, auto * 1000);
}

function stopRecording() {
  clearInterval(recTimer);
  clearTimeout(autoStopTimer);
  if (recorder && recorder.state !== "inactive") recorder.stop();
}

async function onRecorded() {
  if (state !== "recording") { chunks = []; return; } // cancelled
  const type = recorder.mimeType || "video/webm";
  const blob = new Blob(chunks, { type });
  chunks = [];
  const seconds = (Date.now() - recStart) / 1000;
  if (seconds < 0.8 || blob.size < 2000) return showError("That recording was too short. Keep recording for the whole message.", "record");
  setState("processing");
  setSteps("upload");
  qs("#job-status").textContent = `Uploading ${(blob.size / 1e6).toFixed(1)} MB…`;
  const form = new FormData();
  form.append("video", blob, type.includes("mp4") ? "message.mp4" : "message.webm");
  try {
    currentJob = await api(`/api/rooms/${roomId}/translations`, { method: "POST", form });
    onJob(currentJob);
    clearInterval(pollTimer);
    pollTimer = setInterval(async () => {
      if (!currentJob) return clearInterval(pollTimer);
      try { onJob(await api(`/api/jobs/${currentJob.id}`)); } catch { /* consumed or gone */ }
    }, 2500);
  } catch (err) {
    showError(err.message, "upload");
  }
}

const STATUS_TEXT = {
  transcoding: "Preparing video…",
  uploading: "Sending video to Sign-Speak…",
  queued: "Waiting in Sign-Speak's queue…",
  in_progress: "Sign-Speak is translating your signing…",
};

function onJob(job) {
  if (!currentJob || job.id !== currentJob.id) return;
  if (state === "review" || state === "error") return; // already handled (WebSocket and polling both report)
  currentJob = job;
  if (STATUS_TEXT[job.status]) {
    setSteps(job.status === "transcoding" || job.status === "uploading" ? "upload" : "translate");
    qs("#job-status").replaceChildren(pill("busy", STATUS_TEXT[job.status]),
      job.mode === "mock" ? el("span", { class: "tag mock ml-4" }, "MOCK") : "");
    return;
  }
  clearInterval(pollTimer);
  if (job.status === "completed") return showReview(job);
  if (job.status === "canceled") { reset(); qs("#job-status").textContent = "Cancelled."; return; }
  showError(job.error || "Something went wrong.", "translate");
}

function showReview(job) {
  setState("review");
  setSteps("review");
  const draft = qs("#draft");
  draft.value = job.text;
  qs("#original").replaceChildren(job.text
    ? el("span", {}, "Sign-Speak's original: ", el("q", {}, job.text))
    : el("span", {}, "Sign-Speak returned no text. Type what you signed, or sign it again."));
  const tags = [pill(job.mode === "mock" ? "warn" : "ok", job.mode === "mock" ? "MOCK translation" : `IRIS 5, ${job.model}`)];
  if (typeof job.assessment?.min_confidence === "number") tags.push(el("span", { class: "small muted" }, `confidence ${Math.round(job.assessment.min_confidence * 100)}%`));
  if (job.video_seconds) tags.push(el("span", { class: "small muted" }, `${job.video_seconds.toFixed(1)} s of video`));
  if (typeof job.billed_seconds === "number") tags.push(el("span", { class: "small muted" }, `${job.billed_seconds.toFixed(1)} s of credit used`));
  qs("#review-tags").replaceChildren(...tags);
  const unc = job.assessment?.uncertain;
  qs("#uncertain").hidden = !unc;
  qs("#uncertain-reasons").textContent = unc ? job.assessment.reasons.join(" ") + " Check it, fix it, or sign it again." : "";
  qs("#job-status").textContent = "";
  // The original is only worth showing once the signer has changed something.
  const original = qs("#original");
  original.hidden = !!job.text;
  draft.oninput = () => { original.hidden = !!job.text && draft.value.trim() === job.text.trim(); };
  qs("#review").scrollIntoView({ block: "nearest" });   // keep the camera in view where there's room
  draft.focus({ preventScroll: true });
  draft.setSelectionRange(draft.value.length, draft.value.length);
  announce(`Translation ready${unc ? ", but it may be incomplete" : ""}: ${job.text || "no text"}. Edit if needed, then press Control Enter to send.`);
}

function showError(msg, step) {
  clearInterval(pollTimer);
  setState("error");
  setSteps(step || "translate", step || "translate");
  qs("#error-text").textContent = msg;
  qs("#job-status").textContent = "";
  qs("#retry").focus();
}

function reset() {
  currentJob = null;
  clearInterval(pollTimer);
  setState("idle");
  setSteps("record");
}

async function dropJob() {
  // Cancels a running translation or throws away an unsent draft on the server.
  if (currentJob) { try { await api(`/api/jobs/${currentJob.id}/cancel`, { method: "POST" }); } catch { /* gone */ } }
}

qs("#cancel").addEventListener("click", async () => {
  const prev = state;
  setState("idle");
  if (prev === "recording") { clearInterval(recTimer); clearTimeout(autoStopTimer); recorder?.stop(); }
  await dropJob();
  reset();
  qs("#job-status").textContent = "Cancelled. Nothing was sent.";
  qs("#record").focus();
});

// ---------- send ----------
async function sendDraft() {
  setTimeout(showCredit, 1500);
  const text = qs("#draft").value.trim();
  if (!text) { announce("The message is empty.", true); qs("#draft").focus(); return; }
  qs("#send").disabled = true;
  try {
    await api(`/api/rooms/${roomId}/messages`, {
      method: "POST",
      json: { text, job_id: currentJob.id, share_correction: qs("#share-correction").checked },
    });
    announce("Sent.");
    reset();
    qs("#job-status").textContent = "Sent.";
    qs("#record").focus();
  } catch (err) {
    qs("#job-status").textContent = `Couldn't send: ${err.message}`;
  } finally {
    qs("#send").disabled = false;
  }
}
qs("#send").addEventListener("click", sendDraft);
qs("#draft").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); sendDraft(); } });
qs("#rerecord").addEventListener("click", async () => {
  await dropJob(); reset(); await toggleRecord();
  (qs("#record").disabled ? qs("#cancel") : qs("#record")).focus();   // don't drop focus to the page
});
qs("#discard").addEventListener("click", async () => {
  await dropJob();
  reset();
  qs("#job-status").textContent = "Discarded. Nothing was sent.";
  qs("#record").focus();
});
qs("#retry").addEventListener("click", () => { reset(); qs("#record").focus(); });
qs("#type-instead").addEventListener("click", () => { reset(); qs("#typed-card").open = true; qs("#typed").focus(); });

qs("#typed-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = qs("#typed").value.trim();
  if (!text) return;
  try {
    await api(`/api/rooms/${roomId}/messages`, { method: "POST", json: { text, source: "typed_text" } });
    qs("#typed").value = "";
  } catch (err) {
    announce(`Couldn't send: ${err.message}`, true);
  }
});
qs("#typed").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); qs("#typed-form").requestSubmit(); } });

window.addEventListener("pagehide", () => stream?.getTracks().forEach((t) => t.stop()));

setState("idle");
setSteps("record");
