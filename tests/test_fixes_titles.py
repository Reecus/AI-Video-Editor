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
    assert "drawtext=textfile=title0.txt:fontfile=title0.ttf:fontsize=52.5" in g and "between(t,1,3)" in g
    assert pv.title_font(tl.titles[0]).exists()
