# Demo plan (video must be 3 minutes or less)

## Setup

* Laptop running BRIDGE (Linux or WSL2), braille display on USB, BRLTTY running.
* Window 1 (signer): `/signer`, external webcam pointed at the Deaf participant.
* Window 2 (braille): `/braille` on the same screen or a second monitor, so the audience sees the on-screen mirror of the real display.
* A phone filming the braille display's pins and the DeafBlind participant's hands.
* **No display available?** Use the virtual braille board instead: click **Open board in its own window** on the braille screen and put that window on a tablet (touch chords work) or the projector. It's labelled "Virtual board, not hardware" on screen, so say so in the video too.
* `.env` has a real `SIGN_SPEAK_API_KEY` (the header shows **Sign-Speak live**, not MOCK).

## Script (≈2:45)

| Time | Shot | What happens / caption |
|---|---|---|
| 0:00–0:20 | Both participants | "Maria is Deaf and signs ASL. James is DeafBlind and reads braille. They have no shared language… until now." |
| 0:20–0:50 | Signer screen | Maria presses **Start signing**, 3-2-1, signs "Hi, nice to meet you. Want to get coffee?", it auto-stops. Stepper: Upload → Translate (Sign-Speak IRIS 5). |
| 0:50–1:05 | Review card | English appears. Maria fixes one word. "BRIDGE never sends a translation the signer hasn't approved." |
| 1:05–1:30 | Close-up of the display | Pins rise: `Maria: Hi, nice to meet you…` in contracted UEB. James reads, pans with the thumb keys. Mirror on screen shows the same cells. |
| 1:30–2:00 | James's hands | James types "Yes! Where?" on the display's braille keys; dot 8 sends. "Written in braille, back-translated by liblouis." |
| 2:00–2:15 | Signer screen | Reply appears with timestamp, "Braille keyboard" tag. Maria signs back. |
| 2:15–2:35 | Architecture slide | Camera → Sign-Speak IRIS 5 → liblouis → BRLTTY → any of 50+ braille displays; and back. Modular profiles: speech, avatars next. |
| 2:35–2:45 | Closing | "Not a replacement for interpreters. A bridge for the everyday moments when no interpreter is there." |

## Submission form draft

* **Problem / who it's for:** Deaf signers and DeafBlind braille readers usually can't talk directly without an interpreter or SSP, and Texas has no paid SSP program. BRIDGE gives them a direct, two-way channel for everyday conversations.
* **What's new:** the whole app; the braille station (paging, compose, hardware fan-out); the Sign-Speak job pipeline with review-before-send and uncertainty flags; communication profiles.
* **How Sign-Speak is used:** `POST /v1/sign/translations` (model `iris.5.glance`, base64 MP4 input, Idempotency-Key), `GET /v1/sign/translations/{id}` polling with backoff, `POST …/cancel` on timeout/cancel. IRIS 5 is the only path from signing to text.
* **Technical verification:** repository with tests (54 incl. a live BRLTTY daemon), browser e2e script, demo video.
* **Install for judges (free through Jan 5, 2027):** README "Run it". Mock mode works with no key; the virtual braille board works with no hardware (touch, mouse or keyboard).
