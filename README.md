# BRIDGE

**A Deaf signer and a DeafBlind braille reader, one conversation, neither changing how they communicate.**

BRIDGE is a prototype for the [Sign-Speak IRIS 5 Accessibility Hackathon](https://www.sign-speak.com/hackathon).

A Deaf person signs a message to a camera. Sign-Speak's IRIS 5 API turns it into English, the signer checks it, and BRIDGE sends it to the DeafBlind reader, who reads it in braille. The reader answers in braille, and BRIDGE shows that as English on the signer's screen. No interpreter has to be in the room, and nobody has to learn the other person's language.

It's a web app. **Nobody installs anything.** The signer opens a link on a phone or laptop. The braille reader opens the same link on the computer or phone they already use with their screen reader (VoiceOver, JAWS or NVDA) and braille display.

![The braille reader's screen: the latest message, a reply box for screen-reader users, and the virtual braille board](docs/screenshots/braille-screen-reader.png)

```
 Deaf signer (any browser)            BRIDGE server (hosted)                          DeafBlind reader (any browser)
 ─────────────────────────            ──────────────────────                          ──────────────────────────────
 signs to camera ──video──▶ ffmpeg ──▶ Sign-Speak IRIS 5 (async job, polled)
                                         │ English text
 reviews/corrects ◀── draft ─────────────┘
 presses Send ─────────────▶ room ─────▶ the page announces it ──▶ their screen reader ──▶ their braille display
                                         (and liblouis braille on the virtual board)
 reads English ◀──────────── room ◀───── reply box ◀── their screen reader's braille input ◀── braille keys
```

## Put it online (about 10 minutes, free)

BRIDGE comes with a `Dockerfile` and a `render.yaml`, so [Render](https://render.com) can build it straight from this repository.

1. Sign up at render.com with your GitHub account.
2. Choose **New** > **Blueprint**, then pick this repository. Render reads `render.yaml`.
3. Render asks for two values:
   * `SIGN_SPEAK_API_KEY`: your key, starting `s8k_sk_`. Leave it empty to run in the labelled MOCK mode.
   * `BRIDGE_ACCESS_CODE`: a word people must type to join, for example `coffee-42`. This stops strangers who find the link from spending your Sign-Speak credit. Use one.
4. Press **Apply**. After a few minutes you get a link like `https://bridge-xxxx.onrender.com`.

To have a conversation, send both people the link, the access code and a room code you choose (for example `sven`).

* **Signer:** open the link, choose **I sign (ASL)**, and allow the camera. Phones work because Render serves HTTPS.
* **Braille reader:** open the link and choose **I read braille**. In Chrome or Edge, press **Connect display** to have BRIDGE drive your display directly. Otherwise, use your screen reader as usual. New messages are announced, and your screen reader puts them on your display. Type your reply in the reply box with your display's braille keys and press Enter.
* **No display handy?** The braille screen also has a virtual braille board with raised pins and an 8-key Perkins keyboard. See [below](#the-virtual-braille-board).

Things to know about the free plan:

* It sleeps after 15 minutes without visitors. The first visit after that takes about a minute.
* Conversations live only in the server's memory. A restart or a sleep wipes them, which is also how BRIDGE keeps your data from piling up.
* Keep it to one instance. Rooms aren't shared between servers.
* Credit guards, all adjustable in Render's Environment tab: `BRIDGE_MAX_CLIP_SECONDS` (30, the longest recording sent for translation) and `BRIDGE_MAX_TRANSLATIONS_PER_HOUR` (30, for the whole server).

**Any other Docker host** (Fly.io, a VPS, your own PC) works the same way:

```bash
docker build -t bridge .
docker run -p 8000:8000 -e SIGN_SPEAK_API_KEY=s8k_sk_... -e BRIDGE_ACCESS_CODE=coffee-42 bridge
```

## Three ways to connect a braille display

| | **Connect it to the web page (direct)** | **Your own screen reader** | **Display plugged into the BRIDGE computer (kiosk)** |
|---|---|---|---|
| Who it suits | Anyone on Chrome or Edge with a display that speaks HID braille | Braille readers on any device, any browser | A front desk or demo table |
| How | Press **Connect display** on the braille screen and pick the display. The page talks to it over USB or Bluetooth through WebHID | Open the link with VoiceOver (iPhone, iPad, Mac), JAWS or NVDA (Windows) running, as on any website | BRIDGE runs on a Linux PC or Raspberry Pi with BRLTTY, and the display is on its USB |
| Who writes the braille | BRIDGE (liblouis, UEB Grade 2 by default) | The reader's screen reader, with their own settings | BRIDGE (liblouis) |
| Keys | BRIDGE reads them: dot keys type, dot 8 sends, dot 7 deletes, routing keys move the cursor, pan keys scroll | Replies go in a plain text box, typed with the screen reader's braille input | Same as direct, through BRLTTY |
| Limits | Chrome or Edge only (not Safari, iPhone or Firefox). The display must support the HID braille standard (many newer ones do; some need "HID mode" switched on). Turn the screen reader's braille output off first | None beyond the screen reader | Needs Linux and BRLTTY |

BRIDGE shows the direct option when the browser supports it, and the screen-reader box always. If a display was connected before, the page reconnects it on the next visit without asking.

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
| Screen-reader path (VoiceOver/JAWS/NVDA read the page and type replies): **the main way in** | ✅ Built with live regions and a plain reply box, first on the braille screen. ⚠️ **Not yet tried with a real screen reader and display** | axe-core scan: 0 WCAG 2.1 AA violations, light and dark; browser e2e sends a reply through the box |
| **Braille display connected to the web page (WebHID, HID braille usage page 0x41)**: reads the display's own descriptor for its cell count and keys, writes cells, reads dot keys, space, routing keys, pan, rocker, joystick and d-pad | ✅ Working against a fake HID braille display that describes itself like Apple's published example. ⚠️ **Not yet tried on a physical display** | `scripts/hid_check.py`: connect, cells on the pins, pan, chords, routing, send, disconnect, reconnect on reload, 6-dot displays, unsupported browsers |
| WebHID details matched to NVDA's `hidBrailleStandard` driver: a row split over several output reports, the display's live "number of cells" value, 8-dot vs 6-dot cells | ✅ Working against fake descriptors | `scripts/hid_check.py` |
| Every message shows the exact braille cells sent to the reader's display, drawn as raised dots under the print | ✅ Working | Browser e2e and screenshots |
| Sign-Speak credit meter (`GET /usage`, rolling 30 days) and billed seconds per clip | ✅ Parsed against the OpenAPI spec. ⚠️ **Needs your key to show real numbers** | `tests/test_signspeak.py`, `tests/test_api.py` |
| Hosting: Docker image, Render blueprint, one braille station per room, access code, credit guards | ✅ Image built and run the way Render runs it (`PORT`, non-root user); full conversation passes against it. ⚠️ **Not deployed to Render yet** | `docker build`, then `scripts/e2e_browser.py` and `scripts/board_check.py` against the container |
| **Virtual braille board** (stand-in for a display): raised 8-dot pins, cursor routing key over every cell, thumb pan keys, 8-key Perkins deck with space bar, sizes 14/20/32/40/80, pop-out window for a tablet or projector | ✅ Working, always labelled "Virtual board, not hardware" with a dashed outline | `scripts/board_check.py` (chords with several fingers at once, sticky dots with a mouse, routing, space chords, resize, pop-out), API and station tests |
| Full two-way conversation | ✅ Working end to end in Chrome, both hosted-style (container) and through a real BRLTTY daemon | `scripts/e2e_browser.py` |

## Why this stack

* **A web app first.** DeafBlind braille readers already have a screen reader and display set up the way they like it. Meeting them in a browser means no install, no new hardware, and no Linux.
* **Python 3.12 + FastAPI on the server.** **liblouis** (braille translation) and **BrlAPI** (BRLTTY's client API that talks to 50+ display families over USB, Bluetooth and serial) both ship official Python bindings, which powers the virtual board and the optional kiosk mode. The server also keeps the Sign-Speak key away from browsers.
* **Plain HTML, CSS and ES modules in the browser, no build step.** Semantic HTML is the most reliable thing for screen readers, there's nothing to compile on the demo machine, and judges can read the source.
* **WebSockets** push job progress, messages and the live braille display state to every screen.
* **ffmpeg** turns whatever the browser records into a small MP4 that Sign-Speak's docs show working.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the design and [docs/HARDWARE.md](docs/HARDWARE.md) for the braille research and setup.

## Run it on Linux (kiosk mode or development)

Only needed to develop BRIDGE, or to drive a braille display plugged into the BRIDGE computer itself. Ubuntu, Debian and Raspberry Pi OS work best, because BRLTTY is native there.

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

**Windows:** for everyday use, use the hosted link with NVDA or JAWS. To run the server itself on Windows, use Docker Desktop (see above) or WSL2. liblouis needs extra setup natively. The fastest path to a working demo on Windows is WSL2 plus `usbipd-win` to pass the display through, or a Raspberry Pi. Both are covered in [docs/HARDWARE.md](docs/HARDWARE.md).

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
.venv/bin/python -m pytest                                  # 60 tests, includes a live BRLTTY daemon
.venv/bin/python scripts/e2e_browser.py http://127.0.0.1:8000   # two Chrome windows, full conversation
.venv/bin/python scripts/board_check.py http://127.0.0.1:8001  # virtual board (server started with BRIDGE_BRAILLE_ADAPTERS=simulator)
.venv/bin/python scripts/hid_check.py http://127.0.0.1:8001    # display connected to the page over WebHID (fake HID braille device)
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
* **Public links:** set `BRIDGE_ACCESS_CODE` so only people you've told can join. Recordings over `BRIDGE_MAX_CLIP_SECONDS` are refused before they reach Sign-Speak, and the whole server stops sending after `BRIDGE_MAX_TRANSLATIONS_PER_HOUR` in an hour.
* **Still a prototype:** there are no user accounts. Room codes aren't passwords, so use the access code on any public link, and pick room codes that are hard to guess. See [docs/AUDIT.md](docs/AUDIT.md).

## Not a replacement for interpreters

Automated sign recognition can miss or misread signs. BRIDGE makes the signer review every message, flags uncertain translations, and says so on every screen: for medical, legal, emergency or other high-stakes conversations, use a qualified ASL interpreter or a DeafBlind interpreter / Support Service Provider.

## Screenshots

| Signer reviews the translation | Braille reader: the message in print and braille | Reply arrives, with the braille it was |
|---|---|---|
| ![](docs/screenshots/04-review.png) | ![](docs/screenshots/05-braille-received.png) | ![](docs/screenshots/07-signer-got-reply.png) |

| Writing a reply on the braille keys | Virtual board in its own window | Start page |
|---|---|---|
| ![](docs/screenshots/06-braille-composing.png) | ![](docs/screenshots/virtual-board-popout.png) | ![](docs/screenshots/01-home.png) |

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
static/js/hid-braille.js  Drives a display connected to the page (WebHID + HID braille descriptor parsing)
static/                Plain HTML/CSS/JS pages: start, signer, braille station, pop-out board
tests/                 pytest: API, Sign-Speak contract, braille, station, live BRLTTY daemon
scripts/               BRLTTY test display, browser end-to-end, board check, accessibility scan, live API smoke test
docs/                  ARCHITECTURE, HARDWARE (braille research and setup), DEMO (video script), AUDIT
Dockerfile, render.yaml  Hosting: the image, and Render's one-click blueprint
```

## Credits

* [Sign-Speak](https://www.sign-speak.com/) IRIS 5 for ASL recognition.
* [liblouis](https://liblouis.io/) for braille translation and [BRLTTY](https://brltty.app/) / BrlAPI for braille displays. Both are LGPL and are used as installed system libraries, not bundled.
* [Atkinson Hyperlegible Next and Mono](https://www.brailleinstitute.org/freefont/), made for the Braille Institute, under the SIL Open Font License (`static/fonts/OFL-LICENSE.txt`).

## License

BRIDGE's own code is released under the [MIT License](LICENSE). liblouis and BRLTTY keep their own LGPL licenses, and the Atkinson Hyperlegible fonts keep the SIL Open Font License.
