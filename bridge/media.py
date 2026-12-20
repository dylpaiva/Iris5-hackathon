"""Video normalisation for Sign-Speak.

Browsers record WebM (Chrome/Firefox) or MP4 (Safari, newer Chrome). The Sign-Speak
docs only show ``video/mp4`` examples, so when ffmpeg is available we re-encode every
clip to a small H.264 MP4 with no audio track (audio isn't needed for sign recognition
and dropping it is a privacy win). Temporary files are deleted immediately.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import tempfile
from pathlib import Path

log = logging.getLogger(__name__)

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def sniff_mime(data: bytes) -> str:
    if data[4:8] == b"ftyp":
        return "video/mp4"
    if data[:4] == b"\x1a\x45\xdf\xa3":  # EBML header (WebM / Matroska)
        return "video/webm"
    return "application/octet-stream"


async def _run(*args: str) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await proc.communicate()
    except asyncio.CancelledError:
        # Cancelled translation: don't leave ffmpeg running in the background.
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise
    return proc.returncode or 0, out, err


async def probe_seconds(path: Path) -> float | None:
    if not FFPROBE:
        return None
    rc, out, _ = await _run(FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path))
    try:
        return float(json.loads(out)["format"]["duration"]) if rc == 0 else None
    except (KeyError, ValueError, TypeError):
        return None


class UnsupportedVideo(ValueError):
    pass


async def normalise_video(data: bytes) -> tuple[bytes, str, float | None]:
    """Return (video_bytes, mime_type, duration_seconds). Temp files are deleted before returning.

    Only MP4/MOV and WebM/Matroska are accepted, and ffmpeg is pinned to that demuxer and to
    local-file I/O only. That stops a crafted upload (say, an HLS playlist) from making ffmpeg
    read other files on the server or fetch URLs.
    """
    mime = sniff_mime(data)
    if mime not in ("video/mp4", "video/webm"):
        raise UnsupportedVideo("Only MP4 or WebM recordings are accepted.")
    if not FFMPEG:
        log.warning("ffmpeg not found; sending %s as-is", mime)
        return data, mime, None
    with tempfile.TemporaryDirectory(prefix="bridge-") as tmp:
        src = Path(tmp) / "in.bin"
        dst = Path(tmp) / "out.mp4"
        src.write_bytes(data)
        rc, _, err = await _run(
            FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-nostdin",
            "-protocol_whitelist", "file", "-f", "mov" if mime == "video/mp4" else "matroska", "-i", str(src),
            "-an", "-vf", "scale='min(1280,iw)':-2,fps=30", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "23", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dst),
        )
        if rc != 0 or not dst.exists():
            log.warning("ffmpeg failed (%s)", err.decode(errors="replace")[-300:])
            raise UnsupportedVideo("The recording couldn't be read. Try recording again.")
        seconds = await probe_seconds(dst)
        return dst.read_bytes(), "video/mp4", seconds
    # TemporaryDirectory removes both files here.
