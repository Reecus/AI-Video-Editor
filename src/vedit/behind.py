"""He passes under a title and stands up in front of it (plan titles[].behind; user, Day 102).

The title is on screen over him; he ducks under it (the top of his body goes below the title's letters) and
comes up in front of it: from that frame on, a cut-out of him plays above the title. Made only when the plan
asks for it (the user decides, and films the gesture); without a pass under, the title stays in front.

How (no work in Resolve):
- the pass under: the person model (u2net, vedit.dropin) on the low-res twin (DJI .LRF) of each V1 clip under
  the title, the top of his body inside the title's columns, mapped onto the timeline through the clip's zoom.
  The switch is the frame he is lowest in, in his first pass fully under the title's box after he was behind it.
- the cut-out (from the switch to the title's end, in a band around the title): BiRefNet on a square crop of the
  original around the band (full detail: on the whole frame the hair edges came out soft and the text near
  his head was wiped out), gated by the person model and by a clean plate of the room (the median of the frames
  where he is elsewhere): equipment right behind him (the pull-up bars), which both models take for him,
  matches the plate and stays out.
- each V1 clip under the title gets a twin on the track above the titles: the same source range, timing and
  zoom keyframes, a transparent ProRes 4444 at the original's size, empty outside the switch .. title end.
  Its colour is the original's (BT.709 both ways), so it cannot be told from the clip below.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import threading
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import numpy as np

from vedit import motion, project
from vedit.probe import MediaInfo
from vedit.tools import ToolError, find_exe

BEHIND_VERSION = 5  # 2: tiny closing in the gate (the bars came back over the letters), band edges feathered;
                   # 3: small enclosed holes filled (dots of the title through his face);
                   # 4: the plate compared with a shift tolerance (the rack he brushed moved: its handle over the 'D')
                   # 5: the plate's window on a fixed grid; cut-out frames cached by source frame
PREFIX = "delante"  # name of the cut-out clips ("delante <V1 clip>"): drawn above the titles
MARGIN = 0.008  # share of the frame height the top of his body must be under the title's letters (and shadow)
BAND = 0.06  # share of the frame height above and below the title's letters where the cut-out is made
SIDE = 0.05  # share of the frame width left and right of them
FEATHER = 0.02  # share of the frame height the cut-out fades over at the band's edges
AN_W = 360  # px width of the frames the pass under is looked for in
TOP_MIN = 0.03  # share of the title's width: a row with fewer person pixels in its columns is not him
PLATE_STEP = 0.25  # s between the frames the clean plate is made from
PLATE_SPAN = 15.0  # s of source before and after the title's clips they come from
PLATE_GRID = 5.0  # s: the plate's window starts and ends on this grid (a small trim keeps the same plate)
PLATE_MIN = 3  # frames a pixel must be clear of him in for the plate to know it
COVER = 0.15  # person-model value from which a pixel may be him (plate frames)
DIFF = 20  # grey / colour levels: the frame differs from the plate there
CLOSE = 0.0015  # share of the height: holes in the differing area up to about this wide are closed
HOLE = 0.002  # share of the frame: enclosed holes in the gate up to this big are filled
SHIFT = 0.0013  # share of the height: a pixel matching the plate this close by is the room (1 px at 1/Q of 3072)
Q = 4  # the gates are made at 1/Q of the size
CHUNK = 6  # full-size frames decoded at a time


# ---------------------------------------------------------------- geometry


def title_box(t, width: int, height: int) -> tuple[float, float, float, float]:
    """(x0, y0, x1, y1) of the title's letters on the timeline (px), as the preview draws them: centred, the
    centre `t.y` of the height below the frame centre."""
    from PIL import Image, ImageDraw, ImageFont

    from vedit.preview import title_font
    font = ImageFont.truetype(str(title_font(t)), max(1, round(t.size)))
    x0, y0, x1, y1 = ImageDraw.Draw(Image.new("L", (8, 8))).multiline_textbbox((0, 0), t.text, font=font,
                                                                              align="center")
    w, h = x1 - x0, y1 - y0
    cx, cy = width / 2, height / 2 + t.y * height
    return cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2


def scale_of(c, off: float) -> float:
    """The clip's zoom `off` timeline frames into it (keyframes: linear, held before the first / after the last)."""
    if not c.scale_keys:
        return c.scale or 1.0
    keys = sorted(c.scale_keys)
    if off <= keys[0][0]:
        return keys[0][1]
    for (a, va), (b, vb) in zip(keys, keys[1:]):
        if a <= off < b:
            return va + (vb - va) * (off - a) / (b - a)
    return keys[-1][1]


def _size(c, width: int, height: int, off: float) -> tuple[float, float]:
    """The clip's picture size on the timeline at `off` (px): fit x frame_scale x zoom."""
    mw, mh = c.media.width or width, c.media.height or height
    s = min(width / mw, height / mh) * (c.frame_scale or 1.0) * scale_of(c, off)
    return mw * s, mh * s


def to_timeline(c, off: float, un: float, vn: float, width: int, height: int) -> tuple[float, float]:
    """A point of the clip's picture (shares of its width / height) on the timeline (px), `off` frames into it."""
    pw, ph = _size(c, width, height, off)
    px, py = c.position
    return width / 2 + (un - 0.5) * pw + px, height / 2 + (vn - 0.5) * ph - py


def to_picture(c, off: float, x: float, y: float, width: int, height: int) -> tuple[float, float]:
    """A timeline point (px) in the clip's picture (shares of its width / height), `off` frames into it."""
    pw, ph = _size(c, width, height, off)
    px, py = c.position
    return 0.5 + (x - width / 2 - px) / pw, 0.5 + (y - height / 2 + py) / ph


def band_of(c, off: float, box: tuple[float, float, float, float], width: int, height: int
            ) -> tuple[float, float, float, float]:
    """The band the cut-out is made in (the title's letters with BAND / SIDE around them), in the clip's picture
    (shares, clamped to it), `off` frames into the clip."""
    x0, y0, x1, y1 = box
    u0, v0 = to_picture(c, off, x0 - SIDE * width, y0 - BAND * height, width, height)
    u1, v1 = to_picture(c, off, x1 + SIDE * width, y1 + BAND * height, width, height)
    return max(0.0, u0), max(0.0, v0), min(1.0, u1), min(1.0, v1)


# ---------------------------------------------------------------- the pass under


def find_switch(tops: list[float | None], bottom: float, margin: float) -> int | None:
    """Index of the frame he is lowest in, in his first pass fully under the title (the top of his body more than
    `margin` px below its bottom `bottom`), after he was behind it (his body up to or above that bottom).
    `tops`: the top of his body on the timeline (px, None = nobody). None: no pass under."""
    behind = False
    n = len(tops)
    for i, t in enumerate(tops):
        if t is None:
            continue
        if t <= bottom:
            behind = True
        elif behind and t > bottom + margin:
            j = i
            while j < n and tops[j] is not None and tops[j] > bottom + margin:
                j += 1
            return max(range(i, j), key=lambda k: tops[k])
    return None


def body_top(person: np.ndarray, cols: tuple[int, int], min_px: int) -> int | None:
    """First row of `person` (bool) with at least `min_px` pixels in columns [a, b), or None."""
    a, b = cols
    rows = np.nonzero(person[:, a:b].sum(axis=1) >= min_px)[0]
    return int(rows[0]) if len(rows) else None


def _decode(path: str | Path, rate: Fraction, first: int, n: int, size: tuple[int, int], pix: str = "rgb24",
            step: int = 1) -> np.ndarray:
    """`n` frames from source frame `first` (every `step`-th), RGB (k, h, w, 3) uint8 or uint16 (rgb48le)."""
    w, h = size
    t = max(0.0, (first - 0.25) / float(rate))
    vf = (f"select='not(mod(n\\,{step}))'," if step > 1 else "") + f"scale={w}:{h}:flags=area"
    cmd = [find_exe("ffmpeg"), "-v", "error", "-nostdin", "-ss", f"{t:.6f}", "-i", str(path)]
    cmd += (["-t", f"{n / float(rate):.6f}"] if step > 1 else ["-frames:v", str(n)])
    cmd += ["-vf", vf, "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", pix, "-"]
    out = subprocess.run(cmd, capture_output=True)
    if out.returncode != 0:
        raise ToolError(f"ffmpeg could not decode {path}: {out.stderr.decode(errors='replace')[-300:]}")
    dt, ch = (np.uint16, 2) if pix == "rgb48le" else (np.uint8, 1)
    k = len(out.stdout) // (w * h * 3 * ch)
    return np.frombuffer(out.stdout[:k * w * h * 3 * ch], dt).reshape(k, h, w, 3)


def tops_on_timeline(c, offs: range, box, width: int, height: int, person=None) -> list[float | None]:
    """The top of his body inside the title's columns (timeline px, None = not found) at these offsets of
    V1 clip `c` (speed 1, at the timeline's rate), from its low-res twin when there is one."""
    from vedit import dropin
    person = person or dropin.person_mask
    m = c.media
    rate = m.frame_rate or Fraction(30)
    src = motion.low_res_sibling(m) or Path(m.path)
    mw, mh = m.width or width, m.height or height
    size = (AN_W, max(2, round(AN_W * mh / mw / 2) * 2))
    frames = _decode(src, rate, c.src_in + offs.start, len(offs), size)
    x0, _, x1, _ = box
    out: list[float | None] = []
    for k, off in enumerate(offs):
        if k >= len(frames):
            out.append(None)
            continue
        pm = person(frames[k]) > 0.5
        u0, _ = to_picture(c, off, x0, 0, width, height)
        u1, _ = to_picture(c, off, x1, 0, width, height)
        a, b = max(0, int(u0 * size[0])), min(size[0], int(np.ceil(u1 * size[0])))
        top = body_top(pm, (a, b), max(2, round(TOP_MIN * (b - a)))) if b > a else None
        out.append(None if top is None else to_timeline(c, off, 0.5, top / size[1], width, height)[1])
    return out


# ---------------------------------------------------------------- the cut-out


def _box(a: np.ndarray, r: int) -> np.ndarray:
    from vedit.dropin import _box as box
    return box(a.astype(np.float32), max(1, r))


def dilate(mask: np.ndarray, r: int) -> np.ndarray:
    return _box(mask, r) > 1e-3


def erode(mask: np.ndarray, r: int) -> np.ndarray:
    return ~dilate(~mask, r)


def clean_plate(frames: np.ndarray, people: list[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """(plate RGB uint8, reliable bool) from frames of the room and the person model on each: per pixel, the
    median of the frames he is clear of (with a margin); `reliable` where at least PLATE_MIN of them are."""
    n, h, w, _ = frames.shape
    r = max(1, round(0.015 * h))
    clear = np.stack([~dilate(p > COVER, r) for p in people])
    reliable = clear.sum(axis=0) >= PLATE_MIN
    plate = np.zeros((h, w, 3), np.uint8)
    with np.errstate(all="ignore"):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)  # all-NaN pixels: not reliable anyway
            for ch in range(3):
                v = np.where(clear, frames[..., ch].astype(np.float32), np.nan)
                med = np.nanmedian(v, axis=0)
                plate[..., ch] = np.where(reliable, np.nan_to_num(med), 0).astype(np.uint8)
    return plate, reliable


def gate(fq: np.ndarray, pm: np.ndarray, plate: np.ndarray | None, reliable: np.ndarray | None) -> np.ndarray:
    """Where the cut-out may keep the matte (float 0-1, at the small size of `fq`): near the person model's body,
    and, where the clean plate knows the room, only where the frame differs from it (the bars he stands in front
    of are in the plate; his hair over the wall is not)."""
    h = fq.shape[0]
    body = pm > 0.5
    keep = dilate(body, round(0.01 * h))
    if plate is not None and reliable is not None and reliable.any():
        from vedit import dropin
        where = reliable & ~dilate(body, round(0.02 * h))
        lit = plate
        if where.mean() > 0.05:
            lit = np.clip(plate.astype(np.float32) * dropin.light_map(fq, plate, where), 0, 255).astype(np.uint8)
        f = np.stack([_box(fq[..., ch], 1) for ch in range(3)], axis=2)
        p = np.stack([_box(lit[..., ch], 1) for ch in range(3)], axis=2)
        differs = shifted_diff(f, p, round(SHIFT * h)) > DIFF
        # only tiny holes in him closed: a wider closing filled the bars next to his head when his shadow on the
        # wall around them differed from the plate (Day 102: the pull-up bar handle came back over the 'D')
        differs = erode(dilate(differs, round(CLOSE * h)), round(CLOSE * h))
        differs = dilate(differs, round(0.002 * h))
        keep &= differs | ~reliable
        keep |= small_holes(keep, HOLE)
    return _box(keep, 1)


def shifted_diff(f: np.ndarray, p: np.ndarray, r: int) -> np.ndarray:
    """Per pixel, the smallest largest-channel difference between `f` and `p` moved by up to `r` pixels (inside a
    circle): equipment he brushes moves a little (Day 102: the rack's handle beside his head differed from the plate
    only along its edges and was cut out with him, over the 'D'); r 0 = the plain difference."""
    f = f.astype(np.float32)
    p = p.astype(np.float32)
    if r <= 0:
        return np.abs(f - p).max(axis=2)
    h, w = f.shape[:2]
    pp = np.pad(p, ((r, r), (r, r), (0, 0)), mode="edge")
    best = np.full((h, w), np.inf, np.float32)
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            if dx * dx + dy * dy <= r * r:
                best = np.minimum(best, np.abs(f - pp[r + dy:r + dy + h, r + dx:r + dx + w]).max(axis=2))
    return best


def small_holes(mask: np.ndarray, share: float) -> np.ndarray:
    """The holes of `mask` that it encloses on every side and that are at most `share` of the frame: spots of his
    face the colour of the wall behind it (Day 102: white dots of the title through his cheeks). A gap open to the
    room (the bars next to his head) is not a hole."""
    from scipy import ndimage
    holes = ndimage.binary_fill_holes(mask) & ~mask
    if not holes.any():
        return holes
    lab, n = ndimage.label(holes)
    sizes = np.bincount(lab.ravel())[1:]
    return np.isin(lab, 1 + np.nonzero(sizes <= share * mask.size)[0])


def crop_square(band: tuple[float, float, float, float], w: int, h: int) -> tuple[int, int, int]:
    """(x0, y0, side) of the square the matte model sees: the band and some of him around it, inside the frame."""
    u0, v0, u1, v1 = band
    bw, bh = (u1 - u0) * w, (v1 - v0) * h
    side = int(min(min(w, h), max(512, 1.05 * max(bw, bh))))
    cx, cy = (u0 + u1) / 2 * w, (v0 + v1) / 2 * h
    x0 = int(min(max(0, cx - side / 2), w - side))
    y0 = int(min(max(0, cy - side / 2), h - side))
    return x0, y0, side


def frame_alpha(rgb: np.ndarray, band: tuple[float, float, float, float], plate, reliable, person=None,
                matte=None) -> np.ndarray | None:
    """His cut-out's alpha (float 0-1, frame size) inside `band` (shares of the frame), None when he is not in it."""
    from PIL import Image

    from vedit import dropin
    person, matte = person or dropin.person_mask, matte or dropin.matte
    h, w = rgb.shape[:2]
    qs = (max(2, w // Q), max(2, h // Q))
    fq = np.asarray(Image.fromarray(rgb).resize(qs, Image.BILINEAR))
    pm = person(fq)
    u0, v0, u1, v1 = band
    sub = pm[int(v0 * qs[1]):int(np.ceil(v1 * qs[1])), int(u0 * qs[0]):int(np.ceil(u1 * qs[0]))]
    if not (sub > 0.5).any():
        return None
    keep = gate(fq, pm, plate, reliable)
    keep_full = np.asarray(Image.fromarray((keep * 255).astype(np.uint8)).resize((w, h), Image.BILINEAR),
                           np.float32) / 255
    x0, y0, side = crop_square(band, w, h)
    alpha = np.zeros((h, w), np.float32)
    alpha[y0:y0 + side, x0:x0 + side] = matte(rgb[y0:y0 + side, x0:x0 + side])
    alpha *= keep_full
    return alpha * band_ramp(band, w, h)


def band_ramp(band: tuple[float, float, float, float], w: int, h: int) -> np.ndarray:
    """1 inside the band, 0 outside, fading over FEATHER of the height at its edges inside the frame: a hard edge
    showed as a faint line in the preview, whose clip below went through one more encode."""
    u0, v0, u1, v1 = band
    f = max(1.0, FEATHER * h)

    def ramp(n: int, lo: float, hi: float) -> np.ndarray:
        x = np.arange(n, dtype=np.float32) + 0.5
        a = np.ones(n, np.float32) if lo <= 0 else np.clip((x - lo * n) / f, 0, 1)
        b = np.ones(n, np.float32) if hi >= 1 else np.clip((hi * n - x) / f, 0, 1)
        return a * b

    return ramp(h, v0, v1)[:, None] * ramp(w, u0, u1)[None, :]


# ---------------------------------------------------------------- the twin clips


def _key(m: MediaInfo, c, on: tuple[int, int], box, size: tuple[int, int]) -> str:
    blob = json.dumps([BEHIND_VERSION, m.hash, c.src_in, c.duration, list(on), [round(x, 1) for x in box], size,
                       c.scale, [list(k) for k in c.scale_keys], c.frame_scale, list(c.position)])
    return hashlib.sha1(blob.encode()).hexdigest()[:12]


def plate_window(m: MediaInfo, first: int, last: int) -> tuple[int, int, int]:
    """(a, b, step): the source frames [a, b) every `step` the clean plate around [first, last) is made from. The
    window is snapped to a fixed grid, so trimming the title's clip by a few frames gives the same plate (and the
    cut-out frames already made stay valid)."""
    rate = float(m.frame_rate or Fraction(30))
    step = max(1, round(PLATE_STEP * rate))
    grid = step * max(1, round(PLATE_GRID / PLATE_STEP))
    a = max(0, (first - round(PLATE_SPAN * rate)) // grid * grid)
    b = -(-(last + round(PLATE_SPAN * rate)) // grid) * grid
    return a, min(m.frames, b) if m.frames else b, step


def plate_for(m: MediaInfo, first: int, last: int, person=None, log=print) -> tuple[np.ndarray, np.ndarray]:
    """The clean plate of the room at 1/Q size from source frames around [first, last) of the original `m`."""
    from vedit import dropin
    person = person or dropin.person_mask
    rate = m.frame_rate or Fraction(30)
    a, b, step = plate_window(m, first, last)
    w, h = m.width or 1080, m.height or 1920
    size = (max(2, w // Q), max(2, h // Q))
    frames = _decode(m.path, rate, a, b - a, size, step=step)
    log(f"  clean plate of the room from {len(frames)} frames ({float(a / rate):.1f}-{float(b / rate):.1f}s) ...")
    plate, reliable = clean_plate(frames, [person(f) for f in frames])
    return plate, reliable


class Plate:
    """The clean plate of the room for the title's clips in original `m`, made (or read from cache/behind/) the
    first time it is needed; `key` names it without making it (the cut-out frames made with it are cached under
    it)."""

    def __init__(self, m: MediaInfo, first: int, last: int, log=print):
        self.m, self.first, self.last, self.log = m, first, last, log
        a, b, step = plate_window(m, first, last)
        blob = json.dumps([BEHIND_VERSION, m.hash, a, b, step, Q, COVER, PLATE_MIN])
        self.key = hashlib.sha1(blob.encode()).hexdigest()[:12]
        self._value: tuple[np.ndarray, np.ndarray] | None = None

    def __call__(self) -> tuple[np.ndarray, np.ndarray]:
        if self._value is None:
            path = project.project_dir("cache") / "behind" / self.m.hash / f"plate_{self.key}.npz"
            if path.exists():
                z = np.load(path)
                self._value = (z["plate"], z["reliable"])
            else:
                self._value = plate_for(self.m, self.first, self.last, log=self.log)
                path = project.check_writable(path)
                path.parent.mkdir(parents=True, exist_ok=True)
                np.savez_compressed(path, plate=self._value[0], reliable=self._value[1])
        return self._value


def _alpha_path(m: MediaInfo, plate_key: str, frame: int, band) -> Path:
    """Where the cut-out alpha of source frame `frame` of `m` inside `band` (made with plate `plate_key`) is kept."""
    b = "_".join(f"{x:.4f}" for x in band)
    name = hashlib.sha1(f"{frame}|{b}".encode()).hexdigest()[:10]
    return (project.project_dir("cache") / "behind" / m.hash / f"alpha_v{BEHIND_VERSION}_{plate_key}"
            / f"{frame:07d}_{name}.npz")


def _save_alpha(path: Path, a16: np.ndarray | None) -> None:
    path = project.check_writable(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.stem + ".partial.npz")
    if a16 is None or not a16.any():
        np.savez_compressed(tmp, none=np.zeros(0, np.uint8))
    else:
        ys, xs = np.nonzero(a16.any(axis=1))[0], np.nonzero(a16.any(axis=0))[0]
        y0, y1, x0, x1 = ys[0], ys[-1] + 1, xs[0], xs[-1] + 1
        np.savez_compressed(tmp, a=a16[y0:y1, x0:x1], at=np.array([y0, x0, *a16.shape]))
    tmp.replace(path)


def _load_alpha(path: Path) -> np.ndarray | None:
    z = np.load(path)
    if "none" in z:
        return None
    y0, x0, h, w = (int(v) for v in z["at"])
    a16 = np.zeros((h, w), np.uint16)
    a = z["a"]
    a16[y0:y0 + a.shape[0], x0:x0 + a.shape[1]] = a
    return a16


def render_twin(m: MediaInfo, c, on: tuple[int, int], box, size: tuple[int, int], plate, *,
                person=None, matte=None, use_cache: bool = True, log=print) -> Path:
    """The twin of V1 clip `c` (its original `m`): c.duration frames at m's size, him cut out at clip offsets
    [on[0], on[1]) inside the band around the title (`box`, timeline px), transparent elsewhere. Cached.
    `plate`: (plate, reliable) of the room (clean_plate), or a function giving it (called only when a frame is
    made); a Plate also keeps each frame's cut-out in cache/behind/, by source frame: a trim of the clip, which
    makes a new twin, only cuts out the frames not made before."""
    rate = m.frame_rate or Fraction(30)
    w, h = m.width, m.height
    out = project.project_dir("cache") / "behind" / m.hash / f"{_key(m, c, on, box, size)}_v{BEHIND_VERSION}.mov"
    if use_cache and out.exists():
        return out
    out = project.check_writable(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)  # use_cache off: made again (ours, in cache/)
    partial = project.check_writable(out.with_name(out.stem + ".partial.mov"))
    partial.unlink(missing_ok=True)
    plate_key = getattr(plate, "key", None)
    made: list[tuple] = []

    def room() -> tuple:
        if not made:
            made.append(plate() if callable(plate) else plate)
        return made[0]

    fps = f"{rate.numerator}/{rate.denominator}"
    cmd = [find_exe("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgba64le", "-s", f"{w}x{h}", "-framerate", fps, "-i", "-",
           "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuva444p10le",
           "-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "-vendor", "apl0",
           "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
           "-an", "-f", "mov", str(partial)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    err: list[bytes] = []
    th = threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True)
    th.start()
    empty = bytes(w * h * 8)
    done = 0
    try:
        for off in range(0, on[0]):
            proc.stdin.write(empty)
        off = on[0]
        while off < on[1]:
            k = min(CHUNK, on[1] - off)
            frames = _decode(m.path, rate, c.src_in + off, k, (w, h), pix="rgb48le")
            for i in range(k):
                if i >= len(frames):
                    proc.stdin.write(empty)
                    continue
                rgb16 = frames[i].copy()
                band = band_of(c, off + i, box, *size)
                kept = _alpha_path(m, plate_key, c.src_in + off + i, band) if plate_key else None
                if kept is not None and use_cache and kept.exists():
                    a16 = _load_alpha(kept)
                else:
                    rgb8 = (rgb16 >> 8).astype(np.uint8)
                    alpha = frame_alpha(rgb8, band, *room(), person, matte)
                    a16 = None if alpha is None else (np.clip(alpha, 0, 1) * 65535).astype(np.uint16)
                    if kept is not None:
                        _save_alpha(kept, a16)
                if a16 is None or not a16.any():
                    proc.stdin.write(empty)
                    continue
                rgb16[a16 == 0] = 0  # black where he is not: smaller file
                proc.stdin.write(np.dstack([rgb16, a16]).tobytes())
            off += k
            done += k
            log(f"\r  cut-out {done}/{on[1] - on[0]} frames", end="", flush=True)
        for off in range(on[1], c.duration):
            proc.stdin.write(empty)
        proc.stdin.close()
        proc.wait()
    except BaseException:
        proc.kill()
        proc.wait()
        partial.unlink(missing_ok=True)
        raise
    th.join(timeout=5)
    log("")
    if proc.returncode != 0:
        partial.unlink(missing_ok=True)
        raise ToolError(f"ffmpeg failed rendering the cut-out:\n{b''.join(err).decode('utf-8', 'replace')[-2000:]}")
    partial.replace(out)
    return out


def twin_clip(c, media: MediaInfo, track: str):
    """The twin of V1 clip `c` on `track`: same place, length and transform; picture only."""
    from vedit.timeline import Clip
    return Clip(media, track, c.rec_in, c.duration, src_in=0, name=f"{PREFIX} {c.name}", scale=c.scale,
                scale_keys=list(c.scale_keys), frame_scale=c.frame_scale, position=c.position, video_only=True)


@dataclass
class Pass:
    """What the build does for one title: the switch frame (timeline) and the V1 clips that get a twin."""
    title: str
    box: tuple[float, float, float, float]
    switch: int | None  # timeline frame he is in front from; None: no pass under
    lowest: float | None  # the lowest top of his body seen (timeline px)
    clips: list  # (V1 clip, (on_a, on_b) clip offsets)


def find_pass(tl, t, person=None, log=print) -> Pass:
    """Find the pass under title `t` on timeline `tl` (V1 clips under it at speed 1, the timeline's rate)."""
    W, H = tl.width, tl.height
    box = title_box(t, W, H)
    bottom = box[3]
    tops: list[float | None] = []
    frames: list[int] = []
    for c in tl.track("V1"):
        a, b = max(t.rec_in, c.rec_in), min(t.rec_out, c.rec_out)
        if a >= b or c.media.kind != "video":
            continue
        if c.speed != 1.0 or (c.media.frame_rate and c.media.frame_rate != tl.fps):
            log(f"  ! {c.name}: plays at another speed or rate, not looked at")
            continue
        tops += tops_on_timeline(c, range(a - c.rec_in, b - c.rec_in), box, W, H, person)
        frames += list(range(a, b))
    i = find_switch(tops, bottom, MARGIN * H)
    seen = [x for x in tops if x is not None]
    lowest = max(seen) if seen else None
    if i is None:
        return Pass(t.name or t.text, box, None, lowest, [])
    switch = frames[i]
    clips = []
    for c in tl.track("V1"):
        a, b = max(switch, c.rec_in), min(t.rec_out, c.rec_out)
        if a < b and c.media.kind == "video":
            clips.append((c, (a - c.rec_in, b - c.rec_in)))
    return Pass(t.name or t.text, box, switch, lowest, clips)
