"""Milestone 7: clip layout in the report, low-res preview, Markdown edit report."""

import json
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from vedit import cli, preview as pv, report as rp
from vedit.probe import AudioStream, MediaInfo
from vedit.timeline import Clip, Timeline, timeline_from_dict, timeline_to_dict
from vedit.tools import find_exe


def media(path="a.mp4", w=3840, h=2160, audio=True):
    return MediaInfo(path, "video", 1, "h" + path, 100.0, "30/1", 3000, w, h,
                     audio=[AudioStream(0, "aac", 2, 48000)] if audio else [])


def _eval(expr: str, t: float) -> float:
    return eval(expr, {"lt": lambda a, b: float(a < b), "gte": lambda a, b: float(a >= b), "t": t})


def test_pieces_split_at_every_v1_and_v0_edge():
    a, b = media("a.mp4"), media("b.mp4")
    tl = Timeline("t", Fraction(30), 1080, 1920, [
        Clip(a, "V1", 0, 30, 100), Clip(b, "V1", 50, 20, 0),
        Clip(a, "V0", 0, 30, 100, video_only=True), Clip(a, "V2", 10, 10)])
    ps = pv.pieces(tl)
    assert [(p.rec_in, p.duration) for p in ps] == [(0, 30), (30, 20), (50, 20)]
    assert ps[0].fg.media is a and ps[0].bg.media is a
    assert ps[1].fg is None and ps[1].bg is None  # gap: black
    assert ps[2].fg.media is b and ps[2].bg is None


def test_ramp_expression_is_linear_between_keys_and_held_outside():
    e = pv.ramp_expr([(1.0, 1.0), (2.0, 1.5), (4.0, 1.5), (5.0, 1.0)])
    assert "if(" not in e  # flat, no nesting
    for t, want in [(0, 1.0), (1.0, 1.0), (1.5, 1.25), (3, 1.5), (4.5, 1.25), (5, 1.0), (9, 1.0)]:
        assert _eval(e, t) == pytest.approx(want)


def test_zoom_and_volume_follow_the_piece_offset():
    c = Clip(media(), "V1", 0, 90, scale_keys=[(30, 1.0), (60, 2.0)], volume_keys=[(0, -18.0), (30, -26.0)])
    s = pv.scale_at(c, 30, Fraction(30))  # piece starts at the first key
    assert _eval(s, 0) == pytest.approx(1.0) and _eval(s, 0.5) == pytest.approx(1.5)
    assert pv.scale_at(Clip(media(), "V1", 0, 9, scale=1.2), 0, Fraction(30)) == 1.2
    assert "eval=frame" in pv.volume_filter(c, 0, Fraction(30))
    assert pv.volume_filter(Clip(media(), "A2", 0, 9, volume_db=-18), 0, Fraction(30)) == "volume=-18dB"


def test_muted_and_background_clips_are_silent():
    assert pv.has_sound(Clip(media(), "V1", 0, 9))
    assert not pv.has_sound(Clip(media(), "V0", 0, 9, video_only=True))
    assert not pv.has_sound(Clip(media(), "V2", 0, 9, volume_db=-96))
    assert not pv.has_sound(Clip(media(audio=False), "V1", 0, 9))


def test_geometry_matches_resolve_fit_scale_and_position():
    tl = Timeline("t", Fraction(30), 1080, 1920)
    c = Clip(media(), "V1", 0, 30, frame_scale=2.0, position=(108.0, 192.0))
    chain, x, y = pv.placed(c, 0, tl, (540, 960), "in", "out")
    # fit of 3840x2160 in 540x960 = 540 wide; x2 -> 1080x608 (even)
    assert "scale=1080:608" in chain
    assert x == "(W-w)/2+54.00" and y == "(H-h)/2-96.00"  # +y is up in FCPXML, down in FFmpeg
    assert pv.preview_size(tl) == (540, 960)
    assert pv.preview_size(Timeline("t", Fraction(30), 1920, 1080)) == (960, 540)


def test_layout_round_trip():
    a, b = media("a.mp4"), media("m.wav", audio=True)
    tl = Timeline("t", Fraction(30000, 1001), 1080, 1920, [
        Clip(a, "V1", 0, 30, 5, "S001", scale_keys=[(0, 1.0), (10, 1.1)], frame_scale=2.0, position=(1.5, -2.0)),
        Clip(a, "V0", 0, 30, 5, "S001 bg", frame_scale=3.16, volume_db=-96, video_only=True),
        Clip(b, "A2", 0, 30, role="music", volume_keys=[(0, -18.0)])], markers=[(3, "SRT")])
    d = json.loads(json.dumps(timeline_to_dict(tl)))
    back = timeline_from_dict(d, {"a.mp4": a, "m.wav": b})
    assert sorted(map(repr, back.clips)) == sorted(map(repr, tl.clips))
    assert back.fps == tl.fps and back.markers == tl.markers


def test_report_markdown_sections(tmp_path):
    js = tmp_path / "x_edit_v001.json"
    r = {"vedit": "0", "created": "now", "timeline": {"fps": "30/1", "size": [1080, 1920], "frames": 300, "clips": 3},
         "job": {"format": "portrait", "style": {"reframe": "blur"}, "assets": {"music": ["m.wav"]}},
         "params": {"threshold_db": -35}, "sources": [{"path": "a.mp4", "frames": 9, "fps": "30/1", "hash": "abc"}],
         "plan": {"file": "p.json", "digest": "d", "title": "T", "story": "S",
                  "segments": [{"id": "S001", "role": "hook", "rec_in": 0, "rec_out": 90, "zoom": None, "reason": "why"}],
                  "cut": [{"ids": ["S002"], "reason": "dup"}],
                  "broll": [{"asset": "I01", "over": "S001", "offset": 0, "duration": None, "fit": "fit", "reason": "logo"}]},
         "zooms": {"style": "subtle", "zooms": [{"rec_in": 30, "clip": "S001", "kind": "emphasis", "scale": None,
                                                "keys": [[0, 1.0], [5, 1.08], [9, 1.0]], "reason": "word"}]},
         "reframe": {"mode": "blur", "zoom": 2.0, "background_clips": 1},
         "srt_drop_at": {"frame": 3, "timecode": "01:00:00:03"}, "command": "python -m vedit build p.json"}
    md = rp.to_markdown(r, js)
    for want in ["# Edit report: x_edit_v001", "| 1 | S001 | hook |", "- S002: dup", "to the segment end",
                 "up to 1.08 (animated)", "Gaussian Blur", "01:00:00:03", "python -m vedit build p.json",
                 "x_edit_v001_preview.mp4"]:
        assert want in md, want
    assert "None" not in md


def _frames(path: Path) -> tuple[int, bool]:
    r = subprocess.run([find_exe("ffprobe"), "-v", "error", "-count_frames", "-show_entries",
                        "stream=codec_type,nb_read_frames", "-of", "json", str(path)], capture_output=True, text=True)
    st = json.loads(r.stdout)["streams"]
    v = next(int(s["nb_read_frames"]) for s in st if s["codec_type"] == "video")
    return v, any(s["codec_type"] == "audio" for s in st)


def test_cli_silence_writes_layout_and_report_then_preview(vroot, media_dir, capsys):
    music = media_dir / "music_100bpm_long.wav"
    assert cli.main(["music", str(media_dir / "clip_B_landscape.mp4"), "--format", "portrait",
                     "--music", str(music), "--zooms", "punchy", "--no-words"]) == 0
    js = next((vroot / "output" / "clip_B_landscape").glob("*_music_v001.json"))
    r = json.loads(js.read_text(encoding="utf-8"))
    tracks = {c["track"] for c in r["layout"]["clips"]}
    assert {"V0", "V1", "A2"} <= tracks
    md = rp.outputs_for(js)["report"]
    assert md.exists() and "## Music" in md.read_text(encoding="utf-8")

    assert cli.main(["preview", str(js.with_suffix(".fcpxml")), "--dry-run"]) == 0
    assert not rp.outputs_for(js)["preview"].exists()
    assert cli.main(["preview", str(js), "--yes", "--long-side", "320"]) == 0
    out = rp.outputs_for(js)["preview"]
    frames, audio = _frames(out)
    assert frames == r["timeline"]["frames"] and audio
    assert not list((vroot / "cache" / "preview").glob("*/*"))  # work files removed
    assert cli.main(["preview", str(js), "--yes"]) == 1  # never overwrites
    assert cli.main(["report", str(js)]) == 1  # report exists: not overwritten
    assert cli.main(["report", str(js), "--show"]) == 0
    assert "# Edit report" in capsys.readouterr().out
