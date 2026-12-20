"""Rooms, participants, communication profiles and messages.

The core idea: every participant declares how they *send* (input modality) and how
they *receive* (output modalities). A message is stored once, as English text plus
provenance, and the router renders it into each recipient's output modalities.
New modalities (speech-to-text, other sign languages, AAC devices...) plug in by
adding an entry to INPUTS/OUTPUTS and a renderer, without touching the others.

Privacy: everything here is in memory only. Nothing is written to disk unless the
participants turn on "keep transcript" and someone downloads it. Clearing a room
wipes it.
"""

from __future__ import annotations

import secrets
import time
import uuid
from dataclasses import asdict, dataclass, field

INPUTS = {
    "asl_video": {"label": "ASL (camera)", "status": "available"},
    "braille_keys": {"label": "Braille keyboard", "status": "available"},
    "typed_text": {"label": "Typed English", "status": "available"},
    "speech": {"label": "Speech", "status": "planned"},
}
OUTPUTS = {
    "visual_text": {"label": "On-screen English", "status": "available"},
    "braille_display": {"label": "Refreshable braille display", "status": "available"},
    "speech": {"label": "Spoken aloud (text-to-speech)", "status": "available"},
    "large_print": {"label": "Large print", "status": "available"},
    "sign_avatar": {"label": "Signing avatar", "status": "planned"},
}

PRESETS = {
    "signer": {"input": "asl_video", "outputs": ["visual_text"], "label": "Deaf signer"},
    "braille": {"input": "braille_keys", "outputs": ["braille_display"], "label": "DeafBlind braille reader"},
    "hearing": {"input": "typed_text", "outputs": ["visual_text", "speech"], "label": "Typing participant"},
}


@dataclass
class Participant:
    id: str
    name: str
    role: str
    input: str
    outputs: list[str]
    joined_at: float = field(default_factory=time.time)
    online: bool = False
    consent_transcript: bool = False
    # Secret proving "I am this participant". Never included in public().
    token: str = field(default_factory=lambda: secrets.token_urlsafe(24), repr=False)

    def public(self) -> dict:
        d = asdict(self)
        d.pop("token", None)
        d["input_label"] = INPUTS.get(self.input, {}).get("label", self.input)
        d["output_labels"] = [OUTPUTS.get(o, {}).get("label", o) for o in self.outputs]
        return d


@dataclass
class Message:
    id: str
    room_id: str
    author_id: str
    author_name: str
    source: str               # input modality: asl_video | braille_keys | typed_text
    text: str                 # final English that was delivered
    created_at: float
    original_text: str | None = None   # machine translation before any correction
    edited: bool = False
    translation: dict | None = None    # job id, model, mode (live/mock), assessment
    braille_cells: str | None = None   # what a braille author actually typed
    delivered_to: dict = field(default_factory=dict)  # participant_id -> [outputs]

    def public(self) -> dict:
        return asdict(self)


@dataclass
class Room:
    id: str
    participants: dict[str, Participant] = field(default_factory=dict)
    messages: list[Message] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    last_activity: float = field(default_factory=time.time)

    # A transcript may be downloaded only when every person who is here, or who has
    # said anything in this conversation, has agreed. One person can't decide for others.
    def consent_required_from(self) -> list[Participant]:
        authors = {m.author_id for m in self.messages}
        return [p for p in self.participants.values() if p.online or p.id in authors]

    @property
    def keep_transcript(self) -> bool:
        req = self.consent_required_from()
        return bool(req) and all(p.consent_transcript for p in req)

    def add_participant(self, name: str, role: str, input_: str | None = None,
                        outputs: list[str] | None = None, pid: str | None = None) -> Participant:
        preset = PRESETS.get(role, PRESETS["hearing"])
        p = Participant(
            id=pid or uuid.uuid4().hex[:10],
            name=(name or preset["label"]).strip()[:40],
            role=role,
            input=input_ if input_ in INPUTS else preset["input"],
            outputs=[o for o in (outputs or preset["outputs"]) if o in OUTPUTS] or list(preset["outputs"]),
        )
        self.participants[p.id] = p
        return p

    def add_message(self, author: Participant, text: str, source: str, *, original_text: str | None = None,
                    translation: dict | None = None, braille_cells: str | None = None) -> Message:
        text = " ".join(text.split())
        m = Message(
            id=uuid.uuid4().hex[:12], room_id=self.id, author_id=author.id, author_name=author.name,
            source=source, text=text, created_at=time.time(), original_text=original_text,
            edited=original_text is not None and original_text.strip() != text,
            translation=translation, braille_cells=braille_cells,
        )
        self.messages.append(m)
        self.last_activity = time.time()
        return m

    def clear(self) -> None:
        self.messages.clear()

    def snapshot(self) -> dict:
        return {
            "id": self.id,
            "participants": [p.public() for p in self.participants.values()],
            "messages": [m.public() for m in self.messages],
            "keep_transcript": self.keep_transcript,
            "consent_waiting_for": [p.name for p in self.consent_required_from() if not p.consent_transcript],
        }

    def transcript_text(self) -> str:
        lines = [f"BRIDGE transcript, room {self.id}", ""]
        for m in self.messages:
            ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(m.created_at))
            how = INPUTS.get(m.source, {}).get("label", m.source)
            lines.append(f"[{ts}] {m.author_name} ({how}): {m.text}")
            if m.edited and m.original_text:
                lines.append(f"    machine translation before correction: {m.original_text}")
        return "\n".join(lines) + "\n"
