"""FCPXML exporter: structure and exact times (parsed back with ElementTree)."""

import xml.etree.ElementTree as ET
from fractions import Fraction

import pytest

from vedit.exporters.fcpxml import ExportError, export, rt
from vedit.probe import AudioStream, MediaInfo
from vedit.timeline import Clip, Timeline, from_keep_ranges

FPS = Fraction(30)


def video(path="D:/Footage/take1.mp4", fps="30/1", frames=1800, w=1080, h=1920, tc=None):
    return MediaInfo(path=path, kind="video", size=1, hash="h", duration=frames / float(Fraction(fps)), fps=fps,
                     frames=frames, width=w, height=h, timecode=tc,
                     audio=[AudioStream(0, "aac", 2, 48000)])


def secs(s: str) -> Fraction:
    assert s.endswith("s")
    return Fraction(s[:-1])


def parse(tl):
    return ET.fromstring(export(tl).split("\n", 2)[2])  # skip XML decl + DOCTYPE


def test_rational_time():
    assert rt(Fraction(0)) == "0s" and rt(Fraction(2)) == "2s" and rt(Fraction(1001, 30000)) == "1001/30000s"


def test_silence_timeline_spine():
    m = video()
    tl = from_keep_ranges("job", [(m, [(0, 125), (175, 300)])], FPS, (1080, 1920))
    root = parse(tl)
    seq = root.find(".//sequence")
    assert secs(seq.get("duration")) == Fraction(250, 30)
    fmt = root.find(f".//format[@id='{seq.get('format')}']")
    assert (fmt.get("width"), fmt.get("height"), fmt.get("frameDuration")) == ("1080", "1920", "1/30s")
    clips = seq.findall("./spine/asset-clip")
    assert [(secs(c.get("offset")) * 30, secs(c.get("start")) * 30, secs(c.get("duration")) * 30) for c in clips] == [
        (0, 0, 125), (125, 175, 125)]
    asset = root.find(".//asset")
    assert asset.find("media-rep").get("src").startswith("file:///D:/Footage/take1.mp4")
    assert asset.get("hasAudio") == "1"


def test_embedded_timecode_offsets_start():
    m = video(tc="01:00:00:00")
    tl = from_keep_ranges("job", [(m, [(60, 120)])], FPS, (1080, 1920))
    root = parse(tl)
    assert secs(root.find(".//asset").get("start")) == 3600
    assert secs(root.find(".//spine/asset-clip").get("start")) == 3600 + 2


def test_ntsc_and_mixed_rates():
    ntsc = video(path="D:/a.mov", fps="30000/1001", frames=3000)
    pal = video(path="D:/b.mov", fps="25/1", frames=2500)
    tl = from_keep_ranges("mix", [(ntsc, [(0, 300)]), (pal, [(0, 250)])], Fraction(30000, 1001), (1920, 1080))
    root = parse(tl)
    a, b = root.findall(".//spine/asset-clip")
    assert secs(a.get("duration")) == Fraction(300 * 1001, 30000)
    # 250 PAL frames (10 s) -> 300 timeline frames at 29.97
    assert secs(b.get("duration")) == Fraction(300 * 1001, 30000)
    assert secs(b.get("offset")) == secs(a.get("duration"))
    # sequence 1920x1080@29.97, sources 1080x1920@29.97 and 1080x1920@25
    assert len(root.findall(".//format")) == 3


def test_upper_tracks_gaps_and_zooms():
    m = video()
    logo = MediaInfo(path="D:/Brand/logo.png", kind="image", size=1, hash="i", width=600, height=600)
    music = MediaInfo(path="D:/Music/song.mp3", kind="audio", size=1, hash="m", duration=30.0,
                      audio=[AudioStream(0, "mp3", 2, 44100)])
    tl = Timeline("t", FPS, 1080, 1920, [
        Clip(m, "V1", 0, 120, src_in=60, name="c1", scale=1.15),
        Clip(m, "V1", 150, 90, src_in=600, name="c2", scale_keys=[(0, 1.0), (90, 1.3)]),
        Clip(logo, "V2", 30, 60, name="logo"),
        Clip(logo, "V2", 130, 10, name="logo_in_gap"),
        Clip(music, "A2", 0, 240, name="music", volume_db=-12, role="music"),
    ])
    root = parse(tl)
    spine = root.find(".//spine")
    kinds = [e.tag for e in spine]
    assert kinds == ["asset-clip", "gap", "asset-clip"]
    c1, gap, c2 = list(spine)
    assert c1.find("adjust-transform").get("scale") == "1.15 1.15"
    keys = c2.findall(".//keyframe")
    assert [secs(k.get("time")) * 30 for k in keys] == [600, 690]  # in source time
    lanes = {e.get("name"): (e.get("lane"), secs(e.get("offset")) * 30) for e in root.iter("asset-clip") if e.get("lane")}
    assert lanes["logo"] == ("1", 60 + 30)  # parent source time: src_in 60 + 30
    assert lanes["music"] == ("-1", 60)
    assert lanes["logo_in_gap"][0] == "1" and gap.find("asset-clip").get("name") == "logo_in_gap"
    assert secs(gap.find("asset-clip").get("offset")) == 3600 + Fraction(10, 30)
    assert root.find(".//asset-clip[@name='music']/adjust-volume").get("amount") == "-12dB"


def test_invalid_timeline_refused():
    m = video(frames=100)
    bad = Timeline("t", FPS, 1080, 1920, [Clip(m, "V1", 0, 120, src_in=0), Clip(m, "V1", 60, 10, src_in=0)])
    with pytest.raises(ExportError) as e:
        export(bad)
    assert "outside media" in str(e.value) and "overlaps" in str(e.value)


def test_times_written_in_frames():
    """Same form as the milestone-0 files that Resolve accepted (e.g. 125/30s, 1001/30000s)."""
    assert rt(Fraction(125, 30), Fraction(30)) == "125/30s"
    assert rt(Fraction(1001, 30000), Fraction(30000, 1001)) == "1001/30000s"
    assert rt(Fraction(300 * 1001, 30000), Fraction(30000, 1001)) == "300300/30000s"
    m = video(fps="30000/1001", frames=3000)
    tl = from_keep_ranges("job", [(m, [(10, 310)])], Fraction(30000, 1001), (1080, 1920))
    xml = export(tl)
    assert 'frameDuration="1001/30000s"' in xml and 'start="10010/30000s"' in xml
    assert 'duration="300300/30000s"' in xml
