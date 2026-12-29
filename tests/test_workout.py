"""Workout videos: exercise sets from motion, set segments, speed changes (timeline, FCPXML, preview), credits."""

import json
import subprocess
import xml.etree.ElementTree as ET
from fractions import Fraction

import numpy as np
import pytest

from vedit import cli
from vedit import digest as dg
from vedit import motion as mo
from vedit import plan as pl
from vedit import preview as pv
from vedit import subtitles as subs
from vedit import transcribe as tr
from vedit.exporters import fcpxml
from vedit.job import Job
from vedit.probe import AudioStream, MediaInfo, probe
from vedit.timeline import Clip, Timeline, split_clip, timeline_from_dict, timeline_to_dict
from vedit.tools import find_exe

FPS = Fraction(30)


def video(path="D:/F/gym.mp4", frames=9000, w=1080, h=1920, h_="g1"):
    return MediaInfo(path=path, kind="video", size=1, hash=h_, duration=frames / 30, fps="30/1", frames=frames,
                     width=w, height=h, audio=[AudioStream(0, "aac", 2, 48000)])


def W(start, end, text, seg_end=False):
    return tr.Word(start, end, text, 1.0, seg_end)


# ---------------------------------------------------------------- motion


def exercise_frames(seconds=40, start=10.0, end=30.0, period=2.0):
    """Small grey frames: a still room, and a bright block moving up and down (one rep per `period`)
    between `start` and `end` seconds."""
    n = int(seconds * mo.SAMPLE_FPS)
    fr = np.full((n, 40, mo.WIDTH), 60, dtype=np.uint8)
    rng = np.random.default_rng(1)
    fr += rng.integers(0, 3, fr.shape, dtype=np.uint8)  # sensor noise
    for i in range(n):
        t = i / mo.SAMPLE_FPS
        if start <= t < end:
            y = int(15 - 12 * np.cos(2 * np.pi * (t - start) / period))  # starts at the top pose
            fr[i, y:y + 6, 18:30] = 220
        else:
            fr[i, 3:9, 18:30] = 220  # resting at the start pose
    return fr


def test_find_sets_finds_the_set_its_period_and_first_rep():
    rate = Fraction(30)
    sets = mo.find_sets(exercise_frames(), (0, 40 * 30), rate)
    assert len(sets) == 1
    s = sets[0]
    assert s.period == pytest.approx(2.0, abs=0.15)
    assert 8 * 30 <= s.a <= 11 * 30 and 29 * 30 <= s.b <= 31 * 30
    rep_s = (s.rep[1] - s.rep[0]) / 30
    assert 1.6 <= rep_s <= 2.6  # one rep (+ a little padding)
    assert s.a <= s.rep[0] <= s.a + 3 * 30
    assert 8 <= s.reps <= 12


def test_set_edges_follow_the_picture_not_the_window_grid():
    """refine_edges grows a set that the window grid cut short, pulls in one that took in walking (a different
    picture), and does not grow over a long still rest in the start pose."""
    F = mo.SAMPLE_FPS
    fr = exercise_frames(seconds=50, start=13.3, end=33.7)
    fr[: int(9 * F), 3:9, 18:30] = 60
    fr[: int(9 * F), 25:35, 2:10] = 200  # elsewhere in the room until 9 s, then 4.3 s still in the start pose
    a, b = mo.refine_edges(fr, int(17 * F), int(30 * F), 0, len(fr))  # grid too short on both sides
    assert abs(a / F - 13.3) <= 0.6 and abs(b / F - 33.7) <= 0.6
    a, b = mo.refine_edges(fr, int(9 * F), int(33.7 * F), 0, len(fr))  # grid took in the walking
    assert a / F >= 9.0
    a, b = mo.refine_edges(fr, int(13.3 * F), int(33.7 * F), 0, len(fr))
    assert b / F <= 33.7 + 0.6  # 16 s still in the start pose after the set: not grown over


def test_still_footage_and_short_stretches_have_no_sets():
    still = exercise_frames(start=99, end=99)
    assert mo.find_sets(still, (0, 40 * 30), Fraction(30)) == []
    assert mo.find_sets(exercise_frames(), (0, 4 * 30), Fraction(30)) == []  # shorter than a set


def test_wordless_stretches_keep_away_from_speech():
    out = mo.wordless_stretches([(100, 160), (600, 650)], 1000, min_len=120, edge=9)
    assert out == [(169, 591), (659, 1000)]
    assert mo.wordless_stretches([], 500, 120, 9) == [(0, 500)]


# ---------------------------------------------------------------- digest + set treatments


def set_digest(workout=None):
    """Speech 'Vamos.' (1-1.5 s), a set 5-25 s (first rep 5.0-7.0 s), speech 'Diez sentadillas.' (27-28 s)."""
    m = video(frames=40 * 30)
    words = [W(1.0, 1.5, "Vamos."), W(27.0, 27.4, "Diez"), W(27.4, 28.0, "sentadillas.")]
    keeps = [(0, 60), (300, 330), (800, 900), (800 + 100, 1200)]
    st = mo.SetInfo(150, 750, (150, 210), 2.0, 10, 0.9)
    job = Job(sources=["x"], format="portrait", brief="t")
    return dg.build("w", None, job, FPS, (1080, 1920), [m], [keeps], [words],
                    {"threshold_db": -35.0, "min_silence": 0.5, "padding": 0.15, "min_clip": 0.3, "audio_stream": 0},
                    0.3, {}, sets=[[st]], workout=workout)


def test_set_segment_is_kept_whole_and_owns_its_frames():
    d = set_digest()
    kinds = [(s.kind, s.text) for s in d.segments]
    assert ("set", "") in kinds and ("speech", "Vamos.") in kinds and ("speech", "Diez sentadillas.") in kinds
    s = next(x for x in d.segments if x.kind == "set")
    assert s.clips == [(150, 750)] and s.rep == (150, 210) and s.reps == 10
    for o in d.segments:
        if o is not s:  # no other segment plays a frame of the set
            assert all(b <= 150 or a >= 750 for a, b in o.clips), o
    text = dg.to_text(d)
    assert "[set: ~10 reps of 2.0s, first rep 2.0s; demo" in text and "1 exercise sets" in text
    back = dg.Digest.from_dict(json.loads(json.dumps(d.to_dict())))
    assert back.segments == d.segments and dg.content_hash(back) == d.hash


def test_set_pieces_demo_fast_glimpse_and_cap():
    s = dg.DSegment("S002", "set", 0, (150, 750), [(150, 750)], rep=(150, 210), period=2.0, reps=10)
    demo = dg.set_pieces(s, "demo", None, None, FPS, FPS)
    assert [(a, b, t) for a, b, _, t, _ in demo] == [(150, 210, "rep"), (210, 750, "fast")]
    assert demo[0][2] == 1.0 and demo[0][4] == 60
    assert demo[1][4] == 135 and demo[1][2] == pytest.approx(4.0)  # 540 frames at 4x
    fast = dg.set_pieces(s, "fast", 5.0, None, FPS, FPS)
    assert fast == [(150, 750, 5.0, "fast", 120)]
    g = dg.set_pieces(s, "glimpse", None, None, FPS, FPS, {"glimpse": 1.5, "glimpse_speed": 8.0})
    (a, b, sp, tag, n), = g
    assert tag == "glimpse" and n == 45 and b - a == 360 and a > 150 and b < 750 and sp == 8.0
    capped = dg.set_pieces(s, "demo", None, 2.0, FPS, FPS)  # rest: 540 frames into 2 s -> 9x
    assert capped[1][4] == 60 and capped[1][2] == pytest.approx(9.0) and capped[1][1] == 750
    over = dg.set_pieces(s, "fast", None, 1.0, FPS, FPS)  # 600 frames into 1 s would be 20x: capped at 16x
    assert over[0][2] == pytest.approx(dg.MAX_SPEED) and over[0][4] == 30 and over[0][1] - over[0][0] == 480


def plan_for(d, **seg_kw):
    ids = [s.id for s in d.segments]
    set_id = next(s.id for s in d.segments if s.kind == "set")
    segs = [{"id": i, "reason": "kept"} | (seg_kw if i == set_id else {}) for i in ids
            if d.segment(i).kind in ("speech", "set")]
    used = {x["id"] for x in segs}
    cut = [{"ids": [i], "reason": "left out"} for i in ids if i not in used]
    return pl.Plan.model_validate({"digest": d.hash, "story": "a set", "segments": segs, "cut": cut})


def test_plan_check_times_sets_and_rejects_show_on_speech():
    d = set_digest()
    r = pl.check(plan_for(d, show="demo"), d)
    assert r.ok, r.errors
    st = next(p for p in r.placed if p.show)
    assert st.rec_out - st.rec_in == 60 + 135 and st.speed == pytest.approx(4.0)
    speech = next(s.id for s in d.segments if s.kind == "speech")
    bad = plan_for(d)
    next(x for x in bad.segments if x.id == speech).show = "fast"
    assert any("only for exercise sets" in e for e in pl.check(bad, d).errors)


def test_build_timeline_plays_the_rep_then_the_set_sped_up_without_sound():
    d = set_digest()
    m = video(frames=40 * 30)
    tl, placed = pl.build_timeline(plan_for(d, show="demo"), d, [m], {})
    rep = next(c for c in tl.clips if c.name.endswith("_rep"))
    fast = next(c for c in tl.clips if c.name.endswith("_fast"))
    assert (rep.src_in, rep.duration, rep.speed) == (150, 60, 1.0) and rep.scale_keys  # slow push on the rep
    assert (fast.src_in, fast.duration, fast.src_frames(FPS)) == (210, 135, 540) and fast.scale == 1.0
    assert rep.video_only and fast.video_only and fast.rec_in == rep.rec_out
    assert not tl.validate()


def test_set_scale_frames_the_whole_set_and_is_checked():
    """plan segments[].scale (user, Day 100: twenty rounds of one exercise looked all the same): a fixed
    close framing on every piece of the set, shown in the review table; not on speech, not with zoom."""
    d = set_digest()
    m = video(frames=40 * 30)
    p = plan_for(d, show="demo", scale=1.5)
    r = pl.check(p, d)
    assert r.ok, r.errors
    assert pl.describe_zoom(next(x for x in r.placed if x.show).zoom) == "x1.5"
    tl, _ = pl.build_timeline(p, d, [m], {})
    pieces = [c for c in tl.clips if c.name.endswith(("_rep", "_fast"))]
    assert len(pieces) == 2 and all(c.scale == 1.5 and not c.scale_keys for c in pieces)
    both = plan_for(d, show="glimpse", scale=1.5, zoom="punch")
    assert any("zoom or scale" in e for e in pl.check(both, d).errors)
    speech = next(s.id for s in d.segments if s.kind == "speech")
    bad = plan_for(d)
    next(x for x in bad.segments if x.id == speech).scale = 1.3
    assert any("'scale' is for exercise sets" in e for e in pl.check(bad, d).errors)
    moved = plan_for(d, show="demo", scale=1.5, position=[0, -12])
    assert pl.check(moved, d).ok
    tl, _ = pl.build_timeline(moved, d, [m], {})
    assert all(c.position == (0.0, -0.12 * 1920) for c in tl.clips if c.name.endswith(("_rep", "_fast")))
    assert any("give scale too" in e for e in pl.check(plan_for(d, show="demo", position=[0, -5]), d).errors)
    assert any("uncovers the frame edge" in e for e in pl.check(plan_for(d, show="demo", scale=1.2, position=[0, -15]), d).errors)
    sid = next(s.id for s in d.segments if s.kind == "set")
    new, log = pl.apply_revision(p, pl.Revision.model_validate({"ops": [{"op": "update", "id": sid, "scale": "none"}]}))
    assert next(x for x in new.segments if x.id == sid).scale is None and "scale none" in log[0]


def test_revision_updates_show_speed_and_seconds():
    d = set_digest()
    p = plan_for(d, show="demo")
    sid = next(s.id for s in d.segments if s.kind == "set")
    rev = pl.Revision.model_validate({"ops": [{"op": "update", "id": sid, "show": "glimpse", "speed": 10,
                                               "seconds": 2}]})
    new, log = pl.apply_revision(p, rev)
    seg = next(x for x in new.segments if x.id == sid)
    assert (seg.show, seg.speed, seg.seconds) == ("glimpse", 10.0, 2.0) and "show glimpse" in log[0]
    back, _ = pl.apply_revision(new, pl.Revision.model_validate(
        {"ops": [{"op": "update", "id": sid, "speed": "default", "seconds": "none"}]}))
    seg = next(x for x in back.segments if x.id == sid)
    assert seg.speed is None and seg.seconds is None


# ---------------------------------------------------------------- speed on the timeline


def test_speed_source_range_split_and_layout_round_trip():
    m = video()
    c = Clip(m, "V1", 0, 60, src_in=300, speed=4.0, video_only=True)
    assert c.src_frames(FPS) == 240
    a, b = split_clip(c, 20, FPS)
    assert (a.src_in, a.src_frames(FPS), b.src_in, b.src_frames(FPS)) == (300, 80, 380, 160)
    assert b.speed == 4.0 and b.video_only
    tl = Timeline("t", FPS, 1080, 1920, [c])
    back = timeline_from_dict(json.loads(json.dumps(timeline_to_dict(tl))), {m.path: m})
    assert back.clips[0].speed == 4.0
    bad = Timeline("t", FPS, 1080, 1920, [Clip(m, "V1", 0, 60, src_in=8900, speed=4.0)])
    assert any("outside media" in e for e in bad.validate())


def test_fcpxml_time_map_for_sped_up_clips():
    m = video()
    tl = Timeline("t", FPS, 1080, 1920, [Clip(m, "V1", 0, 30, src_in=0, name="normal"),
                                          Clip(m, "V1", 30, 60, src_in=300, speed=4.0, name="fast", video_only=True,
                                               volume_db=-96.0)])
    root = ET.fromstring(fcpxml.export(tl))
    clips = {c.get("name"): c for c in root.iter("asset-clip")}
    assert clips["normal"].find("timeMap") is None
    fast = clips["fast"]
    # anchored at the media start: in-point = (start - first time) x speed = 2.5 s x 4 = 10 s = frame 300
    assert fast.get("start") == "75/30s" and fast.get("duration") == "60/30s" and fast.get("srcEnable") == "video"
    pts = [(p.get("time"), p.get("value")) for p in fast.find("timeMap")]
    assert pts == [("0s", "0s"), ("135/30s", "540/30s")]  # 2 s on the timeline = 8 s of source, ending at 18 s
    kids = [k.tag for k in fast]
    assert kids.index("timeMap") < kids.index("adjust-volume")  # DTD order: timeMap first


def test_words_and_zoom_peaks_map_through_speed():
    m = video()
    tl = Timeline("t", FPS, 1080, 1920, [Clip(m, "V1", 0, 60, src_in=300, speed=4.0)])
    words, _ = subs.retime(tl, {m.path: [W(12.0, 12.5, "hola")]})  # 2 s into the clip's source
    assert len(words) == 1 and words[0].start == 15  # 2 s of source at 4x = 0.5 s on the timeline


def test_transcript_words_are_in_time_order_after_fixes():
    t = tr.Transcript("a.mp4", "h", "es", "m", [tr.Segment(10.0, 600.0, "uno dos", [
        tr.Word(10.0, 10.5, "uno", 1.0), tr.Word(590.0, 590.5, "dos", 1.0)])])
    tr.apply_fixes(t, [type("F", (), {"source": None, "at": (60.0, 62.0), "text": "veinte lagartijas",
                                      "replace": None})()])
    starts = [w.start for w in t.words]
    assert starts == sorted(starts) and len(starts) == 4


def test_preview_renders_a_sped_up_clip(vroot, media_dir):
    m = probe(media_dir / "clip_A_portrait.mp4")
    rate = m.frame_rate
    n = 30
    tl = Timeline("p", rate, 1080, 1920, [Clip(m, "V1", 0, n, src_in=0),
                                          Clip(m, "V1", n, n, src_in=n, speed=3.0, video_only=True)])
    out = vroot / "output" / "speed_preview.mp4"
    pv.render(tl, out, long_side=320)
    r = subprocess.run([find_exe("ffprobe"), "-v", "error", "-count_frames", "-select_streams", "v",
                        "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(out)],
                       capture_output=True, text=True)
    assert int(r.stdout.strip()) == 2 * n


# ---------------------------------------------------------------- credits


def test_credits_text_from_html_links(tmp_path):
    music = tmp_path / "song.mp3"
    music.write_bytes(b"x")
    (tmp_path / "credits.txt").write_text(
        'Music by <a href="https://pixabay.com/users/someone-1/?utm_source=x&amp;y=1">Some One</a> from '
        '<a href="https://pixabay.com/">Pixabay</a>', encoding="utf-8")
    text = cli.credits_text(music)
    assert "Music by Some One from Pixabay" in text
    assert "Some One: https://pixabay.com/users/someone-1/?utm_source=x&y=1" in text
    assert "<a" not in text
    assert cli.credits_text(tmp_path / "other" / "x.mp3") is None


def test_write_credits_never_overwrites(vroot, tmp_path):
    music = tmp_path / "song.mp3"
    music.write_bytes(b"x")
    (tmp_path / "credits.txt").write_text("Music by A", encoding="utf-8")
    out = vroot / "output" / "w"
    first = cli._write_credits(out, str(music))
    assert first.name == "credits.txt" and cli._write_credits(out, str(music)) == first  # same text: reused
    (tmp_path / "credits.txt").write_text("Music by B", encoding="utf-8")
    second = cli._write_credits(out, str(music))
    assert second.name == "credits_v002.txt" and "Music by A" in first.read_text(encoding="utf-8")


def test_revision_changes_a_title_text():
    d = set_digest()
    p = plan_for(d, show="demo")
    speech = next(s.id for s in d.segments if s.kind == "speech")
    p.titles = [pl.PlanTitle(text="12 Press Militar", over=speech, reason="summary")]
    new, log = pl.apply_revision(p, pl.Revision.model_validate(
        {"ops": [{"op": "title", "over": speech, "text": "12 Press Plano*"}]}))
    assert new.titles[0].text == "12 Press Plano*" and p.titles[0].text == "12 Press Militar"
    assert "'12 Press Militar' -> '12 Press Plano*'" in log[0]
    with pytest.raises(pl.PlanError):
        pl.apply_revision(p, pl.Revision.model_validate({"ops": [{"op": "title", "over": "S999", "text": "x"}]}))


def test_revision_changes_a_title_duration():
    d = set_digest()
    p = plan_for(d, show="demo")
    speech = next(s.id for s in d.segments if s.kind == "speech")
    p.titles = [pl.PlanTitle(text="Ronda 4", over=speech, duration=4.9, reason="round")]
    new, log = pl.apply_revision(p, pl.Revision.model_validate(
        {"ops": [{"op": "title", "over": speech, "duration": 4.8}]}))
    assert new.titles[0].duration == 4.8 and "duration 4.8 s" in log[0]
    new, _ = pl.apply_revision(new, pl.Revision.model_validate(
        {"ops": [{"op": "title", "over": speech, "duration": "none"}]}))
    assert new.titles[0].duration is None
    with pytest.raises(Exception):
        pl.Revision.model_validate({"ops": [{"op": "title", "over": speech, "duration": 0}]})


def _rt(s: str) -> Fraction:
    return Fraction(s[:-1]) if "/" in s else Fraction(int(s[:-1]))


def test_fcpxml_time_map_with_embedded_timecode_reaches_the_in_point():
    """DJI clips start at a time-of-day timecode: the in-point must still be (start - first time) x speed."""
    m = video()
    m.timecode = "17:19:26:20"  # a time-of-day timecode, as on the DJI clips
    rate = FPS
    tc = m.tc_frames
    assert tc > 0
    clip = Clip(m, "V1", 0, 132, src_in=4514, speed=6.214814814814815, name="fast", video_only=True)
    fast = next(c for c in ET.fromstring(fcpxml.export(Timeline("t", FPS, 1080, 1920, [clip]))).iter("asset-clip"))
    (t0, v0), (t1, v1) = [(_rt(p.get("time")), _rt(p.get("value"))) for p in fast.find("timeMap")]
    start, dur = _rt(fast.get("start")), _rt(fast.get("duration"))
    speed = (v1 - v0) / (t1 - t0)
    assert t0 == v0 == Fraction(tc) / rate
    assert (start - t0) * speed == Fraction(4514) / rate  # Resolve's in-point
    assert v0 + (start + dur - t0) * speed == Fraction(tc + 4514 + clip.src_frames(FPS)) / rate


def test_title_on_a_part_of_a_set_and_moving_it_there():
    d = set_digest()
    sid = next(s.id for s in d.segments if s.kind == "set")
    speech = [s.id for s in d.segments if s.kind == "speech"][-1]
    p = plan_for(d, show="demo")
    p.titles = [pl.PlanTitle(text="10 Sentadillas", over=speech, reason="summary")]
    new, log = pl.apply_revision(p, pl.Revision.model_validate(
        {"ops": [{"op": "title", "over": speech, "to": sid, "part": "fast"}]}))
    assert (new.titles[0].over, new.titles[0].part) == (sid, "fast") and "moved over" in log[0]
    assert pl.check(new, d).ok
    new.titles[0].part = "glimpse"  # a demo has no glimpse part
    assert any("no 'glimpse' part" in e for e in pl.check(new, d).errors)
    new.titles[0].over, new.titles[0].part = speech, "fast"  # not a set
    assert any("not an exercise set" in e for e in pl.check(new, d).errors)
