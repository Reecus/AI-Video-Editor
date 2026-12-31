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

from dataclasses import asdict, dataclass, field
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
    # Keyframed offset (timeline frame offset in clip, (x, y) timeline pixels, +y up), in place of `position`:
    # the drop-in's cutout falling into the frame (vedit.dropin), one key per frame.
    position_keys: list[tuple[int, tuple[float, float]]] = field(default_factory=list)
    video_only: bool = False  # picture only (a background copy of the clip above): sound off
    # FCPXML <filter-video> effects: (effect uid, name, [(param name, value)]). Experimental:
    # which effects free Resolve maps on import is being tested (resolve_notes §17).
    filters: list[tuple[str, str, list[tuple[str, str]]]] = field(default_factory=list)
    # Playback speed (constant): 4.0 plays 4 source seconds per timeline second (FCPXML timeMap).
    # The clip's source range is src_in + src_frames(); `duration` stays in timeline frames.
    speed: float = 1.0

    @property
    def rec_out(self) -> int:
        return self.rec_in + self.duration

    def src_frames(self, tl_fps: Fraction) -> int:
        """Duration in source frames (differs from `duration` when frame rates differ)."""
        rate = self.media.frame_rate
        if (rate is None or rate == tl_fps) and self.speed == 1.0:
            return self.duration
        return round(self.duration * self.speed * float((rate or tl_fps) / tl_fps))


@dataclass
class Title:
    """Editable on-screen text (FCPXML Basic Title -> a text clip in Resolve), on a track V2+.

    Default look from the user's dia93 edit: Montserrat SemiBold, white, soft drop shadow,
    centred; the build sizes it to 70% of the width (portrait) / 40% (landscape). Free Resolve imports
    the text and font, not the shadow, and its size unit differs (resolve_notes §18).
    """
    text: str
    track: str
    rec_in: int
    duration: int
    name: str = ""
    font: str = "Montserrat"
    face: str = "SemiBold"
    size: float = 105.0  # FCPXML fontSize
    color: str = "1 1 1 1"  # RGBA 0-1
    shadow: bool = True
    y: float = 0.0  # the text's centre below the frame centre, as a share of the frame height (0 = centred)
    # he passes under it and stands in front of it: a cut-out of him plays above it (vedit.behind)
    behind: bool = False

    @property
    def rec_out(self) -> int:
        return self.rec_in + self.duration


@dataclass
class Timeline:
    name: str
    fps: Fraction
    width: int
    height: int
    clips: list[Clip] = field(default_factory=list)
    markers: list[tuple[int, str]] = field(default_factory=list)  # (timeline frame, note)
    titles: list[Title] = field(default_factory=list)
    min_duration: int = 0  # frames: e.g. a black hold at the end with nothing on V1

    def track(self, name: str) -> list[Clip]:
        return sorted((c for c in self.clips if c.track == name), key=lambda c: c.rec_in)

    @property
    def tracks(self) -> list[str]:
        """Tracks in use (clips and titles), video first."""
        names = {c.track for c in self.clips} | {t.track for t in self.titles}
        return sorted(names, key=lambda t: (t[0] != "V", int(t[1:])))

    @property
    def duration(self) -> int:
        return max([c.rec_out for c in self.clips] + [t.rec_out for t in self.titles] + [self.min_duration])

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
        for t in self.titles:
            if t.track[0] != "V" or int(t.track[1:]) < 2:
                errors.append(f"title {t.text!r}: on {t.track} (titles go on V2 or above)")
            if t.duration <= 0 or t.rec_in < 0:
                errors.append(f"title {t.text!r}: bad range {t.rec_in}+{t.duration}")
            if any(c.track == t.track and c.rec_in < t.rec_out and t.rec_in < c.rec_out for c in self.clips) or any(
                    o is not t and o.track == t.track and o.rec_in < t.rec_out and t.rec_in < o.rec_out
                    for o in self.titles):
                errors.append(f"title {t.text!r}: overlaps another item on {t.track}")
        for frame, note in self.markers:
            if not 0 <= frame < max(self.duration, 1):
                errors.append(f"marker {note!r} at frame {frame} is outside the timeline")
        return errors


def clip_to_dict(c: Clip) -> dict:
    """A clip for the JSON report (media by path + hash), enough to rebuild the timeline (preview)."""
    d = {"track": c.track, "name": c.name, "media": c.media.path, "hash": c.media.hash,
         "rec_in": c.rec_in, "duration": c.duration, "src_in": c.src_in}
    if c.scale is not None:
        d["scale"] = c.scale
    if c.scale_keys:
        d["scale_keys"] = [list(k) for k in c.scale_keys]
    if c.frame_scale is not None:
        d["frame_scale"] = c.frame_scale
    if c.position != (0.0, 0.0):
        d["position"] = list(c.position)
    if c.position_keys:
        d["position_keys"] = [[k, list(xy)] for k, xy in c.position_keys]
    if c.volume_db is not None:
        d["volume_db"] = c.volume_db
    if c.volume_keys:
        d["volume_keys"] = [list(k) for k in c.volume_keys]
    if c.role:
        d["role"] = c.role
    if c.video_only:
        d["video_only"] = True
    if c.speed != 1.0:
        d["speed"] = c.speed
    return d


def timeline_to_dict(tl: Timeline) -> dict:
    return {"name": tl.name, "fps": f"{tl.fps.numerator}/{tl.fps.denominator}", "size": [tl.width, tl.height],
            "frames": tl.duration, "clips": [clip_to_dict(c) for c in sorted(tl.clips, key=lambda c: (c.track, c.rec_in))],
            "markers": [list(m) for m in tl.markers],
            "titles": [asdict(t) for t in tl.titles], "min_duration": tl.min_duration}


def timeline_from_dict(d: dict, media: dict[str, MediaInfo]) -> Timeline:
    """Inverse of timeline_to_dict; `media` maps each clip's path to its (probed) MediaInfo."""
    tl = Timeline(d["name"], Fraction(d["fps"]), *d["size"])
    for c in d["clips"]:
        tl.clips.append(Clip(
            media[c["media"]], c["track"], c["rec_in"], c["duration"], c.get("src_in", 0), c.get("name", ""),
            scale=c.get("scale"), scale_keys=[tuple(k) for k in c.get("scale_keys", [])],
            volume_db=c.get("volume_db"), volume_keys=[tuple(k) for k in c.get("volume_keys", [])],
            role=c.get("role"), frame_scale=c.get("frame_scale"), position=tuple(c.get("position", (0.0, 0.0))),
            position_keys=[(k, tuple(xy)) for k, xy in c.get("position_keys", [])],
            video_only=c.get("video_only", False), speed=c.get("speed", 1.0)))
    tl.markers = [tuple(m) for m in d.get("markers", [])]
    tl.titles = [Title(**t) for t in d.get("titles", [])]
    tl.min_duration = d.get("min_duration", 0)
    return tl


def split_clip(c: Clip, at: int, fps: Fraction, names: tuple[str, str] | None = None) -> tuple[Clip, Clip]:
    """Split a clip at timeline frame `at` into two contiguous clips (same source, no gap).

    Zooms and volume keyframes are not copied (the caller sets them); level and framing are.
    """
    if not c.rec_in < at < c.rec_out:
        raise ValueError(f"split point {at} is not inside {c.name} ({c.rec_in}-{c.rec_out})")
    k = at - c.rec_in
    rate = c.media.frame_rate
    src_k = round(k * c.speed * float((rate or fps) / fps))
    a_name, b_name = names or (c.name, c.name)
    keep = dict(volume_db=c.volume_db, role=c.role, frame_scale=c.frame_scale, position=c.position,
                video_only=c.video_only, speed=c.speed)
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
