# Architecture

## Shape

One BRIDGE server runs next to the braille display (it owns the hardware). Everyone else joins from a browser.

```
                 ┌───────────────────────── BRIDGE server (Python / FastAPI) ─────────────────────────┐
 Signer browser  │                                                                                     │
 ─ camera ───────┼─▶ POST /api/rooms/{room}/translations ─▶ media.normalise_video (ffmpeg)             │
 ─ review/send ──┼─▶ POST /api/rooms/{room}/messages        └▶ signspeak.LiveSignSpeak / MockSignSpeak │──▶ api.sign-speak.com
                 │         │                                    create → poll (backoff) → assess        │
                 │         ▼                                                                           │
                 │   conversation.Room ── Hub.deliver ──▶ per-recipient outputs                        │
                 │         ▲                    │                                                       │
 Braille browser │         │                    └──▶ braille.station.BrailleStation                    │
 ─ Perkins keys ─┼─▶ POST /api/braille/input ──▶   (reading position, pages, compose buffer)          │
 ─ SR reply box ─┼─▶ POST /api/braille/reply-text  │ liblouis translate / back-translate              │
                 │                                 ├──▶ BrlapiAdapter ──▶ BRLTTY ──▶ display (USB/BT)   │
 All browsers ◀──┼── WebSocket /ws/{room}: room,    ├──▶ NvdaAdapter ──▶ NVDA ──▶ display (Windows)      │
                 │   message, job, braille events  └──▶ SimulatorAdapter (on-screen, labelled)          │
                 └─────────────────────────────────────────────────────────────────────────────────────┘
```

## Modules

| File | Responsibility |
|---|---|
| `bridge/config.py` | Env/.env settings. The Sign-Speak key never leaves this process. |
| `bridge/signspeak.py` | Live client (base64 or file upload, Idempotency-Key, retry on 429/5xx with Retry-After, error code mapping), mock client with identical lifecycle, `poll_until_done` (backoff, timeout → remote cancel), `assess` (uncertainty). |
| `bridge/media.py` | Sniff MP4/WebM, transcode to H.264 MP4 without audio, measure duration, delete temp files. |
| `bridge/conversation.py` | Rooms, participants, **communication profiles** (input modality + output modalities), messages with provenance (`original_text`, `edited`, translation metadata, braille cells). |
| `bridge/braille/translator.py` | liblouis wrapper (UEB G1/G2, EBAE, computer braille) + labelled fallback. |
| `bridge/braille/station.py` | The braille reader's state machine: messages, 40-cell word-wrapped pages, compose buffer, unread indicator, fan-out to adapters. |
| `bridge/braille/devices/*` | `BrailleAdapter` interface; BrlAPI, NVDA, and the virtual braille board (`simulator.py`) implementations. The board's on-screen keys send the same `InputEvent`s as a display's keys (dots, space, routing, pan), so the station logic can't tell them apart. |
| `bridge/main.py` | HTTP + WebSocket API, job orchestration, delivery routing. |
| `static/` | Three screens: home/profile, signer, braille. No build step. |

## Hosting and braille stations

BRIDGE is meant to be used from a hosted link (see the README's "Put it online"). That shapes two things:

* **One braille station per room.** A station is a braille reader's display state: which message and page they're on, and the reply they're writing. Every room gets its own, so one server carries many conversations at once. The virtual board and the screen-reader reply box both work through the room's station.
* **Hardware on the server is shared, one room at a time.** If the server itself has a display attached through BRLTTY or NVDA (kiosk mode, `BRIDGE_BRAILLE_ADAPTERS` includes `brlapi` or `nvda`), the first braille reader to join while it's free gets it. Readers in other rooms get a virtual station. When the kiosk reader leaves, the display goes back to "BRIDGE ready".
* **Readers' own screen readers do their own braille.** A screen-reader user's display is driven by VoiceOver, JAWS or NVDA on their device, from the page's live region. BRIDGE never sees their hardware, which is what lets it work with any display those screen readers support.

* **Or the page drives the reader's display itself.** In Chrome and Edge, the braille screen can connect to a HID braille display through WebHID. The browser writes the station's cells to it and posts its key presses to the server as the same input events every other display sends. The station only learns the display's size, through `/api/braille/web-device`.

The hosted image (`Dockerfile`) installs liblouis and ffmpeg but not BRLTTY, and runs with `BRIDGE_BRAILLE_ADAPTERS=simulator`.

## Translation job lifecycle

`transcoding → uploading → queued → in_progress → completed | failed | canceled | timeout`

* The first four mirror Sign-Speak's own statuses (`queued`, `in_progress`, `completed`, `failed`, `canceled`); `transcoding`/`uploading` are BRIDGE-side.
* Progress reaches the signer over WebSocket, with a 2.5 s HTTP poll as backup.
* `BRIDGE_TRANSLATION_TIMEOUT` (default 120 s): on timeout BRIDGE cancels the remote job so it stops billing.
* A completed job becomes a **draft**. Nothing is delivered until the signer presses Send. The machine text is stored as `original_text`; if the signer edits it the message is marked *Corrected by signer* and both versions are visible.
* **Uncertainty**: low segment confidence (if the API returns one), empty output, or too few words for the length of the video. The review card and the delivered message both say so.

## Communication profiles (the extensibility point)

Every participant has one input modality and one or more outputs:

| Inputs | Outputs |
|---|---|
| `asl_video` ✅ · `braille_keys` ✅ · `typed_text` ✅ · `speech` (planned) | `visual_text` ✅ · `braille_display` ✅ · `speech` ✅ (browser TTS) · `large_print` ✅ · `sign_avatar` (planned, Sign-Speak `/sign/generations`) |

A message is stored once in English and rendered per recipient. Adding speech-to-text means one new input handler (Sign-Speak's `/audio/transcriptions` fits). Adding a signing avatar means one output renderer calling `/sign/generations`. Neither touches the braille or signer code.

## Why async jobs (not Sign-Speak's real-time WebRTC) for the MVP

Sign-Speak also offers `POST /realtime/calls` (WebRTC). The async API is the better MVP fit: a braille reader receives whole, reviewed messages anyway, review-before-send needs a complete translation, and it's simpler to make reliable for a demo. Real-time captions for the signer's own preview are a good next step.

## Security notes

* Each participant gets a secret token at join (`X-Bridge-Token` header, `?token=` on the WebSocket). Ids are public, tokens aren't. Braille endpoints also check that the caller owns the braille station, and only one online person can own it.
* Events are scoped: room events go to that room, translation drafts go only to their author, and the braille display state goes only to the station's room. `/api/health` and `/api/config` carry no conversation content.
* Secret key server-side only. If BRIDGE is ever deployed with a browser talking to Sign-Speak directly, use a publishable `s8k_pk_` key with a per-key quota (per Sign-Speak's auth docs).
* This is a local/LAN prototype: no accounts, room codes aren't passwords. Put it behind real auth and HTTPS before exposing it to the internet.
