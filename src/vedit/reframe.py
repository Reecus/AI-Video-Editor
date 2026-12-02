"""Reframing: sources whose shape differs from the timeline (landscape footage on
a portrait timeline for TikTok / Instagram).

Resolve conforms a mismatched clip with fit-to-frame: a landscape 16:9 clip on
a 9:16 timeline is a small strip with black bars. Modes:

  - blur:   (default) the clip stays fit-to-frame (whole picture, no zoom
            baked in). Under it, on V0, a second copy of the same clip
            scaled to fill the frame, sound off. Nothing is rendered: the blur
            is added in Resolve (FCPXML cannot carry it), once, and pasted to
            all background clips (resolve_notes §16).
  - face:   fill the frame (crop) and keep the speaker's face in it, found
            with OpenCV on a few small frames per
            second (cached per file). Each V1 clip is framed on the faces in
            its own source range; small differences between clips use the
            source's overall framing, so jump cuts do not wobble. No face:
            the centre.
  - center: plain centre crop
  - fit:    Resolve's fit-to-frame (bars), as before

Modes apply only to clips whose aspect ratio differs from the timeline's by
more than 2%. The crop never shows an edge of the picture: the offset is
limited to the room the fill leaves. Zooms (vedit.zooms) stack on top.

Detection decodes with FFmpeg (2 fps, 480 px wide, grey) and uses the Haar
face cascades that ship with OpenCV (`pip install -e .[reframe]`).
"""

from __future__ import annotations

import statistics
import subprocess
from dataclasses import asdict, dataclass, field
from fractions import Fraction

from vedit import cache
from vedit.probe import MediaInfo
from vedit.timeline import Clip, Timeline
from vedit.tools import ToolError, find_exe

FACES_VERSION = 1
SAMPLE_FPS = 2
SAMPLE_W = 480
MODES = ("blur", "face", "center", "fit")
ASPECT_TOLERANCE = 0.02
STEADY = 0.04  # a clip's framing within this (fraction of source width) of the source's: use the source's
SIZE_RANGE = (0.6, 1.6)  # detections this far from the median face size are false
MAX_SPREAD = 0.3  # ... and this far (fraction of width) from the median position
MIN_COVER = 0.2  # a take needs a face in this share of its samples to be framed on faces
MIN_FACES = 5
CLIP_FACES = 3  # detections a clip needs to be framed on its own faces


@dataclass
class Face:
    t: float  # s from the first video frame
    x: float  # centre, fraction of the picture width (display orientation)
    y: float  # centre, fraction of the height
    size: float  # face width, fraction of the picture width


def mismatched(m: MediaInfo, width: int, height: int) -> bool:
    if m.kind not in ("video", "image") or not m.width or not m.height:
        return False
    a, b = m.width / m.height, width / height
    return abs(a / b - 1) > ASPECT_TOLERANCE


def fill_factor(m: MediaInfo, width: int, height: int) -> float:
    """Scale on top of fit-to-frame that fills the frame."""
    fit = min(width / m.width, height / m.height)
    fill = max(width / m.width, height / m.height)
    return fill / fit


# ---------------------------------------------------------------- face detection


def _frames(info: MediaInfo):
    """(time, grey frame) at SAMPLE_FPS, SAMPLE_W wide, display orientation."""
    import numpy as np

    w = SAMPLE_W
    h = round(SAMPLE_W * info.height / info.width / 2) * 2
    cmd = [find_exe("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error", "-i", info.path,
           "-map", "0:v:0", "-an", "-vf", f"fps={SAMPLE_FPS},scale={w}:{h},format=gray", "-f", "rawvideo", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    size = w * h
    k = 0
    try:
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            yield k / SAMPLE_FPS, np.frombuffer(buf, dtype=np.uint8).reshape(h, w)
            k += 1
    finally:
        proc.stdout.close()
        err = proc.stderr.read().decode("utf-8", "replace")
        if proc.wait() != 0 and k == 0:
            raise ToolError(f"ffmpeg could not decode {info.name}:\n{err[-2000:]}")


def detect_faces(info: MediaInfo, use_cache: bool = True, on_progress=None) -> list[Face]:
    """Faces of a video, cached per file. The largest face per sampled frame."""
    key = f"{info.hash}_v{FACES_VERSION}"
    if use_cache and (hit := cache.load("faces", key)):
        return [Face(**f) for f in hit["faces"]]
    try:
        import cv2
    except ImportError as e:
        raise ToolError("face framing needs OpenCV: python -m pip install -e .[reframe] "
                        "(or use --reframe center)") from e
    cascades = [cv2.CascadeClassifier(cv2.data.haarcascades + n)
                for n in ("haarcascade_frontalface_default.xml", "haarcascade_profileface.xml")]
    out: list[Face] = []
    for t, img in _frames(info):
        h, w = img.shape
        img = cv2.equalizeHist(img)
        found = []
        for cc in cascades:
            for flip in (False, True) if cc is cascades[1] else (False,):  # profile cascade: left-facing only
                src = cv2.flip(img, 1) if flip else img
                for (x, y, fw, fh) in cc.detectMultiScale(src, 1.1, 5, minSize=(max(24, w // 25),) * 2):
                    x = w - x - fw if flip else x
                    found.append((fw * fh, x + fw / 2, y + fh / 2, fw))
        if found:
            _, cx, cy, fw = max(found)
            out.append(Face(round(t, 2), round(cx / w, 4), round(cy / h, 4), round(fw / w, 4)))
        if on_progress and info.duration:
            on_progress(min(1.0, t / info.duration))
    cache.save("faces", key, {"_v": FACES_VERSION, "file": info.name, "faces": [asdict(f) for f in out]})
    return out


# ---------------------------------------------------------------- framing


@dataclass
class Framing:
    clip: str
    rec_in: int
    scale: float
    x: float  # framed point, fraction of the source width (0.5 = centre)
    y: float
    offset: tuple[float, float]  # timeline pixels
    source: str  # face (clip) | face (source) | center | manual


@dataclass
class ReframeReport:
    mode: str
    clips: list[Framing] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _median_point(faces: list[Face], least: int = 1) -> tuple[float, float] | None:
    if len(faces) < max(1, least):
        return None
    return statistics.median(f.x for f in faces), statistics.median(f.y for f in faces)


def reliable(faces: list[Face], duration: float) -> list[Face]:
    """The detections that agree with each other, or [] when there are too few to trust.

    Haar cascades miss turned or low-angle faces and sometimes fire on
    background texture: detections far from the typical face size or
    position are dropped, and a take needs a face in MIN_COVER of its
    samples (else it gets the centre).
    """
    if not faces:
        return []
    size = statistics.median(f.size for f in faces)
    kept = [f for f in faces if SIZE_RANGE[0] * size <= f.size <= SIZE_RANGE[1] * size]
    if kept:
        mx = statistics.median(f.x for f in kept)
        kept = [f for f in kept if abs(f.x - mx) <= MAX_SPREAD]
    samples = max(1, int(duration * SAMPLE_FPS))
    return kept if len(kept) >= max(MIN_FACES, MIN_COVER * samples) else []


def offset_for(m: MediaInfo, width: int, height: int, scale: float, x: float, y: float) -> tuple[float, float]:
    """Timeline-pixel offset that brings source point (x, y) to the frame centre, inside the picture."""
    fit = min(width / m.width, height / m.height)
    pw, ph = m.width * fit * scale, m.height * fit * scale  # picture size on the timeline
    room_x, room_y = max(0.0, (pw - width) / 2), max(0.0, (ph - height) / 2)
    dx = min(room_x, max(-room_x, (0.5 - x) * pw))
    dy = min(room_y, max(-room_y, (y - 0.5) * ph))  # +y is up in FCPXML
    return round(dx, 1), round(dy, 1)


def apply(tl: Timeline, mode: str, faces: dict[str, list[Face]] | None = None,
          manual_x: float | None = None) -> ReframeReport:
    """Set frame_scale / position on mismatched V1 clips (in place)."""
    rep = ReframeReport(mode)
    if mode == "fit":
        return rep
    fps = tl.fps
    faces = faces or {}
    media = {c.media.path: c.media for c in tl.track("V1")}
    faces = {p: reliable(fs, media[p].duration) for p, fs in faces.items() if p in media}
    overall = {p: _median_point(fs) for p, fs in faces.items()}
    for p, fs in faces.items():
        if not fs:
            rep.notes.append(f"{media[p].name}: too few reliable face detections, centre crop")
    for c in tl.track("V1"):
        m = c.media
        if not mismatched(m, tl.width, tl.height):
            continue
        scale = fill_factor(m, tl.width, tl.height)
        x, y, how = 0.5, 0.5, "center"
        if manual_x is not None:
            x, how = manual_x, "manual"
        elif mode == "face" and (src := overall.get(m.path)):
            rate = m.frame_rate or fps
            t0 = float(Fraction(c.src_in) / rate)
            t1 = t0 + float(Fraction(c.duration) / fps)
            own = _median_point([f for f in faces[m.path] if t0 - 0.25 <= f.t <= t1 + 0.25], CLIP_FACES)
            if own and abs(own[0] - src[0]) > STEADY:
                (x, y), how = own, "face (clip)"
            else:
                (x, y), how = src, "face (source)"
        c.frame_scale = round(scale, 4)
        zoom = c.scale or 1.0  # a fixed punch-in: frame for its size (keyframed zooms: the base size)
        c.position = offset_for(m, tl.width, tl.height, scale * zoom, x, y)
        rep.clips.append(Framing(c.name, c.rec_in, c.frame_scale, round(x, 3), round(y, 3), c.position, how))
    return rep


BG_SUFFIX = " bg"


def add_backgrounds(tl: Timeline, zoom: float = 1.0) -> int:
    """Blur mode: under each mismatched V1 clip, a copy of it on V0 that fills the frame (in place).

    Same media and in-point as the clip above, scaled to fill (centre crop),
    sound off. The V1 clip is scaled by `zoom` on top of Resolve's fit-to-frame
    (1 = whole picture; capped at the fill, where no background would show);
    its zooms multiply on top. Returns the number of background clips. Call
    after the V1 edit is final (beat sync, zoom splits).
    """
    n = 0
    for c in tl.track("V1"):
        if not mismatched(c.media, tl.width, tl.height):
            continue
        z = min(zoom, fill_factor(c.media, tl.width, tl.height))
        if z > 1.0:
            c.frame_scale = round(z, 4)
        tl.clips.append(Clip(c.media, "V0", c.rec_in, c.duration, src_in=c.src_in, name=c.name + BG_SUFFIX,
                             frame_scale=round(fill_factor(c.media, tl.width, tl.height), 4),
                             volume_db=-96.0 if c.media.audio else None, video_only=True, speed=c.speed))
        n += 1
    return n


def describe(m: MediaInfo, width: int, height: int) -> str:
    """'3840x2160 on 1080x1920: fill crops 68% of the width' (for messages)."""
    fit = min(width / m.width, height / m.height)
    s = fill_factor(m, width, height)
    kept = min(1.0, width / (m.width * fit * s)), min(1.0, height / (m.height * fit * s))
    side = "width" if kept[0] < 1 else "height"
    return f"{m.width}x{m.height} on {width}x{height}: filling the frame crops {1 - min(kept):.0%} of the {side}"
