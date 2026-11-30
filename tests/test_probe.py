"""Probe parsing (fake ffprobe JSON) and a real probe of the synthetic clips."""

from fractions import Fraction
from pathlib import Path

import pytest

from vedit.probe import parse_probe, probe, snap_rate
from vedit.timecode import parse_fps, tc_to_frames


def raw(video=None, audio=(), fmt_tags=None, extra=()):
    streams = []
    if video:
        streams.append({"codec_type": "video", **video})
    streams += [{"codec_type": "audio", "codec_name": "aac", "channels": 2, "sample_rate": "48000"} for _ in audio]
    streams += list(extra)
    return {"format": {"size": "100", "duration": "10.0", "tags": fmt_tags or {}}, "streams": streams}


def test_phone_portrait_rotation_vfr_timecode():
    v = {"codec_name": "hevc", "width": 1920, "height": 1080, "r_frame_rate": "60/1",
         "avg_frame_rate": "29983/1000", "duration": "10.0", "nb_frames": "300",
         "side_data_list": [{"rotation": -90}], "start_time": "0.0"}
    info = parse_probe(Path("IMG_0001.MOV"), raw(v, audio=[1], fmt_tags={"timecode": "01:00:00:00"}), "h")
    assert (info.width, info.height, info.rotation) == (1080, 1920, 270)
    assert info.vfr and info.frame_rate == Fraction(30000, 1001)
    assert info.frames == int(Fraction(10) * Fraction(30000, 1001))  # nb_frames ignored when VFR
    assert info.tc_frames == 108000
    assert any("variable frame rate" in w for w in info.warnings())


def test_mp3_with_cover_art_is_audio():
    cover = {"codec_type": "video", "codec_name": "mjpeg", "width": 500, "height": 500,
             "disposition": {"attached_pic": 1}}
    info = parse_probe(Path("song.mp3"), raw(None, audio=[1], extra=[cover]), "h")
    assert info.kind == "audio" and info.duration == 10.0


def test_png_is_image():
    v = {"codec_name": "png", "width": 600, "height": 600, "r_frame_rate": "25/1", "avg_frame_rate": "0/0"}
    info = parse_probe(Path("logo.png"), raw(v), "h")
    assert info.kind == "image" and info.frames is None


@pytest.mark.parametrize("measured,expected", [
    (Fraction(2997, 100), Fraction(30000, 1001)), (Fraction(25), Fraction(25)),
    (Fraction(5994, 100), Fraction(60000, 1001)), (Fraction(15), Fraction(15)),
])
def test_snap_rate(measured, expected):
    assert snap_rate(measured) == expected


def test_timecode_drop_frame():
    ntsc = Fraction(30000, 1001)
    assert tc_to_frames("00:01:00;02", ntsc) == 1800  # first frame after the 2-frame drop
    assert tc_to_frames("00:10:00;00", ntsc) == 17982
    assert tc_to_frames("01:00:00:00", Fraction(25)) == 90000
    assert parse_fps("29.97") == ntsc and parse_fps("30000/1001") == ntsc and parse_fps(24) == 24


def test_probe_real_clip(vroot, media_dir):
    info = probe(media_dir / "clip_A_portrait.mp4")
    assert (info.kind, info.width, info.height, info.frame_rate, info.frames) == ("video", 1080, 1920, 30, 1800)
    assert len(info.audio) == 1 and info.audio[0].sample_rate == 48000
    cached = probe(media_dir / "clip_A_portrait.mp4")  # from cache
    assert cached == info
