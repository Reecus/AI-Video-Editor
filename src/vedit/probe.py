"""Read media properties with ffprobe. Never modifies media.

Results are cached in cache/probe/<hash>.json. Only the fields vedit needs
are kept; the raw ffprobe JSON is not stored or shown to the LLM.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from fractions import Fraction
from pathlib import Path

from vedit import cache, media
from vedit.timecode import parse_fps, tc_to_frames
from vedit.tools import ffprobe_json

PROBE_VERSION = 1  # bump when the stored fields change


@dataclass
class AudioStream:
    index: int  # position among audio streams (0 = first), as used by -map 0:a:N
    codec: str
    channels: int
    sample_rate: int
    language: str | None = None


@dataclass
class MediaInfo:
    path: str
    kind: str  # video | image | audio
    size: int
    hash: str
    duration: float = 0.0  # seconds (0 for stills)
    fps: str | None = None  # "30000/1001"
    frames: int | None = None  # source frames (video only)
    width: int | None = None  # display size (rotation applied)
    height: int | None = None
    rotation: int = 0
    vcodec: str | None = None
    pix_fmt: str | None = None
    audio: list[AudioStream] = field(default_factory=list)
    timecode: str | None = None  # embedded start timecode, if any
    video_start: float = 0.0  # stream start_time (seconds)
    vfr: bool = False  # variable frame rate suspected

    @property
    def name(self) -> str:
        return Path(self.path).name

    @property
    def frame_rate(self) -> Fraction | None:
        return parse_fps(self.fps) if self.fps else None

    @property
    def tc_frames(self) -> int:
        """Start timecode as a frame count (0 if none)."""
        if not self.timecode or not self.fps:
            return 0
        try:
            return tc_to_frames(self.timecode, self.frame_rate)
        except ValueError:
            return 0

    @property
    def has_audio(self) -> bool:
        return bool(self.audio)

    def warnings(self) -> list[str]:
        w = []
        if self.vfr:
            w.append("variable frame rate: cuts may drift in Resolve; consider CFR edit copies (milestone 2)")
        if self.kind == "video" and not self.audio:
            w.append("no audio stream")
        if self.vcodec in {"h264", "hevc"}:
            w.append(f"{self.vcodec}: may play slowly in free Resolve on Windows")
        return w

    @classmethod
    def from_dict(cls, d: dict) -> MediaInfo:
        d = dict(d)
        d["audio"] = [AudioStream(**a) for a in d.get("audio", [])]
        d.pop("_v", None)
        return cls(**d)


def _rotation(stream: dict) -> int:
    for sd in stream.get("side_data_list") or []:
        if "rotation" in sd:
            return int(round(float(sd["rotation"]))) % 360
    rot = (stream.get("tags") or {}).get("rotate")
    return int(rot) % 360 if rot else 0


def _rate(s: str | None) -> Fraction | None:
    if not s or s in ("0/0", "0/1"):
        return None
    try:
        r = parse_fps(s)
    except (ValueError, ZeroDivisionError):
        return None
    return r


STANDARD_RATES = [Fraction(24000, 1001), Fraction(24), Fraction(25), Fraction(30000, 1001), Fraction(30),
                  Fraction(48), Fraction(50), Fraction(60000, 1001), Fraction(60), Fraction(100),
                  Fraction(120000, 1001), Fraction(120)]


def snap_rate(rate: Fraction) -> Fraction:
    """Snap a measured rate (e.g. 2997/100, or a VFR average of 29.983) to the nearest standard rate."""
    if rate in STANDARD_RATES:
        return rate
    best = min(STANDARD_RATES, key=lambda s: abs(s - rate))
    if abs(float(best - rate)) / float(best) < 0.01:
        return best
    return rate.limit_denominator(1001)


def parse_probe(path: Path, raw: dict, file_hash: str) -> MediaInfo:
    """Build MediaInfo from ffprobe's JSON (pure function, easy to test)."""
    fmt = raw.get("format") or {}
    streams = raw.get("streams") or []
    v = next(
        (s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")),
        None,
    )
    a_streams = [s for s in streams if s.get("codec_type") == "audio"]
    ext_kind = media.kind_of(path)

    if v is not None and ext_kind == "image":
        kind = "image"
    elif v is not None:
        kind = "video"
    elif a_streams:
        kind = "audio"
    else:
        raise ValueError(f"no usable video or audio stream in {path}")

    info = MediaInfo(path=str(path), kind=kind, size=int(fmt.get("size") or path.stat().st_size), hash=file_hash)
    info.audio = [
        AudioStream(
            index=i,
            codec=s.get("codec_name", "?"),
            channels=int(s.get("channels") or 0),
            sample_rate=int(s.get("sample_rate") or 0),
            language=(s.get("tags") or {}).get("language"),
        )
        for i, s in enumerate(a_streams)
    ]
    info.timecode = (fmt.get("tags") or {}).get("timecode")
    if not info.timecode:
        info.timecode = next(((s.get("tags") or {}).get("timecode") for s in streams if (s.get("tags") or {}).get("timecode")), None)

    if kind == "audio":
        info.duration = float(fmt.get("duration") or a_streams[0].get("duration") or 0)
        return info

    info.vcodec = v.get("codec_name")
    info.pix_fmt = v.get("pix_fmt")
    info.rotation = _rotation(v)
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    info.width, info.height = (h, w) if info.rotation in (90, 270) else (w, h)
    if kind == "image":
        return info

    r_rate, avg_rate = _rate(v.get("r_frame_rate")), _rate(v.get("avg_frame_rate"))
    rate = r_rate or avg_rate
    if rate is None:
        raise ValueError(f"could not read frame rate of {path}")
    if r_rate and avg_rate and abs(float(r_rate - avg_rate)) / float(r_rate) > 0.01:
        info.vfr = True  # phones: r_frame_rate is often the max rate, avg is the real one
        rate = avg_rate
    rate = snap_rate(rate)
    info.fps = f"{rate.numerator}/{rate.denominator}"
    info.duration = float(v.get("duration") or fmt.get("duration") or 0)
    info.video_start = float(v.get("start_time") or 0)
    nb = v.get("nb_frames")
    if nb and str(nb).isdigit() and not info.vfr:
        info.frames = int(nb)
    else:
        info.frames = int(Fraction(info.duration).limit_denominator(1_000_000) * rate)
    return info


def probe(path: Path, use_cache: bool = True) -> MediaInfo:
    path = Path(path).resolve()
    key = cache.quick_hash(path)
    if use_cache and (hit := cache.load("probe", key)) and hit.get("_v") == PROBE_VERSION:
        info = MediaInfo.from_dict(hit)
        info.path = str(path)  # the same file may have moved or been copied
        return info
    info = parse_probe(path, ffprobe_json(path), key)
    cache.save("probe", key, {"_v": PROBE_VERSION, **asdict(info)})
    return info
