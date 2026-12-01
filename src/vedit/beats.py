"""Beat detection on a music track (librosa), cached per file.

librosa's beat tracker finds the beats but its times jitter by about one
analysis hop, it often misses the first beats, and its tempo is slightly off.
Most edit music has a steady tempo, so the detected beats are fitted with a
constant-tempo grid (least squares over beat index), which is then extended
over the whole track. If the fit is poor (rubato, tempo changes) the detected
beats are kept as they are and `steady` is False.

Bars: librosa has no downbeat tracker. The bar start is estimated by assuming
4/4 and picking the beat phase (0-3) with the strongest onsets. Treat
`downbeats` as an estimate.

Audio is decoded with FFmpeg (mono, 22.05 kHz), like the rest of vedit.
"""

from __future__ import annotations

import subprocess
from dataclasses import asdict, dataclass, field

from vedit import cache
from vedit.probe import MediaInfo
from vedit.tools import ToolError, find_exe

BEATS_VERSION = 1
SR = 22050
HOP = 256  # ~11.6 ms onset resolution
BEATS_PER_BAR = 4


@dataclass
class BeatGrid:
    file: str
    duration: float  # s
    tempo: float  # BPM
    beats: list[float] = field(default_factory=list)  # s from the start of the file
    downbeats: list[float] = field(default_factory=list)  # estimated bar starts (4/4)
    steady: bool = True  # beats are a fitted constant-tempo grid
    bar_phase: int = 0  # which beat of the detected ones starts a bar
    bar_confidence: float = 0.0  # strongest phase / mean of the others (1 = no accent)

    @property
    def period(self) -> float:
        return 60.0 / self.tempo if self.tempo else 0.0


def _decode(info: MediaInfo):
    import numpy as np

    cmd = [find_exe("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error",
           "-i", info.path, "-map", "0:a:0", "-vn", "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        raise ToolError(f"ffmpeg could not decode {info.name}:\n{r.stderr.decode('utf-8', 'replace')[-2000:]}")
    return np.frombuffer(r.stdout, dtype=np.float32)


def fit_grid(beats: list[float], duration: float) -> tuple[list[float], float, bool]:
    """Constant-tempo grid through detected beats -> (grid over the whole track, period, steady)."""
    import numpy as np

    if len(beats) < 4:
        return list(beats), 0.0, False
    b = np.asarray(beats, dtype=float)
    diffs = np.diff(b)
    period = float(np.median(diffs))
    # Beat numbers counted gap by gap (a gap of ~2 periods = a skipped beat). Not (b - b0) / period:
    # the median is quantised to the analysis hop and would drift by half a beat on long tracks.
    k = np.concatenate([[0], np.cumsum(np.maximum(1, np.round(diffs / period)))])
    slope, icept = np.polyfit(k, b, 1)
    resid = b - (icept + slope * k)
    # beats that do not sit on one grid (tempo drift, skipped/doubled beats in a free tempo)
    steady = float(np.std(resid)) < 0.02 and float(np.max(np.abs(resid))) < 0.07
    if not steady:
        return [round(float(x), 4) for x in b], period, False
    first = icept - slope * np.floor((icept + 0.03) / slope)  # earliest grid beat >= -30 ms (a hit at 0)
    n = int(np.floor((duration - first) / slope)) + 1
    grid = [round(max(0.0, float(first + slope * i)), 4) for i in range(max(n, 0))]
    return grid, float(slope), True


def align_to_attacks(grid: list[float], attacks: list[float], steady: bool, window: float = 0.07) -> list[float]:
    """Move beats onto the start of the sound.

    The beat tracker marks the onset-strength peak, ~20 ms after a hit starts;
    backtracked onsets mark the attack itself. A steady grid is shifted as a
    whole by the median offset (only if a quarter of the beats have an attack
    nearby); otherwise each beat snaps to its own nearby attack.
    """
    import bisect

    def nearest(t: float) -> float | None:
        i = bisect.bisect_left(attacks, t)
        best = min((attacks[j] for j in (i - 1, i) if 0 <= j < len(attacks)), key=lambda a: abs(a - t), default=None)
        return best if best is not None and abs(best - t) <= window else None

    if not attacks or not grid:
        return grid
    if steady:
        offs = sorted(a - t for t in grid if (a := nearest(t)) is not None)
        if len(offs) < max(2, len(grid) // 4):
            return grid
        shift = offs[len(offs) // 2]
        return [round(max(0.0, t + shift), 4) for t in grid if t + shift > -window]  # a hit at 0 stays
    return [round(a if (a := nearest(t)) is not None else t, 4) for t in grid]


def analyse(info: MediaInfo, use_cache: bool = True) -> BeatGrid:
    """Beat grid of a music file (cached by content hash)."""
    key = f"{info.hash}_v{BEATS_VERSION}"
    if use_cache and (hit := cache.load("beats", key)):
        hit.pop("_v", None)
        hit["file"] = info.path
        return BeatGrid(**hit)
    if not info.audio:
        raise ValueError(f"{info.name}: no audio stream, cannot detect beats")
    try:
        import librosa
        import numpy as np
    except ImportError as e:
        raise ToolError("librosa is not installed: python -m pip install -e .[music]") from e

    y = _decode(info)
    duration = len(y) / SR
    onset = librosa.onset.onset_strength(y=y, sr=SR, hop_length=HOP)
    _, frames = librosa.beat.beat_track(onset_envelope=onset, sr=SR, hop_length=HOP)
    detected = librosa.frames_to_time(frames, sr=SR, hop_length=HOP).tolist()
    grid, period, steady = fit_grid(detected, duration)
    tempo = 60.0 / period if period else 0.0
    attacks = librosa.onset.onset_detect(onset_envelope=onset, sr=SR, hop_length=HOP, backtrack=True, units="time")
    grid = align_to_attacks(grid, attacks.tolist(), steady)

    # Bar phase: onset strength at each grid beat (best of +-2 hops), strongest of 4 phases.
    phase, conf = 0, 1.0
    if len(grid) >= 2 * BEATS_PER_BAR:
        idx = librosa.time_to_frames(np.asarray(grid), sr=SR, hop_length=HOP)
        strength = np.array([onset[max(0, i - 2):i + 3].max() if i < len(onset) else 0.0 for i in idx])
        means = [float(strength[p::BEATS_PER_BAR].mean()) for p in range(BEATS_PER_BAR)]
        phase = int(np.argmax(means))
        others = [m for p, m in enumerate(means) if p != phase]
        conf = round(means[phase] / max(sum(others) / len(others), 1e-9), 2)

    g = BeatGrid(info.path, round(duration, 3), round(tempo, 2), grid, grid[phase::BEATS_PER_BAR],
                 steady, phase, conf)
    data = asdict(g)
    cache.save("beats", key, {"_v": BEATS_VERSION, **data})
    return g
