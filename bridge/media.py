"""Video normalisation for Sign-Speak.

Browsers record WebM (Chrome/Firefox) or MP4 (Safari, newer Chrome). The Sign-Speak
docs only show ``video/mp4`` examples, so when ffmpeg is available we re-encode every
clip to an H.264 MP4 with no audio track. When the clip already is plain H.264,
which Chrome, Edge and Safari record, the video is copied untouched instead. (audio isn't needed for sign recognition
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
        out, err = await asyncio.wait_for(proc.communicate(), timeout=120)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 1, b"", b"timed out"
    except asyncio.CancelledError:
        # Cancelled translation: don't leave ffmpeg running in the background.
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise
    return proc.returncode or 0, out, err


async def probe(path: Path, fmt: str | None = None) -> tuple[float | None, dict]:
    """(duration in seconds, facts about the first video stream: codec, pix_fmt, width, height, rotated). Pinned to local files and, for
    uploads, to the demuxer we already sniffed, so a crafted file can't make ffprobe fetch anything."""
    if not FFPROBE:
        return None, {}
    args = [FFPROBE, "-v", "error", "-protocol_whitelist", "file"]
    if fmt:
        args += ["-f", fmt]
    args += ["-show_entries", "format=duration:stream=codec_type,codec_name,pix_fmt,width,height:stream_side_data=rotation:stream_tags=rotate", "-of", "json", str(path)]
    rc, out, _ = await _run(*args)
    if rc != 0:
        return None, {}
    try:
        info = json.loads(out)
    except ValueError:
        return None, {}
    try:
        seconds = float(info["format"]["duration"])
    except (KeyError, ValueError, TypeError):
        seconds = None
    st = next((x for x in info.get("streams", []) if x.get("codec_type") == "video"), {})
    rotation = any(int(float(d.get("rotation") or 0)) % 360 for d in st.get("side_data_list", []) or []) \
        or int(float((st.get("tags") or {}).get("rotate") or 0)) % 360 != 0
    return seconds, {"codec": st.get("codec_name"), "pix_fmt": st.get("pix_fmt"),
                     "width": st.get("width") or 0, "height": st.get("height") or 0, "rotated": rotation}


async def probe_seconds(path: Path) -> float | None:
    return (await probe(path))[0]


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
    demuxer = "mov" if mime == "video/mp4" else "matroska"
    common = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-nostdin",
              "-protocol_whitelist", "file", "-f", demuxer]
    out_opts = ["-map_metadata", "-1"]   # no creation time or device tags
    with tempfile.TemporaryDirectory(prefix="bridge-") as tmp:
        src = Path(tmp) / "in.bin"
        dst = Path(tmp) / "out.mp4"
        src.write_bytes(data)
        _, v = await probe(src, demuxer)
        rc = 1
        # Copy only plain browser-style H.264 (8-bit 4:2:0, up to 1080p, no rotation flag);
        # anything unusual is re-encoded so Sign-Speak always gets a conventional file.
        plain = (v.get("codec") == "h264" and v.get("pix_fmt") in ("yuv420p", "yuvj420p")
                 and 0 < max(v.get("width", 0), v.get("height", 0)) <= 1920 and not v.get("rotated"))
        if mime == "video/mp4" and plain:
            # Chrome, Edge and Safari already record H.264 MP4. Copy the video as it is and only
            # drop the audio: no re-encode, so this takes a fraction of a second even on a tiny
            # hosting CPU (re-encoding a 10 s clip there took about a minute).
            rc, _, err = await _run(*common, "-i", str(src), "-map", "0:v:0", "-an", "-c:v", "copy",
                                    *out_opts, "-movflags", "+faststart", str(dst))
            if rc != 0:
                log.info("remux failed, re-encoding instead (%s)", err.decode(errors="replace")[-200:])
        if rc != 0:
            # WebM (Firefox, older Chrome) or anything unusual: re-encode, as cheaply as possible.
            # 854 px wide (480p) is plenty for sign recognition and keeps the encode quick.
            rc, _, err = await _run(
                *common, "-i", str(src), "-an", "-vf", "scale='min(854,iw)':-2,fps=30", "-c:v", "libx264",
                "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p", *out_opts, "-movflags", "+faststart", str(dst),
            )
        if rc != 0 or not dst.exists():
            log.warning("ffmpeg failed (%s)", err.decode(errors="replace")[-300:])
            raise UnsupportedVideo("The recording couldn't be read. Try recording again.")
        seconds, _ = await probe(dst)
        return dst.read_bytes(), "video/mp4", seconds
    # TemporaryDirectory removes both files here.
