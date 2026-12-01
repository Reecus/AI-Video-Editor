"""Frame-rate and time helpers. Times inside vedit are integer frames."""

from __future__ import annotations

from fractions import Fraction

# Common NTSC rates written as decimals in job files.
_NTSC = {"23.976": Fraction(24000, 1001), "23.98": Fraction(24000, 1001),
         "29.97": Fraction(30000, 1001), "59.94": Fraction(60000, 1001),
         "47.952": Fraction(48000, 1001), "119.88": Fraction(120000, 1001)}


def parse_fps(value: str | int | float | Fraction) -> Fraction:
    """'30', 30, '29.97', '30000/1001' -> Fraction."""
    if isinstance(value, Fraction):
        fps = value
    else:
        s = str(value).strip()
        if s in _NTSC:
            fps = _NTSC[s]
        elif "/" in s:
            n, d = s.split("/")
            fps = Fraction(int(n), int(d))
        else:
            fps = Fraction(s).limit_denominator(1001)
    if fps <= 0:
        raise ValueError(f"bad frame rate: {value}")
    return fps


def fps_label(fps: Fraction) -> str:
    return str(fps.numerator) if fps.denominator == 1 else f"{float(fps):.3f}".rstrip("0").rstrip(".")


def seconds_to_frame(seconds: float, fps: Fraction, how: str = "round") -> int:
    """Convert seconds to a frame index. how: round | floor | ceil."""
    x = Fraction(seconds).limit_denominator(1_000_000) * fps
    if how == "floor":
        return int(x // 1)
    if how == "ceil":
        return -int((-x) // 1)
    return int(round(x))


def frames_to_seconds(frames: int, fps: Fraction) -> Fraction:
    return Fraction(frames) / fps


def tc_to_frames(tc: str, fps: Fraction) -> int:
    """'01:00:00:00' (NDF) or '01:00:00;00' (drop frame) -> frame count."""
    drop = ";" in tc
    parts = [int(x) for x in tc.replace(";", ":").split(":")]
    if len(parts) != 4:
        raise ValueError(f"bad timecode: {tc}")
    h, m, s, f = parts
    nominal = round(fps)
    frames = ((h * 60 + m) * 60 + s) * nominal + f
    if drop and fps.denominator == 1001:
        dropped = 2 * (nominal // 30)  # 2 per minute at 29.97, 4 at 59.94
        total_min = h * 60 + m
        frames -= dropped * (total_min - total_min // 10)
    return frames


def frames_to_tc(frames: int, fps: Fraction, start_hours: int = 0) -> str:
    """Timeline frame -> non-drop timecode 'HH:MM:SS:FF', as Resolve shows an NDF timeline.

    start_hours=1 gives Resolve's default timeline start (01:00:00:00).
    """
    nominal = round(fps)
    total = start_hours * 3600 * nominal + frames
    f = total % nominal
    s = total // nominal
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}:{f:02d}"


def fmt_hms(seconds: float) -> str:
    seconds = float(seconds)
    m, s = divmod(seconds, 60)
    h, m = divmod(int(m), 60)
    return f"{h}:{m:02d}:{s:05.2f}" if h else f"{m:d}:{s:05.2f}"
