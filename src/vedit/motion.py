"""Exercise sets from the picture (workout videos): where the repeating movement is, and one rep of it.

Deterministic, no AI (rule 4). The footage is decoded small and grey at SAMPLE_FPS (from the DJI
low-res `.LRF` next to a clip when it matches, else the clip itself) and cached in cache/motion/.

For a wordless stretch of a source (between the spoken parts):
  1. Every WINDOW seconds (step STEP), the main movement of the window is its first principal
     component; how strongly that signal repeats (autocorrelation peak at lags MIN_PERIOD..MAX_PERIOD)
     says whether an exercise is going on there.
  2. Runs of repeating windows (short gaps closed) of at least MIN_SET are the sets. A stretch can hold
     several sets (two exercises without talking in between).
  3. The edges of a set are then moved to where the picture stops looking like the set (the window grid
     alone puts them up to a window off): the set's middle gives its look, the mean frame and its
     EDGE_COMPONENTS main movements; a sample belongs to the set while its frame is explained by them
     (residual <= EDGE_THRESHOLD x the set's own 90th percentile). Hanging still between slow pull-ups
     stays in, walking off or standing elsewhere does not, nor standing still in the start pose for more
     than EDGE_STILL s. Edges move at most EDGE_GROW s out, EDGE_SHRINK s in.
     Scored against hand-marked sets: scripts/score_sets.py (edit_plans/dia95/dia95_sets_truth.json).
  4. A set that holds two exercises done back to back (2-4 s changeover, so the windows never stop repeating)
     is split where the movement changes place or amount: per sample, the height in the picture where things
     move (pull-ups high, push-ups low on the floor) and how much moves (squats much more than pull-ups),
     smoothed; the split point is where the two sides differ most, if they differ by SPLIT_HEIGHT (fraction of
     the frame height) or SPLIT_ENERGY (ratio) and both sides last SPLIT_MIN s; then again on each side.
     Each part gets its own edges (step 3), so the changeover is left out.
  5. In a set, the movement signal (first principal component of the whole set) swings between two
     poses. The pose the set starts in is the rep boundary: the first rep runs from the first time the
     signal is at that pose to the next one (about one period later).

All results are in source frames.
"""

from __future__ import annotations

import subprocess
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path

import numpy as np

from vedit import project
from vedit.probe import MediaInfo
from vedit.tools import find_exe as ffmpeg_path

SAMPLE_FPS = 10
WIDTH = 48  # px of the small grey frames (height follows the picture)
WINDOW = 6.0  # s
STEP = 0.5  # s
MIN_PERIOD = 0.8  # s, fastest rep looked for
MAX_PERIOD = 4.0  # s, slowest rep (a window holds 1.5+ of them)
REPEAT = 0.7  # autocorrelation peak that counts as a repeating movement (sets score 0.9+)
MIN_ENERGY = 1.0  # mean grey-level change per sample: below this nothing moves (a flickering screen)
MIN_SET = 8.0  # s of repeating movement for a set
MIN_WINDOWS = 3  # repeating windows a set needs
CLOSE_GAP = 6.0  # s of not-repeating inside a set that still counts as the same set (a pause, a bad rep)
PAD = 0.15  # s added on each side of the rep
EDGE_COMPONENTS = 4  # main movements that describe a set's look (edge refinement)
EDGE_THRESHOLD = 1.4  # residual / set's 90th-percentile residual still counted as the set (dia95: 1.4 best for rest shown)
EDGE_GROW = 10.0  # s an edge may move outwards
EDGE_SHRINK = 6.0  # s an edge may move inwards
EDGE_SMOOTH = 5  # samples of smoothing of the residual
EDGE_STILL = 3.0  # s of stillness (motion < EDGE_STILL_LEVEL x the set's median) an edge does not grow across
EDGE_STILL_LEVEL = 0.25
SPLIT_HEIGHT = 0.08  # change of the height where things move (fraction of the frame) that splits a set (dia95: 0.42 / 0.67 / 0.47)
SPLIT_ENERGY = 1.6  # change of how much moves (ratio) that splits a set (dia95 pull-ups 2.5 vs squats 6.5)
SPLIT_MIN = 5.0  # s each part of a split set lasts at least
SPLIT_SMOOTH = 2.0  # s of smoothing of the split features
MOTION_VERSION = 1


@dataclass(frozen=True)
class SetInfo:
    a: int  # set start (source frames)
    b: int  # set end
    rep: tuple[int, int]  # the first rep
    period: float  # s per rep
    reps: int  # estimated number of reps
    score: float  # how regular the movement is (0-1)


# ---------------------------------------------------------------- frames


def low_res_sibling(m: MediaInfo) -> Path | None:
    """The DJI `.LRF` proxy next to a clip (same name), when it is as long as the clip."""
    p = Path(m.path)
    for ext in (".LRF", ".lrf"):
        lrf = p.with_suffix(ext)
        if lrf.exists():
            try:
                out = subprocess.run([ffmpeg_path("ffprobe"), "-v", "error", "-show_entries", "format=duration",
                                      "-of", "csv=p=0", str(lrf)], capture_output=True, text=True, check=True).stdout
                if abs(float(out.strip()) - m.duration) < 0.1:
                    return lrf
            except (subprocess.CalledProcessError, ValueError, OSError):
                return None
    return None


def _cache_path(m: MediaInfo) -> Path:
    return project.project_dir("cache") / "motion" / f"{m.hash}_v{MOTION_VERSION}.npz"


def frames(m: MediaInfo, use_cache: bool = True, on_progress=None) -> np.ndarray:
    """Small grey frames of the whole clip at SAMPLE_FPS: uint8 array (n, h, WIDTH)."""
    cp = _cache_path(m)
    if use_cache and cp.exists():
        return np.load(cp)["frames"]
    src = low_res_sibling(m) or Path(m.path)
    w, h = m.width or 16, m.height or 9
    height = max(2, round(WIDTH * h / w / 2) * 2)
    cmd = [ffmpeg_path("ffmpeg"), "-v", "error", "-nostdin", "-i", str(src),
           "-vf", f"fps={SAMPLE_FPS},scale={WIDTH}:{height},format=gray", "-f", "rawvideo", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    size = WIDTH * height
    total = max(1, int(m.duration * SAMPLE_FPS))
    chunks, got = [], 0
    while True:
        buf = proc.stdout.read(size * 200)
        if not buf:
            break
        chunks.append(buf)
        got += len(buf) // size
        if on_progress:
            on_progress(min(1.0, got / total))
    err = proc.stderr.read().decode(errors="replace")
    if proc.wait() != 0:
        raise RuntimeError(f"ffmpeg could not decode {src}: {err.strip()[-400:]}")
    data = b"".join(chunks)
    arr = np.frombuffer(data[: len(data) // size * size], dtype=np.uint8).reshape(-1, height, WIDTH)
    p = project.check_writable(cp)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.stem + ".tmp.npz")
    np.savez_compressed(tmp, frames=arr)
    tmp.replace(p)
    return arr


# ---------------------------------------------------------------- analysis


def main_movement(x: np.ndarray) -> np.ndarray:
    """First principal component of frames (n, h, w) over time: the movement that explains most."""
    flat = x.reshape(len(x), -1).astype(np.float32)
    flat -= flat.mean(axis=0)
    if len(flat) < 3 or not flat.any():
        return np.zeros(len(flat), dtype=np.float32)
    u, s, _ = np.linalg.svd(flat, full_matrices=False)
    return u[:, 0] * s[0]


def repetition(sig: np.ndarray, fps: float = SAMPLE_FPS) -> tuple[float, float]:
    """(peak autocorrelation, period s) of a signal over lags MIN_PERIOD..MAX_PERIOD; (0, 0) if flat."""
    sig = sig - sig.mean()
    var = float((sig * sig).sum())
    lo, hi = int(MIN_PERIOD * fps), min(int(MAX_PERIOD * fps), len(sig) - 2)
    if var <= 1e-9 or hi <= lo:
        return 0.0, 0.0
    ac = np.array([float((sig[:-k] * sig[k:]).sum()) / var for k in range(1, hi + 1)])
    ac_n = ac * len(sig) / (len(sig) - np.arange(1, hi + 1))  # unbiased: long lags are not penalised
    best, lag = 0.0, 0
    for k in range(lo, hi):
        i = k - 1
        if ac_n[i] >= ac_n[i - 1] and ac_n[i] >= ac_n[i + 1] and ac_n[i] > best:
            best, lag = float(ac_n[i]), k  # first strong peak wins ties below
            if best >= 0.75:
                break
    return min(best, 1.0), lag / fps


def _smooth(sig: np.ndarray, n: int) -> np.ndarray:
    if n <= 1 or len(sig) < n:
        return sig
    k = np.ones(n) / n
    return np.convolve(np.pad(sig, (n // 2, n - 1 - n // 2), mode="edge"), k, mode="valid")


def _peaks(sig: np.ndarray, min_dist: int) -> list[int]:
    """Local maxima, at least min_dist apart (higher ones win)."""
    cand = [i for i in range(1, len(sig) - 1) if sig[i] >= sig[i - 1] and sig[i] > sig[i + 1]]
    cand.sort(key=lambda i: -sig[i])
    kept: list[int] = []
    for i in cand:
        if all(abs(i - j) >= min_dist for j in kept):
            kept.append(i)
    return sorted(kept)


def first_rep(sig: np.ndarray, period: float, fps: float = SAMPLE_FPS) -> tuple[int, int]:
    """Sample indices [a, b) of the first rep of a set's movement signal."""
    sig = _smooth(sig, max(1, int(period * fps / 6)))
    p = max(2, round(period * fps))
    start_pose = float(np.median(sig[: max(2, p // 3)]))
    hi, lo = _peaks(sig, int(p * 0.6)), _peaks(-sig, int(p * 0.6))
    # the rep boundaries are the turning points on the side of the starting pose
    mean_hi = float(np.mean(sig[hi])) if hi else np.inf
    mean_lo = float(np.mean(sig[lo])) if lo else -np.inf
    bounds = hi if abs(mean_hi - start_pose) <= abs(mean_lo - start_pose) else lo
    other = lo if bounds is hi else hi
    if not other:
        return 0, min(len(sig), p)
    a = max([b for b in bounds if b < other[0]], default=0)  # last time at the start pose before the 1st swing
    nxt = [b for b in bounds if b > other[0]]
    b = nxt[0] if nxt and 0.5 * p <= nxt[0] - a <= 1.8 * p else a + p
    return a, min(len(sig), b)


def refine_edges(fr: np.ndarray, a: int, b: int, lo: int, hi: int) -> tuple[int, int]:
    """Set [a, b) (samples) with its edges moved to where the picture stops looking like the set, within [lo, hi)."""
    lo, hi = max(lo, a - int(EDGE_GROW * SAMPLE_FPS)), min(hi, len(fr), b + int(EDGE_GROW * SAMPLE_FPS))
    if b - a < 3 or hi - lo < 3:
        return a, b
    q = min(int(WINDOW * SAMPLE_FPS), (b - a) // 4)  # the look comes from the middle: the grid's edges may hold rest
    ca, cb = a + q, b - q
    core = fr[ca:cb].reshape(cb - ca, -1).astype(np.float32)
    mu = core.mean(axis=0)
    _, _, vt = np.linalg.svd(core - mu, full_matrices=False)
    basis = vt[:EDGE_COMPONENTS]

    def residual(i0: int, i1: int) -> np.ndarray:
        x = fr[i0:i1].reshape(i1 - i0, -1).astype(np.float32) - mu
        r = x - (x @ basis.T) @ basis
        return np.sqrt((r * r).mean(axis=1))

    ok = _smooth(residual(lo, hi), EDGE_SMOOTH) <= EDGE_THRESHOLD * float(np.percentile(residual(ca, cb), 90))
    diff = np.abs(np.diff(fr[lo:hi].astype(np.int16), axis=0)).mean(axis=(1, 2))
    move = _smooth(np.concatenate([diff[:1], diff]), EDGE_SMOOTH)
    still = move < EDGE_STILL_LEVEL * float(np.median(move[ca - lo:cb - lo]))
    max_still = int(EDGE_STILL * SAMPLE_FPS)

    def grow(i: int, step: int, end: int) -> int:
        """Move from i by step while the picture is the set's; a still run longer than max_still ends it."""
        last_moving, run = i, 0
        while i != end and ok[i + step]:
            i += step
            run = run + 1 if still[i] else 0
            if run > max_still:
                break
            if not still[i]:
                last_moving = i
        return last_moving

    i, j = a - lo, b - lo - 1
    if ok[i]:
        i = grow(i, -1, 0)
    else:
        lim = min(j, i + int(EDGE_SHRINK * SAMPLE_FPS))
        while i < lim and not ok[i]:
            i += 1
    if ok[j]:
        j = grow(j, 1, len(ok) - 1)
    else:
        lim = max(i, j - int(EDGE_SHRINK * SAMPLE_FPS))
        while j > lim and not ok[j]:
            j -= 1
    return lo + i, lo + j + 1


def _split_features(fr: np.ndarray, a: int, b: int) -> tuple[np.ndarray, np.ndarray]:
    """Per sample of [a, b): height (0 top - 1 bottom) of the centre of the movement, and log of how much moves."""
    x = fr[max(0, a - 1):b].astype(np.int16)
    d = np.abs(np.diff(x, axis=0)).astype(np.float32)
    if a == 0:
        d = np.concatenate([d[:1], d])
    rows = d.mean(axis=2)
    h = rows.shape[1]
    height = (rows * np.arange(h)).sum(axis=1) / np.maximum(rows.sum(axis=1), 1e-6) / h
    n = max(1, int(SPLIT_SMOOTH * SAMPLE_FPS))
    return _smooth(height, n), _smooth(np.log(rows.mean(axis=1) + 0.5), n)


def split_points(fr: np.ndarray, a: int, b: int) -> list[int]:
    """Samples where a set [a, b) changes exercise (empty: one exercise)."""
    m = int(SPLIT_MIN * SAMPLE_FPS)
    if b - a < 2 * m:
        return []
    height, energy_ = _split_features(fr, a, b)
    ch, ce = np.cumsum(height), np.cumsum(energy_)
    n = len(height)
    best, at = 0.0, 0
    for k in range(m, n - m + 1):
        dh = abs(ch[k - 1] / k - (ch[-1] - ch[k - 1]) / (n - k))
        de = abs(ce[k - 1] / k - (ce[-1] - ce[k - 1]) / (n - k))
        score = max(dh / SPLIT_HEIGHT, de / np.log(SPLIT_ENERGY))
        if score > best:
            best, at = score, k
    if best < 1.0:
        return []
    return split_points(fr, a, a + at) + [a + at] + split_points(fr, a + at, b)


def find_sets(fr: np.ndarray, stretch: tuple[int, int], rate: Fraction) -> list[SetInfo]:
    """Exercise sets inside source frames [a, b) of a clip whose small frames are `fr`."""
    to_sample = lambda f: int(float(Fraction(f) / rate) * SAMPLE_FPS)  # noqa: E731
    to_src = lambda i: round(Fraction(i, SAMPLE_FPS) * rate)  # noqa: E731
    i0, i1 = to_sample(stretch[0]), min(len(fr), to_sample(stretch[1]))
    win, step = int(WINDOW * SAMPLE_FPS), int(STEP * SAMPLE_FPS)
    if i1 - i0 < int(MIN_SET * SAMPLE_FPS):
        return []
    on: list[tuple[int, float, float]] = []  # (window start sample, score, period) of repeating windows
    for s in range(i0, max(i0 + 1, i1 - win + 1), step):
        w = fr[s:s + win]
        if len(w) < win or energy(w) < MIN_ENERGY:
            continue
        score, period = repetition(main_movement(w))
        if score >= REPEAT:
            on.append((s, score, period))
    groups: list[list[tuple[int, float, float]]] = []
    for x in on:
        if groups and x[0] - (groups[-1][-1][0] + win) <= CLOSE_GAP * SAMPLE_FPS:
            groups[-1].append(x)
        else:
            groups.append([x])
    out = []
    pad = round(PAD * float(rate))
    parts: list[tuple[int, int, list]] = []
    for g in groups:
        a, b = g[0][0], min(i1, g[-1][0] + win)
        if b - a < MIN_SET * SAMPLE_FPS or len(g) < MIN_WINDOWS:
            continue
        cuts = [a] + split_points(fr, a, b) + [b]
        if len(cuts) == 2:
            parts.append((*refine_edges(fr, a, b, i0, i1), g))
            continue
        for x, y in zip(cuts, cuts[1:]):  # one exercise each: own edges inside the set, own windows
            ra, rb = refine_edges(fr, x, y, a, b)
            parts.append((ra, rb, [w for w in g if x <= w[0] + win // 2 < y] or g))
    for a, b, g in parts:
        if out and to_src(a) < out[-1].b:  # grown into the set before it
            a = to_sample(out[-1].b)
        if b - a < SPLIT_MIN * SAMPLE_FPS / 2:
            continue
        period = float(np.median([p for _, _, p in g]))
        p0, p1 = first_rep(main_movement(fr[a:a + win]), period)
        rep = (max(to_src(a), to_src(a + p0) - pad), min(to_src(b), to_src(a + p1) + pad))
        out.append(SetInfo(to_src(a), min(stretch[1], to_src(b)), rep, round(period, 2),
                           max(1, round((b - a) / SAMPLE_FPS / period)),
                           round(float(np.mean([sc for _, sc, _ in g])), 2)))
    return out


def energy(x: np.ndarray) -> float:
    """Mean grey-level change between consecutive samples."""
    return float(np.abs(np.diff(x.astype(np.int16), axis=0)).mean()) if len(x) > 1 else 0.0


def wordless_stretches(words_frames: list[tuple[int, int]], frames: int, min_len: int, edge: int) -> list[tuple[int, int]]:
    """Gaps between spoken sentences (source frames) of at least `min_len`, `edge` away from speech."""
    out, prev = [], 0
    for a, b in sorted(words_frames) + [(frames, frames)]:
        x, y = (prev + edge if prev else 0), (a - edge if a < frames else frames)
        if y - x >= min_len:
            out.append((x, y))
        prev = max(prev, b)
    return out


def to_dict(s: SetInfo) -> dict:
    return asdict(s)


# ---------------------------------------------------------------- activity (timelapse / build videos)

KF_FPS = 1  # samples per second for activity: keyframes only, fast even on 4K HEVC
KF_SIZE = (48, 28)
KF_VERSION = 1
# Mean grey-level change between samples 1 s apart (calibrated on the Terrario build footage, 2026-12-02):
# a glue curing on a tripod ~0.2, filling soil by hand 3-6, sawing / drilling 8-20, handheld walking 25+.
ACTIVITY_LEVELS = ((1.0, "still"), (6.0, "calm"), (15.0, "busy"), (float("inf"), "very busy / camera moving"))


def _kf_cache_path(m: MediaInfo) -> Path:
    return project.project_dir("cache") / "motion" / f"{m.hash}_kf_v{KF_VERSION}.npz"


def keyframes(m: MediaInfo, use_cache: bool = True) -> np.ndarray:
    """Small grey pictures at KF_FPS from the clip's keyframes only: uint8 (n, h, w), sample i at i/KF_FPS s."""
    cp = _kf_cache_path(m)
    if use_cache and cp.exists():
        return np.load(cp)["frames"]
    w, h = KF_SIZE
    cmd = [ffmpeg_path("ffmpeg"), "-v", "error", "-nostdin", "-skip_frame", "nokey", "-i", str(m.path),
           "-vf", f"fps={KF_FPS},scale={w}:{h},format=gray", "-f", "rawvideo", "-"]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg could not decode {m.path}: {proc.stderr.decode(errors='replace')[-400:]}")
    data = proc.stdout
    arr = np.frombuffer(data[: len(data) // (w * h) * (w * h)], dtype=np.uint8).reshape(-1, h, w)
    p = project.check_writable(cp)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.stem + ".tmp.npz")
    np.savez_compressed(tmp, frames=arr)
    tmp.replace(p)
    return arr


def activity(kf: np.ndarray, a_s: float, b_s: float) -> tuple[float, float]:
    """(motion, change) of seconds [a_s, b_s) of a clip: mean grey change between samples 1 s apart, and
    between the first and the last sample (how much the scene ended up different). (0, 0) if too short."""
    i0, i1 = int(a_s * KF_FPS), min(len(kf), int(np.ceil(b_s * KF_FPS)) + 1)
    x = kf[i0:i1].astype(np.int16)
    if len(x) < 2:
        return 0.0, 0.0
    return float(np.abs(np.diff(x, axis=0)).mean()), float(np.abs(x[-1] - x[0]).mean())


def activity_label(motion: float) -> str:
    return next(name for top, name in ACTIVITY_LEVELS if motion < top)
