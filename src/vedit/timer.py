"""Workout timer layer: total time since the watch started (white) and accumulated rest (red).

The user's published workout videos show two lines of digital digits at the top centre: the total time
since "corre tiempo" and, in red, the time spent not exercising. Measured on Dia92.mov (2026-12-12):
MM:SS, white line centred at 15% of the height, red at 20%, digits ~5.5% of the width tall, a thin dark
outline. The user's rules (2026-12-12): rest is all the time he is not doing an exercise; in sped-up clips
the numbers run as fast as the clip (they show real recorded time); visible from the watch-start segment
until the segment before the after poses (plan `timer: {"start", "end"}`); frozen at the end of the
last set.

Deterministic (rule 4). Real time comes from the source clock: the camera's embedded start timecode
(DJI clips, time of day) plus the position in the clip, or the sources back to back when a source has
no timecode. Exercise time = the digest's set segments (also the ones the plan cuts).

The digits are drawn as seven-segment shapes with Pillow (no font needed) and the layer is a transparent
ProRes 4444 video (vedit.captions.encode_layer) placed over the timer range, on the top track.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from fractions import Fraction

from vedit.timeline import Clip, Timeline

# segments a-g of each digit:  a top, b top right, c bottom right, d bottom, e bottom left, f top left, g middle
SEGMENTS = {"0": "abcdef", "1": "bc", "2": "abged", "3": "abgcd", "4": "fgbc", "5": "afgcd", "6": "afgedc",
            "7": "abc", "8": "abcdefg", "9": "abcdfg"}


@dataclass(frozen=True)
class TimerStyle:
    total_x: float = 0.5  # centre of the lines (fraction of the width; job workout.timer_position)
    total_y: float = 0.15  # centre of the white line (fraction of the height)
    rest_y: float = 0.20  # centre of the red line
    digit: float = 0.056  # digit height (fraction of the width)
    total_color: tuple = (245, 245, 245, 255)
    rest_color: tuple = (180, 0, 0, 255)
    outline_color: tuple = (20, 20, 20, 230)
    show_rest: bool = True  # False: only the white total (job workout.timer_rest: false; user, Day 100)


@dataclass(frozen=True)
class Run:
    a: int  # timeline frames [a, b)
    b: int
    total: str
    rest: str


def mmss(seconds: float) -> str:
    s = max(0, int(seconds + 1e-6))
    return f"{s // 60:02d}:{s % 60:02d}"


# ---------------------------------------------------------------- the clock


class Clock:
    """Real (recorded) time of source positions: embedded start timecode + position, or sources back to back."""

    def __init__(self, sources: list):
        self.paths: dict[str, int] = {}
        self.offset: list[float] = []
        self.rate: list[Fraction] = []
        use_tc = all(m.timecode for m in sources)
        run = 0.0
        for i, m in enumerate(sources):
            rate = m.frame_rate or Fraction(30)
            self.rate.append(rate)
            self.offset.append(float(Fraction(m.tc_frames) / rate) if use_tc else run)
            run += m.duration or 0.0
            self.paths[m.path] = i

    def at(self, source: int, frame: float) -> float:
        return self.offset[source] + frame / float(self.rate[source])


def _source_frame(c: Clip, f: int, fps: Fraction) -> float:
    """Source frame (at the media rate) shown at timeline frame f of clip c (speed included)."""
    return c.src_in + (f - c.rec_in) * c.src_frames(fps) / c.duration if c.duration else c.src_in


def runs(tl: Timeline, start: int, end: int, clock: Clock, source_of: dict[str, int],
         sets: list[tuple[int, int, int]]) -> list[Run]:
    """Timer values for timeline frames [start, end): (total, rest) as MM:SS, in runs of equal display.

    source_of: V1 media path -> source index (originals and linked edit copies). sets: (source, a, b)
    exercise spans in source frames. The timer starts at the source position shown at `start` and freezes
    at the end of the last set before the position shown at `end - 1`."""
    v1 = [c for c in tl.track("V1") if c.media.path in source_of]
    clip_at = lambda f: next((c for c in v1 if c.rec_in <= f < c.rec_out), None)  # noqa: E731

    def real(f: int) -> float | None:
        c = clip_at(f)
        return None if c is None else clock.at(source_of[c.media.path], _source_frame(c, f, tl.fps))

    first = next((real(f) for f in range(start, end) if real(f) is not None), None)
    if first is None:
        return []
    last = next((real(f) for f in range(end - 1, start - 1, -1) if real(f) is not None), first)
    spans = sorted((clock.at(s, a), clock.at(s, b)) for s, a, b in sets)
    spans = [(a, b) for a, b in spans if b > first]
    freeze = max((b for a, b in spans if a < last), default=last)

    def values(t: float) -> tuple[str, str]:
        t = min(t, freeze)
        total = max(0.0, t - first)
        work = sum(max(0.0, min(b, t) - max(a, first)) for a, b in spans)
        return mmss(total), mmss(total - work)

    out: list[Run] = []
    shown = values(first)
    for f in range(start, end):
        t = real(f)
        if t is not None:
            shown = values(t)
        if out and (out[-1].total, out[-1].rest) == shown and out[-1].b == f:
            out[-1] = Run(out[-1].a, f + 1, *shown)
        else:
            out.append(Run(f, f + 1, *shown))
    return out


# ---------------------------------------------------------------- drawing


class Renderer:
    """Draws timer states (two MM:SS lines of seven-segment digits) for one frame size."""

    def __init__(self, style: TimerStyle, width: int, height: int):
        self.s, self.w, self.h = style, width, height
        self.dh = max(8, round(style.digit * width))  # digit height
        self.dw = round(self.dh * 0.56)
        self.t = max(2, round(self.dh * 0.15))  # segment thickness
        self.gap = max(1, round(self.dh * 0.16))
        self.outline = max(1, round(self.dh * 0.05))
        self._cache: dict[tuple[str, str], bytes] = {}

    def _segments(self, x: int, y: int, ch: str) -> list[list[tuple[float, float]]]:
        """Polygons of one character whose top-left corner is (x, y)."""
        t, w, h, k = self.t, self.dw, self.dh, self.t / 2
        if ch == ":":
            d = t
            cx = x + d
            return [[(cx - d / 2, y + h * 0.3 - d / 2), (cx + d / 2, y + h * 0.3 - d / 2),
                     (cx + d / 2, y + h * 0.3 + d / 2), (cx - d / 2, y + h * 0.3 + d / 2)],
                    [(cx - d / 2, y + h * 0.7 - d / 2), (cx + d / 2, y + h * 0.7 - d / 2),
                     (cx + d / 2, y + h * 0.7 + d / 2), (cx - d / 2, y + h * 0.7 + d / 2)]]

        def hseg(yc):  # horizontal segment centred on y = yc, pointed ends
            return [(x + k, yc), (x + t, yc - k), (x + w - t, yc - k), (x + w - k, yc), (x + w - t, yc + k), (x + t, yc + k)]

        def vseg(xc, y0, y1):  # vertical segment centred on x = xc
            return [(xc, y0 + k), (xc + k, y0 + t), (xc + k, y1 - t), (xc, y1 - k), (xc - k, y1 - t), (xc - k, y0 + t)]

        top, mid, bot = y + k, y + h / 2, y + h - k
        shapes = {"a": hseg(top), "g": hseg(mid), "d": hseg(bot),
                  "f": vseg(x + k, top, mid), "b": vseg(x + w - k, top, mid),
                  "e": vseg(x + k, mid, bot), "c": vseg(x + w - k, mid, bot)}
        return [shapes[s] for s in SEGMENTS.get(ch, "")]

    def _width(self, text: str) -> int:
        return sum((2 * self.t if ch == ":" else self.dw) for ch in text) + self.gap * (len(text) - 1)

    def draw(self, total: str, rest: str):
        from PIL import Image, ImageDraw, ImageFilter

        img = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0))
        mask = Image.new("L", (self.w, self.h), 0)
        md = ImageDraw.Draw(mask)
        colored = []
        lines = [(total, self.s.total_y, self.s.total_color)]
        if self.s.show_rest:
            lines.append((rest, self.s.rest_y, self.s.rest_color))
        for text, yc, color in lines:
            x = round(self.s.total_x * self.w - self._width(text) / 2)
            y = round(yc * self.h - self.dh / 2)
            polys = []
            for ch in text:
                polys += self._segments(x, y, ch)
                x += (2 * self.t if ch == ":" else self.dw) + self.gap
            for p in polys:
                md.polygon(p, fill=255)
            colored.append((polys, color))
        if self.outline:
            mask = mask.filter(ImageFilter.MaxFilter(2 * self.outline + 1))
            img.paste(Image.new("RGBA", img.size, self.s.outline_color), (0, 0), mask)
        d = ImageDraw.Draw(img)
        for polys, color in colored:
            for p in polys:
                d.polygon(p, fill=color)
        return img

    def blank(self) -> bytes:
        """A fully transparent frame."""
        from PIL import Image

        if ("", "") not in self._cache:
            buf = io.BytesIO()
            Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0)).save(buf, "PNG", compress_level=1)
            self._cache[("", "")] = buf.getvalue()
        return self._cache[("", "")]

    def png(self, total: str, rest: str) -> bytes:
        key = (total, rest if self.s.show_rest else "-")
        if key not in self._cache:
            buf = io.BytesIO()
            self.draw(total, rest).save(buf, "PNG", compress_level=1)
            self._cache[key] = buf.getvalue()
        return self._cache[key]


def frames(renderer: Renderer, rs: list[Run], start: int):
    """(frame count, PNG) pieces of a layer that starts at timeline frame `start`."""
    for r in rs:
        yield r.b - r.a, renderer.png(r.total, r.rest)
