"""A title he passes under (vedit.behind; plan titles[].behind, segments[].join_next): user, Day 102."""

import subprocess
import xml.etree.ElementTree as ET
from fractions import Fraction

import numpy as np
import pytest

from vedit import behind as bh
from vedit import digest as dg
from vedit import plan as pl
from vedit import preview as pv
from vedit import transcribe as tr
from vedit.exporters import fcpxml
from vedit.job import Job
from vedit.probe import AudioStream, MediaInfo, probe
from vedit.timeline import Clip, Timeline, Title
from vedit.tools import find_exe

FPS = Fraction(30)


def video(path="D:/F/take1.mp4", frames=3000, w=1080, h=1920, h_="h1"):
    return MediaInfo(path=path, kind="video", size=1, hash=h_, duration=frames / 30, fps="30/1", frames=frames,
                     width=w, height=h, audio=[AudioStream(0, "aac", 2, 48000)])


# ---------------------------------------------------------------- the pass under


def test_switch_is_his_lowest_frame_in_the_first_pass_fully_under_the_title():
    bottom, margin = 800.0, 10.0
    # far behind it (top above the bottom), ducks under it, lowest at index 5, comes up in front
    tops = [300, 320, 500, 790, 815, 840, 820, 805, 600, 200]
    assert bh.find_switch(tops, bottom, margin) == 5
    assert bh.find_switch([None, 300, None, 830, 850, None, 300], bottom, margin) == 4  # nobody found = no frame


def test_no_switch_without_the_gesture():
    bottom, margin = 800.0, 10.0
    assert bh.find_switch([300, 500, 805, 700, 300], bottom, margin) is None  # never fully under (805 < 810)
    assert bh.find_switch([900, 950, 900], bottom, margin) is None  # under it from the start: never behind it
    assert bh.find_switch([None, None], bottom, margin) is None


def test_body_top_needs_enough_pixels_in_the_title_columns():
    m = np.zeros((100, 60), bool)
    m[10, 5] = True  # a stray pixel outside the columns
    m[30:, 20:40] = True
    m[25, 22] = True  # a single pixel in them: not enough
    assert bh.body_top(m, (15, 45), 3) == 30
    assert bh.body_top(m, (45, 60), 3) is None


def test_timeline_and_picture_points_follow_the_clip_zoom():
    m = video(w=1728, h=3072)
    c = Clip(m, "V1", 100, 60, scale_keys=[(0, 1.0), (30, 1.2)], position=(0.0, 0.0))
    assert bh.scale_of(c, -5) == 1.0 and bh.scale_of(c, 15) == pytest.approx(1.1) and bh.scale_of(c, 40) == 1.2
    for off in (0, 15, 45):
        x, y = bh.to_timeline(c, off, 0.3, 0.7, 1080, 1920)
        assert bh.to_picture(c, off, x, y, 1080, 1920) == pytest.approx((0.3, 0.7))
    assert bh.to_timeline(c, 0, 0.5, 0.25, 1080, 1920) == pytest.approx((540, 480))
    assert bh.to_timeline(c, 45, 0.5, 0.25, 1080, 1920)[1] == pytest.approx(960 - 0.25 * 1920 * 1.2)
    moved = Clip(m, "V1", 0, 10, scale=1.5, position=(0.0, -120.0))  # +y up: the picture moved down
    assert bh.to_timeline(moved, 0, 0.5, 0.5, 1080, 1920) == pytest.approx((540, 1080))


def test_title_box_is_centred_and_moves_with_its_height():
    t = Title("DÍA 102", "V2", 0, 30, size=150.0)
    x0, y0, x1, y1 = bh.title_box(t, 1080, 1920)
    assert (x0 + x1) / 2 == pytest.approx(540) and (y0 + y1) / 2 == pytest.approx(960)
    assert 0.3 * 1080 < x1 - x0 < 1080 and 60 < y1 - y0 < 200
    t.y = -0.1  # 40% of the height
    assert (bh.title_box(t, 1080, 1920)[1] + bh.title_box(t, 1080, 1920)[3]) / 2 == pytest.approx(768)


# ---------------------------------------------------------------- the clean plate and the gate

H_, W_ = 64, 48


def scene(x: int, bar: bool = True) -> tuple[np.ndarray, np.ndarray]:
    """A wall with a dark bar at columns 4-7 (equipment) and him (red) at columns x..x+10, rows 10-63;
    and a person model that takes the bar for him too (both models do, Day 102)."""
    f = np.full((H_, W_, 3), 180, np.uint8)
    if bar:
        f[:, 4:8] = 30
    f[10:, x:x + 10] = (200, 40, 40)
    pm = np.zeros((H_, W_), np.float32)
    pm[10:, x:x + 10] = 1
    if bar and x <= 12:
        pm[20:30, 4:x + 1] = 1  # the bar next to him counts as him
    return f, pm


def test_clean_plate_is_the_room_where_he_was_elsewhere():
    shots = [scene(x) for x in (2, 8, 14, 20, 26, 26, 26)]
    plate, reliable = bh.clean_plate(np.stack([f for f, _ in shots]), [p for _, p in shots])
    assert reliable[:, 4:8].all() and (plate[:, 4:8] == 30).all()  # the bar, seen when he was away from it
    assert (plate[30, 16] == 180).all() and reliable[30, 16]


def test_gate_keeps_him_and_leaves_out_equipment_the_person_model_takes_for_him():
    shots = [scene(x) for x in (2, 20, 28, 36, 36)]
    plate, reliable = bh.clean_plate(np.stack([f for f, _ in shots]), [p for _, p in shots])
    f, pm = scene(12)
    keep = bh.gate(f, pm, plate, reliable)
    assert keep[40, 13:21].min() > 0.9  # him
    assert keep[25, 4:7].max() < 0.1  # the bar right next to him
    no_plate = bh.gate(f, pm, None, None)
    assert no_plate[25, 5] > 0.5  # without the plate the bar would stay in


def test_frame_alpha_only_inside_the_band_and_none_without_him():
    rgb = np.full((96, 54, 3), 120, np.uint8)
    person = lambda f: np.pad(np.ones((f.shape[0] - 4, 6), np.float32), ((4, 0), (f.shape[1] // 2 - 3, f.shape[1] - f.shape[1] // 2 - 3)))  # noqa: E731
    matte = lambda f: np.ones(f.shape[:2], np.float32)  # noqa: E731
    band = (0.1, 0.3, 0.9, 0.5)
    a = bh.frame_alpha(rgb, band, None, None, person, matte)
    assert a[:int(0.3 * 96) - 1].max() == 0 and a[int(0.5 * 96) + 1:].max() == 0
    assert a[40, 27] > 0.9 and a[40, 2] < 0.5
    nobody = bh.frame_alpha(rgb, band, None, None, lambda f: np.zeros(f.shape[:2], np.float32), matte)
    assert nobody is None


def test_crop_square_covers_the_band_inside_the_frame():
    x0, y0, side = bh.crop_square((0.1, 0.3, 0.9, 0.5), 1728, 3072)
    assert side >= 0.8 * 1728 and x0 >= 0 and x0 + side <= 1728 and y0 <= 0.3 * 3072 and y0 + side >= 0.5 * 3072


# ---------------------------------------------------------------- the twin clip


@pytest.fixture
def walk(tmp_path):
    """A 9:16 test clip (BT.709 tagged, like the DJI's), 24 frames."""
    p = tmp_path / "walk.mp4"
    subprocess.run([find_exe("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=108x192:rate=30",
                    "-frames:v", "24", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-colorspace", "bt709",
                    "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv", str(p)], check=True)
    return probe(p, use_cache=False)


def test_twin_is_transparent_outside_its_frames_and_keeps_the_original_colour(vroot, walk):
    c = Clip(walk, "V1", 50, 24, src_in=0, name="S005-S006", scale_keys=[(0, 1.0), (23, 1.08)])
    box = (30.0, 60.0, 78.0, 80.0)  # timeline px on a 108x192 timeline
    person = lambda f: np.ones(f.shape[:2], np.float32)  # noqa: E731
    matte = lambda f: np.ones(f.shape[:2], np.float32)  # noqa: E731
    calls = []
    plate = lambda: calls.append(1) or (None, None)  # noqa: E731
    mov = bh.render_twin(walk, c, (10, 20), box, (108, 192), plate, person=person, matte=matte, log=lambda *a, **k: None)
    m = probe(mov, use_cache=False)
    assert m.frames == 24 and (m.width, m.height) == (108, 192) and calls == [1]
    out = subprocess.run([find_exe("ffmpeg"), "-v", "error", "-i", str(mov), "-f", "rawvideo", "-pix_fmt", "rgba",
                          "-"], capture_output=True, check=True).stdout
    tw = np.frombuffer(out, np.uint8).reshape(24, 192, 108, 4)
    assert tw[:10, ..., 3].max() == 0 and tw[20:, ..., 3].max() == 0
    a = tw[15, ..., 3]
    assert a.max() == 255 and a[:30].max() == 0 and a[150:].max() == 0  # only in the band around the title
    src = bh._decode(walk.path, walk.frame_rate, 15, 1, (108, 192))[0]
    on = a == 255
    assert np.abs(tw[15, ..., :3][on].astype(int) - src[on].astype(int)).max() <= 3  # the clip's own colours
    again = bh.render_twin(walk, c, (10, 20), box, (108, 192), plate, person=person, matte=matte)
    assert again == mov and calls == [1]  # cached: the plate is not made again


def test_twin_clip_copies_the_place_length_and_zoom():
    c = Clip(video(), "V1", 120, 90, src_in=400, name="S005-S006", scale_keys=[(0, 1.0), (12, 1.08)],
             frame_scale=1.2, position=(3.0, -4.0))
    tw = bh.twin_clip(c, video("D:/F/twin.mov", 90, h_="t1"), "V4")
    assert (tw.track, tw.rec_in, tw.duration, tw.src_in) == ("V4", 120, 90, 0)
    assert tw.scale_keys == c.scale_keys and tw.frame_scale == 1.2 and tw.position == (3.0, -4.0)
    assert tw.name == "delante S005-S006" and tw.video_only


def test_preview_draws_the_cut_out_after_the_title_and_fcpxml_puts_it_above():
    m = video()
    tl = Timeline("t", FPS, 1080, 1920)
    c = Clip(m, "V1", 0, 120, src_in=100, name="S005-S006", scale_keys=[(0, 1.0), (12, 1.08)])
    tl.clips.append(c)
    tl.titles.append(Title("DÍA 102", "V2", 0, 120, size=150.0, y=-0.1, behind=True))
    tl.clips.append(bh.twin_clip(c, video("D:/F/twin.mov", 120, h_="t1"), "V3"))
    args, graph, _ = pv.final_job(tl, (540, 960), "pieces.txt", None, [("title0.txt", "font.ttf")])
    text = "\n".join(graph)
    assert "D:/F/twin.mov" in args and text.index("drawtext") < text.index("overlay=")
    xml = fcpxml.export(tl)
    root = ET.fromstring(xml)
    title = root.find(".//title")
    twin = next(e for e in root.iter("asset-clip") if e.get("name") == "delante S005-S006")
    assert int(twin.get("lane")) > int(title.get("lane"))
    assert len(twin.findall(".//param[@name='scale']/keyframeAnimation/keyframe")) == 2
    assert title.find("adjust-transform").get("position") == "0 10"


# ---------------------------------------------------------------- plan: join_next, until, y, behind


def W(start, end, text, seg_end=False):
    return tr.Word(start, end, text, 1.0, seg_end)


def make_digest():
    """S001 'Uno.' (25-50) S002 'Dos.' (85-110) S003 [no speech] S004 'Tres.': as tests/test_plan.py."""
    a = video(w=1080, h=1920)
    words = [W(1.0, 1.5, "Uno."), W(3.0, 3.5, "Dos."), W(12.0, 12.6, "Tres.")]
    job = Job(sources=["x"], format="portrait", brief="test")
    return a, dg.build("t", None, job, FPS, (1080, 1920), [a], [[(25, 50), (85, 110), (150, 300), (355, 385)]],
                       [words], {"threshold_db": -35.0, "min_silence": 0.5, "padding": 0.15, "min_clip": 0.3,
                                 "audio_stream": 0}, 0.3, {})


def plan(d, segs, titles=()):
    return pl.Plan.model_validate({"digest": d.hash, "story": "test story", "segments": segs,
                                   "cut": [{"ids": ["S003", "S004"], "reason": "not used"}], "titles": list(titles)})


def test_join_next_plays_the_source_between_two_segments():
    a, d = make_digest()
    p = plan(d, [{"id": "S001", "reason": "intro", "join_next": True}, {"id": "S002", "reason": "walks up"}])
    r = pl.check(p, d)
    assert r.ok, r.errors
    assert r.placed[0].rec_out - r.placed[0].rec_in == d.segment("S002").clips[0][0] - d.segment("S001").clips[0][0]
    tl, _ = pl.build_timeline(p, d, [a], {})
    v1 = tl.track("V1")
    assert len(v1) == 1 and v1[0].src_in == d.segment("S001").clips[0][0]
    assert v1[0].src_in + v1[0].duration == d.segment("S002").clips[-1][1]  # one take, no cut


def test_join_next_errors():
    a, d = make_digest()
    last = plan(d, [{"id": "S002", "reason": "a b"}, {"id": "S001", "reason": "x y", "join_next": True}])
    assert any("last segment" in e for e in pl.check(last, d).errors)
    back = plan(d, [{"id": "S002", "reason": "a b", "join_next": True}, {"id": "S001", "reason": "x y"}])
    assert any("does not come after it" in e for e in pl.check(back, d).errors)
    trim = plan(d, [{"id": "S001", "reason": "a b", "join_next": True, "trim_end": 0.2}, {"id": "S002", "reason": "x y"}])
    assert any("trim_end" in e for e in pl.check(trim, d).errors)


def test_title_until_y_and_behind_checks_and_revision():
    a, d = make_digest()
    segs = [{"id": "S001", "reason": "intro", "join_next": True}, {"id": "S002", "reason": "walks up"}]
    ok = plan(d, segs, [{"text": "DÍA 102", "over": "S001", "until": "S002", "y": 0.4, "behind": True,
                         "reason": "he ducks under it"}])
    assert pl.check(ok, d).ok
    bad = plan(d, segs, [{"text": "DÍA 102", "over": "S002", "until": "S001", "duration": 2, "reason": "x y"}])
    errors = "\n".join(pl.check(bad, d).errors)
    assert "must come after S002" in errors and "duration or until" in errors
    with pytest.raises(Exception):
        plan(d, segs, [{"text": "x", "over": "S001", "y": 0.95, "reason": "too low"}])
    base = plan(d, [{"id": "S001", "reason": "intro"}, {"id": "S002", "reason": "walks up"}],
                [{"text": "DÍA 102", "over": "S001", "reason": "day"}])
    rev = pl.Revision.model_validate({"ops": [
        {"op": "update", "id": "S001", "join_next": True},
        {"op": "title", "over": "S001", "y": 0.4, "until": "S002", "behind": True}]})
    p2, log = pl.apply_revision(base, rev)
    t = p2.titles[0]
    assert p2.segments[0].join_next and (t.y, t.until, t.behind) == (0.4, "S002", True)
    assert pl.check(p2, d).ok and "40% of the height" in "\n".join(log)
    off = pl.Revision.model_validate({"ops": [{"op": "update", "id": "S001", "join_next": False},
                                              {"op": "title", "over": "S001", "y": "none", "until": "none",
                                               "behind": False}]})
    p3, _ = pl.apply_revision(p2, off)
    assert p3.segments[0].join_next is None and (p3.titles[0].y, p3.titles[0].until, p3.titles[0].behind) == (None, None, None)


def test_band_edges_fade_inside_the_frame_and_not_at_its_border():
    r = bh.band_ramp((0.0, 0.3, 0.8, 0.6), 100, 200)
    assert r[100, 50] == 1 and r[30, 50] == 0 and r[150, 50] == 0
    assert 0 < r[62, 50] < 1  # fades in over 2% of the height (4 rows) above the band
    assert r[100, 0] == 1  # the band reaches the frame's left edge: no fade there
    assert r[100, 79] < 1 and r[100, 85] == 0


def test_small_enclosed_holes_are_filled_and_gaps_open_to_the_room_are_not():
    m = np.zeros((100, 100), bool)
    m[20:90, 20:80] = True
    m[50:53, 40:43] = False  # a dot in his face: enclosed
    m[30:40, 20:30] = False  # a notch open to the outside (the bars next to his head)
    m[60:85, 30:75] = False  # a big enclosed gap (an arm away from the body)
    filled = bh.small_holes(m, 0.002)
    assert filled[51, 41] and not filled[35, 25] and not filled[70, 50]


def test_shifted_diff_forgives_equipment_that_moved_a_pixel_but_not_him():
    room = np.full((40, 40, 3), 200, np.float32)
    room[:, 10:13] = 30  # a dark bar (the rack's handle)
    moved = np.roll(room, 1, axis=1)  # he brushed it: one pixel to the side
    assert bh.shifted_diff(moved, room, 0).max() > 100  # plain difference: its edges differ
    assert bh.shifted_diff(moved, room, 1).max() == 0
    him = moved.copy()
    him[20:30, 25:35] = (150, 60, 50)  # his shirt over the wall
    assert bh.shifted_diff(him, room, 1)[22:28, 27:33].min() > bh.DIFF


def test_plate_window_is_the_same_for_a_small_trim_of_the_clip():
    m = video(frames=60000)
    a, b, step = bh.plate_window(m, 801, 1034)
    assert step == 8 and a % step == 0 and a <= 801 - 450 and b >= 1034 + 450
    assert bh.plate_window(m, 817, 1034) == (a, b, step)  # the intro trimmed by half a second: same plate
    assert bh.Plate(m, 817, 1034).key == bh.Plate(m, 801, 1034).key
    a, b, _ = bh.plate_window(video(frames=900), 10, 300)
    assert a == 0 and 300 + 450 <= b <= 900  # inside the source
    assert bh.plate_window(video(frames=600), 10, 300)[1] == 600


def test_a_trimmed_clip_reuses_the_cut_out_frames_made_before(vroot, walk, monkeypatch):
    box = (30.0, 60.0, 78.0, 80.0)
    person = lambda f: np.ones(f.shape[:2], np.float32)  # noqa: E731
    mattes = []
    matte = lambda f: mattes.append(1) or np.ones(f.shape[:2], np.float32)  # noqa: E731
    plate = bh.Plate(walk, 0, 24, log=lambda *a, **k: None)
    monkeypatch.setattr(bh, "plate_for", lambda *a, **k: (None, None))
    c = Clip(walk, "V1", 0, 24, src_in=0, name="S005-S006")
    first = bh.render_twin(walk, c, (10, 20), box, (108, 192), plate, person=person, matte=matte)
    assert len(mattes) == 10
    trimmed = Clip(walk, "V1", 0, 20, src_in=4, name="S005-S006")  # its start trimmed: a new twin
    second = bh.render_twin(walk, trimmed, (6, 16), box, (108, 192), plate, person=person, matte=matte)
    assert second != first and len(mattes) == 10  # the same source frames 10-19: nothing cut out again
    out = subprocess.run([find_exe("ffmpeg"), "-v", "error", "-i", str(second), "-f", "rawvideo", "-pix_fmt", "rgba",
                          "-"], capture_output=True, check=True).stdout
    tw = np.frombuffer(out, np.uint8).reshape(20, 192, 108, 4)
    assert tw[5, ..., 3].max() == 0 and tw[6, ..., 3].max() == 255 and tw[16, ..., 3].max() == 0
