"""Edit copies: planning (pure) and a real encode of a DJI-like clip."""

import subprocess
from fractions import Fraction

import pytest

from vedit import copies, project
from vedit.cli import main
from vedit.probe import AudioStream, MediaInfo, probe
from vedit.tools import find_exe


def info(w=3840, h=2160, pix="yuv420p10le", fps="30000/1001", dur=60.0, path="D:/DJI/DJI_0055_D.MP4", hash="h1"):
    return MediaInfo(path=path, kind="video", size=1, hash=hash, duration=dur, fps=fps,
                     frames=int(dur * float(Fraction(fps))), width=w, height=h, pix_fmt=pix,
                     audio=[AudioStream(0, "aac", 2, 48000)], timecode="05:26:59;16")


@pytest.mark.parametrize("w,h,profile,expected", [
    (3840, 2160, "proxy", (1920, 1080)),
    (2160, 3840, "proxy", (1080, 1920)),   # portrait
    (1920, 1080, "proxy", (1920, 1080)),   # never upscaled
    (2704, 1520, "proxy", (1922, 1080)),   # even sizes
    (3840, 2160, "edit", (3840, 2160)),
])
def test_target_size(w, h, profile, expected):
    assert copies.target_size(info(w, h), profile) == expected


def test_codec_choice():
    assert copies.codec_for(info(pix="yuv420p10le"), "edit") == ("dnxhr_hqx", "yuv422p10le")
    assert copies.codec_for(info(pix="yuv420p"), "edit") == ("dnxhr_sq", "yuv422p")
    assert copies.codec_for(info(pix="yuv420p10le"), "proxy") == ("dnxhr_lb", "yuv422p")


def test_estimate_scale():
    one_min_1080 = copies.estimate_bytes(info(1920, 1080), 1920, 1080, "dnxhr_lb")
    assert 300e6 < one_min_1080 < 400e6  # ~45 Mbps video + PCM
    assert copies.estimate_bytes(info(), 3840, 2160, "dnxhr_hqx") > 6e9


def test_ffmpeg_args_keep_timecode_and_rate(vroot):
    p = copies.plan(info(), "proxy")
    args = copies.ffmpeg_args(p, p.dest)
    assert args[args.index("-timecode") + 1] == "05:26:59;16"
    assert args[args.index("-r") + 1] == "30000/1001" and "cfr" in args
    assert "scale=1920:1080:flags=lanczos" in args
    assert p.dest.name == "DJI_0055_D.mov"  # original stem kept for Resolve proxy matching


def test_name_clash_gets_suffix(vroot):
    index = {"other": {"file": "DJI_0055_D.mov"}}
    d = copies._dest_for(info(hash="abcdef123"), "proxy", index)
    assert d.name == "DJI_0055_D_abcdef.mov"


def test_verify_catches_mismatch():
    src = info()
    bad = info(fps="30/1")
    bad.timecode = "00:00:00:00"
    problems = copies.verify(src, bad)
    assert any("fps" in p for p in problems) and any("timecode" in p for p in problems)


def test_verify_lets_a_proxy_be_a_few_frames_longer():
    src = info()
    src.frames = 1573
    longer = info()
    longer.frames = 1575  # mod_2: irregular phone timestamps, 2 frames more in the constant-rate copy
    assert copies.verify(src, longer, "proxy") == []
    assert any("frames" in p for p in copies.verify(src, longer, "edit"))
    longer.frames = 1580  # past 0.15 s + 0.1%
    assert any("frames" in p for p in copies.verify(src, longer, "proxy"))


@pytest.fixture
def dji_like(tmp_path_factory):
    """2 s, 2560x1440, 10-bit HEVC, 29.97 fps, drop-frame timecode, stereo AAC."""
    d = tmp_path_factory.mktemp("cam")
    out = d / "DJI_TEST_0001_D.MP4"
    cmd = [find_exe("ffmpeg"), "-hide_banner", "-loglevel", "error",
           "-f", "lavfi", "-i", "testsrc2=s=2560x1440:r=30000/1001:d=2",
           "-f", "lavfi", "-i", "sine=f=440:d=2:sample_rate=48000",
           "-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le", "-x265-params", "log-level=error",
           "-c:a", "aac", "-ac", "2", "-timecode", "05:26:59;16", "-shortest", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip(f"cannot make HEVC test clip: {r.stderr[-300:]}")
    return out


@pytest.mark.parametrize("profile,size,codec_pix", [
    ("proxy", (1920, 1080), "yuv422p"),
    ("edit", (2560, 1440), "yuv422p10le"),
])
def test_real_copy_keeps_frames_and_timecode(vroot, dji_like, profile, size, codec_pix, capsys):
    assert main(["copies", str(dji_like), "--profile", profile, "--yes"]) == 0
    src = probe(dji_like)
    copy = copies.find_copy(src, profile)
    assert copy is not None and copy.name == "DJI_TEST_0001_D.mov"
    c = probe(copy)
    assert (c.width, c.height) == size and c.pix_fmt == codec_pix
    assert c.frames == src.frames and c.frame_rate == Fraction(30000, 1001)
    assert c.tc_frames == src.tc_frames and len(c.audio) == 1
    assert not list(copy.parent.glob("*.partial.mov"))
    # second run: nothing to do
    assert main(["copies", str(dji_like), "--profile", profile, "--yes"]) == 0
    assert "all copies exist" in capsys.readouterr().out


def test_silence_links_copies(vroot, dji_like, capsys):
    assert main(["silence", str(dji_like), "--link", "copies", "--name", "x"]) == 1  # no copies yet
    assert "Make them first" in capsys.readouterr().err
    assert main(["copies", str(dji_like), "--yes"]) == 0
    assert main(["silence", str(dji_like), "--link", "copies", "--name", "x"]) == 0
    xml = (vroot / "output" / "x" / "x_silence_v001.fcpxml").read_text(encoding="utf-8")
    assert "cache/edit_copies/proxy/DJI_TEST_0001_D.mov" in xml
    assert "DJI_TEST_0001_D.MP4" not in xml


def test_copies_refuse_without_confirmation(vroot, dji_like, capsys):
    # stdin is not a TTY under pytest -> must not encode without --yes
    assert main(["copies", str(dji_like)]) == 1
    assert copies.find_copy(probe(dji_like), "proxy") is None
