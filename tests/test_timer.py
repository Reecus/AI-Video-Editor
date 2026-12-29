"""Workout timer layer (vedit.timer): real time + rest over a cut, sped-up timeline, drawing, plan field."""

import io
from fractions import Fraction

import numpy as np
from PIL import Image
import pytest

from vedit import plan as pl
from vedit import timer as tm
from vedit.probe import AudioStream, MediaInfo
from vedit.timeline import Clip, Timeline

FPS = Fraction(30)


def video(path="D:/F/gym.mp4", frames=9000, timecode=None):
    m = MediaInfo(path=path, kind="video", size=1, hash="g1", duration=frames / 30, fps="30/1", frames=frames,
                  width=1080, height=1920, audio=[AudioStream(0, "aac", 2, 48000)])
    m.timecode = timecode
    return m


def cut_timeline(m):
    """0-10 s of the source at normal speed, then source 20-40 s at 4x (5 s on the timeline)."""
    return Timeline("t", FPS, 1080, 1920, [Clip(m, "V1", 0, 300, src_in=0, name="talk"),
                                           Clip(m, "V1", 300, 150, src_in=600, speed=4.0, name="set_fast")])


def at(rs, f):
    return next((r.total, r.rest) for r in rs if r.a <= f < r.b)


def test_timer_shows_real_time_runs_fast_in_sped_up_clips_and_freezes_after_the_last_set():
    m = video()
    rs = tm.runs(cut_timeline(m), 0, 450, tm.Clock([m]), {m.path: 0}, sets=[(0, 650, 1100)])  # a set 21.7-36.7 s
    assert at(rs, 0) == ("00:00", "00:00")
    assert at(rs, 299) == ("00:09", "00:09")  # nothing but rest so far
    assert at(rs, 300) == ("00:20", "00:20")  # the cut skips 10 s of real time: the timer jumps with it
    # 4x: one timeline second shows four seconds of real time
    assert int(at(rs, 330)[0][-2:]) - int(at(rs, 300)[0][-2:]) == 4
    total, rest = at(rs, 449)  # source 39.9 s, after the set ended at 36.7 s: frozen there
    assert total == "00:36" and rest == "00:21"  # 36.7 s total, 15 s of it exercise
    assert rs[0].a == 0 and rs[-1].b == 450 and all(x.b == y.a for x, y in zip(rs, rs[1:]))


def test_clock_uses_the_embedded_timecode_across_sources():
    a, b = video("D:/F/a.mp4", timecode="10:00:00:00"), video("D:/F/b.mp4", timecode="10:05:00:00")
    c = tm.Clock([a, b])
    assert c.at(1, 0) - c.at(0, 0) == pytest.approx(300)  # 5 minutes later, whatever a's length
    c2 = tm.Clock([video("D:/F/a.mp4", frames=600), video("D:/F/b.mp4")])  # no timecode: back to back
    assert c2.at(1, 0) == pytest.approx(20)


def test_renderer_draws_white_total_high_and_red_rest_below():
    r = tm.Renderer(tm.TimerStyle(), 540, 960)
    img = np.asarray(r.draw("12:34", "05:06"))
    rows = np.where(img[:, :, 3] > 0)[0]
    assert 0.10 * 960 < rows.min() and rows.max() < 0.25 * 960  # near the top, nothing elsewhere
    white = (img[:, :, 0] > 200) & (img[:, :, 1] > 200)
    red = (img[:, :, 0] > 150) & (img[:, :, 1] < 60)
    assert np.where(white)[0].mean() < np.where(red)[0].mean()
    assert r.png("00:00", "00:00") is r.png("00:00", "00:00")  # cached per state
    assert np.asarray(Image.open(io.BytesIO(r.blank())))[:, :, 3].max() == 0  # transparent outside the range


def test_renderer_can_draw_the_total_only():
    """job workout.timer_rest: false (user, Day 100): the white total, no red rest line."""
    r = tm.Renderer(tm.TimerStyle(show_rest=False), 540, 960)
    img = np.asarray(r.draw("12:34", "05:06"))
    red = (img[:, :, 0] > 150) & (img[:, :, 1] < 60) & (img[:, :, 3] > 0)
    white = (img[:, :, 0] > 200) & (img[:, :, 1] > 200) & (img[:, :, 3] > 0)
    assert white.any() and not red.any()
    rows = np.where(img[:, :, 3] > 0)[0]
    assert rows.max() < 0.18 * 960  # only the line at 15%
    assert r.png("00:10", "00:01") is r.png("00:10", "00:02")  # the hidden rest does not make new frames
    left = np.asarray(tm.Renderer(tm.TimerStyle(show_rest=False, total_x=0.17, total_y=0.14), 540, 960)
                      .draw("12:34", "05:06"))
    cols = np.where(left[:, :, 3] > 0)[1]
    assert cols.max() < 0.3 * 540 and abs(cols.mean() - 0.17 * 540) < 6  # job workout.timer_position


def test_plan_timer_is_checked():
    from test_workout import plan_for, set_digest

    d = set_digest()
    p = plan_for(d, show="demo")
    ids = [s.id for s in p.segments]
    assert len(ids) >= 2
    d.workout = {"timer": True}
    assert any("without a timer" in w for w in pl.check(p, d).warnings)
    p.timer = pl.PlanTimer(start=ids[0], end=ids[-1])
    r = pl.check(p, d)
    assert r.ok and not any("timer" in w for w in r.warnings)
    p.timer = pl.PlanTimer(start=ids[-1], end=ids[0])
    assert any("end must come after start" in e for e in pl.check(p, d).errors)
    p.timer = pl.PlanTimer(start="S999")
    assert any("S999 is not in the plan" in e for e in pl.check(p, d).errors)
    new, _ = pl.apply_revision(p, pl.Revision.model_validate(
        {"ops": [{"op": "set", "field": "timer", "value": {"start": ids[0], "end": None}}]}))
    assert new.timer == pl.PlanTimer(start=ids[0])
