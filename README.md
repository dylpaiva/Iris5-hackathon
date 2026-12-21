# BRIDGE

**A Deaf signer and a DeafBlind braille reader, one conversation, neither changing how they communicate.**

BRIDGE is a prototype for the [Sign-Speak IRIS 5 Accessibility Hackathon](https://www.sign-speak.com/hackathon).

A Deaf person signs a message to a camera. Sign-Speak's IRIS 5 API turns it into English, the signer checks it, and BRIDGE sends it to a refreshable braille display as contracted braille. The DeafBlind reader answers on the display's braille keys, and BRIDGE turns that back into English on the signer's screen. No interpreter has to be in the room, and nobody has to learn the other person's language.

![The virtual braille board: raised pins, routing keys, and an 8-key Perkins keyboard](docs/screenshots/virtual-board.png)

**Try it in two minutes, with no API key and no braille hardware:**

```bash
sudo apt install python3-louis liblouis-data ffmpeg python3-venv
python3 -m venv --system-site-packages .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m bridge          # open http://127.0.0.1:8000 in two windows
```

Join one window as **I sign (ASL)** and the other as **I read braille**, with the same room code. Without a key, translations come from a clearly labelled MOCK mode. Without a display, the braille reader uses the virtual braille board.

```
 Deaf signer                          BRIDGE server                                DeafBlind reader
 ───────────                          ─────────────                                ────────────────
 signs to camera ──video──▶ ffmpeg ──▶ Sign-Speak IRIS 5 (async job, polled)
                                         │ English text
 reviews/corrects ◀── draft ─────────────┘
 presses Send ─────────────▶ router ──▶ liblouis (UEB Grade 2) ──▶ BrlAPI ──▶ BRLTTY ──▶ refreshable display
                                                                                             │ braille keys
 reads English ◀────────────── router ◀── liblouis back-translation ◀── BrlAPI ◀──────────────┘
```

## What works today (verified in this repo)

| Piece | Status | How it was verified |
|---|---|---|
| Camera capture (MediaRecorder, MP4 or WebM) | ✅ Working | Real Chrome with a fake camera device, `scripts/e2e_browser.py` |
| Video normalisation (ffmpeg → H.264 MP4, audio stripped, temp files deleted) | ✅ Working | `tests/test_api.py` |
| Sign-Speak IRIS 5 client: create job (with `hint` = participant names), poll, cancel, retries, error mapping, opt-in `/feedback` corrections | ✅ Request/response shapes checked against Sign-Speak's OpenAPI spec; live server reached and its auth errors handled. ⚠️ **No real translation run yet (needs your key)** | `tests/test_signspeak.py`; `scripts/live_smoke.py` against api.sign-speak.com returned the expected `401 invalid_api_key` |
| Mock translation mode | ✅ Working, labelled **MOCK** everywhere it appears | Same job lifecycle as the real API |
| Review and correct before sending; original kept; uncertainty warnings | ✅ Working | Browser e2e + API tests |
| English ⇄ braille (liblouis 3.29, UEB Grade 1 and 2, EBAE, 8-dot computer braille) | ✅ Working | Round-trip tests: capitals, numbers, times, phone numbers, punctuation |
| **Output to a braille display through BRLTTY/BrlAPI** | ✅ Working with BRLTTY's software display driver, ⚠️ **not yet tried on a physical display** | `tests/test_brlapi_integration.py` starts a real BRLTTY daemon and checks the cells it renders |
| **Braille keys from the display back into BRIDGE** | ✅ Working through BRLTTY | Same test: keys pressed on the BRLTTY display arrive in BRIDGE's reply buffer |
| NVDA (Windows) adapter | ⚠️ Written against NVDA's documented Controller Client API, **untested** | No Windows machine available |
| Screen-reader path (NVDA/JAWS/VoiceOver read the page and type replies) | ✅ Built with live regions and a plain reply box | axe-core scan: 0 WCAG 2.1 AA violations, light and dark |
| **Virtual braille board** (stand-in for a display): raised 8-dot pins, cursor routing key over every cell, thumb pan keys, 8-key Perkins deck with space bar, sizes 14/20/32/40/80, pop-out window for a tablet or projector | ✅ Working, always labelled "Virtual board, not hardware" with a dashed outline | `scripts/board_check.py` (chords with several fingers at once, sticky dots with a mouse, routing, space chords, resize, pop-out), API and station tests |
| Full two-way conversation | ✅ Working end to end in Chrome, through a real BRLTTY daemon | `scripts/e2e_browser.py` |

## Why this stack

* **Python 3.12 + FastAPI on the server.** The two pieces that matter most for real hardware, **liblouis** (braille translation) and **BrlAPI** (BRLTTY's client API that talks to 50+ display families over USB, Bluetooth and serial), both ship official Python bindings. Putting them in the server means one process owns the display, the translation and the Sign-Speak key.
* **Plain HTML, CSS and ES modules in the browser, no build step.** Semantic HTML is the most reliable thing for screen readers, there's nothing to compile on the demo machine, and judges can read the source.
* **WebSockets** push job progress, messages and the live braille display state to every screen.
* **ffmpeg** turns whatever the browser records into a small MP4 that Sign-Speak's docs show working.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the design and [docs/HARDWARE.md](docs/HARDWARE.md) for the braille research and setup.

## Run it

Linux (Ubuntu/Debian/Raspberry Pi OS) is the recommended demo platform, because BRLTTY is native there.

```bash
# 1. System packages: braille stack + video tools
sudo apt install brltty python3-brlapi python3-louis liblouis-data ffmpeg python3-venv

# 2. Python env (--system-site-packages lets the venv see the apt-installed louis/brlapi bindings)
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements.txt

# 3. Configure
cp .env.example .env          # add SIGN_SPEAK_API_KEY=s8k_sk_... for live mode; leave blank for mock mode

# 4. Start
.venv/bin/python -m bridge    # http://127.0.0.1:8000
```

Open two windows: one joins as **I sign (ASL)**, the other as **I read braille**, same room code.

**No braille display handy?** Run BRLTTY's software display in another terminal and point BRIDGE at it:

```bash
python3 scripts/virtual_display.py              # shows the "display" live in this terminal
BRLAPI_HOST=:7 .venv/bin/python -m bridge       # BRIDGE reports it as "BRLTTY virtual display"
```

**A camera on another device (phone, tablet)?** Browsers only allow cameras on HTTPS or localhost:

```bash
scripts/make_cert.sh                            # self-signed cert for this machine's LAN IP
.venv/bin/python -m bridge --https --host 0.0.0.0
```

**Windows:** the app runs (mock mode, simulator, NVDA adapter), but liblouis needs extra setup there. The fastest path to a working demo on Windows is WSL2 plus `usbipd-win` to pass the display through, or a Raspberry Pi. Both are covered in [docs/HARDWARE.md](docs/HARDWARE.md).

## Check the live Sign-Speak API with your key

```bash
SIGN_SPEAK_API_KEY=s8k_sk_... .venv/bin/python scripts/live_smoke.py                # lists models, uses no credit
SIGN_SPEAK_API_KEY=s8k_sk_... .venv/bin/python scripts/live_smoke.py clip.mp4       # translates one clip
```

## The virtual braille board

When no braille display is plugged in, the braille screen shows a **virtual braille board**. It's built to behave like the real thing, so the whole conversation can be tested and demoed without hardware:

* **Cells with raised pins.** It shows exactly the cells the server would send to a physical display (8 dots each, contracted UEB by default). Hover a cell to see its dots.
* **Cursor routing keys.** There's a small key above every cell. While you write a reply, pressing one moves the editing cursor there (the cursor is dots 7 and 8, and it blinks). Typing inserts at the cursor and Backspace deletes before it. Routing keys on a real display do the same thing through BRLTTY.
* **Thumb keys** at each end pan through long messages. The Previous, Next and Newest buttons move between messages.
* **An 8-key Perkins deck** laid out like a display's keyboard: dots 7 3 2 1 and 4 5 6 8, with a space bar underneath.
  * **Keyboard:** click the deck, then use F D S J K L (dots 1 to 6), A (dot 7) and ; (dot 8). Hold a cell's keys together and release to type it.
  * **Touch screen:** press several keys at once with your fingers and lift to type.
  * **Mouse:** turn on **Sticky dots**, click the dots you want, then press **Type cell**.
  * **Space chords:** Space plus dot 7 (or Space plus B) is backspace. Space plus dot 8 (or Space plus E) sends. Enter and Backspace on a keyboard also work.
* **Sizes 14, 20, 32, 40 and 80 cells,** the common display lengths. A connected display always sets its own size.
* **Open board in its own window** puts the board on a second screen, like a tablet in front of the braille reader or the projector during a demo. It uses the station's session from the window that opened it, so no secret goes in a link.

It is always labelled **Virtual board, not hardware** and has a dashed outline. When a real display is connected, the same board becomes a mirror of that display.

## Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest                                  # 54 tests, includes a live BRLTTY daemon
.venv/bin/python scripts/e2e_browser.py http://127.0.0.1:8000   # two Chrome windows, full conversation
.venv/bin/python scripts/board_check.py http://127.0.0.1:8001  # virtual board (server started with BRIDGE_BRAILLE_ADAPTERS=simulator)
npm i --prefix /tmp/axe axe-core@4 && .venv/bin/python scripts/a11y_check.py http://127.0.0.1:8000 /tmp/axe/node_modules/axe-core/axe.min.js
```

## Privacy and security

* **Video:** held in server memory while it's converted and uploaded, then dropped. Large uploads are briefly spooled to a temp file by the web framework; BRIDGE closes (deletes) it right after reading, and ffmpeg's temp files are deleted as soon as it finishes. Audio is stripped before anything leaves the machine.
* **Conversations:** in memory only. **Clear conversation** wipes the room for everyone, **Leave** removes you, and stopping the server wipes everything. Idle empty rooms are deleted after 12 hours; unsent drafts after 15 minutes.
* **Transcripts:** downloadable only after **everyone** in the conversation ticks "I agree to keeping a transcript". One person can't decide for the others.
* **Drafts are private:** a translation is only visible to the signer until they press Send.
* **Sign-Speak:** keeps translation results for up to 30 days on its side (per its docs). Participant names are sent as a `hint` to help with fingerspelled names. Corrections are sent to Sign-Speak only if the signer ticks the opt-in box.
* **Access:** joining gives each browser tab a secret token (kept in `sessionStorage`, never in a URL). Every API call and the WebSocket need it, so knowing a room code or someone's id isn't enough to read or post. Braille controls only work for the braille participant. The token header also blocks cross-site request forgery.
* **Hardening:** strict Content-Security-Policy (no inline scripts or styles, no third-party hosts; the font is self-hosted), uploads must be real MP4/WebM, and ffmpeg is pinned to that demuxer with local-file I/O only.
* **Secrets:** the Sign-Speak key stays on the server; `/api/config` only says whether one is set.
* **Still a prototype:** run it on a trusted network. Room codes aren't passwords, and there are no user accounts. See [docs/AUDIT.md](docs/AUDIT.md).

## Not a replacement for interpreters

Automated sign recognition can miss or misread signs. BRIDGE makes the signer review every message, flags uncertain translations, and says so on every screen: for medical, legal, emergency or other high-stakes conversations, use a qualified ASL interpreter or a DeafBlind interpreter / Support Service Provider.

## Screenshots

| Signer reviews the translation | Braille station mirroring BRLTTY | Reply arrives |
|---|---|---|
| ![](docs/screenshots/04-review.png) | ![](docs/screenshots/05-braille-received.png) | ![](docs/screenshots/07-signer-got-reply.png) |

| Writing a reply on the braille keys | Virtual board in its own window |
|---|---|
| ![](docs/screenshots/06-braille-composing.png) | ![](docs/screenshots/virtual-board-popout.png) |

## Project layout

```
bridge/
  main.py              FastAPI app: rooms, tokens, messages, translation jobs, WebSocket events
  signspeak.py         Sign-Speak IRIS 5 client (live) and the labelled mock, job polling, confidence checks
  media.py             ffmpeg: browser video -> small H.264 MP4, audio stripped
  conversation.py      Participants, communication profiles, consent, transcripts
  braille/
    translator.py      liblouis English <-> braille (UEB Grade 1/2, EBAE, computer braille)
    station.py         The braille reader's display: paging, reply buffer, cursor, routing keys
    devices/           Adapters: brlapi (BRLTTY, 50+ display families), nvda (Windows), simulator (virtual board)
static/                Plain HTML/CSS/JS pages: start, signer, braille station, pop-out board
tests/                 pytest: API, Sign-Speak contract, braille, station, live BRLTTY daemon
scripts/               BRLTTY test display, browser end-to-end, board check, accessibility scan, live API smoke test
docs/                  ARCHITECTURE, HARDWARE (braille research and setup), DEMO (video script), AUDIT
```

## Credits

* [Sign-Speak](https://www.sign-speak.com/) IRIS 5 for ASL recognition.
* [liblouis](https://liblouis.io/) for braille translation and [BRLTTY](https://brltty.app/) / BrlAPI for braille displays. Both are LGPL and are used as installed system libraries, not bundled.
* [Atkinson Hyperlegible](https://www.brailleinstitute.org/freefont/) by the Braille Institute, under the SIL Open Font License (`static/fonts/OFL-LICENSE.txt`).

## License

BRIDGE's own code is released under the [MIT License](LICENSE). liblouis and BRLTTY keep their own LGPL licenses, and the Atkinson Hyperlegible font keeps the SIL Open Font License.
