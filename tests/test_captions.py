"""Styled caption layer: presets, layout, states and a small real render."""

from fractions import Fraction

import pytest

from vedit import captions as C
from vedit import project
from vedit import subtitles as S
from vedit.probe import probe

FPS = Fraction(30)


def words(texts, step=10):
    return [S.TlWord(i * step, i * step + step - 2, t, 1.0, "a", 0.0) for i, t in enumerate(texts)]


def test_presets_and_overrides():
    s = C.CaptionStyle.from_preset("box", size=50, uppercase=None)
    assert s.size == 50 and s.highlight == "box" and s.uppercase is True
    with pytest.raises(ValueError):
        C.CaptionStyle.from_preset("karaoke")
    with pytest.raises(ValueError):
        C.CaptionStyle.from_preset("clean", colour="#fff")


def test_layout_respects_width_words_and_lines():
    r = C.Renderer(C.CaptionStyle.from_preset("word-highlight"), 1080, 1920)
    assert r.layout(["HOLA"]) == [[0]]
    assert r.layout(["a"] * 6) is None  # max_words 5
    lines = r.layout(["transcripción", "automática"])
    assert lines is not None and len(lines) == 2
    cues = S.build_cues(words("uno dos tres cuatro cinco seis siete ocho".split()), FPS, r.layout,
                        r.style.cue_rules())
    assert all(len(c.words) <= 5 for c in cues)


def test_states_cover_every_frame_and_follow_words():
    r = C.Renderer(C.CaptionStyle.from_preset("word-highlight"), 320, 568)
    cue = S.Cue(5, 40, words(["a", "b", "c"]), [[0, 1, 2]])
    cue.words[0].start = 5
    runs = r.states([cue], 60)
    assert runs[0] == (0, 5, None, None) and runs[-1] == (40, 60, None, None)
    assert [(a, b, i) for a, b, _, i in runs[1:-1]] == [(5, 10, 0), (10, 20, 1), (20, 40, 2)]
    assert all(r1[1] == r2[0] for r1, r2 in zip(runs, runs[1:]))

    clean = C.Renderer(C.CaptionStyle.from_preset("clean"), 320, 568)
    assert [i for _, _, _, i in clean.states([cue], 60)] == [None, None, None]


def test_draw_highlights_the_active_word():
    r = C.Renderer(C.CaptionStyle.from_preset("word-highlight", stroke=0), 400, 400)
    cue = S.Cue(0, 30, words(["AA", "BB"]), [[0, 1]])
    yellow = lambda img: sum(1 for p in img.get_flattened_data() if p[3] > 200 and p[0] > 200 and p[2] < 80)  # noqa: E731
    left, right = r.draw(cue, 0), r.draw(cue, 1)
    assert yellow(left) > 0 and yellow(right) > 0
    bbox_left = left.crop((0, 0, 200, 400))
    assert yellow(bbox_left) > yellow(right.crop((0, 0, 200, 400)))


def test_render_overlay_is_frame_exact_with_alpha(vroot):
    r = C.Renderer(C.CaptionStyle.from_preset("box"), 270, 480)
    cues = S.build_cues(words(["hola", "qué", "tal"]), FPS, r.layout, r.style.cue_rules(), timeline_end=45)
    out = vroot / "output" / "t" / "t_captions.mov"
    C.render_overlay(r, cues, 45, FPS, out)
    info = probe(out)
    assert info.frames == 45 and info.frame_rate == FPS and (info.width, info.height) == (270, 480)
    assert info.vcodec == "prores" and info.pix_fmt.startswith("yuva")
    assert not list(out.parent.glob("*.partial.mov"))
    with pytest.raises(project.UnsafeWriteError):
        C.render_overlay(r, cues, 45, FPS, out)  # never overwrites


def test_render_refuses_outside_output(vroot):
    r = C.Renderer(C.CaptionStyle.from_preset("clean"), 64, 64)
    with pytest.raises(project.UnsafeWriteError):
        C.render_overlay(r, [], 3, FPS, vroot / "input" / "x.mov")
