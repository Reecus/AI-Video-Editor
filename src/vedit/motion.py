"""Exercise sets from the picture (workout videos): where the repeating movement is, and one rep of it.

Deterministic, no AI (rule 4). The footage is decoded small and grey at SAMPLE_FPS (from the DJI
low-res `.LRF` next to a clip when it matches, else the clip itself) and cached in cache/motion/.

For a wordless stretch of a source (between the spoken parts):
  1. Every WINDOW seconds (step STEP), the main movement of the window is its first principal
     component; how strongly that signal repeats (autocorrelation peak at lags MIN_PERIOD..MAX_PERIOD)
     says whether an exercise is going on there.
  2. Runs of repeating windows (short gaps closed) of at least MIN_SET are the sets. A stretch can hold
     several sets (two exercises without talking in between).
  3. In a set, the movement signal (first principal component of the whole set) swings between two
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
    for g in groups:
        a, b = g[0][0], min(i1, g[-1][0] + win)
        if b - a < MIN_SET * SAMPLE_FPS or len(g) < MIN_WINDOWS:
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
