# Audit, Dec 20 2026

A full pass over code, security, privacy, braille output, accessibility, UX and docs. Everything below was fixed and has a test or a browser check unless it says otherwise.

## Security

| Finding | Fix |
|---|---|
| Anyone who knew a room code could read the conversation, post as anyone, or listen on the WebSocket. Participant ids were visible to everyone and worked as credentials. | Per-participant secret token at join, required on every API call and the WebSocket. Rejoining with an id but no matching token creates a new participant. |
| Any page on the LAN could type on the braille station, reply as the DeafBlind participant or change their braille code. | Braille endpoints require the token of the participant who owns the station. |
| A second "braille" participant in any room silently took over the display. | Joining as braille while the owner is online returns 409 with the owner's name. |
| Braille display state (the current message text) was broadcast to every room. | Sent only to the room that owns the station. |
| Translation drafts (unreviewed machine text) were broadcast to everyone in the room. | Sent only to the signer. |
| Cross-site request forgery: another website could make a visitor's browser start translations (spending credits). | Token header requirement (browsers can't add custom headers cross-site without CORS, which BRIDGE doesn't allow). |
| Uploads were passed straight to ffmpeg, which can follow playlists/URLs inside crafted files (local file read / SSRF class of bugs). | Only MP4/WebM by magic bytes; ffmpeg pinned to that demuxer with `-protocol_whitelist file`. |
| Unlimited parallel translations per person. | One running translation per participant (429 otherwise). |
| Cancelling during conversion left ffmpeg running. | The subprocess is killed on cancel. |
| No security headers. | CSP (`default-src 'self'`, no inline script/style), nosniff, no-referrer, frame-ancestors none, Permissions-Policy camera=self, `no-store` on API. All inline styles and the inline script were moved out to satisfy the CSP. |
| `/api/braille` (current message) was public; the start page used it. | Start page uses `/api/health` (device status only). |
| `GET /api/rooms/{id}` and the WebSocket created rooms. | Only joining creates a room. |
| A typed message could be labelled as "Signed (ASL)" via the API. | Only a real translation job can produce `asl_video` messages. |

## Privacy

| Finding | Fix |
|---|---|
| One person could turn on "Keep transcript" for everyone. | Everyone present, and everyone who spoke, must agree individually. The UI says who it's waiting for. |
| Google Fonts request leaked every visitor's IP to Google. | Atkinson Hyperlegible is self-hosted (OFL licence included). |
| README said video was never on disk; the web framework spools large uploads to a temp file. | Upload file closed (deleted) immediately after reading; README wording corrected. |
| Discarded drafts stayed in server memory forever; rooms never expired. | Discard deletes the draft; unsent drafts expire after 15 min; idle empty rooms after 12 h. |
| No way to turn the camera off or to leave. | "Turn off camera" (also stops when the page closes) and "Leave". |

## Braille correctness

| Finding | Fix |
|---|---|
| Emoji and non-Latin text produced liblouis hex-escape gibberish on the display (e.g. `'\x2764'`). | Emoji become a word in parentheses ("(thumbs up)"), other scripts become "(non-English text)", accented Latin is kept. A safety net replaces any non-cell output with a full cell. |
| Sending braille that back-translates to nothing (e.g. a lone capital sign) sent an empty message. | Not sent; the reader gets a notice. |
| No limit on the reply buffer (a stuck key could grow it forever). | 1000-cell cap with a notice. |
| After sending, messages that arrived while composing weren't shown. | The display jumps to the newest message. |
| Mock translations weren't flagged to the braille reader. | "(mock translation)" and "(translation may be incomplete)" are added in braille. |
| BRLTTY's software test driver was reported as "Braille display connected". | Reported as "BRLTTY virtual display (TTY driver)", never as hardware. |

## Sign-Speak integration

| Finding | Fix |
|---|---|
| Confidence was read per segment; the API returns one request-level `confidence`. | Reads the top-level field (checked against the official OpenAPI spec). |
| The WebSocket sent "completed" before the text was filled in, so the review box could open empty. | The final status is sent once, after the result is stored. |
| WebSocket and polling both reporting completion re-opened the review and wiped edits in progress. | Review opens once per job. |
| Inline base64 allowed up to 95 MB (docs say "small inputs only"). | 20 MB inline, larger goes through `POST /files`. Write timeout raised for large uploads. |

## Accessibility and UX

| Finding | Fix |
|---|---|
| The conversation list was rebuilt on every update inside a live region, so screen readers could re-read the whole history. | Incremental rendering; new messages are announced once. |
| Typing participants landed on a camera screen. | Typing-only layout (no camera, typed box open). |
| Several failures were silent (braille key errors, table change, send errors). | All show or announce a message. |
| Hardware retry every 3 s pushed a full update to every screen. | Updates only when status changes. |
| Checkbox labels wrapped badly; a select stretched full width. | Layout fixed. |
| axe-core WCAG 2.1 A/AA + best practice | 0 violations on all three screens, light and dark. |

## Known limits (not fixed, by design or needs hardware)

* No user accounts; room codes aren't passwords. Fine for a LAN demo, not for the internet.
* Not yet run against the live Sign-Speak API with a real key, on a physical braille display, or with NVDA on Windows.
* Back-translation of URLs typed in contracted braille can be ambiguous (a UEB property, not a bug).
