"""Silence detection (FFmpeg silencedetect) and keep-range calculation.

Detection results (raw silences in seconds) are cached per file, threshold,
minimum length and audio stream. Padding and min_clip are applied afterwards,
so changing them re-uses the cache.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from fractions import Fraction

from vedit import cache
from vedit.probe import MediaInfo
from vedit.timecode import seconds_to_frame
from vedit.tools import ffmpeg_stderr

# pace -> defaults. threshold in dBFS, times in seconds.
PRESETS = {
    "relaxed": dict(threshold_db=-40.0, min_silence=0.8, padding=0.25, min_clip=0.4),
    "normal": dict(threshold_db=-35.0, min_silence=0.5, padding=0.15, min_clip=0.3),
    "fast": dict(threshold_db=-32.0, min_silence=0.3, padding=0.08, min_clip=0.2),
}


@dataclass(frozen=True)
class SilenceParams:
    threshold_db: float
    min_silence: float
    padding: float
    min_clip: float
    audio_stream: int = 0

    @classmethod
    def from_preset(cls, pace: str = "normal", **overrides) -> SilenceParams:
        values = dict(PRESETS[pace], audio_stream=0)
        values.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**values)


_START = re.compile(r"silence_start:\s*(-?[\d.]+)")
_END = re.compile(r"silence_end:\s*(-?[\d.]+)")


def parse_silencedetect(log: str, duration: float) -> list[tuple[float, float]]:
    """Silence intervals (start, end) in seconds from ffmpeg's log.

    A silence still open at the end of the file ends at `duration`.
    """
    out: list[tuple[float, float]] = []
    start: float | None = None
    for line in log.splitlines():
        if m := _START.search(line):
            start = max(0.0, float(m.group(1)))
        elif (m := _END.search(line)) and start is not None:
            out.append((start, float(m.group(1))))
            start = None
    if start is not None and start < duration:
        out.append((start, duration))
    return out


def detect(info: MediaInfo, params: SilenceParams, use_cache: bool = True) -> list[tuple[float, float]]:
    """Silences in seconds, relative to the first video frame of the source."""
    if not info.audio:
        return []
    if params.audio_stream >= len(info.audio):
        raise ValueError(f"{info.name}: audio stream {params.audio_stream} requested, file has {len(info.audio)}")
    key = f"{info.hash}_a{params.audio_stream}_{params.threshold_db:g}dB_{params.min_silence:g}s"
    if use_cache and (hit := cache.load("silence", key)):
        raw = [tuple(x) for x in hit["silences"]]
    else:
        log = ffmpeg_stderr([
            "-i", info.path, "-map", f"0:a:{params.audio_stream}", "-vn", "-sn", "-dn",
            "-af", f"silencedetect=noise={params.threshold_db}dB:d={params.min_silence}",
            "-f", "null", "-",
        ])
        raw = parse_silencedetect(log, info.video_start + info.duration)
        cache.save("silence", key, {"file": info.name, "params": asdict(params), "silences": raw})
    # silencedetect reports audio timestamps (pts); frame 0 of the video is at video_start.
    return [(s - info.video_start, e - info.video_start) for s, e in raw]


def keep_ranges(
    silences: list[tuple[float, float]], total_frames: int, fps: Fraction, params: SilenceParams
) -> list[tuple[int, int]]:
    """Source frame ranges [in, out) to keep, after removing padded silences.

    Each silence is shrunk by `padding` on both sides (breathing room around
    speech). Kept pieces shorter than `min_clip` are dropped.
    """
    keeps: list[tuple[int, int]] = []
    cursor = 0
    for s, e in sorted(silences):
        if e - s < params.min_silence:
            continue
        cut_in = seconds_to_frame(s + params.padding, fps, "ceil")
        cut_out = seconds_to_frame(e - params.padding, fps, "floor")
        cut_in, cut_out = max(cut_in, 0), min(cut_out, total_frames)
        if cut_out - cut_in < 1:
            continue
        if cut_in > cursor:
            keeps.append((cursor, cut_in))
        cursor = max(cursor, cut_out)
    if cursor < total_frames:
        keeps.append((cursor, total_frames))

    min_frames = seconds_to_frame(params.min_clip, fps)
    return [(a, b) for a, b in keeps if b - a >= max(1, min_frames)]
