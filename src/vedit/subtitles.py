"""Words on the timeline: re-timing through the cut, cue building, SRT.

Words come from the cached transcript of each *original* source (seconds
from its first video frame). They are mapped onto the timeline through the
V1 clips of the internal Timeline model, not through the silence report, so
the same code works for any cut or re-ordering (LLM plans in milestone 6).

Rules:
  - a word belongs to the V1 clip that contains its midpoint, and is clipped
    to that clip's edges (a word cut in half by a jump cut stays readable)
  - words whose midpoint is in removed material are dropped and reported
    (usually speech that the silence cut removed: worth a look)
  - all times are integer timeline frames; SRT times are timeline-relative
    (Resolve places them from the timeline start, see resolve_notes §8)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Callable

from vedit.timeline import Timeline
from vedit.transcribe import Word, srt_time

SENTENCE_END = (".", "?", "!", "…")
CLAUSE_END = (",", ";", ":")


@dataclass
class TlWord:
    start: int  # timeline frame (inclusive)
    end: int  # timeline frame (exclusive)
    text: str
    prob: float
    source: str  # media path of the V1 clip it plays in
    src_start: float  # original time in the source (s), for reports
    seg_end: bool = False  # Whisper phrase break after this word


@dataclass
class DroppedWord:
    source: str
    src_start: float
    src_end: float
    text: str


@dataclass
class Cue:
    start: int
    end: int
    words: list[TlWord]
    lines: list[list[int]] = field(default_factory=list)  # word indices per line

    @property
    def text(self) -> str:
        lines = self.lines or [list(range(len(self.words)))]
        return "\n".join(" ".join(self.words[i].text for i in line) for line in lines)


# ---------------------------------------------------------------- re-timing


def retime(tl: Timeline, words_by_source: dict[str, list[Word]]) -> tuple[list[TlWord], list[DroppedWord]]:
    """Map source words onto timeline frames through the V1 clips."""
    fps = tl.fps
    out: list[TlWord] = []
    used: set[tuple[str, int]] = set()
    for c in tl.track("V1"):
        words = words_by_source.get(c.media.path)
        if not words:
            continue
        rate = c.media.frame_rate or fps
        s0 = float(Fraction(c.src_in) / rate)
        s1 = s0 + float(Fraction(c.src_frames(fps)) / rate)
        for i, w in enumerate(words):
            mid = (w.start + w.end) / 2
            if not (s0 <= mid < s1):
                continue
            a = c.rec_in + round((max(w.start, s0) - s0) * fps / c.speed)
            b = c.rec_in + round((min(w.end, s1) - s0) * fps / c.speed)
            a = min(max(a, c.rec_in), c.rec_out - 1)
            b = min(max(b, a + 1), c.rec_out)
            out.append(TlWord(a, b, w.text, w.prob, c.media.path, w.start, w.seg_end))
            used.add((c.media.path, i))

    out.sort(key=lambda w: (w.start, w.end))
    for prev, nxt in zip(out, out[1:]):  # Whisper words can overlap slightly
        if prev.end > nxt.start:
            prev.end = max(prev.start + 1, nxt.start)

    on_timeline = {c.media.path for c in tl.track("V1")}
    dropped = [
        DroppedWord(path, w.start, w.end, w.text)
        for path, words in words_by_source.items() if path in on_timeline
        for i, w in enumerate(words) if (path, i) not in used
    ]
    return out, dropped


# ---------------------------------------------------------------- line layout


def adjust_timing(words: list[TlWord], fps: Fraction, delay: float = 0.0, max_word: float | None = None,
                  total: int | None = None) -> list[TlWord]:
    """Display timing of the words (captions + SRT), not the cut.

    max_word: a word longer than this (s) keeps only its last max_word seconds (Whisper
    often stretches a word's start over the pause before it). delay: every word appears
    (and goes) this many seconds later. Words pushed past `total` are clipped or dropped.
    """
    from dataclasses import replace

    d = round(delay * fps)
    cap = round(max_word * fps) if max_word else None
    out = []
    for w in words:
        start, end = w.start, w.end
        if cap and end - start > cap:
            start = end - cap
        start, end = start + d, end + d
        if total is not None:
            end = min(end, total)
        if out and start < out[-1].end:  # Whisper words can overlap by a frame: never two at once
            start = out[-1].end
        if end > start:
            out.append(replace(w, start=start, end=end))
    return out


def wrap(widths: list[float], space: float, max_width: float, max_lines: int) -> list[list[int]] | None:
    """Split words into at most max_lines lines no wider than max_width.

    Uses the fewest lines possible; with two lines, the break is chosen so the
    lines are as even as possible. A single over-long word still gets its own
    line. Returns None if the words do not fit.
    """
    n = len(widths)
    if n == 0:
        return []

    def width(a: int, b: int) -> float:
        return sum(widths[a:b]) + space * (b - a - 1)

    # greedy: fewest lines
    lines, start = [], 0
    for i in range(1, n + 1):
        if i == n or (i > start and width(start, i + 1) > max_width):
            lines.append(list(range(start, i)))
            start = i
    if len(lines) > max_lines:
        return None
    if len(lines) == 2:  # balance two lines (never wider than the greedy split)
        best = min(range(1, n), key=lambda k: max(width(0, k), width(k, n)))
        lines = [list(range(0, best)), list(range(best, n))]
    return lines


def char_layout(max_chars: int, max_lines: int) -> Callable[[list[str]], list[list[int]] | None]:
    """Layout by character count (SRT)."""
    def layout(texts: list[str]) -> list[list[int]] | None:
        return wrap([len(t) for t in texts], 1, max_chars, max_lines)
    return layout


# ---------------------------------------------------------------- cues


@dataclass(frozen=True)
class CueRules:
    max_duration: float = 6.0  # s
    max_gap: float = 0.7  # a pause longer than this starts a new cue (s)
    linger: float = 0.25  # keep the cue up after its last word (s)
    min_duration: float = 0.6  # s
    max_words: int = 99
    comma_break_chars: int = 28  # break after , ; : or a Whisper phrase end once the cue has this many characters


SRT_RULES = CueRules()
SRT_MAX_CHARS = {"portrait": 32, "square": 36, "landscape": 42}


def build_cues(
    words: list[TlWord],
    fps: Fraction,
    layout: Callable[[list[str]], list[list[int]] | None],
    rules: CueRules = SRT_RULES,
    timeline_end: int | None = None,
) -> list[Cue]:
    """Group timeline words into cues that fit the layout, then time them."""
    sec = lambda s: int(round(s * fps))  # noqa: E731
    groups: list[list[TlWord]] = []
    cur: list[TlWord] = []
    for w in words:
        if cur:
            last = cur[-1]
            chars = sum(len(x.text) + 1 for x in cur)
            if (
                w.start - last.end > sec(rules.max_gap)
                or w.source != last.source
                or w.end - cur[0].start > sec(rules.max_duration)
                or len(cur) >= rules.max_words
                or last.text.endswith(SENTENCE_END)
                or ((last.text.endswith(CLAUSE_END) or last.seg_end) and chars >= rules.comma_break_chars)
                or layout([x.text for x in cur + [w]]) is None
            ):
                groups.append(cur)
                cur = []
        cur.append(w)
    if cur:
        groups.append(cur)

    cues = [Cue(g[0].start, g[-1].end, g, layout([x.text for x in g]) or [list(range(len(g)))]) for g in groups]
    end_limit = timeline_end if timeline_end is not None else (cues[-1].end + sec(rules.linger) if cues else 0)
    for i, c in enumerate(cues):
        nxt = cues[i + 1].start if i + 1 < len(cues) else end_limit
        want = max(c.end + sec(rules.linger), c.start + sec(rules.min_duration))
        c.end = max(min(want, nxt), c.start + 1)  # never overlaps the next cue
    return cues


def to_srt(cues: list[Cue], fps: Fraction) -> str:
    blocks = [
        f"{i}\n{srt_time(float(c.start / fps))} --> {srt_time(float(c.end / fps))}\n{c.text}\n"
        for i, c in enumerate(cues, 1)
    ]
    return "\n".join(blocks)
