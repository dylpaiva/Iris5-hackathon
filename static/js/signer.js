// Deaf signer screen: camera capture -> Sign-Speak job -> review/correct -> send.
import {
  api, qs, qsa, el, pill, params, connectSocket, announce, speak, signspeakPill, brailleStatus, LOGO,
} from "/static/js/common.js";
import { renderConversation } from "/static/js/conversation.js";

qs("#brand").insertAdjacentHTML("afterbegin", LOGO);
const { room: roomId, pid } = params();
if (!pid) location.href = "/";

const cfg = await api("/api/config");
qs("#ss-pill").replaceChildren(signspeakPill(cfg));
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
async function join() {
  const saved = JSON.parse(localStorage.getItem("bridge.profile") || "{}");
  const res = await api(`/api/rooms/${roomId}/join`, { method: "POST", json: { participant_id: pid, name: saved.name || "", role: "signer" } });
  if (res.participant.id !== pid) {
    // server restarted: our old id is gone; take the new one
    history.replaceState(null, "", `/signer?room=${roomId}&pid=${res.participant.id}`);
  }
  me = res.participant;
  room = res.room;
  station = res.station;
  stationPid = res.station_participant;
  qs("#who").textContent = `${me.name} · ${me.input_label}`;
  if (me.outputs.includes("large_print")) document.documentElement.style.fontSize = "137.5%";
  render();
}
await join();

const sock = connectSocket(roomId, me.id, onEvent, (s) => {
  qs("#conn-pill").replaceChildren(s === "open" ? pill("ok", "Live") : pill("bad", "Reconnecting…"));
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
  qs("#keep").checked = !!room.keep_transcript;
  const dl = qs("#download");
  dl.setAttribute("aria-disabled", String(!room.keep_transcript));
  dl.href = room.keep_transcript ? `/api/rooms/${roomId}/transcript.txt` : "#";
  renderPartner();
}

function renderPartner() {
  const partner = room?.participants.find((p) => p.id === stationPid && p.id !== me.id);
  const others = (room?.participants || []).filter((p) => p.id !== me.id);
  const bs = brailleStatus(station);
  const box = qs("#partner-detail");
  if (partner) {
    qs("#partner-pill").replaceChildren(pill(bs.kind, bs.text));
    box.replaceChildren(
      el("div", {},
        el("strong", {}, `${partner.name} reads braille`),
        el("p", {}, bs.hw
          ? `Messages go to ${partner.name}'s ${bs.hw.label}${bs.hw.columns ? ` (${bs.hw.columns} cells)` : ""}.`
          : `No physical braille display is connected, so ${partner.name}'s messages show on the on-screen simulator only.`)));
    const composing = station && station.mode === "compose" && station.compose_cells;
    qs("#typing").textContent = composing ? `${partner.name} is writing in braille…` : "";
  } else {
    qs("#partner-pill").replaceChildren(pill("idle", others.length ? `${others.length} other${others.length > 1 ? "s" : ""} here` : "Waiting for others"));
    box.replaceChildren(el("div", {}, el("strong", {}, others.length ? "Others in this room" : "Nobody else is here yet"),
      el("p", {}, others.length ? others.map((p) => `${p.name} (${p.output_labels.join(", ")})`).join(" · ")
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
  rec.disabled = !stream || s === "processing" || s === "countdown";
  qs("#cancel").hidden = !(s === "processing" || s === "countdown" || s === "recording");
  qs("#review").hidden = s !== "review";
  qs("#error-card").hidden = s !== "error";
  qs("#rec-badge").hidden = s !== "recording";
}

// ---------- camera ----------
qs("#enable-cam").addEventListener("click", enableCamera);
async function enableCamera() {
  const overlayText = qs("#overlay-text");
  try {
    stream = await navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { ideal: 30 }, facingMode: "user" }, audio: false });
    qs("#preview").srcObject = stream;
    qs("#overlay").hidden = true;
    const s = stream.getVideoTracks()[0].getSettings();
    qs("#cam-status").textContent = `Camera on · ${s.width || "?"}×${s.height || "?"}`;
    setState("idle");
    setSteps("record");
    qs("#record").focus();
  } catch (err) {
    const insecure = !window.isSecureContext;
    overlayText.textContent = insecure
      ? "Cameras only work on https:// or localhost. Start BRIDGE with --https (see README) or open it on this computer."
      : err.name === "NotAllowedError" ? "Camera permission was blocked. Allow it in the browser's address bar, then try again."
      : err.name === "NotFoundError" ? "No camera was found. Plug one in, or type your message instead."
      : `Couldn't start the camera (${err.name}).`;
    qs("#cam-status").textContent = "Camera off";
  }
}
if (navigator.permissions) {
  navigator.permissions.query({ name: "camera" }).then((p) => { if (p.state === "granted") enableCamera(); }).catch(() => {});
}

function pickMime() {
  const prefs = ["video/mp4;codecs=avc1", "video/mp4", "video/webm;codecs=vp9", "video/webm;codecs=vp8", "video/webm"];
  return prefs.find((t) => window.MediaRecorder && MediaRecorder.isTypeSupported(t)) || "";
}

// ---------- recording ----------
qs("#record").addEventListener("click", toggleRecord);
document.addEventListener("keydown", (e) => {
  if (e.altKey && (e.key === "r" || e.key === "R")) { e.preventDefault(); toggleRecord(); }
});

async function toggleRecord() {
  if (!stream) return;
  if (state === "recording") return stopRecording();
  if (state === "processing" || state === "countdown") return;
  if (qs("#countdown").checked) {
    setState("countdown");
    const ov = qs("#overlay");
    ov.hidden = false;
    for (const n of [3, 2, 1]) {
      if (state !== "countdown") { ov.hidden = true; return; }
      qs("#overlay-text").replaceChildren(el("span", { class: "countdown" }, String(n)));
      qs("#enable-cam").hidden = true;
      await new Promise((r) => setTimeout(r, 800));
    }
    ov.hidden = true;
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
    return showError(`This browser can't record video (${err.message}).`);
  }
  recorder.ondataavailable = (e) => e.data.size && chunks.push(e.data);
  recorder.onstop = onRecorded;
  recorder.start(250);
  recStart = Date.now();
  setState("recording");
  setSteps("record");
  qs("#job-status").textContent = "Recording. Sign your message, then press Stop.";
  recTimer = setInterval(() => {
    const s = Math.floor((Date.now() - recStart) / 1000);
    qs("#rec-time").textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  }, 250);
  const auto = Number(qs("#autostop").value);
  if (auto) autoStopTimer = setTimeout(stopRecording, auto * 1000);
}

function stopRecording() {
  clearInterval(recTimer);
  clearTimeout(autoStopTimer);
  if (recorder && recorder.state !== "inactive") recorder.stop();
}

async function onRecorded() {
  if (state === "idle") return; // cancelled
  const type = recorder.mimeType || "video/webm";
  const blob = new Blob(chunks, { type });
  chunks = [];
  const seconds = (Date.now() - recStart) / 1000;
  if (seconds < 0.8 || blob.size < 2000) return showError("That recording was too short. Hold Start for the whole message.", "record");
  setState("processing");
  setSteps("upload");
  qs("#job-status").textContent = `Uploading ${(blob.size / 1e6).toFixed(1)} MB…`;
  const form = new FormData();
  form.append("participant_id", me.id);
  form.append("video", blob, type.includes("mp4") ? "message.mp4" : "message.webm");
  try {
    currentJob = await api(`/api/rooms/${roomId}/translations`, { method: "POST", form });
    onJob(currentJob);
    pollTimer = setInterval(async () => {
      if (!currentJob) return clearInterval(pollTimer);
      try { onJob(await api(`/api/jobs/${currentJob.id}`)); } catch { /* job consumed or gone */ }
    }, 2500);
  } catch (err) {
    showError(err.message, "upload");
  }
}

const STATUS_TEXT = {
  transcoding: "Preparing video…",
  uploading: "Sending to Sign-Speak…",
  queued: "Waiting in Sign-Speak's queue…",
  in_progress: "Sign-Speak is translating your signing…",
};

function onJob(job) {
  if (!currentJob || job.id !== currentJob.id) return;
  currentJob = job;
  if (STATUS_TEXT[job.status]) {
    setSteps(job.status === "transcoding" || job.status === "uploading" ? "upload" : "translate");
    qs("#job-status").replaceChildren(pill("busy", STATUS_TEXT[job.status]),
      job.mode === "mock" ? el("span", { class: "tag mock", style: "margin-left:.5rem" }, "MOCK") : "");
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
    ? el("span", {}, "Original machine translation (kept for reference): ", el("q", {}, job.text))
    : el("span", {}, "Sign-Speak returned no text. Type what you signed, or sign it again."));
  const tags = [pill(job.mode === "mock" ? "warn" : "ok", job.mode === "mock" ? "MOCK translation" : `IRIS 5 · ${job.model}`)];
  if (job.video_seconds) tags.push(el("span", { class: "small muted" }, `${job.video_seconds.toFixed(1)} s of video`));
  qs("#review-tags").replaceChildren(...tags);
  const unc = job.assessment?.uncertain;
  qs("#uncertain").hidden = !unc;
  qs("#uncertain-reasons").textContent = unc ? job.assessment.reasons.join(" ") + " Check it, fix it, or sign it again." : "";
  qs("#job-status").textContent = "";
  draft.focus();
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
  setState(stream ? "idle" : "idle");
  setSteps("record");
}

qs("#cancel").addEventListener("click", async () => {
  const prev = state;
  setState("idle");
  if (prev === "recording") { clearInterval(recTimer); clearTimeout(autoStopTimer); recorder?.stop(); }
  if (currentJob) { try { await api(`/api/jobs/${currentJob.id}/cancel`, { method: "POST" }); } catch { /* ignore */ } }
  reset();
  qs("#job-status").textContent = "Cancelled. Nothing was sent.";
});

// ---------- send ----------
async function sendDraft() {
  const text = qs("#draft").value.trim();
  if (!text) { qs("#draft").focus(); return; }
  qs("#send").disabled = true;
  try {
    await api(`/api/rooms/${roomId}/messages`, { method: "POST", json: { participant_id: me.id, text, job_id: currentJob.id, share_correction: qs("#share-correction").checked } });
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
qs("#rerecord").addEventListener("click", () => { reset(); toggleRecord(); });
qs("#discard").addEventListener("click", () => { reset(); qs("#job-status").textContent = "Discarded. Nothing was sent."; qs("#record").focus(); });
qs("#retry").addEventListener("click", () => { reset(); qs("#record").focus(); });
qs("#type-instead").addEventListener("click", () => { reset(); qs("#typed-card").open = true; qs("#typed").focus(); });

qs("#typed-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = qs("#typed").value.trim();
  if (!text) return;
  await api(`/api/rooms/${roomId}/messages`, { method: "POST", json: { participant_id: me.id, text, source: "typed_text" } });
  qs("#typed").value = "";
});
qs("#typed").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); qs("#typed-form").requestSubmit(); } });

// ---------- privacy ----------
qs("#keep").addEventListener("change", (e) => api(`/api/rooms/${roomId}/retention`, { method: "POST", json: { keep: e.target.checked } }));
qs("#download").addEventListener("click", (e) => { if (!room.keep_transcript) { e.preventDefault(); announce("Turn on Keep transcript first."); } });
let clearArmed = false;
qs("#clear").addEventListener("click", async (e) => {
  if (!clearArmed) {
    clearArmed = true;
    e.target.textContent = "Press again to clear for everyone";
    setTimeout(() => { clearArmed = false; e.target.textContent = "Clear conversation"; }, 4000);
    return;
  }
  clearArmed = false;
  e.target.textContent = "Clear conversation";
  await api(`/api/rooms/${roomId}/clear`, { method: "POST" });
  announce("Conversation cleared.");
});

setState("idle");
setSteps("record");
