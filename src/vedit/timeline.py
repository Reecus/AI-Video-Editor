"""Internal timeline model. Exporters turn it into FCPXML (and later SRT, previews...).

All times are integer frames:
  - rec_in / duration: timeline frames (timeline fps)
  - src_in: source frames (the media's own fps), counted from the first
    frame of the file (embedded timecode is handled by the exporter)

Tracks: "V1" is the main (spine) track; its clips carry their own audio (A1).
"V2", "V3"... are upper video tracks; "A2", "A3"... extra audio tracks.
"V0" is a video track *below* V1 (blurred backgrounds, vedit.reframe).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction

from vedit.probe import MediaInfo


@dataclass
class Clip:
    media: MediaInfo
    track: str
    rec_in: int
    duration: int
    src_in: int = 0
    name: str = ""
    scale: float | None = None  # fixed punch-in, e.g. 1.15
    scale_keys: list[tuple[int, float]] = field(default_factory=list)  # (timeline frame offset in clip, scale)
    volume_db: float | None = None
    volume_keys: list[tuple[int, float]] = field(default_factory=list)  # (timeline frame offset in clip, dB)
    role: str | None = None  # FCPXML audio role for audio-only clips (music, effects)
    # Reframing (vedit.reframe): scale on top of Resolve's fit-to-frame that fills the frame,
    # and the offset (timeline pixels, +x right, +y up) that keeps the subject in it.
    # Zoom scales multiply with frame_scale in the exporter.
    frame_scale: float | None = None
    position: tuple[float, float] = (0.0, 0.0)
    video_only: bool = False  # picture only (a background copy of the clip above): sound off
    # FCPXML <filter-video> effects: (effect uid, name, [(param name, value)]). Experimental:
    # which effects free Resolve maps on import is being tested (resolve_notes §17).
    filters: list[tuple[str, str, list[tuple[str, str]]]] = field(default_factory=list)

    @property
    def rec_out(self) -> int:
        return self.rec_in + self.duration

    def src_frames(self, tl_fps: Fraction) -> int:
        """Duration in source frames (differs from `duration` when frame rates differ)."""
        rate = self.media.frame_rate
        if rate is None or rate == tl_fps:
            return self.duration
        return round(Fraction(self.duration) * rate / tl_fps)


@dataclass
class Timeline:
    name: str
    fps: Fraction
    width: int
    height: int
    clips: list[Clip] = field(default_factory=list)
    markers: list[tuple[int, str]] = field(default_factory=list)  # (timeline frame, note)

    def track(self, name: str) -> list[Clip]:
        return sorted((c for c in self.clips if c.track == name), key=lambda c: c.rec_in)

    @property
    def tracks(self) -> list[str]:
        return sorted({c.track for c in self.clips}, key=lambda t: (t[0] != "V", int(t[1:])))

    @property
    def duration(self) -> int:
        return max((c.rec_out for c in self.clips), default=0)

    def validate(self) -> list[str]:
        """Problems that would make an invalid or misleading timeline."""
        errors = []
        for t in self.tracks:
            if not (len(t) >= 2 and t[0] in "VA" and t[1:].isdigit()) or t == "A1":
                errors.append(f"bad track name {t!r} (use V1, V2.., A2..; A1 is V1's own audio)")
            prev = None
            for c in self.track(t):
                if c.duration <= 0:
                    errors.append(f"{t} {c.name}: duration {c.duration}")
                if c.rec_in < 0:
                    errors.append(f"{t} {c.name}: starts before 0")
                if prev and c.rec_in < prev.rec_out:
                    errors.append(f"{t} {c.name}: overlaps {prev.name}")
                if c.media.kind != "image" and c.media.frames is not None:
                    if c.src_in < 0 or c.src_in + c.src_frames(self.fps) > c.media.frames:
                        errors.append(
                            f"{t} {c.name}: source range {c.src_in}+{c.src_frames(self.fps)} "
                            f"outside media ({c.media.frames} frames)"
                        )
                prev = c
        for frame, note in self.markers:
            if not 0 <= frame < max(self.duration, 1):
                errors.append(f"marker {note!r} at frame {frame} is outside the timeline")
        return errors


def split_clip(c: Clip, at: int, fps: Fraction, names: tuple[str, str] | None = None) -> tuple[Clip, Clip]:
    """Split a clip at timeline frame `at` into two contiguous clips (same source, no gap).

    Zooms and volume keyframes are not copied (the caller sets them); level and framing are.
    """
    if not c.rec_in < at < c.rec_out:
        raise ValueError(f"split point {at} is not inside {c.name} ({c.rec_in}-{c.rec_out})")
    k = at - c.rec_in
    rate = c.media.frame_rate
    src_k = k if rate is None or rate == fps else round(Fraction(k) * rate / fps)
    a_name, b_name = names or (c.name, c.name)
    keep = dict(volume_db=c.volume_db, role=c.role, frame_scale=c.frame_scale, position=c.position)
    a = Clip(c.media, c.track, c.rec_in, k, c.src_in, a_name, **keep)
    b = Clip(c.media, c.track, at, c.duration - k, c.src_in + src_k, b_name, **keep)
    return a, b


def from_keep_ranges(
    name: str,
    pieces: list[tuple[MediaInfo, list[tuple[int, int]]]],
    fps: Fraction,
    size: tuple[int, int],
) -> Timeline:
    """V1 timeline that plays the kept source ranges of each source, back to back."""
    tl = Timeline(name=name, fps=fps, width=size[0], height=size[1])
    rec = 0
    for info, keeps in pieces:
        rate = info.frame_rate or fps
        stem = info.name.rsplit(".", 1)[0]
        for i, (a, b) in enumerate(keeps, 1):
            dur = b - a if rate == fps else round(Fraction(b - a) * fps / rate)
            if dur <= 0:
                continue
            tl.clips.append(Clip(info, "V1", rec, dur, src_in=a, name=f"{stem}_{i:03d}"))
            rec += dur
    return tl
