"""Drop-in intro (vedit.dropin): he falls from above the frame into the empty room, then the clip goes on."""

import json
import subprocess
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from vedit import cli
from vedit import digest as dg
from vedit import dropin as di
from vedit import plan as pl
from vedit import preview as pv
from vedit import transcribe as tr
from vedit.exporters import fcpxml
from vedit.job import Job
from vedit.probe import AudioStream, MediaInfo, probe
from vedit.timeline import Clip, Timeline, timeline_from_dict, timeline_to_dict
from vedit.tools import find_exe

FPS = Fraction(30)


def video(path="D:/F/gym.mp4", frames=9000, w=1080, h=1920, h_="g1"):
    return MediaInfo(path=path, kind="video", size=1, hash=h_, duration=frames / 30, fps="30/1", frames=frames,
                     width=w, height=h, audio=[AudioStream(0, "aac", 2, 48000)])


def image(path, w=1080, h=1920, h_="i1"):
    return MediaInfo(path=path, kind="image", size=1, hash=h_, width=w, height=h)


# ---------------------------------------------------------------- a synthetic jump

ROOM_W, ROOM_H = 144, 256
FLOOR = 230  # row of his feet
BODY_W, BODY_H = 24, 110
RED = (210, 30, 30)
CONTACT = 132  # first frame with his feet back on the floor
DIP = [0, 9, 15, 18, 18, 16, 13, 10, 7, 4, 1]  # rows his top goes down after the contact (knees braking the fall)


def room() -> np.ndarray:
    yy, xx = np.mgrid[0:ROOM_H, 0:ROOM_W]
    r = np.repeat((170 - 30 * yy / ROOM_H)[..., None], 3, axis=2)
    floor = yy > 0.6 * ROOM_H
    r[floor] = (140, 130, 120)
    r[floor & ((xx + yy) % 24 < 2)] = (110, 100, 95)
    return r.astype(np.uint8)


def body_at(f: int) -> tuple[int, int, int] | None:
    """(left, top, bottom) of the red block on frame `f`, None when he is out of the frame.
    Empty 0-1.5 s, walks in, stands, jumps at frame 120 (12 frames in the air, 30 px up), lands at CONTACT,
    bends his knees, stands, walks out at 5.5 s, empty from 6.5 s."""
    cx = 60
    if f < 45 or f >= 195:
        return None
    if f < 75:
        x = round(-BODY_W + (cx + BODY_W) * (f - 45) / 30)
    elif f >= 165:
        x = round(cx + 90 * (f - 165) / 30)
    else:
        x = cx
    bottom, top = FLOOR, FLOOR - BODY_H
    if 120 <= f < CONTACT:
        t = f - 120
        up = round(4 * 30 * t * (12 - t) / 144)
        bottom, top = bottom - up, top - up
    elif CONTACT <= f < CONTACT + len(DIP):
        top += DIP[f - CONTACT]
    return x, top, bottom


def frame_at(f: int) -> np.ndarray:
    img = room().copy()
    b = body_at(f)
    if b:
        x, top, bottom = b
        img[top:bottom, max(0, x):max(0, min(ROOM_W, x + BODY_W))] = RED
    return img


def jump_video(path: Path, n: int = 270) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [find_exe("ffmpeg"), "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{ROOM_W}x{ROOM_H}",
           "-r", "30", "-i", "-", "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-c:v", "libx264", "-qp", "0",
           "-preset", "ultrafast", "-pix_fmt", "yuv444p", "-colorspace", "bt709", "-color_primaries", "bt709",
           "-color_trc", "bt709", str(path)]  # tagged like the DJI's footage
    data = b"".join(frame_at(f).tobytes() for f in range(n))
    subprocess.run(cmd, input=data, check=True)
    return path


def red_mask(rgb: np.ndarray) -> np.ndarray:
    """Stand-in for the person / matte models: the red block."""
    return ((rgb[..., 0] > 150) & (rgb[..., 1] < 100) & (rgb[..., 2] < 100)).astype(np.float32)


@pytest.fixture
def jump_clip(vroot):
    return probe(jump_video(vroot / "media" / "jump.mp4"))


# ---------------------------------------------------------------- pure analysis


def test_still_runs_find_the_stretches_where_nothing_moves():
    fr = np.zeros((30, 8, 8), np.uint8)
    for i in range(10, 18):  # something moves on samples 10-17; 18 on is the still room again
        fr[i, :, :] = 20 * (i - 9)
    assert di.still_runs(fr, 6) == [(0, 10), (18, 30)]
    assert di.still_runs(fr, 11) == [(18, 30)]
    assert di.still_runs(fr[:1], 1) == []


def test_jump_peaks_find_the_highest_point_of_a_jump_and_not_a_slow_rise():
    h = 480
    tops = [100] * 15 + [90, 70, 60, 70, 90, 100] + [100] * 10
    assert di.jump_peaks(tops, h, 10) == [17]
    small = [100] * 15 + [95, 90, 95, 100] + [100] * 10  # 10 px: below JUMP_RISE x h
    assert di.jump_peaks(small, h, 10) == []
    stays_up = [100] * 15 + [80, 60] + [60] * 20  # stands on something: never comes back down
    assert di.jump_peaks(stays_up, h, 10) == []


def ballistic(feet_blur: bool = False):
    """Feet / head rows of a jump at 512 px: in the air on frames 5-14 (40 px up), contact on frame 15, then his
    legs brake his head (16 px a frame, slower by 4 every frame, then back up a little). `feet_blur`: a coarse
    mask puts his feet on the floor a frame early."""
    def brake(u):
        return 16 * u - 2 * u * u if u <= 4 else 32 - 1.5 * (u - 4)
    feet, heads = [], []
    for t in range(30):
        up = 1.6 * (t - 5) * (15 - t) if 5 <= t <= 15 else 0.0
        f = 400 - up
        heads.append(round(f - 300 + (brake(t - 15) if t > 15 else 0)))
        feet.append(round(f))
    if feet_blur:
        feet[14] = 399
    return feet, heads


# Day 100 (DJI, rows of the person mask at 288x512, from 15 frames before the contact): J1 a 6% jump, J2 a
# low one whose feet the mask joins to their shadow, on the floor by row 4 frames before they are (truth: the
# full-size frames, the first one his feet are still on the floor)
DAY100_J1 = ([444, 445, 444, 444, 438, 438, 416, 413, 412, 413, 417, 433, 437, 445, 447, 446, 447, 419, 443, 444,
              444, 444, 444, 444, 420, 444],
             [97, 84, 68, 56, 45, 34, 27, 22, 19, 19, 22, 27, 35, 45, 57, 71, 85, 96, 106, 110, 112, 110, 107, 102,
              96, 91], 15)
DAY100_J2 = ([446, 446, 446, 446, 447, 447, 447, 447, 437, 431, 425, 408, 406, 407, 412, 440, 444, 447, 448, 448,
              448, 444, 422, 447, 448, 448],
             [126, 124, 120, 112, 100, 85, 70, 57, 45, 35, 27, 21, 18, 16, 18, 22, 30, 38, 51, 63, 79, 92, 102, 107,
              109, 107], 19)


def test_contact_is_the_first_frame_on_the_floor_and_the_head_corrects_a_blurred_foot():
    feet, heads = ballistic()
    air, contact, height = di.contact_from_feet(feet, 512)
    assert (air, contact) == (6, 15) and height == pytest.approx(40 / 512, abs=0.002)
    assert di.contact_index(feet, heads, 512)[0] == 15
    feet, heads = ballistic(feet_blur=True)
    assert di.contact_from_feet(feet, 512)[1] == 14  # the feet alone: a frame early
    assert di.contact_index(feet, heads, 512)[0] == 15  # the head still falling freely on 14
    assert di.contact_from_feet([400] * 30, 512) is None  # arms up, feet on the floor: no jump


@pytest.mark.parametrize("feet, heads, truth", [DAY100_J1, DAY100_J2], ids=["J1", "J2"])
def test_contact_of_filmed_jumps_comes_from_the_head_not_the_feet(feet, heads, truth):
    assert di.contact_index(feet, heads, 512)[0] == truth
    assert di.contact_from_feet(feet, 512)[1] <= truth  # the feet alone are never late, J2 four frames early


def test_settle_is_after_the_dip_and_within_its_limits():
    tops = [100] * 10 + [100, 104, 108, 110, 108, 105, 102, 101, 101, 101, 101] + [101] * 40
    s = di.settle_index(tops, 10, 512, 30.0)
    assert 16 <= s <= 18  # steady once his top stops moving (STEADY x h per frame)
    assert s >= 10 + round(di.SETTLE_MIN * 30)
    shaky = [100] * 10 + [100 + 10 * (i % 2) for i in range(60)]
    assert di.settle_index(shaky, 10, 512, 30.0) == 10 + 12  # never steady: his edits' usual 0.4 s


def test_fall_keys_hold_then_fall_under_gravity():
    keys = di.fall_keys(6, 12, 1000.0)
    assert keys[0] == (0, (0.0, 1000.0)) and keys[1] == (6, (0.0, 1000.0))
    assert keys[-1] == (18, (0.0, 0.0)) and [f for f, _ in keys[1:]] == list(range(6, 19))
    ys = [xy[1] for _, xy in keys[1:]]
    assert all(a > b for a, b in zip(ys, ys[1:]))
    assert dict(keys)[12][1] == pytest.approx(750.0)  # half the time, a quarter of the way: accelerating
    steps = [a - b for a, b in zip(ys, ys[1:])]
    assert all(b > a for a, b in zip(steps, steps[1:]))


def test_light_gain_is_not_pulled_down_by_his_shadow():
    from PIL import Image
    plate = np.asarray(Image.fromarray(room()).resize((120, 200))).copy()
    frame = np.clip(plate.astype(np.float32) * 1.05, 0, 255).astype(np.uint8)  # the DJI 5% brighter
    body = np.zeros((200, 120), bool)
    body[40:150, 50:70] = True
    frame[body] = RED
    frame[150:200, 20:120] = (frame[150:200, 20:120] * 0.6).astype(np.uint8)  # his shadow, a third of the frame
    g = di.light_gain(frame, plate, ~body)
    assert g == pytest.approx([1.05, 1.05, 1.05], abs=0.01)


def test_light_map_follows_light_that_changes_across_the_picture():
    from PIL import Image
    plate = np.asarray(Image.fromarray(room()).resize((120, 240))).astype(np.float32)
    ramp = np.linspace(1.0, 1.08, 240)[:, None, None]  # brighter towards the floor
    frame = np.clip(plate * ramp, 0, 255).astype(np.uint8)
    where = np.ones((240, 120), bool)
    gm = di.light_map(frame, plate.astype(np.uint8), where)
    assert gm.shape == (240, 120, 3)
    assert gm[20, 60, 0] == pytest.approx(ramp[20, 0, 0], abs=0.012)
    assert gm[220, 60, 0] == pytest.approx(ramp[220, 0, 0], abs=0.012)


def test_shadow_alpha_is_a_darker_same_hue_copy_of_the_plate_near_him():
    plate = np.full((100, 100, 3), 150, np.uint8)
    t = plate.copy()
    body = np.zeros((100, 100), bool)
    body[30:80, 45:55] = True
    t[body] = RED
    t[80:85, 40:65] = 100  # his shadow on the floor
    t[5:10, 0:5] = 100  # something dark far above-left of him: not his shadow
    t[85:90, 40:65] = (100, 150, 150)  # another colour: not a shadow
    a = di.shadow_alpha(t, plate, body, 100)
    assert a[82, 50] == pytest.approx(1 - 101 / 151, abs=0.01)
    assert a[7, 2] == 0 and a[87, 50] == 0
    assert a[78, 50] > 0.1 and a[35, 50] < 0.02  # carried on behind his feet, not up behind his back


def test_fill_under_carries_values_into_the_hole():
    s = np.zeros((60, 60), np.float32)
    s[:, 30:] = 0.4
    hole = np.zeros((60, 60), bool)
    hole[20:40, 25:35] = True
    s[hole] = 0
    f = di.fill_under(s, hole, 60)
    assert f[30, 34] == pytest.approx(0.4, abs=0.08) and f[30, 25] < 0.25 and f[0, 45] == pytest.approx(0.4)
    assert np.array_equal(f[~hole], s[~hole])


def test_shadow_fades_in_over_the_end_of_the_fall():
    alpha = np.zeros((40, 40), np.float32)
    alpha[30:34, 10:30] = 0.4
    fr = di.shadow_frames(alpha, 10, 40)
    sums = [float(x.sum()) for x in fr]
    assert sums[:4] == [0.0] * 4  # nothing for the first SHADOW_FROM of the fall
    assert all(b >= a for a, b in zip(sums, sums[1:])) and sums[4] < 0.1 * sums[-1]
    assert np.allclose(fr[-1], alpha, atol=1 / 255)  # full and sharp on the last frame


def test_gate_keeps_the_core_and_the_edge_only_where_the_frame_differs():
    person = np.zeros((200, 200), np.float32)
    person[50:150, 80:120] = 1.0
    differs = np.zeros((200, 200), bool)
    differs[50:150, 80:130] = True  # his body, and a bit past his right edge
    g = di.gate(person, differs, 200)
    assert g[100, 100] and g[100, 80] and g[100, 120]  # core and his edges (the frame differs there)
    assert not g[100, 76]  # left of him the frame is the plate: equipment, not him
    assert not g[10, 10]


def test_plates_rank_by_light_and_leave_out_an_arm_at_the_edge_or_a_changed_room():
    from PIL import Image
    base = np.asarray(Image.fromarray(room()).resize((120, 200)))
    contact = base.copy()
    body = np.zeros((200, 120), bool)
    body[60:180, 50:70] = True
    contact[body] = RED
    darker = np.clip(base.astype(np.float32) / 1.2, 0, 255).astype(np.uint8)  # the DJI's auto exposure
    arm = base.copy()
    arm[90:110, 0:10] = (200, 150, 120)  # his elbow coming in at the left edge
    moved = base.copy()
    moved[0:60, 0:120] = 30  # something big changed in the room
    empty = [(0, 30, 15, darker), (100, 40, 120, base), (200, 30, 215, arm), (300, 30, 315, moved)]
    plates = di._rank_plates(contact, body, empty, 200)
    assert [(p.id, p.mid) for p in plates] == [("P1", 120), ("P2", 15)]
    assert plates[0].matches and not plates[1].matches
    assert plates[1].gain[0] == pytest.approx(1.2, abs=0.03)
    many = [(i, 30, i, base) for i in range(8)]
    assert len(di._rank_plates(contact, body, many, 200)) == di.PLATE_KEEP


def test_jump_dicts_round_trip_and_number_in_recording_order():
    p = di.Plate("", 10, 30, 25, (1.0, 0.99, 1.01), 4.2)
    a = di.Jump("", 1, 50, 60, 72, 0.05, (0.2, 0.9), [p])
    b = di.Jump("", 0, 300, 310, 330, 0.04, (0.2, 0.9), [p])
    c = di.Jump("", 0, 100, 110, 125, 0.06, (0.2, 0.9), [p])
    di.number([a, b, c])
    assert (c.id, b.id, a.id) == ("J1", "J2", "J3")
    back = di.jump_from_dict(json.loads(json.dumps(di.jump_to_dict(a))))
    assert back == a and back.plate() == p and back.plate(p.id) == p
    with pytest.raises(ValueError):
        back.plate("P9")


def test_plate_shot_is_centred_on_its_checked_frame_inside_its_still_stretch():
    p = di.Plate("P1", 100, 40, 130, (1.0, 1.0, 1.0), 2.0)
    assert di.plate_in(p, 19) == 121  # 130 - 9, ends at 140 = the stretch's end
    assert di.plate_in(p, 30) == 110  # clamped: the stretch ends at 140
    assert di.plate_in(di.Plate("P2", 100, 40, 102, (1, 1, 1), 2.0), 19) == 100
    assert di.plate_need(18, FPS, FPS) == 19 and di.plate_need(18, Fraction(60), FPS) == 37


def test_frames_for_the_lead_fall_and_landing():
    j = di.Jump("J1", 0, 100, 110, 125, 0.05, (0.2, 0.9), [])
    assert di.frames_for(j, FPS, FPS) == (6, 12, 15)
    assert di.frames_for(j, Fraction(60), FPS, 0.5) == (6, 15, 8)  # 60 fps footage on a 30 fps timeline


# ---------------------------------------------------------------- on a clip


def test_find_jumps_on_a_filmed_jump(jump_clip):
    js = di.number(di.find_jumps(jump_clip, (0, 270), 0, person=red_mask, use_cache=False, log=lambda *_: None))
    assert len(js) == 1
    j = js[0]
    assert j.id == "J1" and j.contact == CONTACT
    assert CONTACT + 6 <= j.settle <= CONTACT + 12  # steady once the knees stop bending
    assert j.height == pytest.approx(30 / ROOM_H, abs=0.01)
    assert j.body[1] == pytest.approx(FLOOR / ROOM_H, abs=0.01)
    assert [p.id for p in j.plates][:2] == ["P1", "P2"] and all(p.matches for p in j.plates)
    assert {p.mid < 45 or p.mid >= 195 for p in j.plates} == {True}  # only the empty room


def test_still_runs_see_a_hand_at_the_edge(jump_clip):
    from vedit import motion
    fr = motion.frames(jump_clip).copy()
    fr[8:11, 30:34, 0:3] = 255  # a hand coming in at the left edge for 0.3 s (1% of the picture)
    runs = di.still_runs(fr, 6)
    assert not any(a < 9 < b for a, b in runs) and any(b <= 9 for a, b in runs)
    assert di.shot_is_still(jump_clip, 200, 19, 230)  # the empty room at the end
    assert not di.shot_is_still(jump_clip, 30, 19, 10)  # he walks in


def test_no_empty_room_no_jumps(vroot):
    path = vroot / "media" / "busy.mp4"
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 120
    cmd = [find_exe("ffmpeg"), "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{ROOM_W}x{ROOM_H}",
           "-r", "30", "-i", "-", "-c:v", "libx264", "-qp", "0", "-preset", "ultrafast", "-pix_fmt", "yuv444p",
           str(path)]
    subprocess.run(cmd, input=b"".join(frame_at(100).tobytes() for _ in range(n)), check=True)
    m = probe(path)
    msgs = []
    assert di.find_jumps(m, (0, n), 0, person=red_mask, use_cache=False, log=msgs.append) == []
    assert "no empty, still shot" in msgs[0]


def test_cutout_shadow_and_a_preview_of_the_fall(jump_clip, vroot):
    m = jump_clip
    j = di.number(di.find_jumps(m, (0, 270), 0, person=red_mask, use_cache=False, log=lambda *_: None))[0]
    files = di.render_files(m, j, j.plate(), person=red_mask, matte_fn=red_mask, log=lambda *_: None)
    from PIL import Image
    cut = np.asarray(Image.open(files.cutout))
    assert cut.shape == (ROOM_H, ROOM_W, 4)
    on = cut[..., 3] > 128
    assert on[FLOOR - 50, 70] and not on[FLOOR - 50, 20] and not on[20, 70]
    assert files.still is None and files.y0 == pytest.approx((FLOOR - 1) / ROOM_H + di.START_MARGIN, abs=0.01)
    sh = di.shadow_clip(files.shadow, 12, FPS)
    assert sh.suffix == ".mov" and sh.exists() and di.shadow_clip(files.shadow, 12, FPS) == sh  # cached

    lead, fall, landing = di.frames_for(j, m.frame_rate, FPS)
    drop = di.DropIn(j, j.plate(), m, m, probe(files.cutout), probe(sh), files.y0, lead, fall, landing)
    tl = Timeline("drop", FPS, ROOM_W, ROOM_H)
    end = di.place(tl, drop)
    assert end == drop.frames == lead + fall + landing and not tl.validate()
    out = vroot / "output" / "drop_preview.mp4"
    pv.render(tl, out, long_side=ROOM_H)
    cmd = [find_exe("ffmpeg"), "-v", "error", "-i", str(out), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    w, h = probe(out).width, probe(out).height
    frames = np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3)
    assert len(frames) == end

    def top_of(k):
        r = red_mask(frames[k]) > 0.5
        rows = np.where(r.sum(axis=1) >= 3)[0]
        return int(rows[0]) if len(rows) else None

    assert top_of(0) is None and top_of(lead - 1) is None  # the empty room first, he is above the frame
    mid, last = top_of(lead + fall // 2 + 2), top_of(lead + fall - 1)
    assert last is not None and mid is not None and mid < last  # falling down into place
    assert abs(top_of(lead + fall) - (FLOOR - BODY_H) * h / ROOM_H) <= 3  # the real clip at the contact


# ---------------------------------------------------------------- timeline, plan, build


def drop_digest(jumps=True):
    """Speech 'Hoy es el día cien.' at 20-22 s, a jump before it (contact at 10 s), empty room at 1-3 s."""
    m = video(frames=60 * 30)
    words = [tr.Word(20.0, 20.5, "Hoy", 1.0), tr.Word(20.5, 21.0, "es", 1.0), tr.Word(21.0, 21.5, "el", 1.0),
             tr.Word(21.5, 22.0, "día", 1.0), tr.Word(22.0, 22.4, "cien.", 1.0, True)]
    keeps = [(0, 100), (590, 680)]
    j = di.Jump("J1", 0, 290, 300, 313, 0.05, (0.3, 0.88), [di.Plate("P1", 30, 60, 60, (1.0, 1.0, 1.0), 3.0),
                                                            di.Plate("P2", 1200, 40, 1220, (0.9, 0.9, 0.9), 4.0)])
    job = Job(sources=["x"], format="portrait", brief="t")
    return dg.build("d", None, job, FPS, (1080, 1920), [m], [keeps], [words],
                    {"threshold_db": -35.0, "min_silence": 0.5, "padding": 0.15, "min_clip": 0.3, "audio_stream": 0},
                    0.3, {}, jumps=[di.jump_to_dict(j)] if jumps else None)


def drop_plan(d, **kw):
    speech = [s.id for s in d.segments if s.kind == "speech"]
    cut = [{"ids": [s.id], "reason": "out"} for s in d.segments if s.id not in speech]
    return pl.Plan.model_validate({"digest": d.hash, "story": "intro", "segments": [
        {"id": i, "reason": "kept"} for i in speech], "cut": cut,
        "drop_in": {"jump": "J1", "reason": "he falls in"} | kw})


def test_digest_lists_jumps_and_its_hash_changes_only_with_them():
    d = drop_digest()
    assert d.jump("J1").contact == 300 and d.jump("J9") is None
    text = dg.to_text(d)
    assert "## Drop-in jumps" in text and "J1" in text and "P1" in text
    back = dg.Digest.from_dict(json.loads(json.dumps(d.to_dict())))
    assert back.jumps == d.jumps and dg.content_hash(back) == d.hash and back.jump("J1") == d.jump("J1")
    plain = drop_digest(jumps=False)
    assert plain.hash != d.hash and "Drop-in" not in dg.to_text(plain)


def test_plan_check_puts_the_drop_in_first_and_checks_its_jump():
    d = drop_digest()
    r = pl.check(drop_plan(d), d)
    assert r.ok, r.errors
    assert r.drop_in_frames == (6, 12, 13)
    assert r.placed[0].rec_in == 6 + 12 + 13
    bad = pl.check(drop_plan(d).model_copy(update={"drop_in": pl.PlanDropIn(jump="J4", reason="falls")}), d)
    assert any("J4 is not a jump" in e for e in bad.errors)
    bad = pl.check(drop_plan(d, plate="P7"), d)
    assert any("no plate P7" in e for e in bad.errors)
    with pytest.raises(ValueError):
        drop_plan(d, seconds=0.8)  # at most 0.5 s: a longer fall looks slow
    assert not pl.check(drop_plan(drop_digest(jumps=False)), drop_digest(jumps=False)).ok


def test_plan_revision_sets_and_removes_the_drop_in():
    d = drop_digest()
    p = drop_plan(d)
    rev = pl.Revision.model_validate({"request": "no intro", "ops": [
        {"op": "set", "field": "drop_in", "value": None}]})
    assert pl.apply_revision(p, rev)[0].drop_in is None
    rev = pl.Revision.model_validate({"request": "the other plate", "ops": [
        {"op": "set", "field": "drop_in", "value": {"jump": "J1", "reason": "better light", "plate": "P2"}}]})
    new, _ = pl.apply_revision(p, rev)
    assert new.drop_in.plate == "P2" and pl.check(new, d).ok


def test_storyboard_opens_on_the_drop_in_landing():
    from vedit import storyboard as sb
    d = drop_digest()
    ts = sb.tiles(drop_plan(d, plate="P2"), d)
    first = ts[0]
    assert (first["n"], first["id"], first["role"]) == (1, "J1", "entrada")
    assert first["seconds"] == pytest.approx(10.0) and "P2" in first["text"]  # the contact frame, 300 at 30 fps
    assert [t["n"] for t in ts] == list(range(1, len(ts) + 1)) and ts[1]["id"].startswith("S")
    plain = drop_plan(d).model_copy(update={"drop_in": None})
    assert all(t["role"] != "entrada" for t in sb.tiles(plain, d))


def test_demos_of_a_plan_use_its_plate_and_fall_for_its_jump():
    picked = {"jump": "J2", "reason": "higher", "seconds": 0.3, "plate": "P3"}
    assert cli._demo_choice(picked, "J2", None, None) == ("P3", 0.3, True)
    assert cli._demo_choice(picked, "J1", None, None) == (None, 0.4, False)  # the other jumps: their best plate
    assert cli._demo_choice(picked, "J2", "P1", 0.5) == ("P1", 0.5, True)  # options win
    assert cli._demo_choice({"jump": "J1", "reason": "x"}, "J1", None, None) == (None, 0.4, True)
    assert cli._demo_choice(None, "J1", None, None) == (None, 0.4, False)  # a digest


def fake_drop(d, still=False):
    j = d.jump("J1")
    m = video(frames=60 * 30)
    plate = j.plate("P2" if still else None)
    return di.DropIn(j, plate, m, image("C:/c/plate.png") if still else m, image("C:/c/cut.png"),
                     video("C:/c/shadow.mov", frames=12, h_="s1"), 0.89, 6, 12, 13)


def test_build_timeline_plays_plate_fall_and_landing_before_the_first_line():
    d = drop_digest()
    m = video(frames=60 * 30)
    tl, placed = pl.build_timeline(drop_plan(d), d, [m], {}, drop_in=fake_drop(d))
    by = {c.name: c for c in tl.clips}
    plate, sh, cut, land = by[di.PLATE], by[di.SHADOW], by[di.CUTOUT], by[di.LANDING]
    assert (plate.track, plate.rec_in, plate.duration, plate.src_in) == ("V1", 0, 18, 60 - 19 // 2)  # centred
    assert plate.video_only and plate.volume_db == -96.0 and plate.scale == 1.0
    assert (sh.track, sh.rec_in, sh.duration) == ("V2", 6, 12)
    assert (cut.track, cut.rec_in, cut.duration) == ("V3", 0, 18)
    assert cut.position_keys[0] == (0, (0.0, round(0.89 * 1920, 2))) and cut.position_keys[-1] == (18, (0.0, 0.0))
    assert (land.track, land.rec_in, land.duration, land.src_in, land.scale) == ("V1", 18, 13, 300, 1.0)
    first = min((c for c in tl.track("V1") if c.name not in di.NAMES), key=lambda c: c.rec_in)
    assert first.rec_in == 31 and placed[0].rec_in == 31
    assert not tl.validate()
    with pytest.raises(ValueError):
        pl.build_timeline(drop_plan(d), d, [m], {})  # a plan with a drop_in needs its files
    still_tl, _ = pl.build_timeline(drop_plan(d, plate="P2"), d, [m], {}, drop_in=fake_drop(d, still=True))
    st = next(c for c in still_tl.clips if c.name == di.PLATE)
    assert st.media.kind == "image" and st.src_in == 0 and st.volume_db is None


def test_position_keys_round_trip_and_export_as_fcpxml_keyframes():
    d = drop_digest()
    tl, _ = pl.build_timeline(drop_plan(d), d, [video(frames=60 * 30)], {}, drop_in=fake_drop(d))
    media = {c.media.path: c.media for c in tl.clips}
    back = timeline_from_dict(json.loads(json.dumps(timeline_to_dict(tl))), media)
    cut = next(c for c in back.clips if c.name == di.CUTOUT)
    assert cut.position_keys == [(f, (x, y)) for f, (x, y) in di.fall_keys(6, 12, 0.89 * 1920)]
    root = ET.fromstring(fcpxml.export(tl))
    node = next(e for e in root.iter() if e.get("name") == di.CUTOUT)
    at = node.find("adjust-transform")
    assert at is not None and at.get("position") == f"0 {fcpxml.position_attr((0, 0.89 * 1920), 1920).split()[1]}"
    param = next(p for p in at.findall("param") if p.get("name") == "position")
    keys = param.find("keyframeAnimation").findall("keyframe")
    assert len(keys) == len(cut.position_keys)
    assert keys[0].get("value") == "0 89" and keys[-1].get("value") == "0 0"
    assert at.find("param[@name='scale']") is None
    # scale-only keyframes are written as before (no position param)
    zoom = Timeline("z", FPS, 1080, 1920, [Clip(video(), "V1", 0, 30, src_in=0, scale_keys=[(0, 1.0), (30, 1.2)])])
    za = next(ET.fromstring(fcpxml.export(zoom)).iter("adjust-transform"))
    assert [p.get("name") for p in za.findall("param")] == ["scale"]


def test_beat_sync_never_moves_the_drop_in_cut():
    from vedit import music as mu
    d = drop_digest()
    tl, _ = pl.build_timeline(drop_plan(d), d, [video(frames=60 * 30)], {}, drop_in=fake_drop(d))
    v1 = tl.track("V1")
    extend = [10] * len(v1)
    trim = [10] * len(v1)
    for i, c in enumerate(v1):  # what cli._arrange does
        if c.name == di.PLATE:
            extend[i] = trim[i] = 0
        elif c.name == di.LANDING:
            trim[i] = min(trim[i], 2)
    beats = list(range(0, 2000, 15))
    mu.sync_cuts(tl, beats, extend, trim, mu.MusicParams(sync="beat"))
    plate = next(c for c in tl.clips if c.name == di.PLATE)
    cut = next(c for c in tl.clips if c.name == di.CUTOUT)
    land = next(c for c in tl.clips if c.name == di.LANDING)
    assert plate.rec_out == land.rec_in == cut.rec_out == 18 and land.duration >= 11


def test_dropin_files_are_copied_next_to_the_timeline(vroot):
    src = vroot / "cache" / "dropin" / "h"
    src.mkdir(parents=True)
    from PIL import Image
    Image.new("RGBA", (54, 96)).save(src / "cut.png")
    Image.new("RGB", (54, 96)).save(src / "plate.png")
    d = drop_digest()
    drop = fake_drop(d, still=True)
    drop.cutout, drop.plate_media = probe(src / "cut.png"), probe(src / "plate.png")
    tl, _ = pl.build_timeline(drop_plan(d, plate="P2"), d, [video(frames=60 * 30)], {}, drop_in=drop)
    tl.clips = [c for c in tl.clips if c.name != di.SHADOW] + [
        Clip(probe(src / "cut.png"), "V2", 6, 12, name=di.SHADOW)]  # any file stands in for the shadow clip
    base = vroot / "output" / "d" / "d_edit_v001"
    base.parent.mkdir(parents=True)
    rep = cli._dropin_files(tl, base)
    assert set(rep["files"]) == {"cutout", "shadow", "plate"}
    assert (base.parent / "d_edit_v001_dropin_cutout.png").exists()
    cut = next(c for c in tl.clips if c.name == di.CUTOUT)
    assert Path(cut.media.path).name == "d_edit_v001_dropin_cutout.png"
    assert rep["contact_frame"] == 300 and rep["fall_frames"] == 12 and rep["lead_frames"] == 6
    with pytest.raises(Exception):
        cli._dropin_files(tl, base)  # never overwrites


def test_a_still_plate_keeps_every_frame_and_its_colours_at_the_cut(jump_clip, vroot):
    """The plate as a picture (light matched): the preview kept only the frames before the first video piece
    (untagged picture piece -> pass 2 rebuilt its filters), and converted it with the wrong matrix."""
    m = jump_clip
    j = di.number(di.find_jumps(m, (0, 270), 0, person=red_mask, use_cache=False, log=lambda *_: None))[0]
    files = di.render_files(m, j, j.plate(), still=True, person=red_mask, matte_fn=red_mask, log=lambda *_: None)
    assert files.still is not None and files.still.exists()
    lead, fall, landing = di.frames_for(j, m.frame_rate, FPS)
    sh = di.shadow_clip(files.shadow, fall, FPS)
    drop = di.DropIn(j, j.plate(), m, probe(files.still), probe(files.cutout), probe(sh), files.y0, lead, fall,
                     landing)
    tl = Timeline("drop", FPS, ROOM_W, ROOM_H)
    end = di.place(tl, drop)
    tl.clips.append(Clip(m, "V1", end, 20, src_in=230, name="next"))  # the empty room again, as a shot
    out = vroot / "output" / "drop_still.mp4"
    pv.render(tl, out, long_side=ROOM_H)
    cmd = [find_exe("ffmpeg"), "-v", "error", "-i", str(out), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    w, h = probe(out).width, probe(out).height
    frames = np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3).astype(np.int16)
    assert len(frames) == tl.duration
    wall = (slice(10, 40), slice(10, 40))  # away from him and his shadow
    assert np.abs(frames[0][wall] - frames[-1][wall]).mean() < 3  # the picture looks like the footage
