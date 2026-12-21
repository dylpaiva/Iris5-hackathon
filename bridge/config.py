"""Runtime configuration, read once from environment variables (and an optional .env file).

Secrets (the Sign-Speak key) live only here, on the server. Nothing in this module is
ever serialised to the browser except the non-secret fields in ``public_view``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader (KEY=VALUE lines) so we don't need python-dotenv.

    Real environment variables always win over the file.
    """
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


@dataclass(frozen=True)
class Settings:
    signspeak_api_key: str = ""
    signspeak_mode: str = "auto"  # live | mock | auto
    signspeak_model: str = "iris.5.glance"
    signspeak_base_url: str = "https://api.sign-speak.com/v1"
    translation_timeout_s: float = 120.0
    braille_adapters: tuple[str, ...] = ("brlapi", "nvda", "simulator")
    braille_table: str = "en-ueb-g2.ctb"
    host: str = "127.0.0.1"
    port: int = 8000
    # Guards for a server on the public internet, where every translation spends Sign-Speak credit:
    access_code: str = ""              # if set, new participants must enter it to join
    max_translations_per_hour: int = 60  # across the whole server; 0 = no limit
    max_clip_seconds: float = 60.0     # longer recordings are refused before they reach Sign-Speak
    static_dir: Path = field(default_factory=lambda: Path(__file__).resolve().parent.parent / "static")

    @property
    def effective_signspeak_mode(self) -> str:
        if self.signspeak_mode in ("live", "mock"):
            return self.signspeak_mode
        return "live" if self.signspeak_api_key else "mock"

    def public_view(self) -> dict:
        """Safe-to-share subset (no secrets)."""
        return {
            "signspeak_mode": self.effective_signspeak_mode,
            "signspeak_model": self.signspeak_model,
            "signspeak_key_configured": bool(self.signspeak_api_key),
            "translation_timeout_s": self.translation_timeout_s,
            "braille_table": self.braille_table,
            "access_code_required": bool(self.access_code),
            "max_clip_seconds": self.max_clip_seconds,
        }


def load_settings(env_file: Path | None = None) -> Settings:
    _load_dotenv(env_file or Path.cwd() / ".env")
    env = os.environ
    return Settings(
        signspeak_api_key=env.get("SIGN_SPEAK_API_KEY", "").strip(),
        signspeak_mode=env.get("BRIDGE_SIGNSPEAK_MODE", "auto").strip().lower() or "auto",
        signspeak_model=env.get("BRIDGE_SIGNSPEAK_MODEL", "iris.5.glance").strip(),
        signspeak_base_url=env.get("BRIDGE_SIGNSPEAK_BASE_URL", "https://api.sign-speak.com/v1").rstrip("/"),
        translation_timeout_s=float(env.get("BRIDGE_TRANSLATION_TIMEOUT", "120")),
        braille_adapters=tuple(
            a.strip().lower() for a in env.get("BRIDGE_BRAILLE_ADAPTERS", "brlapi,nvda,simulator").split(",") if a.strip()
        ),
        braille_table=env.get("BRIDGE_BRAILLE_TABLE", "en-ueb-g2.ctb").strip(),
        host=env.get("BRIDGE_HOST", "127.0.0.1"),
        port=int(env.get("BRIDGE_PORT") or env.get("PORT") or "8000"),  # PORT: set by Render and most hosts
        access_code=env.get("BRIDGE_ACCESS_CODE", "").strip(),
        max_translations_per_hour=int(env.get("BRIDGE_MAX_TRANSLATIONS_PER_HOUR", "60")),
        max_clip_seconds=float(env.get("BRIDGE_MAX_CLIP_SECONDS", "60")),
    )
