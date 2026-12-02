"""Edit plans (milestone 6): schema, validation, revisions, timeline building.

The LLM writes a plan that only names digest segment IDs and asset IDs; it
never writes times. Python checks it against the digest and turns it into
exact frames. Schema and rules for the LLM: docs/plan_schema.md.

Files (edit_plans/<name>/):
  <name>_digest_<hash>.json/.md   what the plan was made from (vedit digest)
  <name>_plan_vNNN.json           full plans, never overwritten
  <name>_revision_vNNN.json       a change request as a list of operations;
                                  `vedit plan <plan> --revise <file>` applies it
                                  and writes the next plan version
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from vedit.digest import MAX_SPEED, Digest, DSegment, set_pieces
from vedit.probe import MediaInfo
from vedit.timeline import Clip, Timeline

ZOOMS = ("punch", "push", "none")
OVER_TARGET = 0.10  # a plan may run this much over the target duration
UNDER_TARGET = 0.25  # shorter than this under the target: a warning
BROLL_MIN = 0.5  # s, shortest b-roll placement
_ID = re.compile(r"^S\d{3,}$")
_RANGE = re.compile(r"^(S\d{3,})\s*-\s*(S\d{3,})$")


class PlanError(ValueError):
    pass


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlanSegment(_Strict):
    id: str
    role: str = ""  # hook | context | point | story | payoff | cta | outro | ...
    reason: str = Field(min_length=3)
    zoom: Literal["punch", "push", "none"] | None = None  # None: the zoom rules decide
    # exercise sets only (kind "set"): demo = first rep at normal speed + the rest sped up,
    # fast = all sped up, glimpse = a short sped-up look (default fast)
    show: Literal["demo", "fast", "glimpse"] | None = None
    speed: float | None = Field(None, ge=1.5, le=MAX_SPEED)  # of the sped-up part (default: job's workout.speed)
    seconds: float | None = Field(None, gt=0, le=60)  # cap of the sped-up part on the timeline / glimpse length


class PlanCut(_Strict):
    ids: list[str] = Field(min_length=1)  # "S004" or a range "S004-S009"
    reason: str = Field(min_length=3)

    @field_validator("ids", mode="before")
    @classmethod
    def _one(cls, v):
        return [v] if isinstance(v, str) else v


class PlanBroll(_Strict):
    asset: str  # B01 / I01 from the digest
    over: str  # a segment of the plan
    offset: float = Field(0.0, ge=0)  # s after the segment starts
    duration: float | None = Field(None, gt=0)  # s; default: to the segment's end (or the asset's)
    start: float = Field(0.0, ge=0)  # s into the b-roll video
    fit: Literal["fill", "fit"] = "fill"  # fill crops to the frame, fit shows it whole
    reason: str = Field(min_length=3)


class PlanTitle(_Strict):
    text: str = Field(min_length=1, max_length=80)  # editable text clip in Resolve (Basic Title)
    over: str  # a segment of the plan
    offset: float = Field(0.0, ge=0)  # s after the segment starts (or after on_word)
    on_word: str | None = None  # start when this word of the segment is spoken (as its subtitle shows)
    duration: float | None = Field(None, gt=0)  # s; default: to the segment's end (last segment: through hold_end)
    size: Literal["normal", "large"] = "normal"  # ignored: titles span 70% (portrait) / 40% (landscape) of the width
    # exercise sets: start with this part of the set (and by default end with it) instead of the segment
    part: Literal["rep", "fast", "glimpse"] | None = None
    reason: str = Field(min_length=3)


class LowConfidence(_Strict):
    id: str
    note: str = Field(min_length=3)


class Plan(_Strict):
    version: Literal[1] = 1
    digest: str
    title: str = ""
    story: str = Field(min_length=3)  # the structure in a sentence or two
    segments: list[PlanSegment] = Field(min_length=1)  # in playing order
    cut: list[PlanCut] = Field(default_factory=list)
    broll: list[PlanBroll] = Field(default_factory=list)
    titles: list[PlanTitle] = Field(default_factory=list)
    hold_end: float = Field(0.0, ge=0, le=10)  # s after the last segment (e.g. under an end title)
    hold: Literal["black", "freeze"] = "black"  # what hold_end shows: black (user's choice) or the last frame
    low_confidence: list[LowConfidence] = Field(default_factory=list)
    notes: str = ""
    revised_from: str | None = None  # set by vedit when a revision is applied
    revision: str | None = None


# ---------------------------------------------------------------- revisions


class _Op(_Strict):
    pass


class OpRemove(_Op):
    op: Literal["remove"]
    id: str
    reason: str = Field(min_length=3)


class OpInsert(_Op):
    op: Literal["insert"]
    id: str
    after: str | None = None  # None = at the start
    role: str = ""
    reason: str = Field(min_length=3)
    zoom: Literal["punch", "push", "none"] | None = None
    show: Literal["demo", "fast", "glimpse"] | None = None
    speed: float | None = Field(None, ge=1.5, le=MAX_SPEED)
    seconds: float | None = Field(None, gt=0, le=60)


class OpMove(_Op):
    op: Literal["move"]
    id: str
    after: str | None = None


class OpUpdate(_Op):
    op: Literal["update"]
    id: str
    role: str | None = None
    reason: str | None = None
    zoom: Literal["punch", "push", "none", "rules"] | None = None  # "rules": drop the plan's zoom
    show: Literal["demo", "fast", "glimpse"] | None = None
    speed: float | Literal["default"] | None = None  # "default": the job's speed
    seconds: float | Literal["none"] | None = None  # "none": no cap


class OpReplace(_Op):
    op: Literal["replace"]  # swap a segment for another (e.g. a better take), same place
    id: str
    by: str
    reason: str = Field(min_length=3)


class OpBrollAdd(PlanBroll):
    op: Literal["broll_add"]


class OpBrollRemove(_Op):
    op: Literal["broll_remove"]
    asset: str
    over: str


class OpFlag(_Op):
    op: Literal["flag"]
    id: str
    note: str = Field(min_length=3)


class OpUnflag(_Op):
    op: Literal["unflag"]
    id: str


class OpSet(_Op):
    op: Literal["set"]
    field: Literal["title", "story", "notes"]
    value: str


class OpTitle(_Op):
    op: Literal["title"]  # change the title over a segment: its text, where it goes, which part of a set
    over: str
    text: str | None = Field(None, min_length=1, max_length=80)
    to: str | None = None  # move it over another segment (offset and on_word are reset)
    part: Literal["rep", "fast", "glimpse", "none"] | None = None  # "none": the whole segment


Op = Annotated[Union[OpRemove, OpInsert, OpMove, OpUpdate, OpReplace, OpBrollAdd, OpBrollRemove, OpFlag,
                     OpUnflag, OpSet, OpTitle], Field(discriminator="op")]


class Revision(_Strict):
    base: str | None = None  # the plan file it changes (informative)
    request: str = ""  # what was asked, in the user's words
    ops: list[Op] = Field(min_length=1)


def apply_revision(plan: Plan, rev: Revision) -> tuple[Plan, list[str]]:
    """New plan with the operations applied (the input is not changed). Returns (plan, change log)."""
    p = plan.model_copy(deep=True)
    log: list[str] = []

    def pos(sid: str) -> int:
        for i, s in enumerate(p.segments):
            if s.id == sid:
                return i
        raise PlanError(f"{sid} is not in the plan")

    def uncut(sid: str) -> None:
        for c in p.cut:
            if sid in c.ids:
                c.ids.remove(sid)
        p.cut = [c for c in p.cut if c.ids]

    def after_index(after: str | None) -> int:
        return 0 if after is None else pos(after) + 1

    for n, op in enumerate(rev.ops, 1):
        try:
            if isinstance(op, OpRemove):
                seg = p.segments.pop(pos(op.id))
                p.cut.append(PlanCut(ids=[op.id], reason=op.reason))
                p.broll = [b for b in p.broll if b.over != op.id]
                log.append(f"- {op.id} removed ({op.reason})" + (f", was {seg.role}" if seg.role else ""))
            elif isinstance(op, OpInsert):
                if any(s.id == op.id for s in p.segments):
                    raise PlanError(f"{op.id} is already in the plan (use move)")
                uncut(op.id)
                p.segments.insert(after_index(op.after), PlanSegment(id=op.id, role=op.role, reason=op.reason,
                                                                     zoom=op.zoom, show=op.show, speed=op.speed,
                                                                     seconds=op.seconds))
                log.append(f"+ {op.id} inserted {'at the start' if op.after is None else 'after ' + op.after}")
            elif isinstance(op, OpMove):
                seg = p.segments.pop(pos(op.id))
                p.segments.insert(after_index(op.after), seg)
                log.append(f"~ {op.id} moved {'to the start' if op.after is None else 'after ' + op.after}")
            elif isinstance(op, OpUpdate):
                seg = p.segments[pos(op.id)]
                changed = []
                if op.role is not None:
                    seg.role = op.role
                    changed.append(f"role {op.role}")
                if op.reason is not None:
                    seg.reason = op.reason
                    changed.append("reason")
                if op.zoom is not None:
                    seg.zoom = None if op.zoom == "rules" else op.zoom
                    changed.append(f"zoom {op.zoom}")
                if op.show is not None:
                    seg.show = op.show
                    changed.append(f"show {op.show}")
                if op.speed is not None:
                    seg.speed = None if op.speed == "default" else float(op.speed)
                    changed.append(f"speed {op.speed}")
                if op.seconds is not None:
                    seg.seconds = None if op.seconds == "none" else float(op.seconds)
                    changed.append(f"seconds {op.seconds}")
                log.append(f"~ {op.id} updated: {', '.join(changed) or 'nothing'}")
            elif isinstance(op, OpReplace):
                i = pos(op.id)
                if any(s.id == op.by for s in p.segments):
                    raise PlanError(f"{op.by} is already in the plan")
                old = p.segments[i]
                uncut(op.by)
                p.segments[i] = PlanSegment(id=op.by, role=old.role, reason=op.reason, zoom=old.zoom, show=old.show,
                                            speed=old.speed, seconds=old.seconds)
                p.cut.append(PlanCut(ids=[op.id], reason=f"replaced by {op.by}: {op.reason}"))
                for b in p.broll:
                    if b.over == op.id:
                        b.over = op.by
                log.append(f"~ {op.id} replaced by {op.by} ({op.reason})")
            elif isinstance(op, OpBrollAdd):
                p.broll.append(PlanBroll(**op.model_dump(exclude={"op"})))
                log.append(f"+ b-roll {op.asset} over {op.over}")
            elif isinstance(op, OpBrollRemove):
                before = len(p.broll)
                p.broll = [b for b in p.broll if not (b.asset == op.asset and b.over == op.over)]
                if len(p.broll) == before:
                    raise PlanError(f"no b-roll {op.asset} over {op.over} in the plan")
                log.append(f"- b-roll {op.asset} over {op.over}")
            elif isinstance(op, OpFlag):
                p.low_confidence = [x for x in p.low_confidence if x.id != op.id] + [LowConfidence(id=op.id, note=op.note)]
                log.append(f"? {op.id} flagged: {op.note}")
            elif isinstance(op, OpUnflag):
                p.low_confidence = [x for x in p.low_confidence if x.id != op.id]
                log.append(f"  {op.id} unflagged")
            elif isinstance(op, OpSet):
                setattr(p, op.field, op.value)
                log.append(f"~ {op.field} changed")
            elif isinstance(op, OpTitle):
                hits = [t for t in p.titles if t.over == op.over]
                if len(hits) != 1:
                    raise PlanError(f"{len(hits)} titles over {op.over} (needs exactly one)")
                t = hits[0]
                changed = []
                if op.text is not None:
                    changed.append(f"{t.text!r} -> {op.text!r}")
                    t.text = op.text
                if op.to is not None:
                    t.over, t.offset, t.on_word = op.to, 0.0, None
                    changed.append(f"moved over {op.to}")
                if op.part is not None:
                    t.part = None if op.part == "none" else op.part
                    changed.append(f"part {op.part}")
                log.append(f"~ title over {op.over}: {', '.join(changed) or 'nothing'}")
        except PlanError as e:
            raise PlanError(f"revision op {n} ({op.op}): {e}") from e
    return p, log


# ---------------------------------------------------------------- loading


def _load_json(path: Path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise PlanError(f"cannot read {path}: {e}") from e


def _pretty(e: ValidationError) -> str:
    out = []
    for err in e.errors():
        loc = ".".join(str(x) for x in err["loc"])
        out.append(f"  {loc}: {err['msg']}")
    return "\n".join(out)


def load_plan(path: Path) -> Plan:
    try:
        return Plan.model_validate(_load_json(path))
    except ValidationError as e:
        raise PlanError(f"{path} does not match the plan schema (docs/plan_schema.md):\n{_pretty(e)}") from e


def load_revision(path: Path) -> Revision:
    try:
        return Revision.model_validate(_load_json(path))
    except ValidationError as e:
        raise PlanError(f"{path} does not match the revision schema (docs/plan_schema.md):\n{_pretty(e)}") from e


def plan_name(path: Path) -> str:
    """'dia93' from edit_plans/dia93/dia93_plan_v002.json."""
    m = re.match(r"^(.*)_plan_v\d{3,}$", Path(path).stem)
    return m.group(1) if m else Path(path).parent.name


# ---------------------------------------------------------------- validation


def expand_ids(items: list[str], d: Digest) -> list[str]:
    """'S004-S007' -> S004, S005, S006, S007 (digest order)."""
    order = [s.id for s in d.segments]
    out = []
    for x in items:
        x = x.strip()
        m = _RANGE.match(x)
        if m and m.group(1) in order and m.group(2) in order:
            a, b = order.index(m.group(1)), order.index(m.group(2))
            out += order[min(a, b):max(a, b) + 1]
        else:
            out.append(x)
    return out


@dataclass
class Placed:
    """A plan segment on the timeline (before beat sync)."""
    id: str
    role: str
    rec_in: int
    rec_out: int
    zoom: str | None
    reason: str
    show: str | None = None  # set segments: demo | fast | glimpse
    speed: float | None = None  # set segments: speed of the sped-up part (after rounding to frames)


@dataclass
class Check:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    frames: int = 0  # planned timeline length (before beat sync)
    placed: list[Placed] = field(default_factory=list)
    cut_ids: list[str] = field(default_factory=list)
    hold_frames: int = 0  # plan.hold_end in frames (included in `frames`)

    @property
    def ok(self) -> bool:
        return not self.errors


def check(plan: Plan, d: Digest) -> Check:
    """Every rule the plan must meet. Errors block the build; warnings are for the review."""
    r = Check()
    E, W = r.errors.append, r.warnings.append
    fps = d.frame_rate
    if plan.digest != d.hash:
        E(f"plan is for digest {plan.digest}, but the current digest is {d.hash} (re-plan, or build from that digest)")

    used: list[str] = []
    rec = 0
    for s in plan.segments:
        seg = d.segment(s.id)
        if not _ID.match(s.id):
            E(f"segments: {s.id!r} is not a segment ID (S001...)")
            continue
        if seg is None:
            E(f"segments: {s.id} does not exist in the digest")
            continue
        if s.id in used:
            E(f"segments: {s.id} is used twice")
            continue
        used.append(s.id)
        if seg.kind == "set":
            pieces = seg_pieces(s, seg, d)
            n = sum(x[4] for x in pieces)
            fast = [x[2] for x in pieces if x[3] != "rep"]
            r.placed.append(Placed(s.id, s.role, rec, rec + n, s.zoom, s.reason, s.show or "fast",
                                   round(fast[0], 2) if fast else None))
        else:
            for k in ("show", "speed", "seconds"):
                if getattr(s, k) is not None:
                    E(f"segments: {s.id} is {seg.kind}, '{k}' is only for exercise sets")
            n = d.tl_frames(seg)
            r.placed.append(Placed(s.id, s.role, rec, rec + n, s.zoom, s.reason))
        rec += n
    r.frames = rec

    cut: list[str] = []
    for c in plan.cut:
        for sid in expand_ids(c.ids, d):
            if d.segment(sid) is None:
                E(f"cut: {sid} does not exist in the digest")
            elif sid in used:
                E(f"cut: {sid} is also in segments")
            elif sid not in cut:
                cut.append(sid)
    r.cut_ids = cut
    missing = [s.id for s in d.segments if s.id not in used and s.id not in cut]
    if missing:
        E(f"not accounted for (put each in segments, or in cut with a reason): {_ranges(missing, d)}")

    placed = {p.id: p for p in r.placed}
    for i, b in enumerate(plan.broll, 1):
        a = d.asset(b.asset)
        where = f"broll {i} ({b.asset} over {b.over})"
        if a is None:
            E(f"{where}: no asset {b.asset} in the digest")
            continue
        p = placed.get(b.over)
        if p is None:
            E(f"{where}: {b.over} is not in the plan's segments")
            continue
        seg_s = float(Fraction(p.rec_out - p.rec_in) / fps)
        if b.offset >= seg_s - BROLL_MIN / 2:
            E(f"{where}: offset {b.offset:g}s is past the segment ({seg_s:.1f}s)")
            continue
        dur = b.duration if b.duration is not None else seg_s - b.offset
        if a.kind == "video":
            if b.start >= a.duration:
                E(f"{where}: start {b.start:g}s is past the end of {a.name} ({a.duration:.1f}s)")
                continue
            if b.duration is not None and b.start + b.duration > a.duration + 1e-6:
                E(f"{where}: {b.start:g}s + {b.duration:g}s runs past the end of {a.name} ({a.duration:.1f}s)")
        elif b.start:
            W(f"{where}: start is ignored for images")
        if b.offset + dur > seg_s + 1e-6:
            W(f"{where}: runs {b.offset + dur - seg_s:.1f}s past the end of {b.over} (over the next segment)")
        if dur < BROLL_MIN:
            E(f"{where}: {dur:.2f}s is too short (min {BROLL_MIN:g}s)")

    for i, t in enumerate(plan.titles, 1):
        where = f"title {i} ({t.text!r} over {t.over})"
        p = placed.get(t.over)
        if p is None:
            E(f"{where}: {t.over} is not in the plan's segments")
            continue
        seg_s = float(Fraction(p.rec_out - p.rec_in) / fps)
        last = plan.segments[-1].id == t.over
        room = seg_s + (plan.hold_end if last else 0)
        if t.part is not None:
            seg = d.segment(t.over)
            ps = seg_pieces(next(s for s in plan.segments if s.id == t.over), seg, d) if seg.kind == "set" else []
            hit = next((x for x in ps if x[3] == t.part), None)
            if hit is None:
                E(f"{where}: {t.over} has no '{t.part}' part" + ("" if seg.kind == "set" else " (not an exercise set)"))
                continue
            if t.on_word is not None:
                E(f"{where}: on_word and part do not go together")
            room = float(Fraction(hit[4]) / fps) + (plan.hold_end if last and hit is ps[-1] else 0)
            seg_s = float(Fraction(hit[4]) / fps)
        if t.on_word is not None:
            seg = d.segment(t.over)
            norm = lambda x: "".join(ch for ch in x.lower() if ch.isalnum() or ch == "%")
            if seg is not None and norm(t.on_word) not in [norm(w) for w in (seg.text or "").split()]:
                E(f"{where}: on_word {t.on_word!r} is not a word of {t.over}")
        if t.offset >= room:
            E(f"{where}: offset {t.offset:g}s is past the segment ({seg_s:.1f}s)")
        elif t.duration is not None and t.offset + t.duration > room + 1e-6:
            W(f"{where}: runs {t.offset + t.duration - room:.1f}s past {t.over} (over the next segment)")
    if plan.hold_end and plan.hold_end * fps < 1:
        E(f"hold_end {plan.hold_end:g}s is shorter than a frame")
    r.hold_frames = round(plan.hold_end * fps)
    rec += r.hold_frames
    r.frames = rec

    for x in plan.low_confidence:
        if d.segment(x.id) is None:
            E(f"low_confidence: {x.id} does not exist in the digest")

    if d.target_duration:
        t = float(Fraction(rec) / fps)
        if t > d.target_duration * (1 + OVER_TARGET):
            E(f"plan runs {t:.1f}s, over the target {d.target_duration:g}s (+{OVER_TARGET:.0%} allowed)")
        elif t < d.target_duration * (1 - UNDER_TARGET):
            W(f"plan runs {t:.1f}s, well under the target {d.target_duration:g}s")
    for s in plan.segments:
        seg = d.segment(s.id)
        if seg is not None and seg.retake_of and seg.retake_of in used:
            W(f"{s.id} looks like a retake of {seg.retake_of}, and both are used")
    return r


def _ranges(ids: list[str], d: Digest) -> str:
    """Compact 'S001-S004, S009' for messages."""
    order = {s.id: i for i, s in enumerate(d.segments)}
    groups: list[list[str]] = []
    for sid in sorted(ids, key=lambda x: order.get(x, 0)):
        if groups and order.get(sid, -9) == order.get(groups[-1][-1], -9) + 1:
            groups[-1].append(sid)
        else:
            groups.append([sid])
    return ", ".join(g[0] if len(g) == 1 else f"{g[0]}-{g[-1]}" for g in groups)


def rebase_problems(plan: Plan, old: Digest, new: Digest) -> list[str]:
    """Why the plan cannot move from digest `old` to `new` ([] = it can).

    Every segment ID the plan names must exist in both with the same kind and
    text, and both digests must cover the same segments (none new, none gone).
    Clip frames may differ (other silence settings, words added back), and
    the new digest may have more assets (added at the end of a group).
    """
    out = []
    if [s.id for s in old.segments] != [s.id for s in new.segments]:
        out.append(f"segment IDs differ ({len(old.segments)} -> {len(new.segments)} segments)")
    for s in old.segments:
        t = new.segment(s.id)
        if t is None:
            continue
        if (t.kind, t.text, t.source) != (s.kind, s.text, s.source):
            out.append(f"{s.id}: {s.kind} {s.text[:40]!r} -> {t.kind} {t.text[:40]!r}")
    old_a = [(a.id, a.hash) for a in old.assets]
    if old_a != [(a.id, a.hash) for a in new.assets][:len(old_a)]:
        out.append("assets differ (new assets may only be added at the end)")
    return out


# ---------------------------------------------------------------- building


def _tl_len(n: int, rate: Fraction, fps: Fraction) -> int:
    return n if rate == fps else round(Fraction(n) * fps / rate)


def fill_scale(media: MediaInfo, width: int, height: int) -> float | None:
    """Extra scale that turns Resolve's fit-to-frame into fill (crop), or None when they match."""
    if not media.width or not media.height:
        return None
    fit = min(width / media.width, height / media.height)
    fill = max(width / media.width, height / media.height)
    s = round(fill / fit, 4)
    return s if s > 1.001 else None


def seg_pieces(s: PlanSegment, seg: DSegment, d: Digest) -> list[tuple[int, int, float, str, int]]:
    """How a set segment of the plan plays (vedit.digest.set_pieces with the plan's choices)."""
    from vedit.timecode import parse_fps
    return set_pieces(seg, s.show, s.speed, s.seconds, parse_fps(d.sources[seg.source].fps), d.frame_rate, d.workout)


def build_timeline(plan: Plan, d: Digest, linked: list[MediaInfo], assets: dict[str, MediaInfo],
                   punch: float = 1.1, push_to: float = 1.06) -> tuple[Timeline, list[Placed]]:
    """V1 from the plan's segments (source-adjacent pieces are joined), b-roll on V2+.

    `linked`: the media each digest source plays from (originals or edit copies),
    by source index. `assets`: asset ID -> MediaInfo.
    """
    fps = d.frame_rate
    tl = Timeline(d.name, fps, d.size[0], d.size[1])
    placed: list[Placed] = []
    rec = 0
    prev: tuple[Clip, str | None] | None = None  # last V1 clip and the zoom of its segment
    for s in plan.segments:
        seg: DSegment = d.segment(s.id)
        media = linked[seg.source]
        rate = media.frame_rate or fps
        start = rec
        if seg.kind == "set":  # exercise set: the rep at normal speed, sped-up parts; picture only
            for a, b, sp, tag, n in seg_pieces(s, seg, d):
                c = Clip(media, "V1", rec, n, src_in=a, name=f"{s.id}_{tag}", speed=sp, video_only=True,
                         volume_db=-96.0 if media.audio else None)
                if tag == "rep":
                    zoom = s.zoom or "push"  # the rep is the moment to look at: a slow push by default
                    if zoom == "punch":
                        c.scale = punch
                    elif zoom == "push" and n > 1:
                        c.scale_keys = [(0, 1.0), (n - 1, push_to)]
                    else:
                        c.scale = 1.0
                else:
                    c.scale = punch if s.zoom == "punch" else 1.0  # no rule zooms on sped-up footage
                tl.clips.append(c)
                rec += n
            prev = None
            placed.append(Placed(s.id, s.role, start, rec, s.zoom, s.reason, s.show or "fast"))
            continue
        for k, (a, b) in enumerate(seg.clips, 1):
            n = _tl_len(b - a, rate, fps)
            if n <= 0:
                continue
            last, last_zoom = prev if prev else (None, None)
            if (last is not None and last.media.path == media.path and s.zoom is None and last_zoom is None
                    and last.src_in + last.src_frames(fps) == a):
                last.duration += n  # continuous source: no cut between these segments
                last.name = f"{last.name.split('-')[0].split('_')[0]}-{s.id}"
            else:
                name = s.id if len(seg.clips) == 1 else f"{s.id}_{k}"
                c = Clip(media, "V1", rec, n, src_in=a, name=name)
                if s.zoom == "punch":
                    c.scale = punch
                elif s.zoom == "push" and n > 1:
                    c.scale_keys = [(0, 1.0), (n - 1, push_to)]
                elif s.zoom == "none":
                    c.scale = 1.0  # blocks the zoom rules on this clip
                tl.clips.append(c)
                prev = (c, s.zoom)
            rec += n
        placed.append(Placed(s.id, s.role, start, rec, s.zoom, s.reason))

    by_id = {p.id: p for p in placed}
    spans: dict[str, list[tuple[int, int]]] = {}
    for b in sorted(plan.broll, key=lambda b: (by_id[b.over].rec_in, b.offset)):
        p, m = by_id[b.over], assets[b.asset]
        rec_in = p.rec_in + round(b.offset * fps)
        dur_s = b.duration if b.duration is not None else float(Fraction(p.rec_out - rec_in) / fps)
        n = max(1, round(dur_s * fps))
        src_in = 0
        if m.kind == "video":
            rate = m.frame_rate or fps
            src_in = round(b.start * rate)
            n = min(n, _tl_len(m.frames - src_in, rate, fps))  # no further than the asset
        track = next(t for t in (f"V{k}" for k in range(2, 99))
                     if all(rec_in >= y or rec_in + n <= x for x, y in spans.get(t, [])))
        spans.setdefault(track, []).append((rec_in, rec_in + n))
        c = Clip(m, track, rec_in, n, src_in=src_in, name=f"{b.asset} over {b.over}")
        if b.fit == "fill":
            c.scale = fill_scale(m, tl.width, tl.height)
        if m.audio:
            c.volume_db = -96.0  # b-roll sound off (raise it in Resolve if wanted)
        tl.clips.append(c)
    return tl, placed


def describe_show(pc: Placed) -> str:
    if not pc.show:
        return ""
    return pc.show + (f" {pc.speed:g}x" if pc.speed else "")


def describe_zoom(z: str | None) -> str:
    return {"punch": "punch", "push": "push", "none": "no zoom"}.get(z or "", "")
