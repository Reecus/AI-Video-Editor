"""A plan as a picture: one frame per planned segment, in playing order (for the review before any build).

`vedit storyboard <plan.json>` -> `edit_plans/<name>/<plan>_storyboard.png`. Each tile shows what
the segment will show: the b-roll / picture that covers it (when one starts with it), else a frame
from the middle of the segment (sets: the middle of the shown rep), with its number, ID, role, the
title over it (if any) and the first words said. Frames are read from a DJI .LRF low-res twin when
one sits next to the source (same timing, much faster), else from the source itself. Read-only on media.
"""

from __future__ import annotations

import subprocess
import textwrap
from fractions import Fraction
from types import SimpleNamespace
from pathlib import Path

from vedit import project
from vedit.tools import ToolError, find_exe

THUMB_W = 180
COLS = 8
LABEL_H = 58


def _frame_source(path: str) -> str:
    p = Path(path)
    for ext in (".LRF", ".lrf"):
        twin = p.with_suffix(ext)
        if twin.exists():
            return str(twin)
    return str(p)


def grab(path: str, seconds: float, width: int, height: int):
    """One frame of a video (or a picture) scaled to fill width x height, as a PIL image."""
    from io import BytesIO

    from PIL import Image

    args = [find_exe("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin"]
    if Path(path).suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
        args += ["-ss", f"{max(0.0, seconds):.3f}"]
    args += ["-i", path, "-frames:v", "1",
             "-vf", f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}",
             "-f", "image2pipe", "-vcodec", "png", "-"]
    r = subprocess.run(args, capture_output=True)
    if r.returncode != 0 or not r.stdout:
        raise ToolError(f"could not read a frame of {Path(path).name} at {seconds:.1f}s")
    return Image.open(BytesIO(r.stdout)).convert("RGB")


def _font(size: int):
    from PIL import ImageFont

    for name in ("arialbd.ttf", "arial.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def tiles(plan, digest) -> list[dict]:
    """What each tile shows: {n, id, role, title, text, path, seconds}."""
    segs = {s.id: s for s in digest.segments}
    assets = {a.id: a for a in digest.assets}
    covers = {}
    for b in plan.broll:
        if b.offset < 0.5 and b.over not in covers:
            covers[b.over] = b
    titles = {}
    for t in plan.titles:
        titles.setdefault(t.over, f"{t.text} {t.sub}" if t.sub else t.text)
    out = []
    jump = digest.jump(plan.drop_in.jump) if getattr(plan, "drop_in", None) else None
    if jump:  # the drop-in plays first: the frame he lands on, with what falls into the empty room
        src = digest.sources[jump.source]
        plate = jump.plate(plan.drop_in.plate)
        out.append({"n": 1, "id": jump.id, "role": "entrada", "title": None,
                    "text": f"cae desde arriba ({plan.drop_in.seconds:g} s) al cuarto vacío {plate.id}",
                    "path": _frame_source(src.path), "seconds": float(Fraction(jump.contact) / Fraction(src.fps)),
                    "over": "", "show": None})
    hook = [SimpleNamespace(id=sid, role="gancho", show=None) for sid in (plan.hook.ids if plan.hook else [])]
    for i, ps in enumerate(hook + list(plan.segments), len(out) + 1):
        s = segs[ps.id]
        src = digest.sources[s.source]
        rate = Fraction(src.fps)
        if ps.id in covers and ps.role != "gancho":
            b = covers[ps.id]
            a = assets[b.asset]
            path, secs = (a.path, b.start + 0.5) if a.kind == "video" else (a.path, 0.0)
            what = f"{b.asset}"
        else:
            a0, b0 = s.rep if (s.kind == "set" and s.rep) else (s.clips[0] if s.clips else s.span)
            path, secs = _frame_source(src.path), float(Fraction(a0 + b0, 2) / rate)
            what = ""
        label = s.text if s.text else {"set": f"[serie ~{s.reps} reps]", "work": "[trabajo]"}.get(s.kind, "[sin voz]")
        out.append({"n": i, "id": ps.id, "role": ps.role, "title": None if ps.role == "gancho" else titles.get(ps.id), "text": label,
                    "path": path, "seconds": secs, "over": what, "show": ps.show})
    return out


def render(plan, digest, out: Path, cols: int = COLS, thumb_w: int = THUMB_W) -> Path:
    """Write the storyboard PNG (never overwrites)."""
    from PIL import Image, ImageDraw

    out = project.check_writable(out)
    if out.exists():
        raise project.UnsafeWriteError(f"refusing to overwrite existing output: {out}")
    w, h = digest.size
    th = round(thumb_w * h / w)
    ts = tiles(plan, digest)
    rows = (len(ts) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * thumb_w, rows * (th + LABEL_H)), (24, 24, 24))
    d = ImageDraw.Draw(sheet)
    small, big = _font(12), _font(max(14, thumb_w // 9))
    for k, t in enumerate(ts):
        x, y = (k % cols) * thumb_w, (k // cols) * (th + LABEL_H)
        try:
            img = grab(t["path"], t["seconds"], thumb_w, th)
        except ToolError:
            img = Image.new("RGB", (thumb_w, th), (60, 0, 0))
        sheet.paste(img, (x, y))
        if t["title"]:  # the title as it sits on screen: centred, white with a dark edge
            lines = textwrap.wrap(t["title"], 14)[:3]
            for j, line in enumerate(lines):
                tw = d.textlength(line, font=big)
                ty = y + th // 2 - len(lines) * big.size // 2 + j * big.size
                d.text((x + (thumb_w - tw) / 2, ty), line, font=big, fill="white", stroke_width=2, stroke_fill="black")
        head = f"{t['n']}. {t['id']} {t['role']}" + (f" ({t['show']})" if t["show"] else "") + \
               (f" +{t['over']}" if t["over"] else "")
        d.rectangle([x, y + th, x + thumb_w - 1, y + th + LABEL_H - 1], fill=(24, 24, 24))
        d.text((x + 4, y + th + 3), head, font=small, fill=(255, 210, 80))
        for j, line in enumerate(textwrap.wrap(t["text"], 28)[:3]):
            d.text((x + 4, y + th + 18 + j * 13), line, font=small, fill=(220, 220, 220))
        d.rectangle([x, y, x + thumb_w - 1, y + th + LABEL_H - 1], outline=(70, 70, 70))
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "xb") as f:
        sheet.save(f, format="PNG")
    return out
