"""LLM digest (milestone 6): the footage as numbered segments in a compact text.

A segment is the unit an edit plan picks, drops and re-orders:
  - speech: a sentence (Whisper words grouped at sentence ends, long pauses,
    or a length limit), with the silence cut already applied inside it
  - nonspeech: kept material without words of at least `nonspeech_min`
    seconds (action, ambience), split into pieces of at most `nonspeech_max`
  - untranscribed: kept material of a source without a transcript
  - set: an exercise set (workout videos, vedit.motion), kept whole
  - work: build / process videos (job `timelapse`): everything without speech, kept whole (no silence
    cut) in pieces of at most `timelapse.chunk` s, with how much moves in it; the plan plays it sped up

Neighbouring speech segments split the pause between them at its midpoint,
so playing adjacent segments in their original order gives the silence cut,
minus short wordless pieces cut off from the speech by a removed silence
(breaths, clicks): those are grouped into a nonspeech segment when they add
up to `nonspeech_min`, else left out (milestone 1 backlog: tiny clips).
`clips` are the kept source frames (silence cut) of a segment: the build
plays those.

The digest is written once per content (`<name>_digest_<hash>.json` + `.md`
in edit_plans/<name>/). The JSON is the contract between the plan and the
build: the plan names the digest hash, the build uses its frames. The .md is
the only thing the LLM reads (rule 5: compact text with IDs, no raw data).
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field, fields
from fractions import Fraction
from pathlib import Path

from vedit import project
from vedit.probe import MediaInfo
from vedit.subtitles import CLAUSE_END, SENTENCE_END
from vedit.timecode import fmt_hms, fps_label, parse_fps
from vedit.transcribe import Word

DIGEST_VERSION = 1
LOW_PROB = 0.5
OWNED = ("set", "work")  # kinds kept whole (no silence cut) that own exactly their frames


@dataclass(frozen=True)
class SegmentRules:
    max_gap: float = 0.8  # s of pause that ends a sentence segment
    max_len: float = 15.0  # s: past this, break at the next comma / Whisper phrase end
    hard_len: float = 30.0  # s: past this, break at the next word
    nonspeech_min: float = 1.5  # s of kept material without words that becomes its own segment
    nonspeech_max: float = 8.0  # s, longer stretches are split into equal pieces
    edge: float = 0.3  # s of a pause that always stays with the speech next to it
    word_pad: float = 0.08  # s kept around a word the silence cut had removed
    word_gap: float | None = None  # s: a longer wordless gap between two words of a segment is cut (fillers)
    gap_pad: float = 0.1  # s of such a gap kept next to each word

    @classmethod
    def from_job(cls, job) -> SegmentRules:
        s = getattr(job, "silence", None)
        kw = {}
        if s is not None and s.sentence_gap:
            kw["max_gap"] = s.sentence_gap
        if s is not None and s.word_gap:
            kw["word_gap"] = s.word_gap
        return cls(**kw)


@dataclass
class DSource:
    path: str
    name: str
    hash: str
    fps: str
    frames: int
    duration: float
    transcribed: bool


@dataclass
class DSegment:
    id: str
    kind: str  # speech | nonspeech | untranscribed | set (an exercise set, vedit.motion) | work (timelapse)
    source: int  # index into Digest.sources
    span: tuple[int, int]  # source frames [a, b) owned by this segment
    clips: list[tuple[int, int]]  # kept source frames inside the span (what is played)
    text: str = ""
    words: int = 0
    low: int = 0  # low-confidence words
    retake_of: str | None = None  # an earlier segment that says nearly the same
    # set segments: the first rep (source frames), seconds per rep, reps counted, regularity 0-1
    rep: tuple[int, int] | None = None
    period: float = 0.0
    reps: int = 0
    score: float = 0.0
    # work segments: mean picture change between samples 1 s apart, and first-to-last change (vedit.motion)
    motion: float | None = None
    change: float | None = None

    def frames(self) -> int:
        return sum(b - a for a, b in self.clips)


@dataclass
class DAsset:
    id: str  # B01 (b-roll), I01 (image)
    group: str  # broll | images
    path: str
    name: str
    kind: str  # video | image
    duration: float  # s (0 for images)
    width: int | None
    height: int | None
    hash: str


@dataclass
class Digest:
    name: str
    job_file: str | None
    fps: str  # timeline rate "30000/1001"
    format: str
    size: tuple[int, int]
    target_duration: float | None  # s
    language: str | None
    brief: str
    style: dict
    silence: dict
    sources: list[DSource]
    segments: list[DSegment]
    assets: list[DAsset] = field(default_factory=list)
    music: dict | None = None  # {"name", "duration", "tempo"}: information only
    rescued_words: int = 0  # words the silence cut removed, added back to their segment
    workout: dict | None = None  # job.workout when sets were searched (speeds for the set treatments)
    left_out_s: float = 0.0  # short wordless pieces (breaths, noises) not in any segment
    timelapse: dict | None = None  # job.timelapse when work segments were made (default speed)
    outro: dict | None = None  # {"name", "path", "hash", "duration", "frames", "fps"}: played after the plan
    # workout videos: jumps filmed before he first speaks, for a drop-in intro (vedit.dropin; jump dicts)
    jumps: list[dict] | None = None
    version: int = DIGEST_VERSION
    hash: str = ""

    @property
    def frame_rate(self) -> Fraction:
        return parse_fps(self.fps)

    def segment(self, sid: str) -> DSegment | None:
        return self._index().get(sid)

    def _index(self) -> dict[str, DSegment]:
        if getattr(self, "_idx", None) is None or len(self._idx) != len(self.segments):
            self._idx = {s.id: s for s in self.segments}
        return self._idx

    def asset(self, aid: str) -> DAsset | None:
        return next((a for a in self.assets if a.id == aid), None)

    def jump(self, jid: str):
        """The drop-in jump with this ID (vedit.dropin.Jump), or None."""
        from vedit import dropin
        hit = next((j for j in self.jumps or [] if j["id"] == jid), None)
        return dropin.jump_from_dict(hit) if hit else None

    def tl_frames(self, seg: DSegment) -> int:
        """Timeline frames a segment takes (its clips at the timeline rate)."""
        rate = parse_fps(self.sources[seg.source].fps)
        fps = self.frame_rate
        if rate == fps:
            return seg.frames()
        return sum(round(Fraction(b - a) * fps / rate) for a, b in seg.clips)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("_idx", None)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> Digest:
        d = dict(d)
        d["size"] = tuple(d["size"])
        d["sources"] = [DSource(**s) for s in d["sources"]]
        d["segments"] = [DSegment(**{**s, "span": tuple(s["span"]), "clips": [tuple(c) for c in s["clips"]],
                                     "rep": tuple(s["rep"]) if s.get("rep") else None})
                         for s in d["segments"]]
        d["assets"] = [DAsset(**a) for a in d.get("assets", [])]
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})  # older digests: extra keys ignored


# ---------------------------------------------------------------- segmentation


def sentences(words: list[Word], rules: SegmentRules) -> list[list[Word]]:
    """Group words into sentence segments.

    A sentence ends at . ? ! …, at a pause of max_gap, or at a Whisper phrase
    break followed by a capitalised word (unpunctuated transcripts). Long ones
    break at the next comma / phrase break after max_len, or anywhere after hard_len.
    """
    groups: list[list[Word]] = []
    cur: list[Word] = []
    for w in words:
        if cur:
            last = cur[-1]
            length = last.end - cur[0].start
            if (
                w.start - last.end >= rules.max_gap
                or last.text.endswith(SENTENCE_END)
                or (last.seg_end and w.text[:1].isupper())
                or length >= rules.hard_len
                or (length >= rules.max_len and (last.text.endswith(CLAUSE_END) or last.seg_end))
            ):
                groups.append(cur)
                cur = []
        cur.append(w)
    if cur:
        groups.append(cur)
    return groups


def trim_word_gaps(clips: list[tuple[int, int]], ws: list[Word], rate: Fraction,
                   rules: SegmentRules) -> list[tuple[int, int]]:
    """A speech segment's clips without its fillers: wordless gaps longer than rules.word_gap between
    two words (gap_pad kept next to each word), and the material before its first / after its last
    word kept to rules.edge. Fillers are voiced, so the silence cut leaves them in; Whisper writes no
    word for them."""
    pad, edge = round(rules.gap_pad * rate), round(rules.edge * rate)
    a = int(ws[0].start * rate)
    b = -int(-ws[-1].end * rate // 1)
    clips = _intersect(clips, a - edge, b + edge)
    taken = []
    for w1, w2 in zip(ws, ws[1:]):
        if w2.start - w1.end > rules.word_gap:
            x, y = -int(-w1.end * rate // 1) + pad, int(w2.start * rate) - pad
            if y > x:
                taken.append((x, y))
    return _subtract(clips, taken) if taken else clips


def _intersect(keeps: list[tuple[int, int]], a: int, b: int) -> list[tuple[int, int]]:
    return [(max(x, a), min(y, b)) for x, y in keeps if min(y, b) > max(x, a)]


def _subtract(keeps: list[tuple[int, int]], taken: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Kept frames not covered by `taken` (both sorted, non-overlapping)."""
    out = []
    for x, y in keeps:
        cur = x
        for a, b in taken:
            if b <= cur or a >= y:
                continue
            if a > cur:
                out.append((cur, a))
            cur = max(cur, b)
        if cur < y:
            out.append((cur, y))
    return out


def _split_even(a: int, b: int, max_len: int) -> list[tuple[int, int]]:
    n = max(1, -(-(b - a) // max_len))
    edges = [a + round((b - a) * k / n) for k in range(n + 1)]
    return list(zip(edges, edges[1:]))


def _pack(clips: list[tuple[int, int]], max_len: int) -> list[list[tuple[int, int]]]:
    """Clips in groups of at most max_len frames (long clips split evenly)."""
    pieces = [p for x, y in clips for p in _split_even(x, y, max_len)]
    groups: list[list[tuple[int, int]]] = [[]]
    for p in pieces:
        if groups[-1] and sum(b - a for a, b in groups[-1]) + p[1] - p[0] > max_len:
            groups.append([])
        groups[-1].append(p)
    return [g for g in groups if g]


@dataclass(frozen=True)
class WorkSpan:
    """A wordless stretch kept whole for a timelapse (source frames)."""
    a: int
    b: int


def work_spans(words: list[Word] | None, frames: int, rate: Fraction, rules: SegmentRules, min_work: float,
               chunk: float) -> list[WorkSpan]:
    """Timelapse material of one source: the stretches between spoken sentences (`edge` away from them) of
    at least `min_work` s (at the clip's start or end, `nonspeech_min` is enough), in even pieces of at most
    `chunk` s. A source without words is all work."""
    f = lambda x: round(x * rate)  # noqa: E731
    edge = f(rules.edge)
    cores = [(max(0, int(g[0].start * rate)), min(frames, -int(-g[-1].end * rate // 1)))
             for g in sentences(words or [], rules)]
    out: list[WorkSpan] = []
    prev = None
    for a, b in cores + [(frames, frames)]:
        x = 0 if prev is None else prev + edge
        y = frames if a >= frames else a - edge
        at_edge = prev is None or a >= frames
        if y - x >= (f(rules.nonspeech_min) if at_edge else f(min_work)):
            out += [WorkSpan(p, q) for p, q in _split_even(x, y, max(1, f(chunk)))]
        prev = b if prev is None else max(prev, b)
    return out


def segment_source(words: list[Word] | None, keeps: list[tuple[int, int]], frames: int, rate: Fraction,
                   rules: SegmentRules, min_clip: int = 1, sets: list | None = None) -> tuple[list[dict], int, int]:
    """Segments of one source, in source frames.

    Returns (segments, words added back that the silence cut removed, frames
    of short wordless pieces left out). Each segment: {"kind", "span", "clips", "words"}.

    1. speech: one per sentence; its span reaches to the middle of the pause
       to its neighbours, its clips are the kept frames in the span that come
       within `edge` of its words
    2. long wordless stretches (>= nonspeech_min, one kept piece) are cut out
       of the pauses first and become nonspeech segments
    3. what is left (short noises, breaths, separated from the speech by a
       removed silence) is grouped per pause: a nonspeech segment if the group
       has nonspeech_min in total, else left out
    4. sets (vedit.motion.SetInfo, workout videos): kept whole (no silence cut), never split; the
       silence-cut material inside them belongs to no other segment
    5. work spans (WorkSpan, timelapse) are handled like sets, as kind "work"
    """
    f = lambda s: round(s * rate)  # noqa: E731
    ns_min, ns_max, edge = f(rules.nonspeech_min), max(1, f(rules.nonspeech_max)), f(rules.edge)

    if words is None and sets and all(isinstance(x, WorkSpan) for x in sets):
        words = []  # timelapse: a source without sound is all work
    if words is None:  # no transcript: the kept pieces themselves
        segs = [{"kind": "untranscribed", "span": g_span, "clips": g, "words": []}
                for x, y in keeps if y - x >= min_clip
                for g in _pack([(x, y)], ns_max) for g_span in [(g[0][0], g[-1][1])]]
        return segs, 0, 0

    items: list[tuple[int, int, str, list[Word]]] = []  # (core start, core end, kind, words)
    for g in sentences(words, rules):
        a = max(0, int(g[0].start * rate))
        b = min(frames, max(a + 1, -int(-g[-1].end * rate // 1)))
        items.append((a, b, "speech", g))
    cores = [(a, b) for a, b, _, _ in items]
    set_of: dict[tuple[int, int], object] = {}
    for s in sets or []:
        free = _subtract([(s.a, s.b)], cores)  # a set never takes speech
        if free:
            a, b = max(free, key=lambda r: r[1] - r[0])
            if b - a >= (1 if isinstance(s, WorkSpan) else ns_min):
                set_of[(a, b)] = s
                items.append((a, b, "work" if isinstance(s, WorkSpan) else "set", []))
    if set_of:
        keeps = _subtract(keeps, sorted(set_of))

    bounds = [(0, 0, False)] + [(a, b, True) for a, b in cores] + [(frames, frames, False)]
    for (_, prev_end, ps), (next_start, _, ns) in zip(bounds, bounds[1:]):
        for x, y in _intersect(keeps, prev_end + (edge if ps else 0), next_start - (edge if ns else 0)):
            if y - x >= ns_min:
                items += [(p, q, "nonspeech", []) for p, q in _split_even(x, y, ns_max)]
    items.sort(key=lambda t: t[0])

    def boundary(x, y) -> int:
        """Where item x ends and the next item y starts."""
        if x[2] in OWNED or y[2] in OWNED:
            return x[1] if x[2] in OWNED else y[0]  # a set / work span owns exactly its frames
        if (x[2] == "speech") == (y[2] == "speech"):
            return (x[1] + y[0]) // 2  # same kind: split the pause in the middle
        return y[0] if x[2] == "speech" else x[1]  # the pause edge stays with the speech

    out: list[dict] = []
    rescued = 0
    for i, (a, b, kind, ws) in enumerate(items):
        start = 0 if i == 0 else boundary(items[i - 1], items[i])
        end = frames if i == len(items) - 1 else boundary(items[i], items[i + 1])
        if kind in OWNED:
            out.append({"kind": kind, "span": (a, b), "clips": [(a, b)], "words": [], "set": set_of[(a, b)]})
            continue
        clips = _intersect(keeps, start, end)
        if kind == "speech":
            clips = [(x, y) for x, y in clips if y > a - edge and x < b + edge]
            clips, n = protect_words(clips, ws, rate, (start, end), f(rules.word_pad), min_clip)
            rescued += n
            if rules.word_gap and ws:
                clips = trim_word_gaps(clips, ws, rate, rules)
            mids = [(w.start + w.end) / 2 * rate for w in ws]
            clips = [(x, y) for x, y in clips if y - x >= min_clip or any(x <= m < y for m in mids)]  # no flash clips
        if not clips:
            continue
        out.append({"kind": kind, "span": (start, end), "clips": clips, "words": ws})

    # short wordless leftovers, grouped per pause between speech
    taken = sorted(c for s in out if s["kind"] not in OWNED for c in s["clips"])
    left_out = 0
    group: list[tuple[int, int]] = []

    def flush():
        nonlocal left_out
        total = sum(y - x for x, y in group)
        if total >= ns_min:
            for g in _pack(group, ns_max):
                out.append({"kind": "nonspeech", "span": (g[0][0], g[-1][1]), "clips": g, "words": []})
        else:
            left_out += total
        group.clear()

    speech_cores = [(a, b) for a, b, kind, _ in items if kind == "speech"]
    for x, y in _subtract(keeps, taken):
        if rules.word_gap and any(a <= x and y <= b for a, b in speech_cores):
            left_out += y - x  # a filler cut out of a sentence: never its own segment
            continue
        if group and any(group[-1][1] <= a < x for a, _ in cores):
            flush()  # speech between: a new pause
        group.append((x, y))
    if group:
        flush()
    out.sort(key=lambda s: s["span"][0])
    return out, rescued, left_out


def protect_words(clips: list[tuple[int, int]], words: list[Word], rate: Fraction, span: tuple[int, int],
                  pad: int, join: int) -> tuple[list[tuple[int, int]], int]:
    """Add back words the silence cut removed (quiet words: '19', a soft first word).

    A word whose middle is not in a kept clip gets its own frames (+ pad)
    added, inside the segment's span; pieces closer than `join` merge.
    Returns (clips, words added back).
    """
    add = []
    for w in words:
        mid = (w.start + w.end) / 2 * rate
        if any(x <= mid < y for x, y in clips):
            continue
        add.append((max(span[0], int(w.start * rate) - pad), min(span[1], -int(-w.end * rate // 1) + pad)))
    if not add:
        return clips, 0
    merged: list[list[int]] = []
    for x, y in sorted(clips + add):
        if merged and x - merged[-1][1] < join:
            merged[-1][1] = max(merged[-1][1], y)
        else:
            merged.append([x, y])
    return [(x, y) for x, y in merged if y > x], len(add)


def _norm(text: str) -> list[str]:
    return re.sub(r"[^\w\s]", " ", text.lower()).split()


def mark_retakes(segs: list[DSegment], window: int = 40) -> None:
    """Flag speech segments that repeat an earlier one (retakes, false starts)."""
    speech = [s for s in segs if s.kind == "speech"]
    toks = {s.id: _norm(s.text) for s in speech}
    for i, s in enumerate(speech):
        a = toks[s.id]
        best, best_r = None, 0.0
        for t in speech[max(0, i - window):i]:
            b = toks[t.id]
            short = min(len(a), len(b))
            if short < 3:
                continue
            m = difflib.SequenceMatcher(None, a, b, autojunk=False)
            matched = sum(blk.size for blk in m.get_matching_blocks())
            r = matched / short
            if r >= 0.7 and r > best_r and m.ratio() >= 0.45:
                best, best_r = t.id, r
        s.retake_of = best


def build(name: str, job_file: str | None, job, fps: Fraction, size: tuple[int, int],
          infos: list[MediaInfo], keeps: list[list[tuple[int, int]]], words: list[list[Word] | None],
          silence_params: dict, min_clip_s: float, assets: dict[str, list[MediaInfo]],
          music: dict | None = None, language: str | None = None,
          rules: SegmentRules = SegmentRules(), sets: list[list] | None = None,
          workout: dict | None = None, timelapse: dict | None = None, activity: list | None = None,
          outro: dict | None = None, jumps: list[dict] | None = None) -> Digest:
    """Segment every source and assemble the digest (hash included).

    timelapse: job.timelapse (enabled) -> work segments; `activity`: per source, a function
    (start s, end s) -> (motion, change) for them (vedit.motion), or None.
    """
    sources: list[DSource] = []
    segs: list[DSegment] = []
    rescued = 0
    left_out = 0.0
    for si, (m, k, ws) in enumerate(zip(infos, keeps, words)):
        rate = m.frame_rate or fps
        sources.append(DSource(m.path, m.name, m.hash, f"{rate.numerator}/{rate.denominator}", m.frames or 0,
                               round(m.duration, 3), ws is not None))
        owned = sets[si] if sets else None
        if timelapse:
            owned = work_spans(ws, m.frames or 0, rate, rules, timelapse["min_work"], timelapse["chunk"])
        parts, n_rescued, n_left = segment_source(ws, k, m.frames or 0, rate, rules, max(1, round(min_clip_s * rate)),
                                                  owned)
        rescued += n_rescued
        left_out += float(Fraction(n_left) / rate)
        for p in parts:
            ws_ = p["words"]
            st = p.get("set") if p["kind"] == "set" else None
            mot = chg = None
            if p["kind"] == "work" and activity and activity[si]:
                mot, chg = (round(v, 1) for v in activity[si](float(p["span"][0] / rate), float(p["span"][1] / rate)))
            segs.append(DSegment(
                id=f"S{len(segs) + 1:03d}", kind=p["kind"], source=si, span=p["span"],
                clips=p["clips"], text=" ".join(w.text for w in ws_).strip(), words=len(ws_),
                low=sum(w.prob < LOW_PROB for w in ws_),
                rep=tuple(st.rep) if st else None, period=st.period if st else 0.0,
                reps=st.reps if st else 0, score=st.score if st else 0.0, motion=mot, change=chg,
            ))
    mark_retakes(segs)

    dassets: list[DAsset] = []
    for group, prefix in (("broll", "B"), ("images", "I")):
        for i, a in enumerate(assets.get(group, []), 1):
            dassets.append(DAsset(f"{prefix}{i:02d}", group, a.path, a.name, a.kind, round(a.duration, 3),
                                  a.width, a.height, a.hash))

    target = parse_duration(job.target_duration)
    d = Digest(
        name=name, job_file=job_file, fps=f"{fps.numerator}/{fps.denominator}", format=job.format,
        size=tuple(size), target_duration=target, language=language or job.language, brief=(job.brief or "").strip(),
        style=job.style.model_dump(), silence=silence_params, sources=sources, segments=segs,
        assets=dassets, music=music, rescued_words=rescued, left_out_s=round(left_out, 2), workout=workout,
        timelapse=timelapse, outro=outro,
        jumps=json.loads(json.dumps(jumps)) if jumps else None,  # as read back from the .json
    )
    d.hash = content_hash(d)
    return d


def content_hash(d: Digest) -> str:
    core = {
        "v": d.version, "fps": d.fps, "size": list(d.size),
        "sources": [s.hash for s in d.sources],
        "segments": [[s.id, s.kind, s.source, list(s.span), [list(c) for c in s.clips], s.text]
                     + ([list(s.rep)] if s.rep else []) for s in d.segments],
        "assets": [[a.id, a.hash] for a in d.assets],
        "job": [d.target_duration, d.brief, d.format],
    }
    if d.outro:  # only when there is one: older digests keep their hash
        core["outro"] = d.outro["hash"]
    if d.jumps:  # the same: only when the footage has a drop-in jump
        core["jumps"] = [[j["id"], j["source"], j["contact"], j["settle"],
                          [[p["id"], p["frame"], p["frames"], p["mid"]] for p in j["plates"]]] for j in d.jumps]
    return hashlib.sha1(json.dumps(core, ensure_ascii=False).encode()).hexdigest()[:8]


def parse_duration(v) -> float | None:
    """'60s', '90', '1:30', '2m', 'keep all' -> seconds (None = no target)."""
    if v is None:
        return None
    s = str(v).strip().lower()
    if not s or s in ("keep all", "all", "none", "off"):
        return None
    try:
        if ":" in s:
            parts = [float(x) for x in s.split(":")]
            secs = 0.0
            for p in parts:
                secs = secs * 60 + p
            return secs
        if s.endswith("min"):
            return float(s[:-3]) * 60
        if s.endswith("m"):
            return float(s[:-1]) * 60
        if s.endswith("s"):
            return float(s[:-1])
        return float(s)
    except ValueError as e:
        raise ValueError(f"target_duration {v!r}: use seconds ('60s', '90'), '1:30', '2m' or 'keep all'") from e


# ---------------------------------------------------------------- set treatments

SHOWS = ("demo", "fast", "glimpse")
MAX_SPEED = 16.0
WORKOUT_DEFAULTS = {"speed": 4.0, "glimpse": 1.5, "glimpse_speed": 8.0}


def set_pieces(seg: DSegment, show: str | None, speed: float | None, seconds: float | None, rate: Fraction,
               fps: Fraction, workout: dict | None = None) -> list[tuple[int, int, float, str, int]]:
    """How a set segment plays: [(source a, source b, speed, tag, timeline frames)].

    demo:    the first rep at normal speed, then the rest of the set at `speed`
    fast:    the whole set at `speed`
    glimpse: `seconds` (default workout.glimpse) from the middle of the set at `speed` (workout.glimpse_speed)
    `seconds` caps the sped-up part on the timeline (demo/fast): the speed goes up to MAX_SPEED, past
    that the end of the set is left out. Speeds are adjusted to whole timeline frames.
    """
    w = {**WORKOUT_DEFAULTS, **(workout or {})}
    show = show or "fast"
    a, b = seg.clips[0]
    k = float(fps / rate)  # timeline frames per source frame at normal speed
    out: list[tuple[int, int, float, str, int]] = []

    def add(x: int, y: int, sp: float, tag: str, cap: float | None) -> None:
        if cap is not None:
            sp = min(MAX_SPEED, max(sp, (y - x) * k / (cap * float(fps))))
            y = min(y, x + int(cap * float(fps) * sp / k))
        if y - x <= 0:
            return
        n = max(1, round((y - x) * k / sp))
        out.append((x, y, (y - x) * k / n, tag, n))

    if show == "glimpse":
        sp = speed or w["glimpse_speed"]
        length = min(b - a, round((seconds or w["glimpse"]) * float(fps) * sp / k))
        x = max(a, min((a + b) // 2 - length // 2, b - length))
        add(x, x + length, sp, "glimpse", None)
        return out
    sp = speed or w["speed"]
    rest = a
    if show == "demo" and seg.rep:
        ra, rb = max(a, seg.rep[0]), min(b, seg.rep[1])
        n = max(1, round((rb - ra) * k))
        out.append((ra, rb, (rb - ra) * k / n, "rep", n))
        rest = rb
    add(rest, b, sp, "fast", seconds)
    return out


WORK_MAX_SPEED = 100.0  # timelapse: Resolve's retime goes far higher; past this a cut is better


def work_pieces(seg: DSegment, speed: float | None, seconds: float | None, rate: Fraction, fps: Fraction,
                timelapse: dict | None = None) -> list[tuple[int, int, float, str, int]]:
    """How a work segment plays: [(source a, source b, speed, "work", timeline frames)].

    The whole segment at `speed` (default timelapse.speed). `seconds` sets its length on the timeline
    instead (the speed follows, up to WORK_MAX_SPEED; past that the end of the segment is left out).
    The speed is adjusted to whole timeline frames.
    """
    a, b = seg.clips[0]
    k = float(fps / rate)
    sp = speed or (timelapse or {}).get("speed", 8.0)
    if seconds is not None:
        sp = min(WORK_MAX_SPEED, (b - a) * k / (seconds * float(fps)))
        b = min(b, a + int(seconds * float(fps) * sp / k))
    n = max(1, round((b - a) * k / sp))
    return [(a, b, (b - a) * k / n, "work", n)]


# ---------------------------------------------------------------- text for the LLM


def _t(frames: int, rate: Fraction) -> str:
    s = float(Fraction(frames) / rate)
    m, s = divmod(s, 60)
    return f"{int(m)}:{s:04.1f}"


def _activity(motion: float) -> str:
    from vedit.motion import activity_label
    return activity_label(motion)


def to_text(d: Digest) -> str:
    """The compact digest the LLM reads."""
    fps = d.frame_rate
    total = sum(d.tl_frames(s) for s in d.segments)
    raw = sum(s.duration for s in d.sources)
    kinds = {k: sum(s.kind == k for s in d.segments) for k in ("speech", "nonspeech", "untranscribed", "set", "work")}
    style = d.style
    lines = [
        f"# Digest {d.name} (digest {d.hash})",
        "",
        f"format {d.format} {d.size[0]}x{d.size[1]} @ {fps_label(fps)} fps · target "
        + (f"{d.target_duration:g}s" if d.target_duration else "none (keep what serves the brief)")
        + f" · language {d.language or '?'}",
        f"style: pace {style.get('pace')}, zooms {style.get('zooms')}, captions {style.get('captions')}, "
        f"music {style.get('music_sync')}",
        f"brief: {d.brief or '(none)'}",
        "",
        f"material: {len(d.sources)} source(s), {fmt_hms(raw)} raw -> {fmt_hms(float(total / fps))} after the "
        f"silence cut; {len(d.segments)} segments ({kinds['speech']} speech"
        + (f", {kinds['set']} exercise sets" if kinds["set"] else "")
        + (f", {kinds['work']} work (timelapse)" if kinds["work"] else "")
        + (f", {kinds['nonspeech']} no speech" if kinds["nonspeech"] else "")
        + (f", {kinds['untranscribed']} not transcribed" if kinds["untranscribed"] else "") + ")",
    ]
    if d.rescued_words:
        lines.append(f"note: {d.rescued_words} quiet word(s) the silence cut removed are kept in their segments")
    if d.left_out_s:
        lines.append(f"note: {d.left_out_s:.1f}s of short wordless pieces (breaths, noises) are not in any segment")
    if kinds["work"]:
        sp = (d.timelapse or {}).get("speed", 8.0)
        lines.append(f"work segments: footage without speech, durations at normal speed; the plan plays each at "
                     f"`speed` (default {sp:g}x, up to {WORK_MAX_SPEED:g}x) or in `seconds`. motion = how much moves "
                     "(still <1, calm <6, busy <15, then very busy / camera moving), change = how different the "
                     "end looks from the start (progress, or a camera move)")
    if d.outro:
        lines.append(f"outro: {d.outro['name']} ({d.outro['duration']:.1f}s) plays after the last segment with its own "
                     "sound, added by the build (it counts toward the target)")
    lines += ["", "## Sources", ""]
    for i, s in enumerate(d.sources, 1):
        ids = [x.id for x in d.segments if x.source == i - 1]
        rng = f"{ids[0]}-{ids[-1]}" if ids else "no segments"
        lines.append(f"{i} {s.name}  {fmt_hms(s.duration)}  ({rng})" + ("" if s.transcribed else "  not transcribed"))

    lines += ["", "## Segments", "",
              "id    src@time  dur    text   (flags: ~Sxxx = retake of Sxxx, ?n = n unclear words)"]
    for s in d.segments:
        src = d.sources[s.source]
        rate = parse_fps(src.fps)
        dur = float(Fraction(d.tl_frames(s)) / fps)
        head = f"{s.id}  {s.source + 1}@{_t(s.clips[0][0], rate):>6}  {dur:4.1f}s"
        if s.kind == "speech":
            flags = (f"  ~{s.retake_of}" if s.retake_of else "") + (f"  ?{s.low}" if s.low else "")
            lines.append(f'{head}  "{s.text}"{flags}')
        elif s.kind == "set":
            est = {show: float(Fraction(sum(x[4] for x in set_pieces(s, show, None, None, rate, fps, d.workout))) / fps)
                   for show in SHOWS}
            rep_s = float(Fraction(s.rep[1] - s.rep[0]) / rate) if s.rep else 0.0
            lines.append(f"{head}  [set: ~{s.reps} reps of {s.period:.1f}s, first rep {rep_s:.1f}s; "
                         f"demo {est['demo']:.1f}s, fast {est['fast']:.1f}s, glimpse {est['glimpse']:.1f}s]")
        elif s.kind == "work":
            n = work_pieces(s, None, None, rate, fps, d.timelapse)[0][4]
            act = (f"{_activity(s.motion)}, motion {s.motion:g}, change {s.change:g}; "
                   if s.motion is not None else "")
            lines.append(f"{head}  [work: {act}{float(Fraction(n) / fps):.1f}s at the default speed]")
        elif s.kind == "nonspeech":
            lines.append(f"{head}  [no speech]")
        else:
            lines.append(f"{head}  [not transcribed]")

    if d.jumps:
        from vedit.dropin import GAIN_OK
        lines += ["", "## Drop-in jumps (plan `drop_in`: he falls into the empty room, then this clip goes on)", "",
                  "Each is a candidate for the intro: propose the likeliest in the plan; `vedit dropin <plan .json>` "
                  "renders a short demo of each, the user picks one. Pn = empty-room shots for it, best light first.", ""]
        for j in d.jumps:
            src = d.sources[j["source"]]
            rate = parse_fps(src.fps)
            nxt = min((x for x in d.segments if x.source == j["source"] and x.kind == "speech"
                       and x.clips and x.clips[0][0] >= j["settle"]), key=lambda x: x.clips[0][0], default=None)
            plates = ", ".join(
                f"{p['id']} @{_t(p['mid'], rate)} ({'shot' if max(abs(g - 1) for g in p['gain']) <= GAIN_OK else 'still'})"
                for p in j["plates"][:3])
            lines.append(f"{j['id']}  {j['source'] + 1}@{_t(j['contact'], rate):>6}"
                         + (f" (then {nxt.id})" if nxt else "")
                         + f"  feet {j['height'] * 100:.0f}% of the frame up, landing "
                         f"{float(Fraction(j['settle'] - j['contact']) / rate):.2f}s; empty room {plates}")
    if d.assets or d.music:
        lines += ["", "## Assets", ""]
        for a in d.assets:
            size = f"{a.width}x{a.height}" if a.width else ""
            dur = f"{a.duration:.1f}s  " if a.kind == "video" else ""
            lines.append(f"{a.id}  {a.group:<6} {a.name}  {dur}{size}")
        if d.music:
            m = d.music
            lines.append(f"music  {m['name']}  {fmt_hms(m['duration'])}, {m['tempo']:.0f} BPM "
                         "(placed and beat-synced automatically, not part of the plan)")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- files


def folder(name: str) -> Path:
    return project.project_dir("edit_plans") / name


def paths(name: str, h: str) -> tuple[Path, Path]:
    base = folder(name) / f"{name}_digest_{h}"
    return base.with_suffix(".json"), base.with_suffix(".md")


def save(d: Digest) -> tuple[Path, Path, bool]:
    """Write the digest JSON + text once per content hash. Returns (json, md, new)."""
    js, md = paths(d.name, d.hash)
    if js.exists() and md.exists():
        return js, md, False
    if not js.exists():
        project.write_new(js, json.dumps(d.to_dict(), indent=1, ensure_ascii=False))
    if not md.exists():
        project.write_new(md, to_text(d))
    return js, md, True


def load(name: str, h: str) -> Digest:
    js, _ = paths(name, h)
    if not js.exists():
        found = sorted(project.project_dir("edit_plans").glob(f"*/*_digest_{h}.json"))
        if not found:
            raise ValueError(f"digest {h} not found in edit_plans/ (run 'vedit digest <job>' again)")
        js = found[0]
    return Digest.from_dict(json.loads(js.read_text(encoding="utf-8")))
