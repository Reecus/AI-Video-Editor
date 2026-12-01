"""Reframing landscape footage for portrait timelines (fill + face framing)."""

import json
import shutil
from fractions import Fraction

import pytest

from vedit import reframe as rf
from vedit.cli import main
from vedit.exporters.fcpxml import export
from vedit.probe import AudioStream, MediaInfo
from vedit.timeline import Clip, Timeline, split_clip
from vedit import zooms as zm

FPS = Fraction(30)


def video(w=3840, h=2160, path="D:/F/take.mp4", frames=900):
    return MediaInfo(path=path, kind="video", size=1, hash="h", duration=frames / 30, fps="30/1", frames=frames,
                     width=w, height=h, audio=[AudioStream(0, "aac", 2, 48000)])


def portrait(*clips):
    return Timeline("t", FPS, 1080, 1920, list(clips))


def faces(xs, t0=0.0, size=0.25):
    return [rf.Face(round(t0 + i / 2, 2), x, 0.4, size) for i, x in enumerate(xs)]


def test_mismatch_and_fill():
    assert rf.mismatched(video(), 1080, 1920) and not rf.mismatched(video(), 1920, 1080)
    assert not rf.mismatched(video(1080, 1920), 1080, 1920)
    assert rf.fill_factor(video(), 1080, 1920) == pytest.approx(3.1605, abs=1e-4)
    assert "crops 68% of the width" in rf.describe(video(), 1080, 1920)


def test_offset_keeps_the_point_centred_but_never_shows_an_edge():
    m, s = video(), rf.fill_factor(video(), 1080, 1920)  # picture 3413 px wide on the timeline
    assert rf.offset_for(m, 1080, 1920, s, 0.5, 0.5) == (0.0, 0.0)
    dx, dy = rf.offset_for(m, 1080, 1920, s, 0.4, 0.5)
    assert dx == pytest.approx(341.3, abs=0.1) and dy == 0.0  # move right to bring a left face in
    assert rf.offset_for(m, 1080, 1920, s, 0.0, 0.5)[0] == pytest.approx((3413.3 - 1080) / 2, abs=0.1)


def test_reliable_drops_outliers_and_sparse_takes():
    fs = faces([0.45] * 10) + [rf.Face(9.0, 0.9, 0.4, 0.25), rf.Face(9.5, 0.45, 0.4, 0.05)]
    kept = rf.reliable(fs, 10.0)  # 20 samples
    assert len(kept) == 10 and all(f.x == 0.45 for f in kept)
    assert rf.reliable(faces([0.45] * 3), 20.0) == []  # 3 of 40 samples: not enough


def test_apply_face_framing_per_source_and_per_clip():
    m = video()
    a = Clip(m, "V1", 0, 90, src_in=0, name="a")  # 0-3 s: face at 0.40
    b = Clip(m, "V1", 90, 90, src_in=450, name="b")  # 15-18 s: face at 0.62
    c = Clip(m, "V1", 180, 60, src_in=600, name="c", scale=1.2)  # 20-22 s: no faces there
    tl = portrait(a, b, c)
    fs = faces([0.40] * 7) + faces([0.62] * 7, t0=15.0) + faces([0.42] * 6, t0=24.0)
    rep = rf.apply(tl, "face", {m.path: fs})
    assert [f.source for f in rep.clips] == ["face (source)", "face (clip)", "face (source)"]
    assert a.frame_scale == pytest.approx(3.1605) and a.position[0] > 0 and b.position[0] < 0
    assert abs(c.position[0]) > abs(a.position[0])  # same point, bigger picture with the punch-in


def test_center_fit_and_matching_sources():
    m, ok = video(), video(1080, 1920, "D:/F/phone.mp4")
    tl = portrait(Clip(m, "V1", 0, 30), Clip(ok, "V1", 30, 30))
    assert rf.apply(tl, "fit").clips == []
    rep = rf.apply(tl, "center")
    assert len(rep.clips) == 1 and tl.clips[0].position == (0.0, 0.0) and tl.clips[1].frame_scale is None


def test_export_multiplies_zoom_and_writes_position():
    m = video()
    fixed = Clip(m, "V1", 0, 30, name="f", scale=1.1, frame_scale=3.1605, position=(192.0, 0.0))
    keyed = Clip(m, "V1", 30, 30, name="k", scale_keys=[(0, 1.0), (29, 1.08)], frame_scale=2.0)
    xml = export(portrait(fixed, keyed))
    assert 'position="10 0" anchor="0 0" scale="3.4766 3.4766"' in xml  # 192 px = 10% of 1920
    assert 'scale="2 2">' in xml and 'value="2.16 2.16"' in xml


def test_split_keeps_framing():
    c = Clip(video(), "V1", 0, 60, frame_scale=3.16, position=(100.0, 0.0))
    a, b = split_clip(c, 30, FPS)
    assert a.frame_scale == b.frame_scale == 3.16 and b.position == (100.0, 0.0)


def test_upscale_warning_knows_the_fill():
    hd = video(1920, 1080)
    tl = portrait(Clip(hd, "V1", 0, 30, name="x"))
    z = [zm.Zoom("x", 0, 30, "punch", scale=1.1)]
    assert zm.upscale_warnings(tl, z) == []  # fit: 0.56 x 1.1, below the source pixels
    assert "1.96x" in zm.upscale_warnings(tl, z, fill=True)[0]  # fill: 1.78 x 1.1


@pytest.fixture
def landscape_take(tmp_path_factory, media_dir):
    d = tmp_path_factory.mktemp("ext") / "Tomas"
    d.mkdir()
    shutil.copy(media_dir / "clip_B_landscape.mp4", d / "take.mp4")
    return d / "take.mp4"


def test_cli_silence_reframes_landscape_on_portrait(vroot, landscape_take, capsys):
    assert main(["silence", str(landscape_take), "--name", "r", "--format", "portrait", "--reframe", "center"]) == 0
    out = vroot / "output" / "r"
    assert 'scale="3.1605 3.1605"' in (out / "r_silence_v001.fcpxml").read_text(encoding="utf-8")
    report = json.loads((out / "r_silence_v001.json").read_text(encoding="utf-8"))
    assert report["reframe"]["mode"] == "center" and report["reframe"]["clips"]
    assert main(["silence", str(landscape_take), "--name", "r", "--format", "portrait", "--reframe", "fit"]) == 0
    assert "scale=" not in (out / "r_silence_v002.fcpxml").read_text(encoding="utf-8")
    assert "Resolve adds bars" in capsys.readouterr().out


# ---------------------------------------------------------------- blur mode (background copy below)


def test_backgrounds_go_below_v1_and_audio_moves_down():
    m = video()
    song = MediaInfo(path="D:/m.wav", kind="audio", size=1, hash="s", duration=60,
                     audio=[AudioStream(0, "pcm_s16le", 2, 48000)])
    tl = portrait(Clip(m, "V1", 0, 60, src_in=100, name="a"), Clip(m, "V1", 60, 30, src_in=400, name="b", scale=1.08),
                  Clip(song, "A2", 0, 90, name="music"))
    assert rf.add_backgrounds(tl) == 2
    v0 = tl.track("V0")
    assert [(c.name, c.rec_in, c.duration, c.src_in) for c in v0] == [("a bg", 0, 60, 100), ("b bg", 60, 30, 400)]
    assert all(c.media is m and c.frame_scale == pytest.approx(3.1605) and c.scale is None for c in v0)
    assert tl.validate() == []
    xml = export(tl)
    assert xml.count('lane="-1"') == 2 and 'lane="-2"' in xml  # backgrounds, then the music
    assert xml.count('srcEnable="video"') == 2 and xml.count('amount="-96dB"') == 2
    assert xml.count('scale="3.1605 3.1605"') == 2  # only the backgrounds fill; the main clip keeps the fit
    assert 'scale="1.08 1.08"' in xml


def test_matching_clips_get_no_background():
    tl = portrait(Clip(video(1080, 1920), "V1", 0, 30))
    assert rf.add_backgrounds(tl) == 0 and not tl.track("V0")


@pytest.fixture
def broll(tmp_path_factory, media_dir):
    d = tmp_path_factory.mktemp("ext") / "Broll"
    d.mkdir()
    shutil.copy(media_dir / "broll.mp4", d / "city.mp4")
    return d / "city.mp4"


def test_cli_blur_is_the_default_and_renders_nothing(vroot, broll, capsys):
    assert main(["silence", str(broll), "--name", "b", "--format", "portrait"]) == 0
    assert "Gaussian Blur" in capsys.readouterr().out
    xml = (vroot / "output" / "b" / "b_silence_v001.fcpxml").read_text(encoding="utf-8")
    assert 'lane="-1"' in xml and " bg" in xml
    report = json.loads((vroot / "output" / "b" / "b_silence_v001.json").read_text(encoding="utf-8"))
    assert report["reframe"] == {"mode": "blur", "zoom": 2.0, "background_clips": 1}
    assert not (vroot / "cache" / "edit_copies").exists()


def test_blur_zoom_on_the_main_picture():
    m = video()
    tl = portrait(Clip(m, "V1", 0, 30, name="a"), Clip(m, "V1", 30, 30, name="b", scale=1.08),
                  Clip(m, "V1", 60, 30, name="c", scale_keys=[(0, 1.0), (29, 1.04)]))
    rf.add_backgrounds(tl, 2.0)
    assert [c.frame_scale for c in tl.track("V1")] == [2.0, 2.0, 2.0]
    xml = export(tl)
    assert 'scale="2 2"' in xml and 'scale="2.16 2.16"' in xml and 'value="2.08 2.08"' in xml  # zooms multiply
    tl2 = portrait(Clip(m, "V1", 0, 30))
    rf.add_backgrounds(tl2, 5.0)
    assert tl2.clips[0].frame_scale == pytest.approx(3.1605)  # capped at the fill
    tl3 = portrait(Clip(m, "V1", 0, 30))
    rf.add_backgrounds(tl3, 1.0)
    assert tl3.track("V1")[0].frame_scale is None  # whole picture: nothing written


def test_upscale_warning_counts_the_blur_zoom():
    hd = video(1920, 1080)
    tl = portrait(Clip(hd, "V1", 0, 30, name="x"))
    z = [zm.Zoom("x", 0, 30, "punch", scale=1.1)]
    assert zm.upscale_warnings(tl, z, base=1.5) == []  # 0.56 x 1.5 x 1.1 = 0.93
    assert "1.24x" in zm.upscale_warnings(tl, z, base=2.0)[0]  # 0.56 x 2 x 1.1


def test_cli_reframe_zoom_option(vroot, broll):
    assert main(["silence", str(broll), "--name", "z", "--format", "portrait", "--reframe-zoom", "1"]) == 0
    report = json.loads((vroot / "output" / "z" / "z_silence_v001.json").read_text(encoding="utf-8"))
    assert report["reframe"]["zoom"] == 1.0
    assert main(["silence", str(broll), "--name", "z", "--format", "portrait", "--reframe-zoom", "0.5"]) == 1


def test_export_video_filters():
    uid = ".../Filters.localized/Blur.localized/Gaussian.effectBundle"
    c = Clip(video(), "V1", 0, 30, name="a", filters=[(uid, "Gaussian Blur", [("Amount", "9999/100/100/1/0/0", "50")])])
    d = Clip(video(), "V1", 30, 30, name="b", filters=[(uid, "Gaussian Blur", [])])
    xml = export(portrait(c, d))
    assert xml.count("<effect ") == 1 and f'uid="{uid}"' in xml  # one resource, shared
    assert '<param name="Amount" key="9999/100/100/1/0/0" value="50"/>' in xml
    assert '<filter-video ref="fx1" name="Gaussian Blur"/>' in xml
