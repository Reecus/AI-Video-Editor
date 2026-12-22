"""Placeholder cards for approved b-roll opportunities that have no material yet (plan `broll_wanted`).

A card is a still the size of the timeline: dark grey, "B-ROLL W1" and what it should show, so the
preview keeps the planned rhythm before the material exists. Cards live in cache/placeholders/<name>/
(generated, content-named, reused). `vedit deliver` refuses a timeline that still has one.
"""

from __future__ import annotations

import hashlib
import textwrap
from pathlib import Path

from vedit import project

DIR = "placeholders"
BG, FG, ACCENT = (32, 32, 36, 255), (235, 235, 235, 255), (255, 212, 0, 255)


def card_path(name: str, wid: str, show: str, size: tuple[int, int]) -> Path:
    h = hashlib.sha1(f"{wid}|{show}|{size[0]}x{size[1]}".encode("utf-8")).hexdigest()[:10]
    return project.project_dir("cache") / DIR / name / f"{wid}_{h}.png"


def is_placeholder(path: str | Path) -> bool:
    try:
        Path(path).resolve().relative_to((project.project_dir("cache") / DIR).resolve())
        return True
    except ValueError:
        return False


def _font(size: int):
    from PIL import ImageFont

    from vedit.captions import find_font
    for name in ("Montserrat SemiBold.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(str(find_font(name)), size)
        except (ValueError, OSError):
            continue
    return ImageFont.load_default()


def render_card(name: str, wid: str, show: str, size: tuple[int, int]) -> Path:
    """The card PNG (made once, then reused)."""
    from PIL import Image, ImageDraw

    out = project.check_writable(card_path(name, wid, show, size))
    if out.exists():
        return out
    w, h = size
    k = min(w, h) / 1080
    img = Image.new("RGBA", size, BG)
    d = ImageDraw.Draw(img)
    big, small = _font(round(96 * k)), _font(round(60 * k))
    label = f"B-ROLL {wid}"
    lw = d.textlength(label, font=big)
    chars = max(12, int(w * 0.8 / (34 * k)))
    lines = textwrap.wrap(show, chars)[:6]
    line_h = round(78 * k)
    top = h / 2 - (round(130 * k) + line_h * len(lines)) / 2
    d.text(((w - lw) / 2, top), label, font=big, fill=ACCENT)
    for i, line in enumerate(lines):
        tw = d.textlength(line, font=small)
        d.text(((w - tw) / 2, top + round(130 * k) + i * line_h), line, font=small, fill=FG)
    m = round(24 * k)
    d.rectangle((m, m, w - m, h - m), outline=ACCENT, width=max(2, round(6 * k)))
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".partial.png")
    img.convert("RGB").save(tmp, "PNG")
    tmp.replace(out)
    return out
