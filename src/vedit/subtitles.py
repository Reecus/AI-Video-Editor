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
            if c.video_only:  # picture only (a set, a muted segment): its words are not heard, not "dropped"
                used.add((c.media.path, i))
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


def outside(words: list[TlWord], spans: list[tuple[int, int]]) -> list[TlWord]:
    """The words that do not overlap any [start, end) frame span (e.g. while a title is on screen)."""
    return [w for w in words if not any(a < w.end and w.start < b for a, b in spans)]


def clear_of(cues: list[Cue], spans: list[tuple[int, int]]) -> list[Cue]:
    """Cues kept off these [start, end) frame spans: a cue that lingers into one ends where it starts,
    a cue that starts inside one is dropped."""
    out = []
    for c in cues:
        for a, b in spans:
            if c.start < b and a < c.end:
                if c.start >= a:
                    break
                c.end = a
        else:
            out.append(c)
    return out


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


def onset_levels(env, starts: list[float], below: float = 18.0, above_floor: float = 10.0,
                 quiet: float = 8.0, strong: float = 8.0) -> tuple[float, float, float] | None:
    """(voice, quiet, strong) thresholds in dB for one source's loudness envelope: voice = the speech
    level (median peak of the first 0.2 s of its words) minus `below`, at least `above_floor` over the
    noise floor (10th percentile); quiet = within `quiet` dB of the floor; strong = the speech level
    minus `strong` (a word's own voice, not the fading tail of the word before)."""
    import statistics

    if env is None or not env.db or not starts:
        return None
    peaks = [max(env.db[int(s / env.step):int(s / env.step) + 4] or [-90.0]) for s in starts]
    floor = sorted(env.db)[len(env.db) // 10]
    level = statistics.median(peaks)
    return max(level - below, floor + above_floor), floor + quiet, level - strong


def onset_shift(env, start: float, end: float, levels: tuple[float, float, float], min_left: float = 0.12) -> float:
    """Seconds from a word's Whisper start to where its voice starts (0 = already on it).

    Whisper often puts the start of the first word after a pause inside the pause (user, 2026-12-20).
    A word that starts on strong voice is where it should be. One that starts quiet, or on the fading
    tail of the word before (below the strong level), starts at the first voiced window after its first
    quiet window; never later than `min_left` s before its end.
    """
    thr, quiet, strong = levels
    k0 = int(start / env.step)
    k_max = int((start + max(0.0, end - start - min_left)) / env.step)
    k_end = min(int(end / env.step), len(env.db) - 1)
    q = next((i for i in range(k0, min(k_max, k_end) + 1) if env.db[i] < quiet), None)
    lead_in = env.db[k0 + 1:q] if q is not None else []  # k0 itself may still be the word before
    if q is not None and env.db[k0] < quiet:
        first = q
    elif q is not None and not any(v >= strong for v in lead_in):
        first = q  # only a fading tail before the quiet: not this word
    else:
        first = k0  # starts on its own voice
    k = next((i for i in range(first, k_end + 1) if env.db[i] >= thr), k0)
    k = min(k, k_max)  # the voice starts late in the word: as late as the word allows
    return max(0.0, k * env.step - start) if k > k0 else 0.0


def snap_onsets(words: list[TlWord], envs: dict, fps: Fraction, min_left: float = 0.12) -> tuple[list[TlWord], int]:
    """Timeline words that start when the voice does (see onset_shift). `envs`: source path ->
    loudness envelope (vedit.zooms.Envelope: `db` per `step` s from the first video frame).
    Returns (words, how many moved). Transcripts are snapped at the source already (vedit.cli,
    snap_source_words); this catches what is left."""
    levels = {p: onset_levels(e, [w.src_start for w in words if w.source == p]) for p, e in envs.items()}
    out, moved = [], 0
    for w in words:
        env, lv = envs.get(w.source), levels.get(w.source)
        if env is None or lv is None:
            out.append(w)
            continue
        dur = float((w.end - w.start) / fps)
        shift = int(round(onset_shift(env, w.src_start, w.src_start + dur, lv, min_left) * fps))
        if shift > 0:
            moved += 1
            w = TlWord(w.start + shift, w.end, w.text, w.prob, w.source, w.src_start + shift / float(fps), w.seg_end)
        out.append(w)
    return out, moved


def snap_source_words(words: list, env, min_left: float = 0.12) -> int:
    """Transcript words (source seconds, `start` / `end`, changed in place) that start with their voice:
    the digest and the silence cut then keep no pause before them. A word still far longer than its
    letters after that (Whisper stretched it over a filler, 'yyyy' / 'mi... eeh') ends at a plausible
    length: the rest becomes a gap the job's silence.word_gap cuts. Returns how many moved."""
    lv = onset_levels(env, [w.start for w in words])
    if lv is None:
        return 0
    moved = 0
    for w in words:
        s = onset_shift(env, w.start, w.end, lv, min_left)
        if s > 0:
            w.start = round(w.start + s, 3)
            moved += 1
        letters = sum(c.isalnum() for c in w.text)
        if w.end - w.start > 0.12 * letters + 0.8:  # vedit.transcribe.stretched
            w.end = round(w.start + 0.1 * letters + 0.35, 3)
            moved += s <= 0
    return moved


@dataclass(frozen=True)
class CueRules:
    max_duration: float = 6.0  # s
    max_gap: float = 0.7  # a pause longer than this starts a new cue (s)
    linger: float = 0.25  # keep the cue up after its last word (s)
    min_duration: float = 0.6  # s
    max_words: int = 99
    comma_break_chars: int = 28  # break after , ; : or a Whisper phrase end once the cue has this many characters
    pause_break: float | None = None  # a shorter pause (s) that also breaks, once the cue has 2+ words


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
                or (rules.pause_break and len(cur) >= 2 and w.start - last.end >= sec(rules.pause_break))
                or w.source != last.source
                # a cut between them: more than a pause of the original was left out, or the plan
                # jumps (a hook, a moved segment): never one box across it
                or abs((w.src_start - last.src_start) - float((w.start - last.start) / fps)) > rules.max_gap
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
