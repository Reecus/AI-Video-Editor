"""Thumbnails for talking videos: candidate frames from the plan, then the final picture with its text.

1. `candidates(plan, digest)`: frames sampled from the plan's speech segments (and its hook), read from the
   DJI .LRF twin or the original at low resolution, scored by
     sharpness (variance of the Laplacian: no motion blur),
     the face (OpenCV Haar cascade, `.[reframe]`): its size, and two eyes found in it (eyes open, facing us),
     exposure (neither dark nor blown out);
   the best `n`, at least one segment apart, go on a numbered contact sheet to choose from.
2. `compose(...)`: the chosen frame from the ORIGINAL at full size, cropped to the thumbnail shape around
   the face, with the text in the fixed series look: Montserrat SemiBold, upper case, white with a thick
   black edge, the last line yellow, on a soft dark gradient on the side away from the face (landscape) or
   in the upper part (portrait cover, inside the apps' safe zone).
   Sizes: youtube 1280x720 (16:9, under 2 MB: JPEG when the PNG is bigger), cover 1080x1920 (TikTok /
   Instagram / Shorts cover).
Nothing here is an LLM choice: the plan's author proposes the texts, the user picks frame and text.
"""

from __future__ import annotations

import io
import subprocess
import textwrap
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path

from vedit import project
from vedit.tools import ToolError, find_exe

SIZES = {"youtube": (1280, 720), "cover": (1080, 1920)}
YOUTUBE_MAX_BYTES = 2_000_000
SAMPLE_W = 480
WHITE, YELLOW, BLACK = (255, 255, 255), (255, 212, 0), (0, 0, 0)


@dataclass
class Candidate:
    n: int
    id: str  # segment
    path: str  # the original (the final is taken from it)
    seconds: float  # into the original
    score: float
    sharp: float
    face: tuple[float, float, float, float] | None  # x, y, w, h as fractions of the frame
    eyes: bool
    text: str  # the segment's words (to see what was being said)


def _source_for_sampling(path: str) -> str:
    from vedit.storyboard import _frame_source
    return _frame_source(path)


def frame(path: str, seconds: float, width: int | None = None):
    """One frame as a PIL RGB image (scaled to `width` when given, else full size)."""
    from PIL import Image

    vf = ["-vf", f"scale={width}:-2"] if width else []
    args = [find_exe("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-ss", f"{max(0.0, seconds):.3f}",
            "-i", path, "-frames:v", "1", *vf, "-f", "image2pipe", "-vcodec", "png", "-"]
    r = subprocess.run(args, capture_output=True)
    if r.returncode != 0 or not r.stdout:
        raise ToolError(f"could not read a frame of {Path(path).name} at {seconds:.1f}s")
    return Image.open(io.BytesIO(r.stdout)).convert("RGB")


def _laplacian_var(gray) -> float:
    import numpy as np
    g = gray.astype("float32")
    lap = (-4 * g[1:-1, 1:-1] + g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:])
    return float(np.var(lap))


def _cascades():
    try:
        import cv2
    except ImportError:
        return None
    face = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    eye = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_eye.xml")
    return cv2, face, eye


def score_image(img, cascades=None) -> tuple[float, float, tuple | None, bool]:
    """(score, sharpness, face box as fractions or None, eyes found) of a PIL image."""
    import numpy as np

    gray = np.asarray(img.convert("L"))
    h, w = gray.shape
    sharp = _laplacian_var(gray)
    mean = float(gray.mean())
    exposure = 1.0 - min(1.0, abs(mean - 120) / 120)
    face, eyes = None, False
    if cascades:
        cv2, fc, ec = cascades
        eq = cv2.equalizeHist(gray)
        faces = fc.detectMultiScale(eq, scaleFactor=1.1, minNeighbors=5, minSize=(max(24, w // 20),) * 2)
        if len(faces):
            x, y, fw, fh = max(faces, key=lambda f: f[2] * f[3])
            face = (x / w, y / h, fw / w, fh / h)
            top = eq[y:y + fh // 2 + fh // 8, x:x + fw]
            found = ec.detectMultiScale(top, scaleFactor=1.1, minNeighbors=6, minSize=(max(8, fw // 10),) * 2)
            eyes = len(found) >= 2
    sharp_n = min(1.0, sharp / 400.0)  # ~400 is crisp at 480 px wide
    if face:
        size = min(1.0, face[2] / 0.25)  # a face a quarter of the width is plenty
        face_n = 0.6 + 0.4 * size + (0.4 if eyes else 0.0)
    else:
        face_n = 0.35 if cascades else 1.0  # no face: worse (unless we cannot look)
    return round(sharp_n * face_n * (0.5 + 0.5 * exposure), 4), round(sharp, 1), face, eyes


def sample_points(plan, digest, per_segment: int = 3, max_segments: int = 40) -> list[tuple[str, str, float, str]]:
    """(segment id, original path, seconds, text) to look at."""
    ids = (list(plan.hook.ids) if getattr(plan, "hook", None) else []) + [s.id for s in plan.segments]
    segs = [digest.segment(i) for i in dict.fromkeys(ids)]
    segs = [s for s in segs if s is not None and s.kind == "speech" and s.clips]
    if len(segs) > max_segments:
        step = len(segs) / max_segments
        segs = [segs[int(i * step)] for i in range(max_segments)]
    out = []
    for s in segs:
        src = digest.sources[s.source]
        rate = Fraction(src.fps)
        total = sum(b - a for a, b in s.clips)
        for k in range(per_segment):
            pos = total * (k + 1) / (per_segment + 1)
            for a, b in s.clips:  # the kept frame at that position
                if pos < b - a:
                    out.append((s.id, src.path, float(Fraction(a + int(pos)) / rate), s.text))
                    break
                pos -= b - a
    return out


def candidates(plan, digest, n: int = 6, on_progress=None) -> list[Candidate]:
    cas = _cascades()
    points = sample_points(plan, digest)
    scored: list[Candidate] = []
    for i, (sid, path, secs, text) in enumerate(points):
        try:
            img = frame(_source_for_sampling(path), secs, SAMPLE_W)
        except ToolError:
            continue
        score, sharp, face, eyes = score_image(img, cas)
        scored.append(Candidate(0, sid, path, round(secs, 3), score, sharp, face, eyes, text))
        if on_progress:
            on_progress((i + 1) / len(points))
    scored.sort(key=lambda c: -c.score)
    best: list[Candidate] = []
    for c in scored:  # one per segment: variety to choose from
        if all(b.id != c.id for b in best):
            best.append(c)
        if len(best) == n:
            break
    for k, c in enumerate(best, 1):
        c.n = k
    return best


def contact_sheet(cands: list[Candidate], out: Path, thumb_w: int = 360) -> Path:
    from PIL import Image, ImageDraw

    from vedit.storyboard import _font
    out = project.check_writable(out)
    if out.exists():
        raise project.UnsafeWriteError(f"refusing to overwrite existing output: {out}")
    imgs = [frame(_source_for_sampling(c.path), c.seconds, thumb_w) for c in cands]
    th = max(i.height for i in imgs)
    cols = min(3, len(imgs))
    rows = (len(imgs) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * thumb_w, rows * (th + 46)), (24, 24, 24))
    d = ImageDraw.Draw(sheet)
    big, small = _font(26), _font(13)
    for k, (c, im) in enumerate(zip(cands, imgs)):
        x, y = (k % cols) * thumb_w, (k // cols) * (th + 46)
        sheet.paste(im, (x, y))
        d.text((x + 8, y + 6), f"C{c.n}", font=big, fill=YELLOW, stroke_width=3, stroke_fill=BLACK)
        info = f"{c.id} · {c.score:.2f}" + (" · cara" if c.face else "") + (" · ojos" if c.eyes else "")
        d.text((x + 6, y + th + 4), info, font=small, fill=YELLOW)
        d.text((x + 6, y + th + 22), textwrap.shorten(c.text, 50), font=small, fill=(220, 220, 220))
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    return out


def _title_font(size: int):
    from PIL import ImageFont

    from vedit.captions import find_font
    for name in ("Montserrat ExtraBold.ttf", "Montserrat Bold.ttf", "Montserrat SemiBold.ttf", "arialbd.ttf"):
        try:
            return ImageFont.truetype(str(find_font(name)), size)
        except (ValueError, OSError):
            continue
    return ImageFont.load_default()


def crop_box(src_w: int, src_h: int, size: tuple[int, int], face: tuple | None) -> tuple[int, int, int, int]:
    """The largest box of the thumbnail's shape in the source, centred on the face when there is one
    (horizontally; vertically the face sits in the upper half)."""
    tw, th = size
    k = min(src_w / tw, src_h / th)
    w, h = round(tw * k), round(th * k)
    cx = (face[0] + face[2] / 2) * src_w if face else src_w / 2
    cy = (face[1] + face[3] / 2) * src_h + h * 0.08 if face else src_h / 2
    x = min(max(0, round(cx - w / 2)), src_w - w)
    y = min(max(0, round(cy - h / 2)), src_h - h)
    return x, y, x + w, y + h


def compose(path: str, seconds: float, text: str, kind: str, out: Path, face: tuple | None = None) -> Path:
    """The final thumbnail: the original frame, cropped and sized, with the text. Never overwrites."""
    from PIL import Image, ImageDraw

    size = SIZES[kind]
    out = project.check_writable(out)
    if out.exists():
        raise project.UnsafeWriteError(f"refusing to overwrite existing output: {out}")
    src = frame(path, seconds)
    if face is None:
        _, _, face, _ = score_image(src.resize((SAMPLE_W, round(src.height * SAMPLE_W / src.width))), _cascades())
    img = src.crop(crop_box(src.width, src.height, size, face)).resize(size, Image.LANCZOS)
    w, h = size
    words = text.strip().upper()
    portrait = h > w
    # text block: portrait -> upper part, 86% wide; landscape -> the half away from the face, 52% wide
    face_x = (face[0] + face[2] / 2) if face else 0.5
    if portrait:
        box_w, x0, top = w * 0.86, w * 0.07, h * 0.12
    else:
        box_w = w * 0.52
        x0 = w * 0.04 if face_x >= 0.5 else w - box_w - w * 0.04
        top = None
    fs = round(h * (0.075 if portrait else 0.15))
    while True:
        font = _title_font(fs)
        chars = max(4, int(box_w / (fs * 0.62)))
        lines = textwrap.wrap(words, chars)
        widest = max(font.getlength(l) for l in lines) if lines else 0
        if (widest <= box_w and len(lines) <= 3) or fs < 24:
            break
        fs = round(fs * 0.92)
    line_h = round(fs * 1.08)
    block_h = line_h * len(lines)
    y0 = top if top is not None else (h - block_h) / 2
    # soft dark gradient behind the text
    shade = Image.new("L", size, 0)
    sd = ImageDraw.Draw(shade)
    if portrait:
        for yy in range(round(y0 + block_h + h * 0.08)):
            sd.line([(0, yy), (w, yy)], fill=int(150 * max(0.0, 1 - yy / (y0 + block_h + h * 0.08))))
    else:
        for xx in range(w):
            d = (xx / w) if x0 > w / 2 else (1 - xx / w)
            sd.line([(xx, 0), (xx, h)], fill=int(170 * max(0.0, d - 0.25) / 0.75))
    img = Image.composite(Image.new("RGB", size, BLACK), img, shade)
    d = ImageDraw.Draw(img)
    stroke = max(3, round(fs * 0.09))
    for i, line in enumerate(lines):
        lw = font.getlength(line)
        x = x0 + (box_w - lw) / 2
        fill = YELLOW if (i == len(lines) - 1 and len(lines) > 1) else WHITE
        d.text((x, y0 + i * line_h), line, font=font, fill=fill, stroke_width=stroke, stroke_fill=BLACK)
    out.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    if kind == "youtube" and buf.tell() > YOUTUBE_MAX_BYTES:
        out = project.check_writable(out.with_suffix(".jpg"))
        if out.exists():
            raise project.UnsafeWriteError(f"refusing to overwrite existing output: {out}")
        img.save(out, "JPEG", quality=92)
    else:
        with open(out, "xb") as f:
            f.write(buf.getvalue())
    return out


def to_json(cands: list[Candidate]) -> list[dict]:
    return [asdict(c) for c in cands]
