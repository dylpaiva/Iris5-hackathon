# Braille hardware: research, decision, setup

## 1. The pieces are different things

| Layer | Job | Examples |
|---|---|---|
| **Braille translator** | Print English ⇄ braille cells (contractions, capitals, numbers, punctuation) | **liblouis** (used by NVDA, BRLTTY, Orca, ChromeVox, JAWS-adjacent tools), Duxbury |
| **Display driver** | Speaks one manufacturer's protocol over USB / Bluetooth / serial / HID; raises and lowers pins; reports key presses | **BRLTTY** (Linux, also macOS/Windows builds, ChromeOS), NVDA's built-in drivers, JAWS drivers, Apple's VoiceOver |
| **Screen reader** | Decides *what* to show (focused control, page text) and routes braille keyboard input as typing | NVDA, JAWS, Narrator, VoiceOver, Orca |
| **The display** | Pins + keys | Focus 40, Brailliant BI 40X, APH Mantis Q40 / Chameleon 20, Orbit Reader 20/40, HIMS BrailleSense… |

BRIDGE has to own the translator choice (so it can show contracted UEB and back-translate replies) and then hand cells to a driver through a **documented** API. We never talk vendor protocols directly.

## 2. Options evaluated

| Option | What it is | Verdict |
|---|---|---|
| **BRLTTY + BrlAPI** | Open-source driver daemon for 50+ display families. BrlAPI is its documented client API: take over the display (`enterTtyModeWithPath`), write dots (`writeDots`), read keys (`readKeyWithTimeout`), including braille-keyboard dots (`KEY_CMD_PASSDOTS`), panning and routing keys. Official Python bindings. | **Primary adapter.** Verified here against a running BRLTTY daemon, both directions. Same code path as a physical display: only the BRLTTY driver underneath changes. |
| **NVDA Controller Client** | NV Access's documented DLL for other apps: `nvdaController_brailleMessage`, `nvdaController_speakText`, `nvdaController_testIfRunning`. NVDA keeps driving the display with the user's own drivers and tables. Braille input arrives as typing in the focused field. | **Windows adapter**, written, untested (no Windows box). Best for people who already use NVDA daily. |
| **Screen reader reading the web page** | Any screen reader + display reads BRIDGE's live region and types replies into a normal text box. | **Built in.** Zero setup for existing NVDA/JAWS/VoiceOver users. Less control over what's on the display. |
| **USB HID Braille (HID Usage Page 0x41) via WebHID** | A standard HID usage page for braille displays (2018). Newer displays (Orbit, recent Focus/Brailliant, Mantis) support it; Windows 11 Narrator, ChromeOS and others use it. Chrome's WebHID could talk to it directly from the page. | **Best future adapter** (browser-only, no install). Not built yet: needs a display to test report descriptors against. |
| **Vendor SDKs** | Some vendors publish SDKs (e.g. HumanWare/Freedom Scientific developer docs) but coverage varies and they're per-brand. | Not needed: BRLTTY already covers them through documented drivers. |
| **Bluetooth** | BRLTTY supports Bluetooth displays directly (`braille-device bluetooth:XX:XX:XX:XX:XX:XX`), NVDA does too. | Covered by the BRLTTY adapter. USB is more reliable for a live demo. |
| Reverse-engineering a vendor protocol | | **Not done and not needed.** |

**Decision:** BRIDGE translates with liblouis itself, then sends dot patterns to the display through BrlAPI. On Windows it can instead hand print text to NVDA. A virtual braille board (raised pins, routing keys, an 8-key Perkins deck) stands in for a display during development and demos, and is always labelled as virtual.

## 3. Recommended demo rig

1. **A Linux laptop or a Raspberry Pi 4/5** (Raspberry Pi OS / Ubuntu) running the BRIDGE server, with the braille display plugged in by USB.
2. **The signer's camera** on the same machine (external webcam) or on another device over HTTPS (`scripts/make_cert.sh`).
3. **Borrow a display** if you don't own one. Ask the Texas Deafblind Project at TSBVI, iCanConnect Texas, Region 17 ESC in Lubbock, or a DeafBlind tester who can bring their own. Check the model is in BRLTTY's supported list (https://brltty.app/doc/Drivers/).

### Linux setup

```bash
sudo apt install brltty python3-brlapi python3-louis liblouis-data
# Plug in the display, then check BRLTTY found it:
sudo systemctl restart brltty
journalctl -u brltty -n 30          # look for "Braille Display Dimensions: 40 columns"
# Let your user connect to BrlAPI:
sudo usermod -aG brlapi "$USER"     # log out and back in (or run BRIDGE with sudo for a quick test)
```

If BRLTTY doesn't pick the display automatically, set it in `/etc/brltty.conf`, for example:

```
braille-driver fs          # fs = Freedom Scientific Focus; hw = HumanWare; ht = Handy Tech; bm = Baum; ...
braille-device usb:
```

Then start BRIDGE. Within 3 seconds the braille screen shows **Braille display connected · <driver> via BRLTTY · 40 cells**. Unplugging flips it to **Not connected** and the virtual board keeps working; plugging back in reconnects automatically.

**Desktop Linux note:** while BRIDGE is connected, it owns the display (BrlAPI tty mode). Stop BRIDGE to give it back to Orca or the console.

### Windows options

* **NVDA path (simplest for NVDA users):** download the NVDA Controller Client from NV Access (it's in the NVDA source release under `extras/controllerClient`), put `nvdaControllerClient.dll` in `vendor/x64/`, and in NVDA set *Braille → Show messages → Show indefinitely*. BRIDGE shows **NVDA screen reader: Connected** when NVDA is running. Replies: focus the reply box and type with the display's keys; NVDA back-translates.
* **WSL2 + usbipd-win:** run BRIDGE and BRLTTY inside Ubuntu on WSL2 and attach the display with `usbipd attach --wsl --busid <id>`. Then follow the Linux steps.
* **liblouis on native Windows:** the liblouis project publishes Windows builds with the Python bindings; without them BRIDGE falls back to a built-in uncontracted translator and says so in the UI.

### Direct from the web page (WebHID)

Since the USB-IF published the HID braille usage page (0x41) in 2018, many displays describe themselves to the computer in a standard way: how many cells they have, and which bits are dot keys, the space bar, routing keys and panning keys. Chrome and Edge let a web page talk to such a device through WebHID, after the user picks it in a browser prompt.

BRIDGE uses that in `static/js/hid-braille.js`:

* It reads the device's report layout from `HIDDevice.collections`. Nothing is hard-coded per model.
* Cells go out as one output report, one byte per cell (bit 0 = dot 1, the same layout as Unicode braille and BrlAPI). A 6-dot display (logical maximum 63) never gets dots 7 and 8.
* Keys come back as input reports and go through the same chord rules as BRLTTY: dot 7 alone deletes, dot 8 alone sends, space plus dot 7 or dot 8 too, routing keys move the cursor, and pan, rocker, joystick and d-pad keys page and move between messages.
* The browser tells the server the display's real size, so pages are laid out for it.

Known limits:

* Chrome and Edge only. Safari, iPhone and Firefox don't have WebHID, so those readers use their screen reader.
* Only displays that support HID braille. Some older models only speak their vendor protocol, and some newer ones need HID mode switched on.
* If NVDA, JAWS or VoiceOver is also using the display, both write to it. Turn the screen reader's braille output off first, or use the screen-reader path instead.
* The usage IDs for "8-dot cell" and "6-dot cell" are 0x03 and 0x04, and published references disagree on which is which. BRIDGE accepts both and decides from the logical maximum.
* Tested only against a fake device that describes itself like Apple's published example descriptor (`scripts/hid_check.py`). The first real display is the real test.

## 4. Key mapping on a physical display

| On the display | BRIDGE |
|---|---|
| Braille keys (dots 1–6, 7, 8) | Type a cell into the reply (shown with a dots-7-8 cursor) |
| Space bar | Space |
| Dot 7 alone, or Space + dot 7 | Backspace |
| Dot 8 alone, or Space + dot 8 | Send the reply |
| Panning keys | Previous / next 40-cell page of the current message (word-wrapped, never splits a word) |
| Line up / line down (rocker) | Previous / next message |
| Home | Newest message |
| Dots 7-8 in the last cell while you're writing | A new message arrived |

Exact physical keys vary by model. BRLTTY maps each model's keys to these commands (see the model's BRLTTY key table).

## 5. Adding a device type

Write a subclass of `bridge/braille/devices/base.py:BrailleAdapter` (`start`, `stop`, `status`, `show(cells, text)`, call `emit(InputEvent)` for keys) and register it in `bridge/braille/devices/__init__.py`. Then list it in `BRIDGE_BRAILLE_ADAPTERS`.

## 6. What still needs a real display

* Confirm BRLTTY detection and key mapping on the specific model you demo with.
* Check how the model reports braille-keyboard input through BrlAPI (`PASSDOTS` vs. keysyms). BRIDGE handles both, and the braille screen's "Last key" readout shows exactly what arrived.
* Time it: how long from Send to pins up (expected well under a second).
