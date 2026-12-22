"""Transcript fixes (job.transcript_fixes), titles and the held last frame (plan.titles / hold_end)."""

import json
from fractions import Fraction

import pytest
from pydantic import ValidationError

from vedit import preview as pv
from vedit.exporters import fcpxml
from vedit.job import TranscriptFix
from vedit.probe import MediaInfo
from vedit.timeline import Clip, Timeline, Title, timeline_from_dict, timeline_to_dict
from vedit.transcribe import Segment, Transcript, Word, apply_fixes, spread_words


def transcript():
    words = [Word(1.0, 1.2, "Así"), Word(1.3, 1.4, "que"), Word(1.5, 1.7, "bueno,"), Word(1.8, 2.0, "tengo"),
             Word(2.1, 2.2, "que"), Word(2.3, 2.6, "creerme.")]
    words2 = [Word(5.0, 5.2, "Un"), Word(5.3, 5.5, "100"), Word(5.5, 5.6, "%"), Word(5.7, 6.0, "mejor")]
    return Transcript("D:/x/take_2.MP4", "h", "es", "m", [Segment(1.0, 2.6, "...", words), Segment(5.0, 6.0, "...", words2)])


def texts(t):
    return [w.text for w in t.words]


def test_replace_keeps_the_timing_of_the_words_it_replaces():
    t = transcript()
    notes = apply_fixes(t, [TranscriptFix(replace="Así que bueno, tengo que creerme.", text="Así que van a tener que creerme."),
                            TranscriptFix(replace="un 100%", text="1%", source="take_2")])
    assert texts(t) == ["Así", "que", "van", "a", "tener", "que", "creerme.", "1%", "mejor"]
    assert t.words[0].start == 1.0 and t.words[6].end <= 2.6
    assert t.words[7].start == 5.0 and len(t.segments) == 2 and len(notes) == 2


def test_replace_needs_whole_words_and_reports_misses():
    t = transcript()
    notes = apply_fixes(t, [TranscriptFix(replace="ngo que", text="x", source="take_2.MP4")])
    assert texts(t) == texts(transcript()) and notes[0].startswith("!")
    assert apply_fixes(transcript(), [TranscriptFix(replace="bueno", text="x", source="other.MP4")]) == []


def test_at_adds_missed_speech_and_replaces_what_was_heard_there():
    t = transcript()
    apply_fixes(t, [TranscriptFix(at=(0.0, 1.45), text="Hola a todos", source="take_2.MP4")])
    assert texts(t)[:4] == ["Hola", "a", "todos", "bueno,"]
    assert t.segments[0].text == "Hola a todos" and t.words[2].seg_end  # its own phrase
    ws = spread_words("uno dos tres", 1.0, 4.0)
    assert ws[0].start == 1.0 and ws[-1].end <= 4.0 and all(a.end <= b.start for a, b in zip(ws, ws[1:]))


def test_fix_validation():
    with pytest.raises(ValidationError):
        TranscriptFix(text="x")  # neither
    with pytest.raises(ValidationError):
        TranscriptFix(text="x", at=(1, 2))  # no source
    with pytest.raises(ValidationError):
        TranscriptFix(text="x", at=(3, 2), source="a")


def media(path="a.mp4"):
    return MediaInfo(path, "video", 1, "h", 10.0, "30/1", 300, 1920, 1080)


def test_title_export_and_round_trip():
    tl = Timeline("t", Fraction(30), 1080, 1920, [Clip(media(), "V1", 0, 90)],
                  titles=[Title("Continuará... & más", "V2", 60, 60)])
    assert tl.duration == 120 and "V2" in tl.tracks and not tl.validate()
    x = fcpxml.export(tl)
    assert 'name="Basic Title"' in x and "Continuará... &amp; más</text-style>" in x and 'lane="1"' in x
    assert '<gap name="Gap" offset="90/30s"' in x  # the spine covers the title's tail
    back = timeline_from_dict(json.loads(json.dumps(timeline_to_dict(tl))), {"a.mp4": tl.clips[0].media})
    assert back.titles == tl.titles


def test_title_rules():
    bad = Timeline("t", Fraction(30), 1080, 1920, [Clip(media(), "V1", 0, 90), Clip(media(), "V2", 0, 30)],
                   titles=[Title("a", "V1", 0, 30), Title("b", "V2", 10, 30)])
    errs = " ".join(bad.validate())
    assert "titles go on V2" in errs and "overlaps" in errs


def test_preview_draws_titles():
    tl = Timeline("t", Fraction(30), 1080, 1920, [Clip(media(), "V1", 0, 90)], titles=[Title("Fin", "V2", 30, 60)])
    _, graph, _ = pv.final_job(tl, (540, 960), "p.txt", None, [("title0.txt", "title0.ttf")])
    g = ";".join(graph)
    assert "drawtext=textfile=title0.txt:fontfile=title0.ttf:fontsize=52.5" in g and "between(t,0.983333,2.983333)" in g
    assert pv.title_font(tl.titles[0]).exists()


def test_preview_upper_tracks_frame_exact():
    # b-roll on V2 from frame 429 at 29.97 fps: no frame of V1 may show through (ms-rounded pieces)
    fps = Fraction(30000, 1001)
    tl = Timeline("t", fps, 1080, 1920, [Clip(media(), "V1", 0, 900), Clip(media(), "V2", 429, 30)])
    _, graph, _ = pv.final_job(tl, (540, 960), "p.txt", None)
    g = ";".join(graph)
    assert "[0:v]settb=expr=1001/30000,setpts=N[m0]" in g
    assert "setpts=N+429" in g and "between(t,14.297617,15.298617)" in g


def test_preview_keyed_zoom_is_sub_pixel(media_dir, tmp_path):
    # a slow push on a frame-filling clip: one fixed scale + perspective (no per-frame whole-pixel resize)
    import subprocess
    src = sorted(media_dir.glob("*.mp4"))[0]
    from vedit.probe import probe
    m = probe(src)
    fps = Fraction(30)
    c = Clip(m, "V1", 0, 30, scale_keys=[(0, 1.0), (29, 1.04)])
    tl = Timeline("t", fps, m.width, m.height, [c])
    chain, x, y = pv.placed(c, 0, tl, (m.width // 2 * 2, m.height // 2 * 2), "i", "o")
    assert "perspective=" in chain and "eval=frame" in chain and "eval=frame:" not in chain.split("perspective")[0]
    out = tmp_path / "z.mp4"
    graph = f"[0:v]fps=30,setpts=PTS-STARTPTS[i];{chain}"
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-filter_complex", graph, "-map", "[o]",
                        "-frames:v", "30", str(out)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_fcpxml_title_keeps_line_breaks():
    tl = Timeline("t", Fraction(30), 1080, 1920, [Clip(media(), "V1", 0, 90)],
                  titles=[Title("15 Goblet squats\n(+6 kg)", "V2", 0, 30, name="15 Goblet squats (+6 kg)")])
    x = fcpxml.export(tl)
    assert ">15 Goblet squats&#10;(+6 kg)</text-style>" in x
    assert 'name="15 Goblet squats (+6 kg)"' in x


def test_preview_keyed_zoom_keeps_aspect_on_wide_picture():
    # blur reframe: landscape main picture at 2x on a portrait frame (wider than the frame, shorter than it).
    # The smooth-zoom path must crop the overflow, never squash the picture to the canvas (dia_94_5).
    import re
    from vedit.probe import MediaInfo
    m = MediaInfo(path="x.mp4", kind="video", size=1, hash="h", duration=10.0, fps="30", frames=300, width=3840, height=2160)
    c = Clip(m, "V1", 0, 30, scale_keys=[(0, 1.0), (29, 1.15)], frame_scale=2.0)
    tl = Timeline("t", Fraction(30), 1080, 1920, [c])
    chain, _, _ = pv.placed(c, 0, tl, (540, 960), "i", "o")
    sw, sh = map(int, re.search(r"scale=(\d+):(\d+)", chain).groups())
    assert abs(sw / sh - 16 / 9) < 0.01
    assert "crop=" in chain and "perspective=" in chain


def test_title_sub_line_sits_under_the_title():
    """plan titles[].sub: a smaller line under the title (DÍA 97 / otra vez...), the title does not move."""
    from vedit import cli
    from vedit.plan import PlanTitle

    main = Title("DÍA 97", "V2", 0, 90, size=270.0)
    shown, size, y = cli._sub_layout("otra vez...", main, 1080, 1920, "portrait")
    assert shown == "otra vez..." and size == pytest.approx(270 * cli.SUB_SCALE)
    assert 0.08 < y < 0.15  # just below the centred title, well inside the frame
    sub = Title(shown, "V3", 30, 60, size=size, y=y)
    tl = Timeline("t", Fraction(30), 1080, 1920, [Clip(media(), "V1", 0, 90)], titles=[main, sub])
    assert not tl.validate()
    x = fcpxml.export(tl)
    assert x.count("<adjust-transform") == 1 and f'position="0 {round(-100 * y, 2):g}"' in x
    _, graph, _ = pv.final_job(tl, (540, 960), "p.txt", None, [("t0.txt", "t0.ttf"), ("t1.txt", "t1.ttf")])
    g = ";".join(graph)
    assert "y=(h-text_h)/2:enable" in g and f"y=(h-text_h)/2+{pv._num(y)}*h" in g
    back = timeline_from_dict(json.loads(json.dumps(timeline_to_dict(tl))), {"a.mp4": tl.clips[0].media})
    assert back.titles == tl.titles
    with pytest.raises(ValidationError):
        PlanTitle(text="DÍA 97", over="S001", sub="", reason="opening title")
