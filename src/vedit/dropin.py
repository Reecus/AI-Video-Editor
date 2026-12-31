"""Drop-in intro for workout videos: he falls into the empty room from above the frame, lands, and the video
goes on from the landing (user, 2026-12-29; measured on his hand-made Day 30 / 60 / 90 edits).

The timeline (vedit.plan builds it when the plan has `drop_in`):

    V3  cutout  [the contact frame, his body only (PNG with alpha): from above the frame down to its place]
    V2  shadow  [           his shadow at the contact frame, fading in over the end of the fall (ProRes 4444)]
    V1  plate   [the empty room: LEAD s, then the fall]  [the clip from the contact frame until he is steady]  ...

The fall is gravity (accelerating, `fall` s, at most FALL_MAX; user: "unos .5 s máximo, con gravedad"): one
position keyframe per frame, so Resolve's interpolation does not matter. His own edits: 0.17-0.33 s of empty
room first, 0.33-0.53 s of landing before the cut to "Hoy es el día...".

Everything is found in the footage (rule 4, no LLM):
  1. Plates: still stretches of the clip (cached 10 fps grey frames, vedit.motion; no pixel may move, so a hand
     at the edge breaks one) with nobody in them (a person segmentation model checks one frame of each).
  2. Jumps, in the stretch before he first speaks: his silhouette against a plate (gain-matched: the DJI
     auto exposure changes when he walks in) on every 10 fps sample; the top of his body goes up and comes back.
  3. Each jump at full frame rate: the contact frame is the first one with his feet back on the floor. The
     feet of the person mask only bound it (on a low jump the mask joins them to their shadow on the floor);
     his head gives it: one free-fall parabola from take-off, then his legs braking it. He is steady when the
     top of his body stops moving.
  4. Plates for that jump, best first: the light around him (residual after a per-channel gain that his shadow
     does not pull down); one with a change touching the frame edge (an arm coming in) is left out. A shot of
     the plate plays when its light already matches (within GAIN_OK) and nothing moves in the frames played;
     else a still of its checked frame, its light matched zone by zone (light_map, from the original).
  5. Cutout: BiRefNet's edges, kept only where the person model sees him (a pull-up station behind him is not
     him) and, near his outline, where the frame differs from the plate.
  6. Shadow: outside his body, where the contact frame is a darker copy of the plate (same hue), carried on
     behind his body (he is not there yet during the fall); it fades in over the end of the fall (user).

Models (downloaded once to cache/models/, CPU via onnxruntime, which faster-whisper already installs):
  person  u2net_human_seg (Apache-2.0), 320 px input, ~0.3 s a frame: plates, feet, the cutout's gate
  matte   BiRefNet general lite (MIT), 1024 px input, ~6 s a frame: only the contact frame's edges
"""

from __future__ import annotations

import io
import json
import subprocess
import urllib.request
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from pathlib import Path

import numpy as np

from vedit import motion, project
from vedit.probe import MediaInfo
from vedit.tools import find_exe

DROPIN_VERSION = 7

LEAD = 0.2  # s of empty room before he appears (his edits: 0.17-0.33 s)
FALL = 0.4  # s, default fall (gravity); a plan gives 0.25-0.5
FALL_MIN, FALL_MAX = 0.25, 0.5
SETTLE_MIN, SETTLE_MAX = 0.2, 2.0  # s of landing after the contact frame
SEARCH = 120.0  # s: jumps are looked for in at most the first this-many seconds before he first speaks
START_MARGIN = 0.01  # share of the frame height his feet start above the top edge

# Names of the timeline clips (the build, beat sync, deliver and the report know them by name)
PLATE, SHADOW, CUTOUT, LANDING = "dropin_plate", "dropin_shadow", "dropin_cutout", "dropin_landing"
NAMES = (PLATE, SHADOW, CUTOUT, LANDING)

# ---------------------------------------------------------------- analysis constants
AN_W = 288  # px width of the full-rate analysis frames (height follows the picture)
STILL_ENERGY = 1.5  # mean grey change between 10 fps samples below which nothing moves
LOCAL_DIFF = 12  # grey levels: a pixel of the 10 fps samples that changes this much moved
LOCAL_MAX = 0.001  # share of such pixels a still sample may have (a hand at the edge is ~0.3%)
STILL_MIN = 0.6  # s, shortest still stretch that can be a plate
EMPTY_MAX = 0.03  # share of the frame the person model may find in an empty room (rings, pads...)
PLATE_CHECKS = 40  # still stretches checked for being empty, nearest the jump stretch first
PLATE_KEEP = 5  # plates kept per jump (best first)
STRAY = 0.003  # share of his body area: a change touching the frame edge (an elbow coming in) rules a plate out
EDGE = 0.02  # share of the frame width: the border band looked at for STRAY
DIFF = 22  # grey / colour levels: a pixel differs from the plate
JUMP_RISE = 0.04  # share of the frame height the top of his body goes up in a jump
JUMP_BACK = 1.2  # s within which it comes back down
AIR = 0.015  # share of the frame height his feet are above the floor when he is in the air
TOUCH = 0.006  # ... and at most this far above it on the contact frame
LAG = 0.7  # frames between his feet touching the floor and his head starting to brake (Day 100: 0.4 and 1.0)
STEADY = 0.004  # share of the frame height a steady body top moves per frame (3 frames in a row)
GAIN_OK = 0.015  # a plate shot plays as it is when its light is within 1.5% of the contact frame (3% showed)
MEAN, STD = np.array([0.485, 0.456, 0.406]), np.array([0.229, 0.224, 0.225])

MODELS = {  # kind: (file in cache/models, URL, bytes, licence)
    "person": ("u2net-human-seg.onnx",
               "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2net_human_seg.onnx",
               175997641, "Apache-2.0"),
    "matte": ("birefnet-general-lite.onnx",
              "https://github.com/danielgatis/rembg/releases/download/v0.0.0/BiRefNet-general-bb_swin_v1_tiny-epoch_232.onnx",
              224005088, "MIT"),
}


@dataclass
class Plate:
    """An empty, still stretch of the clip, as matched to one jump's contact frame."""
    id: str  # P1, P2... (best first)
    frame: int  # first source frame of the still stretch
    frames: int  # its length (source frames)
    mid: int  # the frame that was compared (and used as a still)
    gain: tuple[float, float, float]  # per-channel factor that matches its light to the contact frame
    diff: float  # mean difference left after the gain, outside his body (0-255)

    @property
    def matches(self) -> bool:
        """Its light is already that of the contact frame: the shot plays as it is (no rendered still)."""
        return max(abs(g - 1) for g in self.gain) <= GAIN_OK


@dataclass
class Jump:
    id: str  # J1, J2... (in recording order over all sources)
    source: int  # digest source index
    peak: int  # source frames
    contact: int  # first frame with his feet back on the floor
    settle: int  # first frame he is steady again (the landing plays contact..settle)
    height: float  # how high his feet got, share of the frame height
    body: tuple[float, float]  # top and bottom of his body on the contact frame, share of the frame height
    plates: list[Plate] = field(default_factory=list)

    def plate(self, pid: str | None = None) -> Plate:
        if pid is None:
            return self.plates[0]
        hit = next((p for p in self.plates if p.id == pid), None)
        if hit is None:
            raise ValueError(f"{self.id} has no plate {pid} (it has {', '.join(p.id for p in self.plates)})")
        return hit


def jump_to_dict(j: Jump) -> dict:
    return asdict(j)


def jump_from_dict(d: dict) -> Jump:
    d = dict(d)
    d["body"] = tuple(d["body"])
    d["plates"] = [Plate(**{**p, "gain": tuple(p["gain"])}) for p in d.get("plates", [])]
    return Jump(**d)


# ---------------------------------------------------------------- pure analysis (tested on synthetic data)


def still_runs(fr: np.ndarray, min_len: int) -> list[tuple[int, int]]:
    """Runs [i0, i1) of samples (10 fps grey frames) in which nothing moves, at least `min_len` long."""
    if len(fr) < 2:
        return []
    d = np.abs(np.diff(fr.astype(np.int16), axis=0))
    e = d.mean(axis=(1, 2))
    local = (d > LOCAL_DIFF).mean(axis=(1, 2))  # a hand moving at the edge barely changes the mean
    still = np.concatenate([[False], (e < STILL_ENERGY) & (local <= LOCAL_MAX)])  # sample i equals sample i-1
    runs, start = [], None
    for i, s in enumerate(list(still) + [False]):
        if s and start is None:
            start = i - 1  # the sample before it belongs to the run too
        elif not s and start is not None:
            if i - start >= min_len:
                runs.append((start, i))
            start = None
    return runs


def gain_of(frame: np.ndarray, plate: np.ndarray, where: np.ndarray | None = None) -> np.ndarray:
    """Per-channel factor that brings `plate` to the light of `frame` (medians, over `where` when given)."""
    f = frame.astype(np.float32)
    p = plate.astype(np.float32)
    if f.ndim == 2:
        f, p = f[..., None], p[..., None]
    sel = where if where is not None and where.any() else np.ones(f.shape[:2], bool)
    return np.array([np.median(f[..., c][sel]) / max(1.0, float(np.median(p[..., c][sel])))
                     for c in range(f.shape[2])], np.float32)


def silhouette(frame: np.ndarray, plate: np.ndarray, thr: float = DIFF) -> np.ndarray:
    """Where `frame` differs from the gain-matched `plate` (bool, frame size)."""
    g = gain_of(frame, plate)
    f = frame.astype(np.float32)
    p = plate.astype(np.float32)
    if f.ndim == 2:
        return np.abs(f - p * g[0]) > thr
    return (np.abs(f - p * g) > thr).any(axis=2)


def top_bottom(mask: np.ndarray, min_px: int = 2) -> tuple[int | None, int | None]:
    """First and last row with at least `min_px` set pixels (None, None when empty)."""
    rows = np.where(mask.sum(axis=1) >= min_px)[0]
    return (int(rows[0]), int(rows[-1])) if len(rows) else (None, None)


def jump_peaks(tops: list[int | None], h: int, sample_fps: float = motion.SAMPLE_FPS) -> list[int]:
    """Samples where the top of his body is highest in a jump: it rose JUMP_RISE x h above where it was in
    the second before, and comes back down within JUMP_BACK s. Nearby peaks: the highest one."""
    rise = JUMP_RISE * h
    back = round(JUMP_BACK * sample_fps)
    n = len(tops)
    out: list[tuple[int, float]] = []
    for i in range(n):
        if tops[i] is None:
            continue
        before = [t for t in tops[max(0, i - round(sample_fps)):max(0, i - 2)] if t is not None]
        if len(before) < round(0.5 * sample_fps):
            continue
        base = float(np.median(before))
        up = base - tops[i]
        if up < rise:
            continue
        near = [t for t in tops[max(0, i - 3):i + 4] if t is not None]
        if tops[i] > min(near):
            continue
        later = [t for t in tops[i + 1:i + 1 + back] if t is not None]
        if not any(t >= base - 0.3 * up for t in later):
            continue
        if out and i - out[-1][0] <= round(sample_fps):
            if up > out[-1][1]:
                out[-1] = (i, up)
            continue
        out.append((i, up))
    return [i for i, _ in out]


def contact_from_feet(feet: list[int | None], h: int, floor_frames: int = 5) -> tuple[int, int, float] | None:
    """(first airborne index, contact index, height share) from the lowest body row of consecutive frames
    around a jump (rows grow downwards). None when the feet never leave the floor (arms raised, not a jump)."""
    known = [(i, f) for i, f in enumerate(feet) if f is not None]
    if len(known) < floor_frames + 3:
        return None
    floor = float(np.median([f for _, f in known[-floor_frames:]]))
    air = next((i for i, f in known if f < floor - AIR * h), None)
    if air is None:
        return None
    contact = next((i for i, f in known if i > air and f >= floor - TOUCH * h), None)
    if contact is None:
        return None
    lowest = min(f for i, f in known if air <= i <= contact)
    return air, contact, (floor - lowest) / h


def contact_index(feet: list[int | None], tops: list[int | None], h: int) -> tuple[int, float] | None:
    """(contact index, height share) of a jump from the lowest and highest body rows of consecutive frames.

    The feet alone put the contact early: a coarse mask or motion blur stretches them down, and on a low jump
    the mask joins them to their shadow on the floor (Day 100 J2: 4 frames early, his feet still in the air).
    His head tells: from take-off it follows one parabola (gravity), then his legs brake it. The two-phase fit
    of it that fits best (parabola, plus a braking from moment t0 on), from take-off to the lowest point of the
    landing, gives t0 to a tenth of a frame; his feet touched LAG frames before, and the first frame after
    that is the contact (Day 100: 11.545 s and 14.915 s, each the first frame his feet are still on the floor)."""
    hit = contact_from_feet(feet, h)
    if hit is None:
        return None
    air, c_f, height = hit
    t0 = braking_start(tops, air, c_f)
    return (c_f if t0 is None else int(np.ceil(t0 - LAG))), height


def braking_start(tops: list[int | None], air: int, c_f: int) -> float | None:
    """When his head stops falling freely (fractional index), from the top rows between take-off `air` and the
    lowest point of the landing after `c_f` (feet back at floor level). None without a clear fall then brake."""
    n = len(tops)
    after = [i for i in range(c_f, min(n, c_f + 30)) if tops[i] is not None]
    if not after:
        return None
    dip = max(after, key=lambda i: tops[i])
    idx = [i for i in range(air, dip + 1) if tops[i] is not None]
    lo, hi = max(air + 3, c_f - 2), dip - 1
    if len(idx) < 8 or hi <= lo:
        return None
    t = np.array(idx, float)
    y = np.array([tops[i] for i in idx], float)
    best = None
    for t0 in np.arange(lo, hi, 0.1):
        u = np.maximum(0.0, t - t0)
        a = np.stack([t * t, t, np.ones_like(t), u * u], 1)
        sol = np.linalg.lstsq(a, y, rcond=None)[0]
        err = float(np.mean((a @ sol - y) ** 2))
        if best is None or err < best[0]:
            best = (err, float(t0), sol)
    _, t0, sol = best
    if sol[0] <= 0 or sol[3] >= 0:  # rows grow downwards: falling = +t², the legs pulling it back = -u²
        return None
    return t0


def shadowish(contact_rgb: np.ndarray, plate_rgb: np.ndarray) -> np.ndarray:
    """Pixels that are a darker copy of the plate with the same hue (a shadow, not something else)."""
    t = contact_rgb.astype(np.float32) + 1
    p = plate_rgb.astype(np.float32) + 1
    ratio = t.mean(axis=2) / p.mean(axis=2)
    hue = np.abs(t / t.sum(axis=2, keepdims=True) - p / p.sum(axis=2, keepdims=True)).max(axis=2)
    return (ratio < 1.0) & (hue <= 0.05)


def settle_index(tops: list[int | None], contact: int, h: int, rate: float,
                 lo: float = SETTLE_MIN, hi: float = SETTLE_MAX) -> int:
    """Index of the first frame he is steady after landing: after the dip of the landing, the top of his body
    moves at most STEADY x h per frame for 3 frames in a row. Between `lo` and `hi` s after the contact."""
    first, last = contact + round(lo * rate), min(len(tops) - 1, contact + round(hi * rate))
    seg = [(i, tops[i]) for i in range(contact, min(len(tops), contact + round(1.0 * rate))) if tops[i] is not None]
    dip = max(seg, key=lambda x: x[1])[0] if seg else contact
    tol = STEADY * h
    for k in range(max(first, dip + 1), last - 1):
        run = tops[k - 1:k + 3]
        if any(t is None for t in run):
            continue
        if all(abs(run[j + 1] - run[j]) <= tol for j in range(3)):
            return k
    return min(last, contact + round(0.4 * rate))  # never steady in the window: his edits' usual landing


def light_gain(frame: np.ndarray, plate: np.ndarray, where: np.ndarray) -> np.ndarray:
    """Per-channel factor that brings `plate` (RGB) to the light of `frame`, over `where`, unbiased by his
    shadow: shadows only darken, so the most common pixel ratio is the light, refined by the mean of the
    ratios within 2% of it. (The median of everything but his body came out 3-5% dark on Day 100: a
    visible jump where the plate still cuts to the clip.)"""
    from PIL import Image, ImageFilter
    fb = np.asarray(Image.fromarray(frame).filter(ImageFilter.BoxBlur(2)), np.float32) + 1
    pb = np.asarray(Image.fromarray(plate).filter(ImageFilter.BoxBlur(2)), np.float32) + 1
    sel = where if where.any() else np.ones(where.shape, bool)
    out = []
    for c in range(3):
        r = (fb[..., c] / pb[..., c])[sel]
        r = r[(r > 0.5) & (r < 2.0)]
        if len(r) < 50:
            out.append(float(np.median(fb[..., c][sel]) / max(1.0, float(np.median(pb[..., c][sel])))))
            continue
        h, e = np.histogram(r, bins=300, range=(0.5, 2.0))
        k = int(np.convolve(h, np.ones(5) / 5, mode="same").argmax())
        top = (e[k] + e[k + 1]) / 2
        near = r[np.abs(r - top) <= 0.02]
        out.append(float(near.mean()) if len(near) else float(top))
    return np.array(out, np.float32)


def light_map(frame: np.ndarray, plate: np.ndarray, where: np.ndarray, cells: tuple[int, int] = (6, 12)) -> np.ndarray:
    """A smooth per-pixel, per-channel gain (h, w, 3) bringing `plate` to the light of `frame`: the DJI's exposure
    and white balance do not change evenly over the picture. One light_gain per cell of a `cells` (across, down)
    grid, over `where`; a cell with too little of it, or far off the whole frame's gain (something there,
    not light), takes the whole frame's."""
    from PIL import Image
    g0 = light_gain(frame, plate, where)
    H, W = where.shape
    cx, cy = cells
    grid = np.empty((cy, cx, 3), np.float32)
    for i in range(cy):
        for k in range(cx):
            ys, xs = slice(i * H // cy, (i + 1) * H // cy), slice(k * W // cx, (k + 1) * W // cx)
            w = where[ys, xs]
            if w.mean() < 0.4:
                grid[i, k] = g0
                continue
            g = light_gain(frame[ys, xs], plate[ys, xs], w)
            grid[i, k] = np.where(np.abs(g - g0) <= 0.08, g, g0)
    return np.stack([np.asarray(Image.fromarray(grid[..., c], "F").resize((W, H), Image.BILINEAR))
                     for c in range(3)], axis=2)


def plate_match(contact_rgb: np.ndarray, plate_rgb: np.ndarray, body: np.ndarray) -> tuple[np.ndarray, float]:
    """(gain, mean difference left after it) of a plate against the contact frame, outside his body."""
    out = ~body
    g = light_gain(contact_rgb, plate_rgb, out)
    d = np.abs(contact_rgb.astype(np.float32) - plate_rgb.astype(np.float32) * g)
    return g, float(d[out].mean()) if out.any() else 255.0


def fall_keys(lead: int, fall: int, y0: float) -> list[tuple[int, tuple[float, float]]]:
    """Position keyframes (frame in the cutout clip, (x, y) timeline px, +y up) of a fall under gravity: held
    `y0` above its place during the lead, then y0 x (1 - (k / fall)^2) on every frame, 0 at the clip's end."""
    keys = [(0, (0.0, round(y0, 2))), (lead, (0.0, round(y0, 2)))]
    keys += [(lead + k, (0.0, round(y0 * (1 - (k / fall) ** 2), 2))) for k in range(1, fall + 1)]
    return keys


def shadow_alpha(contact_rgb: np.ndarray, plate_rgb: np.ndarray, body: np.ndarray, h_px: int) -> np.ndarray:
    """His shadow (0-1, how much darker the floor / wall is) from the contact frame and the gain-matched plate:
    outside his body, where the contact frame is a darker copy of the plate with the same hue, near him; the
    faint edge fades out instead of stopping. Behind his body (hidden on the contact frame, but in the fall he is
    not there yet) it is carried on from around it: a hole the shape of his legs showed in the floor shadow."""
    t = contact_rgb.astype(np.float32) + 1
    p = plate_rgb.astype(np.float32) + 1
    ratio = t.mean(axis=2) / p.mean(axis=2)
    s = np.clip(1 - ratio, 0, 0.85)
    s[~shadowish(contact_rgb, plate_rgb) | body] = 0
    rows, cols = np.where(body)
    if len(rows):  # only near him: from his head down, about a body height to each side
        bh = rows.max() - rows.min()
        near = np.zeros_like(body)
        near[rows.min():, max(0, cols.min() - bh):cols.max() + bh + 1] = True
        s[~near] = 0
    s *= np.clip((s - 0.02) / 0.06, 0, 1) ** 2 * (3 - 2 * np.clip((s - 0.02) / 0.06, 0, 1))  # noise out, soft edge
    return fill_under(s, body, h_px)


def _box(a: np.ndarray, r: int) -> np.ndarray:
    """Mean over a (2r+1)^2 box (edges clamped), twice: close to a Gaussian, numpy only."""
    for _ in range(2):
        for ax in (0, 1):
            pad = [(0, 0), (0, 0)]
            pad[ax] = (r + 1, r)
            c = np.cumsum(np.pad(a, pad, mode="edge"), axis=ax, dtype=np.float64)
            hi = np.take(c, range(2 * r + 1, c.shape[ax]), axis=ax)
            lo = np.take(c, range(0, c.shape[ax] - 2 * r - 1), axis=ax)
            a = ((hi - lo) / (2 * r + 1)).astype(np.float32)
    return a


def fill_under(s: np.ndarray, hole: np.ndarray, h_px: int) -> np.ndarray:
    """`s` inside `hole` from the values around it (normalised blurs, wider and wider)."""
    if not hole.any():
        return s
    out = s.astype(np.float32).copy()
    known = (~hole).astype(np.float32)
    left = hole.copy()
    for share in (0.01, 0.03, 0.08):
        r = max(1, round(share * h_px))
        num, den = _box(out * known, r), _box(known, r)
        fill = left & (den > 0.05)
        out[fill] = num[fill] / den[fill]
        known[fill] = 1.0
        left &= ~fill
        if not left.any():
            break
    out[left] = 0
    return out


def gate(person: np.ndarray, differs: np.ndarray, h_px: int) -> np.ndarray:
    """Where the cutout may keep the matte (bool): well inside the person mask, and in a band around its edge
    only where the frame differs from the plate (equipment right behind him is in the plate too)."""
    from PIL import Image, ImageFilter
    pm = Image.fromarray((person > 0.5).astype(np.uint8) * 255)
    core = np.asarray(pm.filter(ImageFilter.MinFilter(_odd(0.01 * h_px)))) > 0
    outer = np.asarray(pm.filter(ImageFilter.MaxFilter(_odd(0.015 * h_px)))) > 0
    dif = Image.fromarray(differs.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(_odd(0.004 * h_px)))
    return core | (outer & (np.asarray(dif) > 0))


def shadow_frames(alpha: np.ndarray, n: int, h_px: int) -> list[np.ndarray]:
    """The shadow over the `n` frames of the fall: nothing at first, then fading in (and sharpening) from
    SHADOW_FROM of the fall, full on the last frame (the next one is the real clip, with the real shadow)."""
    from PIL import Image, ImageFilter
    img = Image.fromarray((np.clip(alpha, 0, 1) * 255).astype(np.uint8))
    out = []
    for k in range(n):
        p = (k + 1) / n
        f = min(1.0, max(0.0, (p - SHADOW_FROM) / (1 - SHADOW_FROM))) ** 2
        sigma = (1 - f) * SHADOW_BLUR * h_px
        a = np.asarray(img.filter(ImageFilter.GaussianBlur(sigma)) if sigma >= 0.5 else img, np.float32) / 255
        out.append(a * f)
    return out


SHADOW_FROM = 0.4  # share of the fall when his shadow starts to fade in
SHADOW_BLUR = 0.02  # blur of the shadow when it starts, share of the frame height


def _odd(x: float) -> int:
    n = max(3, int(round(x)))
    return n if n % 2 else n + 1


# ---------------------------------------------------------------- models


def model_path(kind: str) -> Path:
    """The model file (downloaded once into cache/models/)."""
    name, url, size, lic = MODELS[kind]
    path = project.project_dir("cache") / "models" / name
    if path.exists():
        return path
    p = project.check_writable(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    print(f"downloading the {kind} segmentation model {name} ({size / 1e6:.0f} MB, {lic}) to cache/models/ ...")
    part = p.with_name(p.name + ".part")
    urllib.request.urlretrieve(url, part)
    if part.stat().st_size != size:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"{name}: downloaded size differs from {size} bytes; try again")
    part.replace(p)
    return p


_SESSIONS: dict[str, object] = {}


def _session(kind: str):
    if kind not in _SESSIONS:
        try:
            import onnxruntime as ort
        except ImportError as e:  # pragma: no cover - installed with faster-whisper
            raise RuntimeError("the drop-in needs onnxruntime (pip install -e .[dropin])") from e
        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        _SESSIONS[kind] = ort.InferenceSession(str(model_path(kind)), opts, providers=["CPUExecutionProvider"])
    return _SESSIONS[kind]


def _run(kind: str, rgb: np.ndarray, side: int, scale_max: bool) -> np.ndarray:
    from PIL import Image
    s = _session(kind)
    x = np.asarray(Image.fromarray(rgb).resize((side, side), Image.BILINEAR), np.float32)
    x = x / max(float(x.max()), 1e-6) if scale_max else x / 255.0
    x = ((x - MEAN) / STD).transpose(2, 0, 1)[None].astype(np.float32)
    y = s.run(None, {s.get_inputs()[0].name: x})[0][0, 0]
    return y


def person_mask(rgb: np.ndarray) -> np.ndarray:
    """u2net_human_seg: how much each pixel is a person (0-1, frame size). Its raw output: no per-picture
    normalisation (that would turn an empty room's noise into a person)."""
    from PIL import Image
    y = np.clip(_run("person", rgb, 320, True), 0, 1)
    img = Image.fromarray((y * 255).astype(np.uint8)).resize((rgb.shape[1], rgb.shape[0]), Image.BILINEAR)
    return np.asarray(img, np.float32) / 255


def matte(rgb: np.ndarray) -> np.ndarray:
    """BiRefNet: the foreground's soft edges (0-1, frame size). Finds equipment too: see gate()."""
    from PIL import Image
    y = 1 / (1 + np.exp(-_run("matte", rgb, 1024, False)))
    img = Image.fromarray((y * 255).astype(np.uint8)).resize((rgb.shape[1], rgb.shape[0]), Image.BILINEAR)
    return np.asarray(img, np.float32) / 255


# ---------------------------------------------------------------- frames


def _size_for(m: MediaInfo, width: int | None) -> tuple[int, int]:
    w, h = m.width or 1080, m.height or 1920
    if width is None:
        return w, h
    return width, max(2, round(width * h / w / 2) * 2)


def decode(path: str | Path, rate: Fraction, first: int, n: int, size: tuple[int, int]) -> np.ndarray:
    """`n` frames from source frame `first` as RGB (n, h, w, 3) uint8, scaled to `size`."""
    w, h = size
    t = max(0.0, (first - 0.25) / float(rate))  # a quarter frame early: the first frame output is `first`
    cmd = [find_exe("ffmpeg"), "-v", "error", "-nostdin", "-ss", f"{t:.6f}", "-i", str(path), "-frames:v", str(n),
           "-vf", f"scale={w}:{h}:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    out = subprocess.run(cmd, capture_output=True)
    if out.returncode != 0:
        raise RuntimeError(f"ffmpeg could not decode {path}: {out.stderr.decode(errors='replace')[-300:]}")
    k = len(out.stdout) // (w * h * 3)
    return np.frombuffer(out.stdout[:k * w * h * 3], np.uint8).reshape(k, h, w, 3)


def grab(path: str | Path, rate: Fraction, frame: int, size: tuple[int, int]) -> np.ndarray:
    fr = decode(path, rate, frame, 1, size)
    if not len(fr):
        raise RuntimeError(f"no frame {frame} in {path}")
    return fr[0]


# ---------------------------------------------------------------- detection


def _cache_file(m: MediaInfo, stretch: tuple[int, int]) -> Path:
    return project.project_dir("cache") / "dropin" / f"{m.hash}_{stretch[0]}-{stretch[1]}_jumps_v{DROPIN_VERSION}.json"


def find_jumps(m: MediaInfo, stretch: tuple[int, int], source: int = 0, *, person=None, use_cache: bool = True,
               log=print) -> list[Jump]:
    """Jumps (with their plates) in source frames [stretch) of clip `m` (the part before he first speaks).
    `person`: the person segmenter (rgb -> 0-1 mask), the u2net model by default (tests pass a stand-in)."""
    cp = _cache_file(m, stretch)
    if use_cache and person is None and cp.exists():
        return [jump_from_dict(j) for j in json.loads(cp.read_text(encoding="utf-8"))]
    person = person or person_mask
    rate = m.frame_rate or Fraction(30)
    src = motion.low_res_sibling(m) or Path(m.path)
    size = _size_for(m, AN_W)
    H = size[1]
    fr = motion.frames(m, use_cache=use_cache)
    sfps = motion.SAMPLE_FPS
    to_frame = lambda i: min((m.frames or 1) - 1, round(i / sfps * rate))  # noqa: E731
    a_s, b_s = int(stretch[0] / rate * sfps), int(stretch[1] / rate * sfps)

    # 1. still stretches with nobody in them: inside the jump stretch first, then nearest to it
    runs = still_runs(fr, round(STILL_MIN * sfps))
    runs.sort(key=lambda r: (not (a_s <= (r[0] + r[1]) // 2 < b_s), min(abs(r[0] - a_s), abs(r[1] - b_s))))
    empty: list[tuple[int, int, int, np.ndarray]] = []  # (first frame, frames, mid frame, analysis picture)
    for r0, r1 in runs[:PLATE_CHECKS]:
        mid = to_frame((r0 + r1) // 2)
        img = grab(src, rate, mid, size)
        if float((person(img) > 0.5).mean()) <= EMPTY_MAX:
            empty.append((to_frame(r0), to_frame(r1) - to_frame(r0), mid, img))
    if not empty:
        log(f"  {m.name}: no empty, still shot of the room found: no drop-in (film a few seconds of it)")
        _save(cp, [], person is person_mask)
        return []

    # 2. jumps at 10 fps: the silhouette against the first plate (grey, gain-matched)
    ref = fr[min(len(fr) - 1, int(empty[0][2] / rate * sfps))]
    tops: list[int | None] = []
    for i in range(a_s, min(b_s, len(fr))):
        sil = silhouette(fr[i], ref)
        top, _ = top_bottom(sil)
        tops.append(top if sil.mean() >= 0.02 else None)
    peaks = [a_s + i for i in jump_peaks(tops, fr.shape[1], sfps)]

    # 3. each one at full frame rate: contact (feet), steady again (top of the body), its plates
    jumps: list[Jump] = []
    plate_full = empty[0][3]
    for pk in peaks:
        fp = to_frame(pk)
        w0 = max(stretch[0], fp - round(0.5 * rate))
        w1 = min(stretch[1], fp + round((0.8 + SETTLE_MAX) * rate))
        frames = decode(src, rate, w0, w1 - w0, size)
        if len(frames) < round(rate):
            continue
        m0, m1 = max(0, fp - w0 - round(0.3 * rate)), min(len(frames), fp - w0 + round(0.7 * rate))
        feet: list[int | None] = [None] * len(frames)
        heads: list[int | None] = [None] * len(frames)
        masks: dict[int, np.ndarray] = {}
        for k in range(m0, m1):
            pmask = person(frames[k]) > 0.5
            masks[k] = pmask
            heads[k], feet[k] = top_bottom(pmask)
        hit = contact_index(feet[m0:m1], heads[m0:m1], H)
        if hit is None:
            continue  # the feet never left the floor: arms up, a squat... not a jump
        c, height = hit
        c += m0
        btops = [top_bottom(silhouette(f, plate_full))[0] for f in frames]
        s = settle_index(btops, c, H, float(rate))
        contact_rgb = frames[c]
        body = masks[c]
        top, bottom = top_bottom(body)
        plates = _rank_plates(contact_rgb, body, empty, H)
        if not plates:
            continue
        jumps.append(Jump("", source, fp, w0 + c, w0 + s, round(height, 4),
                          (round(top / H, 4), round(bottom / H, 4)), plates))
    for j in jumps:
        log(f"  {m.name}: jump, contact at {j.contact / float(rate):.2f}s, feet {j.height * 100:.0f}% of the "
            f"frame up, steady {(j.settle - j.contact) / float(rate):.2f}s later; empty room "
            + ", ".join(f"{p.id} {p.mid / float(rate):.1f}s ({'shot' if p.matches else 'still'}, light "
                        f"x{max(p.gain, key=lambda g: abs(g - 1)):.2f})" for p in j.plates[:3]))
    _save(cp, jumps, person is person_mask)
    return jumps


def _rank_plates(contact_rgb: np.ndarray, body: np.ndarray, empty: list, h_px: int) -> list[Plate]:
    """Plates for one contact frame, best first (at most PLATE_KEEP). Left out: a plate where a change touches
    the frame edge (his elbow coming in: the person model misses a lone arm), or where much else changed."""
    from PIL import Image, ImageFilter
    wide = np.asarray(Image.fromarray(body.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(_odd(0.03 * h_px)))) > 0
    body_area = max(1, int(body.sum()))
    out = []
    for f0, n, mid, img in empty:
        g, diff = plate_match(contact_rgb, img, wide)
        lit = np.clip(img.astype(np.float32) * g, 0, 255)
        changed = silhouette(contact_rgb, img) & ~wide & ~shadowish(contact_rgb, lit)  # his shadow is no change
        if _edge_blob(changed) > STRAY * body_area:
            continue
        if changed.sum() > 0.25 * body_area:  # something else differs a lot: not the same empty room
            continue
        out.append(Plate("", f0, n, mid, tuple(round(float(x), 4) for x in g), round(diff, 2)))
    out.sort(key=lambda p: (p.diff + 60 * max(abs(x - 1) for x in p.gain) * (0 if p.matches else 1), p.mid))
    out = out[:PLATE_KEEP]
    for i, p in enumerate(out, 1):
        p.id = f"P{i}"
    return out


def _solid(changed: np.ndarray) -> np.ndarray:
    """Solid change: thin lines and specks (a slight camera shift, noise) opened away."""
    from PIL import Image, ImageFilter
    im = Image.fromarray(changed.astype(np.uint8) * 255)
    return np.asarray(im.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.MaxFilter(5))) > 0


def _edge_blob(changed: np.ndarray) -> int:
    """Pixels of solid change in the frame's border band."""
    solid = _solid(changed)
    b = max(2, round(EDGE * changed.shape[1]))
    band = np.zeros_like(solid)
    band[:, :b] = band[:, -b:] = band[:b, :] = band[-b:, :] = True
    return int((solid & band).sum())


def _save(cp: Path, jumps: list[Jump], ok: bool) -> None:
    if not ok:
        return
    p = project.check_writable(cp)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps([jump_to_dict(j) for j in jumps], indent=1), encoding="utf-8")


def number(jumps: list[Jump]) -> list[Jump]:
    """J1, J2... in recording order (source, then time)."""
    jumps.sort(key=lambda j: (j.source, j.contact))
    for i, j in enumerate(jumps, 1):
        j.id = f"J{i}"
    return jumps


# ---------------------------------------------------------------- the files the timeline uses


@dataclass
class Files:
    cutout: Path  # PNG, source size, his body only
    shadow: Path  # PNG, source size, black with the shadow as alpha (full strength)
    still: Path | None  # PNG of the plate with its gain, when the shot cannot play as it is
    y0: float  # share of the frame height the cutout starts above its place


def _asset_dir(m: MediaInfo) -> Path:
    return project.project_dir("cache") / "dropin" / m.hash


def render_files(m: MediaInfo, j: Jump, plate: Plate, *, still: bool | None = None, person=None, matte_fn=None,
                 use_cache: bool = True, log=print) -> Files:
    """Cutout, shadow (and the plate still) for jump `j` at the clip's own size, from the original (cached).
    `still`: make the gain-matched still of the plate (default: when the plate's light does not match)."""
    still = (not plate.matches) if still is None else still
    from PIL import Image
    rate = m.frame_rate or Fraction(30)
    folder = _asset_dir(m)
    stem = f"f{j.contact}_{plate.mid}_v{DROPIN_VERSION}"
    cut_p, sh_p, st_p, meta_p = (folder / f"{stem}_cutout.png", folder / f"{stem}_shadow.png",
                                 folder / f"{stem}_plate.png", folder / f"{stem}.json")
    if (use_cache and person is None and cut_p.exists() and sh_p.exists() and meta_p.exists()
            and (st_p.exists() or not still)):
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        return Files(cut_p, sh_p, st_p if still else None, meta["y0"])
    person, matte_fn = person or person_mask, matte_fn or matte
    size = _size_for(m, None)
    W, H = size
    log(f"  {j.id}: cutting him out of frame {j.contact} ({W}x{H}) ...")
    t = grab(m.path, rate, j.contact, size)
    p = grab(m.path, rate, plate.mid, size)
    # gates and shadow at a quarter of the size (coarse anyway), edges from the matte at full size
    q = (max(2, W // 4), max(2, H // 4))
    tq = np.asarray(Image.fromarray(t).resize(q, Image.BILINEAR))
    pm = person(tq)
    # the light again, from the original (the analysis read the low-res proxy, another encode: 1-2% off)
    from PIL import ImageFilter
    wide = np.asarray(Image.fromarray((pm > 0.5).astype(np.uint8) * 255).filter(
        ImageFilter.MaxFilter(_odd(0.03 * q[1])))) > 0
    pq0 = np.asarray(Image.fromarray(p).resize(q, Image.BILINEAR))
    g = light_gain(tq, pq0, ~wide)
    clear = ~wide & ~shadowish(tq, np.clip(pq0.astype(np.float32) * g, 0, 255))  # not him, not his shadow
    gmap = light_map(tq, pq0, clear)
    gfull = np.stack([np.asarray(Image.fromarray(gmap[..., c], "F").resize(size, Image.BILINEAR))
                      for c in range(3)], axis=2)
    p_lit = np.clip(p.astype(np.float32) * gfull, 0, 255).astype(np.uint8)
    pq = np.asarray(Image.fromarray(p_lit).resize(q, Image.BILINEAR))
    gate_q = gate(pm, (np.abs(tq.astype(np.int16) - pq.astype(np.int16)) > DIFF).any(axis=2), q[1])
    soft = Image.fromarray(gate_q.astype(np.uint8) * 255).resize(size, Image.BILINEAR)
    alpha = matte_fn(t) * (np.asarray(soft, np.float32) / 255)
    top, bottom = top_bottom(alpha > 0.5)
    if bottom is None:
        raise RuntimeError(f"{j.id}: the cutout came out empty")
    a8 = (np.clip(alpha, 0, 1) * 255).astype(np.uint8)
    rgba = np.dstack([t, a8])
    body_q = np.asarray(Image.fromarray(a8).resize(q, Image.BILINEAR)) > 25
    sh_q = shadow_alpha(tq, pq, body_q, q[1])
    sh = np.asarray(Image.fromarray((sh_q * 255).astype(np.uint8)).resize(size, Image.BILINEAR))
    folder_w = project.check_writable(folder)
    folder_w.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgba, "RGBA").save(project.check_writable(cut_p))
    Image.fromarray(np.dstack([np.zeros((H, W, 3), np.uint8), sh]), "RGBA").save(project.check_writable(sh_p))
    if still:
        Image.fromarray(p_lit).save(project.check_writable(st_p))
    y0 = round(bottom / H + START_MARGIN, 4)
    project.check_writable(meta_p).write_text(json.dumps({"y0": y0, "jump": jump_to_dict(j), "plate": plate.id,
                                                          "gain": [round(float(x), 4) for x in g]}), encoding="utf-8")
    return Files(cut_p, sh_p, st_p if still else None, y0)


def shadow_clip(shadow_png: Path, n: int, fps: Fraction, *, use_cache: bool = True) -> Path:
    """The shadow fading in over the `n` frames of the fall, a transparent ProRes 4444 .mov (cached)."""
    from PIL import Image
    from vedit import captions
    fps_tag = f"{fps.numerator}-{fps.denominator}"
    out = shadow_png.with_name(shadow_png.stem + f"_{n}f_{fps_tag}.mov")
    if use_cache and out.exists():
        return out
    sh = Image.open(shadow_png)
    alpha = np.asarray(sh.getchannel("A"), np.float32) / 255
    H, W = alpha.shape
    black = np.zeros((H, W, 3), np.uint8)
    pieces = []
    for a in shadow_frames(alpha, n, H):
        buf = io.BytesIO()
        Image.fromarray(np.dstack([black, (a * 255).astype(np.uint8)]), "RGBA").save(buf, "PNG", compress_level=1)
        pieces.append((1, buf.getvalue()))
    if out.exists():  # use_cache off: make it again (our own file, in cache/)
        project.check_writable(out).unlink()
    return captions.encode_layer(pieces, n, fps, out, what="drop-in shadow")


# ---------------------------------------------------------------- timeline


@dataclass
class DropIn:
    """What the build places at the start of the timeline."""
    jump: Jump
    plate: Plate
    media: MediaInfo  # the clip the landing plays from (original or edit copy)
    plate_media: MediaInfo  # the same clip (a shot of the empty room) or the plate still
    cutout: MediaInfo
    shadow: MediaInfo  # ProRes clip, `fall` frames
    y0: float
    lead: int  # timeline frames of empty room before he appears
    fall: int  # timeline frames of the fall
    landing: int  # timeline frames of the landing (contact .. steady)

    @property
    def frames(self) -> int:
        return self.lead + self.fall + self.landing


def plate_need(n: int, rate: Fraction, fps: Fraction) -> int:
    """Source frames a plate shot needs for `n` timeline frames (one spare)."""
    return int(np.ceil(n * float(rate / fps))) + 1


def plate_in(plate: Plate, n: int) -> int:
    """First source frame of the `n` source frames played of a plate shot: centred on the frame that was checked."""
    return max(plate.frame, min(plate.mid - n // 2, plate.frame + plate.frames - n))


def shot_is_still(m: MediaInfo, first: int, n: int, ref: int) -> bool:
    """Nothing moves in source frames [first, first + n) of `m` (each against frame `ref`, at analysis size):
    the 10 fps samples can miss a hand going by."""
    rate = m.frame_rate or Fraction(30)
    src = motion.low_res_sibling(m) or Path(m.path)
    size = _size_for(m, AN_W)
    frames = decode(src, rate, first, n, size)
    if len(frames) < n:
        return False
    r = grab(src, rate, ref, size)
    limit = 0.002 * size[0] * size[1]
    for f in frames:
        changed = (np.abs(f.astype(np.int16) - r.astype(np.int16)) > DIFF).any(axis=2)
        if _solid(changed).sum() > limit:
            return False
    return True


def frames_for(j: Jump, rate: Fraction, fps: Fraction, seconds: float = FALL) -> tuple[int, int, int]:
    """(lead, fall, landing) in timeline frames."""
    land = j.settle - j.contact
    landing = land if rate == fps else round(Fraction(land) * fps / rate)
    return round(LEAD * fps), max(2, round(seconds * fps)), max(1, landing)


def place(tl, di: DropIn, rec: int = 0) -> int:
    """Put the drop-in on `tl` from frame `rec`: plate + landing on V1, shadow on V2, cutout on V3.
    Returns the frame after it."""
    from vedit.timeline import Clip
    n = di.lead + di.fall
    still = di.plate_media.kind == "image"
    first = 0 if still else plate_in(di.plate, plate_need(n, di.plate_media.frame_rate or tl.fps, tl.fps))
    tl.clips.append(Clip(di.plate_media, "V1", rec, n, src_in=first, name=PLATE,
                         scale=1.0, video_only=True,
                         volume_db=-96.0 if (not still and di.plate_media.audio) else None))
    tl.clips.append(Clip(di.shadow, "V2", rec + di.lead, di.fall, name=SHADOW))
    tl.clips.append(Clip(di.cutout, "V3", rec, n, name=CUTOUT,
                         position_keys=fall_keys(di.lead, di.fall, di.y0 * tl.height)))
    tl.clips.append(Clip(di.media, "V1", rec + n, di.landing, src_in=di.jump.contact, name=LANDING, scale=1.0))
    return rec + di.frames


def prepare(d, plan_drop_in, infos: list[MediaInfo], linked: list[MediaInfo], *, use_cache: bool = True,
            log=print) -> DropIn:
    """The plan's drop-in ready for the build: its files rendered (cached) and probed.

    `d`: the digest; `plan_drop_in`: vedit.plan.PlanDropIn; `infos` / `linked`: the digest sources as originals /
    as the media the timeline plays (originals or edit copies). The cutout, shadow and still come from the original."""
    from vedit.probe import probe
    j = d.jump(plan_drop_in.jump)
    if j is None:
        raise ValueError(f"drop_in: {plan_drop_in.jump} is not a jump of digest {d.hash}")
    plate = j.plate(plan_drop_in.plate)
    m, link = infos[j.source], linked[j.source]
    rate = m.frame_rate or d.frame_rate
    lead, fall, landing = frames_for(j, rate, d.frame_rate, plan_drop_in.seconds)
    need = plate_need(lead + fall, rate, d.frame_rate)
    # a shot too short for the lead and fall, or with something moving in it: a still of its checked frame
    still = (not plate.matches or plate.frames < need
             or not shot_is_still(m, plate_in(plate, need), need, plate.mid))
    files = render_files(m, j, plate, still=still, use_cache=use_cache, log=log)
    shadow = shadow_clip(files.shadow, fall, d.frame_rate, use_cache=use_cache)
    plate_media = probe(files.still, use_cache=False) if files.still else link
    log(f"drop-in {j.id}: {LEAD:g}s of empty room ({plate.id}, {'a still, light matched' if still else 'its shot'}), "
        f"{fall / float(d.frame_rate):.2f}s fall, {landing / float(d.frame_rate):.2f}s landing")
    return DropIn(j, plate, link, plate_media, probe(files.cutout, use_cache=False), probe(shadow, use_cache=False),
                  files.y0, lead, fall, landing)
