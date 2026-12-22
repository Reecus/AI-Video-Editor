"""The user's look (dia93 render, 2026-12-01): boxed captions, subtitle timing, titles, black end hold."""

from fractions import Fraction

import pytest

from vedit import captions, preview as pv
from vedit.exporters import fcpxml
from vedit.probe import MediaInfo
from vedit.subtitles import Cue, TlWord, adjust_timing
from vedit.timeline import Clip, Timeline, Title


def w(start, end, text="hola"):
    return TlWord(start, end, text, 1.0, "a.mp4", start / 30)  # source time = timeline time (no cut)


def test_boxed_is_the_default_look():
    from vedit.job import Style
    assert Style().captions == "boxed" and captions.CAPTION_PRESETS[0] == "boxed"
    s = captions.CaptionStyle.from_preset("boxed")
    assert (s.max_words, s.delay, s.max_word, s.background, s.position) == (1, 0.13, 1.0, "#00000080", 0.80)


def test_boxed_draws_a_half_black_box_centred_at_80_percent():
    try:
        r = captions.Renderer(captions.CaptionStyle.from_preset("boxed"), 1080, 1920)
    except ValueError:
        pytest.skip("Montserrat SemiBold is not installed")
    img = r.draw(Cue(0, 10, [w(0, 10, "terminé")]), None)
    a = img.getchannel("A")
    box = a.getbbox()
    x0, y0, x1, y1 = box
    assert abs((y0 + y1) / 2 - 0.80 * 1920) < 6  # measured: centre y 1535
    assert 125 <= y1 - y0 <= 150  # measured: 137 px high
    assert abs((x0 + x1) / 2 - 540) < 3
    corner_in = img.getpixel((x0 + 30, y0 + 4))
    assert corner_in[:3] == (0, 0, 0) and 120 <= corner_in[3] <= 136  # 50% black
    assert img.getpixel((x0, y0))[3] == 0  # rounded corner


def test_timing_delays_and_trims_stretched_words():
    fps = Fraction(30000, 1001)
    out = adjust_timing([w(10, 20, "Este"), w(20, 87, "19"), w(87, 100, "minutos")], fps, delay=0.13, max_word=1.0,
                        total=102)
    assert [(x.start, x.end) for x in out] == [(14, 24), (61, 91), (91, 102)]  # +4 frames; '19' keeps its last 30
    assert adjust_timing([w(10, 20)], fps, total=5) == []


def media(path="a.mp4", w_=1920, h=1080):
    return MediaInfo(path, "video", 1, "h", 10.0, "30/1", 300, w_, h)


def test_title_look_in_fcpxml_and_preview():
    t = Title("DÍA 93*", "V2", 0, 30, size=210.0)
    tl = Timeline("t", Fraction(30), 1080, 1920, [Clip(media(), "V1", 0, 60)], titles=[t])
    x = fcpxml.export(tl)
    assert 'font="Montserrat"' in x and 'fontFace="SemiBold"' in x and 'fontSize="210"' in x
    assert 'shadowColor="0 0 0 0.6"' in x
    _, g, _ = pv.final_job(tl, (540, 960), "p.txt", None, [("t.txt", "t.ttf")])
    assert "shadowcolor=black@0.55" in ";".join(g)
    try:
        assert "montserrat" in pv.title_font(t).name.lower()
    except ValueError:
        pass


def test_black_hold_extends_the_timeline_and_music():
    from vedit import music as mu
    tl = Timeline("t", Fraction(30), 1080, 1920, [Clip(media(), "V1", 0, 60)], min_duration=120)
    assert tl.duration == 120 and not tl.validate()
    x = fcpxml.export(tl)
    assert '<gap name="Gap" offset="2s"' in x or '<gap name="Gap" offset="60/30s"' in x
    assert [(p.rec_in, p.duration, p.fg) for p in pv.pieces(tl)][-1] == (60, 60, None)  # black
    assert mu  # placement end is checked in the CLI test below


def test_subtitle_force_style_for_the_preview():
    s = pv.subtitle_style({"size": 104, "position": 0.8, "background": "#00000080", "box_pad": 0.22},
                          (540, 960), "Montserrat SemiBold")
    assert "Fontname=Montserrat SemiBold" in s and "BorderStyle=3" in s and "OutlineColour=&H7F000000" in s


def test_overlapping_words_never_show_twice():
    fps = Fraction(30)
    out = adjust_timing([w(10, 12, "en"), w(11, 20, "realidad"), w(12, 13, "x")], fps)
    assert [(x.start, x.end, x.text) for x in out] == [(10, 12, "en"), (12, 20, "realidad")]
    r = captions.Renderer.__new__(captions.Renderer)  # states() only needs the style
    r.style = captions.CaptionStyle(highlight="none")
    runs = r.states([Cue(10, 12, [w(10, 12)]), Cue(11, 20, [w(11, 20)])], 30)
    assert sum(b - a for a, b, _, _ in runs) == 30  # every frame exactly once


def test_preview_draws_subtitles_in_the_look(vroot, tmp_path):
    from vedit.timeline import Clip, Timeline
    try:
        captions.find_font("Montserrat SemiBold.ttf")
    except ValueError:
        pytest.skip("Montserrat SemiBold is not installed")
    tl = Timeline("t", Fraction(30), 1080, 1920, [Clip(media(), "V1", 0, 30)])
    work = vroot / "cache" / "w"
    work.mkdir(parents=True)
    style = dict(captions.PRESETS["boxed"])
    assert pv._caption_layer([(0, 10, "hola"), (10, 20, "mundo")], style, tl, (540, 960), work) == "captions.mov"
    assert (work / "captions.mov").stat().st_size > 0


def test_titles_span_70_percent_portrait_40_landscape():
    from PIL import ImageFont
    from vedit.cli import _title_layout

    def _title_size(*a):
        return _title_layout(*a)[1]
    t = Title("Continuará...", "V2", 0, 1)
    for (w_, h, fmt, share) in [(1080, 1920, "portrait", 0.70), (1920, 1080, "landscape", 0.40)]:
        size = _title_size(t.text, w_, h, fmt)
        font = ImageFont.truetype(str(pv.title_font(t)), round(size))
        l, _, r, _ = font.getbbox(t.text)
        assert abs((r - l) / w_ - share) < 0.02
    assert _title_size("Hi", 1080, 1920, "portrait") <= 0.25 * 1080  # short text: capped


def test_long_titles_wrap_instead_of_shrinking():
    from vedit.cli import _title_layout
    text, size = _title_layout("15 Goblet squats (+6 kg)", 1080, 1920, "portrait")
    assert text == "15 Goblet squats\n(+6 kg)" and size >= 0.08 * 1080
    text, size = _title_layout("18 Side to side lunges", 1080, 1920, "portrait")
    assert text.count("\n") == 1 and size >= 0.08 * 1080
    assert _title_layout("15 Comandos", 1080, 1920, "portrait")[0] == "15 Comandos"  # fits: one line
    assert _title_layout("60 Lagartijas\n45 Air squats", 1080, 1920, "portrait")[0] == "60 Lagartijas\n45 Air squats"
    assert _title_layout("Continuará...", 1920, 1080, "landscape")[0] == "Continuará..."


def test_boxed_phrases_of_three_words_cut_at_pauses():
    from vedit.subtitles import build_cues
    s = captions.CaptionStyle.from_preset("boxed", max_words=3)
    assert (s.max_words, s.max_lines, s.max_word) == (3, 1, None)  # one line, no word trimming for phrases
    assert captions.CaptionStyle.from_preset("boxed").max_lines == 1  # word by word stays one line
    fps = Fraction(30)
    words = [w(0, 8, "hoy"), w(8, 16, "vamos"), w(16, 24, "a"), w(24, 32, "ver"),  # 4 words, no pause
             w(32, 40, "algo"), w(52, 60, "nuevo"), w(60, 68, "y"), w(68, 76, "bueno")]  # 0.4 s pause
    cues = build_cues(words, fps, lambda t: [list(range(len(t)))], s.cue_rules(), 100)
    assert [" ".join(x.text for x in c.words) for c in cues] == ["hoy vamos a", "ver algo", "nuevo y bueno"]


def test_boxed_phrase_takes_fewer_words_when_wide():
    # long words: fewer words in the box rather than a second line or text off the frame (user, 2026-12-20)
    from vedit.subtitles import build_cues
    try:
        r = captions.Renderer(captions.CaptionStyle.from_preset("boxed", max_words=3), 1080, 1920)
    except ValueError:
        pytest.skip("Montserrat SemiBold is not installed")
    assert r.layout(["hola"]) == [[0]]
    assert r.layout(["muchísimas", "cosas", "nuevas"]) is None  # wider than the frame on one line
    assert r.layout(["a", "b", "c", "d"]) is None  # more than max_words
    words = [w(0, 8, "muchísimas"), w(8, 16, "cosas"), w(16, 24, "nuevas"), w(24, 32, "hoy")]
    cues = build_cues(words, Fraction(30), r.layout, r.style.cue_rules(), 100)
    assert all(len(c.words) < 3 for c in cues) and sum(len(c.words) for c in cues) == 4
    assert all(c.lines == [list(range(len(c.words)))] for c in cues)
