"""Styled caption layer: a transparent ProRes 4444 video for track V2.

Free Resolve cannot receive animated, styled titles as editable text through
a timeline file, so the styled captions are rendered (resolve_notes §8):
the SRT carries the editable text, this layer carries the look.

How it renders: every caption "state" (a cue with one word highlighted) is
drawn once with Pillow as an RGBA PNG. The PNGs are piped to FFmpeg frame by
frame (image2pipe at the timeline rate), so each word change lands on an
exact timeline frame. The file covers the whole timeline (transparent where
nobody speaks) and starts at timeline frame 0.

Presets (style.captions in the job): boxed (default), word-highlight, box, clean.
boxed is the user's own look (dia93, 2026-12-01): one word at a time, as spoken,
Montserrat SemiBold on a 50% black rounded box at 80% of the height, shown 4
frames (0.13 s) after the word starts; a word longer than 1 s keeps only its last
second (Whisper stretches words over the pause before them).
Any preset value can be overridden in the job's `captions:` section.
"""

from __future__ import annotations

import io
import os
import subprocess
import threading
from dataclasses import dataclass, fields
from fractions import Fraction
from pathlib import Path

from vedit import project
from vedit.subtitles import Cue, CueRules, wrap
from vedit.tools import ToolError, find_exe

# Sizes are pixels for a 1080 px short side (scaled to the timeline).
PRESETS: dict[str, dict] = {
    "boxed": dict(font="Montserrat SemiBold.ttf", size=104, uppercase=False, color="#FFFFFF", highlight="none",
                  stroke=0, background="#00000080", position=0.80, max_words=1, max_lines=1,
                  delay=0.13, max_word=1.0, pause_break=0.3),
    "word-highlight": dict(font="ariblk.ttf", size=74, uppercase=True, color="#FFFFFF",
                           highlight="color", highlight_color="#FFD400", stroke=7, max_words=5),
    "box": dict(font="ariblk.ttf", size=70, uppercase=True, color="#FFFFFF", highlight="box",
                highlight_color="#FFD400", highlight_text="#111111", stroke=6, max_words=5),
    "clean": dict(font="arialbd.ttf", size=56, uppercase=False, color="#FFFFFF", highlight="none",
                  stroke=5, max_words=14, max_lines=2),
}
CAPTION_PRESETS = tuple(PRESETS)
# ProRes 4444 bitrate of a mostly transparent caption layer, Mbps at 1080x1920 @ 30
# (measured ~22 with continuous speech; a little headroom).
_EST_MBPS = 30


@dataclass(frozen=True)
class CaptionStyle:
    font: str = "arialbd.ttf"  # file name in the Windows/user fonts or assets/fonts, or a path
    size: int = 70
    uppercase: bool = False
    color: str = "#FFFFFF"
    highlight: str = "color"  # color | box | none
    highlight_color: str = "#FFD400"
    highlight_text: str = "#111111"  # text colour on the box (box mode)
    stroke: int = 6
    stroke_color: str = "#000000"
    position: float | None = None  # vertical centre, fraction of height (default by format)
    max_width: float | None = None  # fraction of the frame width (default by format)
    max_lines: int = 2
    max_words: int = 5
    line_spacing: float = 1.1
    background: str | None = None  # "#RRGGBBAA": a rounded box behind each line (boxed)
    box_pad: float = 0.22  # box: horizontal padding, fraction of the font size
    delay: float = 0.0  # s: cues appear this much after the words start (SRT too)
    max_word: float | None = None  # s: a longer word is shown only for its last max_word seconds
    pause_break: float | None = None  # s: with several words per cue, a pause this long starts a new cue

    @classmethod
    def from_preset(cls, preset: str, **overrides) -> CaptionStyle:
        if preset not in PRESETS:
            raise ValueError(f"unknown caption preset {preset!r} (use: {', '.join(PRESETS)}, off)")
        names = {f.name for f in fields(cls)}
        bad = set(overrides) - names
        if bad:
            raise ValueError(f"unknown caption settings: {', '.join(sorted(bad))}")
        values = dict(PRESETS[preset])
        given = {k: v for k, v in overrides.items() if v is not None}
        values.update(given)
        if preset == "boxed" and values.get("max_words", 5) > 1:
            # boxed phrases (talking-vlog, real-life-vlog): up to N words cut at pauses, on ONE line that
            # fits the frame: fewer words when long ones would not fit (user, 2026-12-20); trimming
            # stretched words is only for word-by-word cues
            if "max_lines" not in given:
                values["max_lines"] = 1
            if "max_word" not in given:
                values["max_word"] = None
        return cls(**values)

    def cue_rules(self) -> CueRules:
        return CueRules(max_duration=3.5 if self.highlight != "none" else 6.0, max_gap=0.6,
                        max_words=self.max_words, comma_break_chars=12, pause_break=self.pause_break)


def find_font(name: str) -> Path:
    p = Path(name)
    if p.is_file():
        return p
    dirs = [project.root() / "assets" / "fonts"]
    if os.environ.get("WINDIR"):
        dirs.append(Path(os.environ["WINDIR"]) / "Fonts")
    if os.environ.get("LOCALAPPDATA"):
        dirs.append(Path(os.environ["LOCALAPPDATA"]) / "Microsoft" / "Windows" / "Fonts")
    dirs += [Path("/usr/share/fonts/truetype/dejavu"), Path("/Library/Fonts")]
    for d in dirs:
        for cand in (name, f"{name}.ttf", f"{name}.otf"):
            if (d / cand).is_file():
                return d / cand
    raise ValueError(f"font not found: {name} (give a path, or put it in assets/fonts/)")


class Renderer:
    """Lays out and draws caption states for one frame size."""

    def __init__(self, style: CaptionStyle, width: int, height: int):
        from PIL import ImageFont

        self.style, self.w, self.h = style, width, height
        portrait = height > width
        k = min(width, height) / 1080
        self.size = max(8, round(style.size * k))
        self.stroke = round(style.stroke * k)
        self.font = ImageFont.truetype(str(find_font(style.font)), self.size)
        self.position = style.position if style.position is not None else (0.70 if portrait else 0.84)
        self.max_width = width * (style.max_width if style.max_width is not None else (0.86 if portrait else 0.80))
        ascent, descent = self.font.getmetrics()
        self.line_h = round((ascent + descent) * style.line_spacing)
        self.space = self.font.getlength(" ")
        self.pad = round(self.size * 0.16)  # box padding
        self._blank: bytes | None = None

    def text(self, t: str) -> str:
        return t.upper() if self.style.uppercase else t

    def layout(self, texts: list[str]) -> list[list[int]] | None:
        if len(texts) > self.style.max_words:
            return None
        widths = [self.font.getlength(self.text(t)) + 2 * self.stroke for t in texts]
        extra = 2 * self.pad if self.style.highlight == "box" else 0
        if self.style.background:
            extra = 2 * round(self.size * self.style.box_pad)
        return wrap(widths, self.space, self.max_width - extra, self.style.max_lines)

    def png(self, img) -> bytes:
        buf = io.BytesIO()
        img.save(buf, "PNG", compress_level=1)
        return buf.getvalue()

    def blank(self) -> bytes:
        from PIL import Image

        if self._blank is None:
            self._blank = self.png(Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0)))
        return self._blank

    def draw(self, cue: Cue, active: int | None):
        """RGBA image of a cue with word `active` highlighted (None: no highlight)."""
        from PIL import Image, ImageDraw

        s = self.style
        img = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        lines = cue.lines or [list(range(len(cue.words)))]
        if s.background:
            return self._draw_boxed(img, d, cue, lines)
        top = round(self.h * self.position - self.line_h * len(lines) / 2)
        for li, line in enumerate(lines):
            texts = [self.text(cue.words[i].text) for i in line]
            widths = [self.font.getlength(t) for t in texts]
            x = (self.w - (sum(widths) + self.space * (len(texts) - 1))) / 2
            y = top + li * self.line_h
            for i, t, wd in zip(line, texts, widths):
                is_active = active == i and s.highlight != "none"
                fill = s.color
                if is_active and s.highlight == "box":
                    l, t_, r, b = d.textbbox((x, y), t, font=self.font)
                    d.rounded_rectangle((l - self.pad, t_ - self.pad, r + self.pad, b + self.pad),
                                        radius=self.pad, fill=s.highlight_color)
                    d.text((x, y), t, font=self.font, fill=s.highlight_text)
                else:
                    if is_active:
                        fill = s.highlight_color
                    d.text((x, y), t, font=self.font, fill=fill,
                           stroke_width=self.stroke, stroke_fill=s.stroke_color)
                x += wd + self.space
        return img

    def _draw_boxed(self, img, d, cue: Cue, lines: list[list[int]]):
        """Each line on its own rounded box; the box height is fixed by the font (not by the letters),
        centred on the capital letters; `position` is the centre of the middle line."""
        from PIL import Image, ImageDraw

        s = self.style
        _, cap_top, _, base = self.font.getbbox("H")  # relative to the text origin
        cap = base - cap_top
        pad_x = round(self.size * s.box_pad)
        above, below = round(cap * 0.43), round(cap * 0.40)  # measured on the user's render
        radius = max(2, round(self.size * 0.12))
        n = len(lines)
        for li, line in enumerate(lines):
            text = " ".join(self.text(cue.words[i].text) for i in line)
            cy = self.h * s.position + (li - (n - 1) / 2) * (cap + above + below + round(self.size * 0.15))
            w = self.font.getlength(text)
            x = (self.w - w) / 2
            y = cy - (cap_top + base) / 2
            l, _, r, _ = d.textbbox((x, y), text, font=self.font)
            box = (round(l - pad_x), round(y + cap_top - above), round(r + pad_x), round(y + base + below))
            layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
            ImageDraw.Draw(layer).rounded_rectangle(box, radius=radius, fill=s.background)
            img.alpha_composite(layer)
            d.text((x, y), text, font=self.font, fill=s.color, stroke_width=self.stroke, stroke_fill=s.stroke_color)
        return img

    def states(self, cues: list[Cue], total: int) -> list[tuple[int, int, Cue | None, int | None]]:
        """(start, end, cue, active word) runs covering frames [0, total)."""
        runs: list[tuple[int, int, Cue | None, int | None]] = []
        pos = 0
        for c in cues:
            if c.start > pos:
                runs.append((pos, c.start, None, None))
            if c.end <= pos:
                continue  # inside the previous cue (overlapping cues): skip it
            if self.style.highlight == "none":
                runs.append((max(c.start, pos), c.end, c, None))
            else:
                for i, w in enumerate(c.words):
                    a = max(c.start if i == 0 else max(w.start, c.start), pos)
                    b = c.words[i + 1].start if i + 1 < len(c.words) else c.end
                    b = min(b, c.end)
                    pos = max(pos, b) if b > a else pos
                    if b > a:
                        runs.append((a, b, c, i))
            pos = max(pos, c.end)
        if pos < total:
            runs.append((pos, total, None, None))
        return runs


def estimate_bytes(width: int, height: int, frames: int, fps: Fraction) -> int:
    secs = frames / float(fps)
    return int(_EST_MBPS * (width * height) / (1080 * 1920) * 1e6 / 8 * secs)


def render_overlay(renderer: Renderer, cues: list[Cue], total: int, fps: Fraction, out: Path,
                   on_progress=None) -> Path:
    """Render the caption layer to `out` (.mov, ProRes 4444 with alpha). Never overwrites."""
    pieces = ((b - a, renderer.blank() if cue is None else renderer.png(renderer.draw(cue, active)))
              for a, b, cue, active in renderer.states(cues, total))
    return encode_layer(pieces, total, fps, out, on_progress, "caption layer")


def encode_layer(pieces, total: int, fps: Fraction, out: Path, on_progress=None, what: str = "layer") -> Path:
    """Encode (frame count, RGBA PNG bytes) pieces as a transparent ProRes 4444 .mov of `total` frames at `fps`.
    Never overwrites; written to a .partial file and checked (frame count, rate) before it gets its name."""
    out = project.check_writable(out)
    if out.exists():
        raise project.UnsafeWriteError(f"refusing to overwrite existing output: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    partial = project.check_writable(out.with_name(out.stem + ".partial.mov"))
    partial.unlink(missing_ok=True)  # leftover from an interrupted run (ours, in output/ or cache/)

    cmd = [find_exe("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error",
           "-f", "image2pipe", "-framerate", f"{fps.numerator}/{fps.denominator}", "-c:v", "png", "-i", "-",
           "-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "-vendor", "apl0",
           "-timecode", "00:00:00:00", "-an", "-f", "mov", str(partial)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    err: list[bytes] = []
    t = threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True)
    t.start()
    done = 0
    try:
        for n, png in pieces:
            for _ in range(n):
                proc.stdin.write(png)
            done += n
            if on_progress:
                on_progress(done / max(1, total))
        proc.stdin.close()
        proc.wait()
    except BaseException:
        proc.kill()
        proc.wait()
        partial.unlink(missing_ok=True)
        raise
    t.join(timeout=5)
    if proc.returncode != 0:
        partial.unlink(missing_ok=True)
        raise ToolError(f"ffmpeg failed rendering the {what}:\n{b''.join(err).decode('utf-8', 'replace')[-2000:]}")

    from vedit.probe import probe

    info = probe(partial, use_cache=False)
    if info.frames != total or info.frame_rate != fps:
        partial.unlink(missing_ok=True)
        raise ToolError(f"{what} failed verification: {info.frames} frames @ {info.fps}, "
                        f"expected {total} @ {fps}")
    os.replace(partial, out)
    return out

