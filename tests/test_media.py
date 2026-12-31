"""Video normalisation: H.264 MP4 is copied (fast), WebM is re-encoded; audio always goes."""
import json
import shutil
import subprocess

import pytest

from bridge.media import UnsupportedVideo, normalise_video

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def make(tmp_path, ext, vcodec):
    out = tmp_path / f"in.{ext}"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", "2", "-c:v", vcodec, "-c:a",
                    "aac" if ext == "mp4" else "libopus", "-shortest", str(out)], check=True)
    return out.read_bytes()


def streams(tmp_path, data):
    p = tmp_path / "out.mp4"
    p.write_bytes(data)
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,width",
                                      "-of", "json", str(p)], capture_output=True, check=True).stdout)
    return info["streams"]


async def test_h264_mp4_is_copied_not_reencoded(tmp_path):
    video, mime, seconds = await normalise_video(make(tmp_path, "mp4", "libx264"))
    st = streams(tmp_path, video)
    assert mime == "video/mp4" and [s["codec_type"] for s in st] == ["video"]   # audio dropped
    assert st[0]["codec_name"] == "h264" and st[0]["width"] == 1280               # untouched
    assert seconds and 1.5 < seconds < 2.5


async def test_webm_is_reencoded_small(tmp_path):
    video, mime, _ = await normalise_video(make(tmp_path, "webm", "libvpx"))
    st = streams(tmp_path, video)
    assert mime == "video/mp4" and [s["codec_type"] for s in st] == ["video"]
    assert st[0]["codec_name"] == "h264" and st[0]["width"] == 854


async def test_other_files_are_refused():
    with pytest.raises(UnsupportedVideo):
        await normalise_video(b"#EXTM3U\n#EXT-X-VERSION:3\n")


async def test_unusual_h264_is_reencoded(tmp_path):
    out = tmp_path / "in.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30",
                    "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv444p", str(out)], check=True)
    video, _, _ = await normalise_video(out.read_bytes())
    p = tmp_path / "o.mp4"
    p.write_bytes(video)
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=pix_fmt,width", "-of", "json", str(p)],
                                     capture_output=True, check=True).stdout)
    assert info["streams"][0] == {"pix_fmt": "yuv420p", "width": 854}
