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

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from vedit.digest import MAX_SPEED, WORK_MAX_SPEED, Digest, DSegment, set_pieces, work_pieces
from vedit.probe import MediaInfo
from vedit.timecode import parse_fps
from vedit.timeline import Clip, Timeline

ZOOMS = ("punch", "push", "none")
OVER_TARGET = 0.10  # a plan may run this much over the target duration
UNDER_TARGET = 0.25  # shorter than this under the target: a warning
BROLL_MIN = 0.5  # s, shortest b-roll placement
BROLL_SNAP = 0.25  # s, a b-roll ending this close to its segment's end is snapped to it
HOOK_MAX = 6.0  # s, a longer hook gets a warning (a teaser is a line or two)
TEASER = "teaser"  # Placed.show of the hook's clips at the start (the segment may also play in its place)
JOIN_MAX = 5.0  # s, the most source a segment's join_next plays between it and the next segment
_ID = re.compile(r"^S\d{3,}$")
_WANT = re.compile(r"^W\d+$")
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
    # sets: speed of the sped-up part, 1.5-16 (default: job's workout.speed); work segments (timelapse):
    # the segment's speed, 1-100 (default: job's timelapse.speed)
    speed: float | None = Field(None, ge=1.0, le=WORK_MAX_SPEED)
    # sets: cap of the sped-up part on the timeline / glimpse length; work: the segment's length on the timeline
    seconds: float | None = Field(None, gt=0, le=60)
    # speech / nonspeech: seconds of the segment's kept material left out at its start / end
    # (a stumble or false start inside a segment the silence cut kept whole)
    trim_start: float | None = Field(None, gt=0, le=10)
    trim_end: float | None = Field(None, gt=0, le=10)
    # sets / work: a fixed scale about the frame centre on the whole segment, in place of the zoom
    # (e.g. 1.5: a close shot between wide ones, so a run of repeated rounds does not look the same)
    scale: float | None = Field(None, ge=1.0, le=2.0)
    # with scale: offset after it in % of the frame's width / height (+x right, +y up), e.g. [0, -12] moves
    # the picture down so the head stays in a close shot when he stands up
    position: tuple[float, float] | None = None
    # speech / nonspeech: "off" plays the segment picture only, like a set: no voice, no subtitles, no music
    # ducking (e.g. a spoken round count that only carries a b-roll of the round: user, Day 101)
    sound: Literal["off"] | None = None
    # speech / nonspeech: play on into the next plan segment with no cut between them: the source between the
    # two plays too (e.g. him walking up to the camera, which the silence cut removed: user, Day 102). The
    # next plan segment must follow it in the same source, at most JOIN_MAX s later.
    join_next: Literal[True] | None = None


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
    # extra scale on top of fill / fit (about the frame centre) and offset after it, in % of the
    # frame's width / height (+x right, +y up): to line a shot up with the one before (Day 1 vs today)
    scale: float | None = Field(None, ge=0.2, le=10)
    position: tuple[float, float] | None = None
    reason: str = Field(min_length=3)


class PlanWanted(_Strict):
    """A b-roll opportunity with no material yet (talking videos): what a picture should show over a segment.
    Approved ones without material play as a placeholder card (preview only; `vedit deliver` refuses them).
    When material is found: `broll_add` with its asset + `wanted_remove`."""
    id: str  # W1, W2...
    over: str  # a segment of the plan
    offset: float = Field(0.0, ge=0)  # s after the segment starts
    seconds: float = Field(gt=0, le=15)  # how long it covers
    show: str = Field(min_length=3)  # what it shows, for the user ("la pantalla del móvil con la app")
    why: str = Field(min_length=3)  # why a picture helps here
    query: str = ""  # stock search words (English), for scripts/stock_search.py
    approved: bool = False  # the user said yes: get material for it (placeholder until then)


class PlanTitle(_Strict):
    text: str = Field(min_length=1, max_length=80)  # editable text clip in Resolve (Basic Title)
    over: str  # a segment of the plan
    offset: float = Field(0.0, ge=0)  # s after the segment starts (or after on_word)
    on_word: str | None = None  # start when this word of the segment is spoken (as its subtitle shows)
    duration: float | None = Field(None, gt=0)  # s; default: to the segment's end (last segment: through hold_end)
    size: Literal["normal", "large"] = "normal"  # ignored: titles span 70% (portrait) / 40% (landscape) of the width
    # exercise sets: start with this part of the set (and by default end with it) instead of the segment
    part: Literal["rep", "fast", "glimpse"] | None = None
    # a smaller second line under the title (the title itself stays where it is), from sub_offset s after
    # the title starts until the title ends, e.g. "DÍA 97" then "otra vez..." a second later
    sub: str | None = Field(None, min_length=1, max_length=80)
    sub_offset: float = Field(0.0, ge=0)
    # the title's centre, as a share of the frame height from the top (default 0.5: centred)
    y: float | None = Field(None, ge=0.1, le=0.9)
    # a later segment of the plan: the title lasts until that segment ends (in place of duration)
    until: str | None = None
    # he passes under the title and stands up in front of it: from the frame he is fully under it, a cut-out
    # of him plays above the title (vedit.behind). Only when the user asks for it and filmed the gesture
    # (user, Day 102); the build checks the pass under and leaves the title in front without it.
    behind: Literal[True] | None = None
    reason: str = Field(min_length=3)


class PlanTimer(_Strict):
    """Workout timer layer (vedit.timer): shown from `start` until `end` (the first segment without it)."""
    start: str  # the watch-start segment ("corre tiempo")
    end: str | None = None  # e.g. the after poses; None = to the end of the plan


class PlanHook(_Strict):
    """A teaser at the very start: these speech segments (from later in the video) play first, whole.
    Each is also in `segments` (it plays again in its place) or in `cut` (it plays only here)."""
    ids: list[str] = Field(min_length=1, max_length=3)
    reason: str = Field(min_length=3)
    zoom: Literal["punch", "push", "none"] = "punch"


class PlanDropIn(_Strict):
    """Workout intro (vedit.dropin): he falls from above the frame into the empty room and lands; the jump's clip
    plays on from the landing until he is steady, then the plan's first segment. Played before everything."""
    jump: str = Field(pattern=r"^J\d+$")  # a jump of the digest (`vedit dropin` renders a demo of each)
    reason: str = Field(min_length=3)
    seconds: float = Field(0.4, ge=0.25, le=0.5)  # the fall (gravity); the user: about 0.5 s at most
    plate: str | None = Field(None, pattern=r"^P\d+$")  # an empty-room shot of that jump (default: its best)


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
    broll_wanted: list[PlanWanted] = Field(default_factory=list)  # b-roll opportunities without material
    titles: list[PlanTitle] = Field(default_factory=list)
    hold_end: float = Field(0.0, ge=0, le=10)  # s after the last segment (e.g. under an end title)
    hold: Literal["black", "freeze"] = "black"  # what hold_end shows: black (user's choice) or the last frame
    # job music.playlist: the next track of assets.music starts with each of these segments (e.g. the chill
    # intro track hands over to the workout track when the watch starts)
    music_changes: list[str] = Field(default_factory=list)
    # workout videos: the timer layer (total time white, rest red) over these segments
    timer: PlanTimer | None = None
    # talking videos: a teaser from later in the video before the first segment (viewer retention)
    hook: PlanHook | None = None
    # workout videos: the intro falls in from above (a jump of the digest), before the hook and the segments
    drop_in: PlanDropIn | None = None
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
    speed: float | None = Field(None, ge=1.0, le=WORK_MAX_SPEED)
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
    trim_start: float | Literal["none"] | None = None  # "none": no trim
    trim_end: float | Literal["none"] | None = None
    scale: float | Literal["none"] | None = None  # sets / work: fixed scale; "none": back to the zoom
    position: tuple[float, float] | Literal["none"] | None = None  # with scale; "none": centred
    sound: Literal["off", "on"] | None = None  # speech / nonspeech: "off" mutes it, "on" brings its sound back
    join_next: bool | None = None  # speech / nonspeech: true = no cut into the next segment, false = back to the cut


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


class OpWantedAdd(PlanWanted):
    op: Literal["wanted_add"]


class OpWantedUpdate(_Op):
    op: Literal["wanted_update"]
    id: str
    approved: bool | None = None
    over: str | None = None
    offset: float | None = Field(None, ge=0)
    seconds: float | None = Field(None, gt=0, le=15)
    show: str | None = None
    why: str | None = None
    query: str | None = None


class OpWantedRemove(_Op):
    op: Literal["wanted_remove"]  # dropped by the user, or filled by a broll_add
    id: str


class OpFlag(_Op):
    op: Literal["flag"]
    id: str
    note: str = Field(min_length=3)


class OpUnflag(_Op):
    op: Literal["unflag"]
    id: str


class OpSet(_Op):
    op: Literal["set"]
    field: Literal["title", "story", "notes", "music_changes", "timer", "hook", "drop_in"]
    # music_changes: a list of segment IDs; timer: {start, end} or null; hook: {ids, reason, zoom?} or null;
    # drop_in: {jump, reason, seconds?, plate?} or null
    value: str | list[str] | PlanTimer | PlanHook | PlanDropIn | None

    @model_validator(mode="after")
    def _kind(self):
        if self.field == "timer":
            if self.value is not None and not isinstance(self.value, PlanTimer):
                raise ValueError("set: timer takes {\"start\": ID, \"end\": ID} or null")
        elif self.field == "hook":
            if self.value is not None and not isinstance(self.value, PlanHook):
                raise ValueError("set: hook takes {\"ids\": [IDs], \"reason\": ...} or null")
        elif self.field == "drop_in":
            if self.value is not None and not isinstance(self.value, PlanDropIn):
                raise ValueError("set: drop_in takes {\"jump\": \"J1\", \"reason\": ...} or null")
        elif (self.field == "music_changes") != isinstance(self.value, list):
            raise ValueError("set: music_changes takes a list of segment IDs, the text fields a string")
        return self


class OpTitle(_Op):
    op: Literal["title"]  # change the title over a segment: its text, where it goes, which part of a set
    over: str
    text: str | None = Field(None, min_length=1, max_length=80)
    to: str | None = None  # move it over another segment (offset and on_word are reset)
    part: Literal["rep", "fast", "glimpse", "none"] | None = None  # "none": the whole segment
    duration: float | Literal["none"] | None = None  # s; "none": back to the default (to the segment's / part's end)
    sub: str | None = Field(None, min_length=1, max_length=80)  # its smaller second line; "none" removes it
    sub_offset: float | None = Field(None, ge=0)
    y: float | Literal["none"] | None = None  # its centre, share of the height from the top; "none": centred
    until: str | None = None  # a later segment: the title lasts to its end; "none": back to duration / its segment
    behind: bool | None = None  # true: he passes under it and stands in front (vedit.behind); false: off

    @field_validator("y")
    @classmethod
    def _height(cls, v):
        if isinstance(v, float) and not 0.1 <= v <= 0.9:
            raise ValueError("y is a share of the frame height, 0.1-0.9 (or \"none\")")
        return v

    @field_validator("duration")
    @classmethod
    def _positive(cls, v):
        if isinstance(v, float) and v <= 0:
            raise ValueError("duration must be > 0 s (or \"none\")")
        return v


Op = Annotated[Union[OpRemove, OpInsert, OpMove, OpUpdate, OpReplace, OpBrollAdd, OpBrollRemove, OpFlag,
                     OpUnflag, OpSet, OpTitle, OpWantedAdd, OpWantedUpdate, OpWantedRemove], Field(discriminator="op")]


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
                p.broll_wanted = [w for w in p.broll_wanted if w.over != op.id]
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
                for k in ("trim_start", "trim_end", "scale"):
                    v = getattr(op, k)
                    if v is not None:
                        setattr(seg, k, None if v == "none" else float(v))
                        changed.append(f"{k} {v}")
                if op.position is not None:
                    seg.position = None if op.position == "none" else tuple(op.position)
                    changed.append(f"position {op.position}")
                if op.sound is not None:
                    seg.sound = None if op.sound == "on" else "off"
                    changed.append(f"sound {op.sound}")
                if op.join_next is not None:
                    seg.join_next = True if op.join_next else None
                    changed.append("joined to the next segment" if op.join_next else "cut before the next segment")
                log.append(f"~ {op.id} updated: {', '.join(changed) or 'nothing'}")
            elif isinstance(op, OpReplace):
                i = pos(op.id)
                if any(s.id == op.by for s in p.segments):
                    raise PlanError(f"{op.by} is already in the plan")
                old = p.segments[i]
                uncut(op.by)
                p.segments[i] = PlanSegment(id=op.by, role=old.role, reason=op.reason, zoom=old.zoom, show=old.show,
                                            speed=old.speed, seconds=old.seconds, scale=old.scale,
                                            position=old.position)
                p.cut.append(PlanCut(ids=[op.id], reason=f"replaced by {op.by}: {op.reason}"))
                for b in [*p.broll, *p.broll_wanted]:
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
            elif isinstance(op, OpWantedAdd):
                if any(w.id == op.id for w in p.broll_wanted):
                    raise PlanError(f"b-roll opportunity {op.id} already exists")
                p.broll_wanted.append(PlanWanted(**op.model_dump(exclude={"op"})))
                log.append(f"+ b-roll wanted {op.id} over {op.over}: {op.show}")
            elif isinstance(op, OpWantedUpdate):
                hit = next((w for w in p.broll_wanted if w.id == op.id), None)
                if hit is None:
                    raise PlanError(f"no b-roll opportunity {op.id} in the plan")
                changed = {k: v for k, v in op.model_dump(exclude={"op", "id"}).items() if v is not None}
                for k, v in changed.items():
                    setattr(hit, k, v)
                log.append(f"~ b-roll wanted {op.id}: " + ", ".join(f"{k} {v}" for k, v in changed.items()))
            elif isinstance(op, OpWantedRemove):
                before = len(p.broll_wanted)
                p.broll_wanted = [w for w in p.broll_wanted if w.id != op.id]
                if len(p.broll_wanted) == before:
                    raise PlanError(f"no b-roll opportunity {op.id} in the plan")
                log.append(f"- b-roll wanted {op.id}")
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
                if op.duration is not None:
                    t.duration = None if op.duration == "none" else op.duration
                    changed.append(f"duration {op.duration}" + ("" if op.duration == "none" else " s"))
                if op.sub is not None:
                    t.sub = None if op.sub == "none" else op.sub
                    t.sub_offset = 0.0 if t.sub is None else t.sub_offset
                    changed.append(f"sub {op.sub!r}")
                if op.sub_offset is not None:
                    t.sub_offset = op.sub_offset
                    changed.append(f"sub_offset {op.sub_offset:g} s")
                if op.y is not None:
                    t.y = None if op.y == "none" else float(op.y)
                    changed.append("centred" if t.y is None else f"at {t.y:.0%} of the height")
                if op.until is not None:
                    t.until = None if op.until == "none" else op.until
                    changed.append(f"until {op.until}")
                if op.behind is not None:
                    t.behind = True if op.behind else None
                    changed.append("he passes under it and stands in front" if op.behind else "in front of him")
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
    show: str | None = None  # set segments: demo | fast | glimpse; work segments: timelapse
    speed: float | None = None  # set / work segments: speed of the sped-up part (after rounding to frames)


@dataclass
class Check:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    frames: int = 0  # planned timeline length (before beat sync)
    placed: list[Placed] = field(default_factory=list)
    cut_ids: list[str] = field(default_factory=list)
    hold_frames: int = 0  # plan.hold_end in frames (included in `frames`)
    outro_frames: int = 0  # the digest's outro clip (included in `frames`)
    drop_in_frames: tuple[int, int, int] | None = None  # (lead, fall, landing) of the drop-in, before everything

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
    if plan.drop_in:
        rec = _check_drop_in(plan.drop_in, d, r)
    if plan.hook:
        for sid in plan.hook.ids:
            seg = d.segment(sid)
            if seg is None:
                E(f"hook: {sid} does not exist in the digest")
            elif seg.kind != "speech":
                E(f"hook: {sid} is {seg.kind}; a hook is a spoken line")
            elif plan.hook.ids.count(sid) > 1:
                E(f"hook: {sid} is listed twice")
            else:
                n = d.tl_frames(seg)
                r.placed.append(Placed(sid, "hook", rec, rec + n, plan.hook.zoom, plan.hook.reason, TEASER))
                rec += n
        if rec / fps > HOOK_MAX:
            W(f"hook runs {float(rec / fps):.1f}s: a teaser works best under {HOOK_MAX:g}s")
        if plan.segments and plan.segments[0].id == plan.hook.ids[0]:
            W(f"hook: {plan.hook.ids[0]} is also the first segment (it plays twice in a row)")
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
        if seg.kind in ("set", "work") and (s.trim_start or s.trim_end):
            E(f"segments: {s.id} is {seg.kind}: trim_start / trim_end are for speech and no-speech segments")
        if seg.kind in ("set", "work") and s.sound is not None:
            E(f"segments: {s.id} is {seg.kind}: it plays without sound already ('sound' is for speech "
              "and no-speech segments)")
        if seg.kind in ("set", "work") and s.join_next:
            E(f"segments: {s.id} is {seg.kind}: join_next is for speech and no-speech segments")
        if s.scale is not None and s.zoom is not None:
            E(f"segments: {s.id}: give zoom or scale, not both")
        if s.position is not None and s.scale is None:
            E(f"segments: {s.id}: position moves a scaled picture: give scale too")
        elif s.position is not None and any(abs(v) > (s.scale - 1) * 50 + 1e-6 for v in s.position):
            E(f"segments: {s.id}: position {list(s.position)} uncovers the frame edge at scale {s.scale:g} "
              f"(at most {(s.scale - 1) * 50:g}% each way)")
        if seg.kind == "set":
            if s.speed is not None and not 1.5 <= s.speed <= MAX_SPEED:
                E(f"segments: {s.id} speed {s.speed:g}: exercise sets take 1.5-{MAX_SPEED:g}")
            pieces = seg_pieces(s, seg, d)
            n = sum(x[4] for x in pieces)
            fast = [x[2] for x in pieces if x[3] != "rep"]
            r.placed.append(Placed(s.id, s.role, rec, rec + n, _zoom_or_scale(s), s.reason, s.show or "fast",
                                   round(fast[0], 2) if fast else None))
        elif seg.kind == "work":
            if s.show is not None:
                E(f"segments: {s.id} is a work segment, 'show' is only for exercise sets (use speed or seconds)")
            if s.speed is not None and s.seconds is not None:
                E(f"segments: {s.id}: give speed or seconds, not both")
            pieces = seg_pieces(s, seg, d)
            n = sum(x[4] for x in pieces)
            if s.seconds is not None and pieces[0][2] >= WORK_MAX_SPEED - 0.01 and pieces[0][1] < seg.clips[0][1]:
                W(f"{s.id}: {s.seconds:g}s is under its length at {WORK_MAX_SPEED:g}x: its end is left out")
            r.placed.append(Placed(s.id, s.role, rec, rec + n, _zoom_or_scale(s), s.reason, "timelapse",
                                   round(pieces[0][2], 2)))
        else:
            for k in ("show", "speed", "seconds"):
                if getattr(s, k) is not None:
                    E(f"segments: {s.id} is {seg.kind}, '{k}' is only for exercise sets")
            if s.scale is not None:
                E(f"segments: {s.id} is {seg.kind}, 'scale' is for exercise sets and work segments (use zoom)")
            if s.join_next:
                problem = _join_problem(plan, s, d)
                if problem:
                    E(f"segments: {s.id} join_next: {problem}")
            clips = segment_clips(plan, s, d)
            if not clips:
                E(f"segments: {s.id}: trim_start + trim_end leave nothing of it")
            rate = parse_fps(d.sources[seg.source].fps)
            n = sum(_tl_len(b - a, rate, fps) for a, b in clips)
            r.placed.append(Placed(s.id, s.role, rec, rec + n, _zoom_or_scale(s), s.reason))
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

    placed = {p.id: p for p in r.placed if p.show != TEASER}  # b-roll, titles...: the segment's own place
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

    seen_w: set[str] = set()
    for w in plan.broll_wanted:
        where = f"b-roll wanted {w.id} (over {w.over})"
        if not _WANT.match(w.id):
            E(f"{where}: ids are W1, W2...")
        if w.id in seen_w:
            E(f"{where}: {w.id} is used twice")
        seen_w.add(w.id)
        p = placed.get(w.over)
        if p is None:
            E(f"{where}: {w.over} is not in the plan's segments")
            continue
        seg_s = float(Fraction(p.rec_out - p.rec_in) / fps)
        if w.offset >= seg_s - BROLL_MIN / 2:
            E(f"{where}: offset {w.offset:g}s is past the segment ({seg_s:.1f}s)")
        elif w.seconds < BROLL_MIN:
            E(f"{where}: {w.seconds:g}s is too short (min {BROLL_MIN:g}s)")
        elif w.offset + w.seconds > seg_s + 1e-6:
            W(f"{where}: runs {w.offset + w.seconds - seg_s:.1f}s past the end of {w.over} (over the next segment)")
        if w.approved:
            W(f"{where}: approved, no material yet (a placeholder card in the preview; deliver refuses it)")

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
        if t.until is not None:
            order_ = [s.id for s in plan.segments]
            if t.until not in placed:
                E(f"{where}: until {t.until} is not in the plan's segments")
            elif order_.index(t.until) <= order_.index(t.over):
                E(f"{where}: until {t.until} must come after {t.over} in the plan")
            if t.duration is not None:
                E(f"{where}: give duration or until, not both")
            if t.part is not None:
                E(f"{where}: until is for titles over whole segments (not with part)")
        if t.offset >= room:
            E(f"{where}: offset {t.offset:g}s is past the segment ({seg_s:.1f}s)")
        if t.sub is None and t.sub_offset:
            E(f"{where}: sub_offset without a sub")
        if t.sub is not None and t.sub_offset >= (t.duration or room - t.offset):
            E(f"{where}: sub {t.sub!r} starts {t.sub_offset:g}s in, after the title ends")
        elif t.duration is not None and t.offset + t.duration > room + 1e-6:
            W(f"{where}: runs {t.offset + t.duration - room:.1f}s past {t.over} (over the next segment)")
    order = [s.id for s in plan.segments]
    for sid in plan.music_changes:
        if sid not in placed:
            E(f"music change at {sid}: not in the plan's segments")
    known = [order.index(x) for x in plan.music_changes if x in placed]
    if known != sorted(set(known)):
        E("music_changes must be in playing order, each segment once")
    if plan.music_changes and plan.music_changes[0] == order[0]:
        E(f"music change at {order[0]}: the first segment already starts the first track")
    if plan.timer:
        for sid in (plan.timer.start, plan.timer.end):
            if sid is not None and sid not in placed:
                E(f"timer: {sid} is not in the plan's segments")
        if plan.timer.end in placed and plan.timer.start in placed                 and order.index(plan.timer.end) <= order.index(plan.timer.start):
            E("timer: end must come after start (end = the first segment without the timer)")
    elif d.workout is not None and d.workout.get("timer", False):
        W("workout video without a timer: add \"timer\": {\"start\": <watch start>, \"end\": <after poses>}")
    if plan.hold_end and plan.hold_end * fps < 1:
        E(f"hold_end {plan.hold_end:g}s is shorter than a frame")
    r.hold_frames = round(plan.hold_end * fps)
    if d.outro:
        r.outro_frames = _tl_len(d.outro["frames"], Fraction(d.outro["fps"]), fps)
    rec += r.hold_frames + r.outro_frames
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


def _check_drop_in(di: PlanDropIn, d: Digest, r: Check) -> int:
    """Errors of the plan's drop-in; returns its timeline frames (0 when it cannot play)."""
    from vedit import dropin
    E = r.errors.append
    j = d.jump(di.jump)
    if j is None:
        have = ", ".join(x["id"] for x in d.jumps or []) or "none (no jump found before he first speaks)"
        E(f"drop_in: {di.jump} is not a jump of the digest (jumps: {have})")
        return 0
    if di.plate is not None and all(p.id != di.plate for p in j.plates):
        E(f"drop_in: {di.jump} has no plate {di.plate} (it has {', '.join(p.id for p in j.plates)})")
        return 0
    src = d.sources[j.source]
    rate = parse_fps(src.fps)
    # the cutout, its shadow and the plate are the clip's own size, fitted like the clip: same shape only
    from vedit.probe import probe as _probe
    try:
        m = _probe(Path(src.path))
        w, h = m.width or d.size[0], m.height or d.size[1]
    except Exception:  # the media is offline: checked again at build time
        w, h = d.size
    if abs(w / h - d.size[0] / d.size[1]) > 0.01:
        E(f"drop_in: {src.name} is {w}x{h}, the timeline {d.size[0]}x{d.size[1]}: the drop-in needs footage "
          "in the timeline's shape (no reframing)")
        return 0
    lead, fall, landing = dropin.frames_for(j, rate, d.frame_rate, di.seconds)
    r.drop_in_frames = (lead, fall, landing)
    return lead + fall + landing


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
    source, and both digests must cover the same segments (none new, none gone).
    Clip frames may differ (other silence settings, words added back), the text may
    differ (job `transcript_fixes`: see `rebase_text_changes`), and the new digest
    may have more assets (added at the end of a group).
    """
    out = []
    if [s.id for s in old.segments] != [s.id for s in new.segments]:
        out.append(f"segment IDs differ ({len(old.segments)} -> {len(new.segments)} segments)")
    for s in old.segments:
        t = new.segment(s.id)
        if t is None:
            continue
        if (t.kind, t.source) != (s.kind, s.source):
            out.append(f"{s.id}: {s.kind} {s.text[:40]!r} -> {t.kind} {t.text[:40]!r}")
    old_a = [(a.id, a.hash) for a in old.assets]
    if old_a != [(a.id, a.hash) for a in new.assets][:len(old_a)]:
        out.append("assets differ (new assets may only be added at the end)")
    return out


def rebase_text_changes(old: Digest, new: Digest) -> list[str]:
    """Segments whose text changed between two digests (shown on a rebase, e.g. transcript fixes)."""
    out = []
    for s in old.segments:
        t = new.segment(s.id)
        if t is not None and t.text != s.text:
            out.append(f"{s.id}: {s.text[:40]!r} -> {t.text[:40]!r}")
    return out


# ---------------------------------------------------------------- building


def trimmed_clips(s: PlanSegment, seg: DSegment, d: Digest) -> list[tuple[int, int]]:
    """A speech / nonspeech segment's source clips without the plan's trim_start / trim_end
    (seconds of kept material, counted at the source rate)."""
    clips = [tuple(c) for c in seg.clips]
    if s.trim_start is None and s.trim_end is None:
        return clips
    rate = parse_fps(d.sources[seg.source].fps)

    def cut_head(cs: list[tuple[int, int]], n: int) -> list[tuple[int, int]]:
        out = []
        for a, b in cs:
            if n >= b - a:
                n -= b - a
                continue
            out.append((a + n, b))
            n = 0
        return out

    if s.trim_start:
        clips = cut_head(clips, round(s.trim_start * rate))
    if s.trim_end:
        clips = [(-b, -a) for a, b in cut_head([(-b, -a) for a, b in reversed(clips)], round(s.trim_end * rate))]
        clips.reverse()
    return clips


def _next_in_plan(plan: Plan, s: PlanSegment) -> PlanSegment | None:
    ids = [x.id for x in plan.segments]
    i = ids.index(s.id) if s.id in ids else -1
    return plan.segments[i + 1] if 0 <= i < len(ids) - 1 else None


def _join_problem(plan: Plan, s: PlanSegment, d: Digest) -> str | None:
    """Why `s` cannot play on into the next plan segment (join_next), or None."""
    seg = d.segment(s.id)
    nxt = _next_in_plan(plan, s)
    if nxt is None:
        return "it is the last segment of the plan"
    other = d.segment(nxt.id)
    if other is None:
        return None  # reported for that segment
    if other.kind not in ("speech", "nonspeech"):
        return f"the next segment {nxt.id} is {other.kind}: join_next is for speech and no-speech segments"
    if other.source != seg.source:
        return f"the next segment {nxt.id} is from another source"
    if s.trim_end:
        return "with trim_end: the join would play the trimmed end again (drop one of them)"
    a, b = trimmed_clips(s, seg, d), trimmed_clips(nxt, other, d)
    if not a or not b:
        return None  # reported as an empty segment
    gap = b[0][0] - a[-1][1]
    rate = parse_fps(d.sources[seg.source].fps)
    if gap < 0:
        return f"the next segment {nxt.id} does not come after it in the source"
    if gap > JOIN_MAX * rate:
        return f"{float(gap / rate):.1f}s of source between it and {nxt.id} (at most {JOIN_MAX:g}s)"
    return None


def segment_clips(plan: Plan, s: PlanSegment, d: Digest) -> list[tuple[int, int]]:
    """A speech / nonspeech segment's source clips as the plan plays them: trimmed (trim_start / trim_end) and,
    with join_next, its last clip running on to where the next plan segment starts (the source between them
    plays: no cut)."""
    seg = d.segment(s.id)
    clips = trimmed_clips(s, seg, d)
    if s.join_next and clips and _join_problem(plan, s, d) is None:
        nxt = _next_in_plan(plan, s)
        b = trimmed_clips(nxt, d.segment(nxt.id), d)
        clips[-1] = (clips[-1][0], max(clips[-1][1], b[0][0]))
    return clips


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
    """How a set or work segment of the plan plays (vedit.digest.set_pieces / work_pieces with the plan's choices)."""
    from vedit.timecode import parse_fps
    rate = parse_fps(d.sources[seg.source].fps)
    if seg.kind == "work":
        return work_pieces(seg, s.speed, s.seconds, rate, d.frame_rate, d.timelapse)
    return set_pieces(seg, s.show, s.speed, s.seconds, rate, d.frame_rate, d.workout)


PUSH_RUN = 8.0  # s: a run of push segments grows by one push (push_to) every this long


def _continue_push(run: list[Clip], push_to: float, fps: Fraction) -> None:
    """Consecutive speech segments with zoom "push": one slow push-in across the cuts between them, so the framing
    keeps creeping in instead of going back to 1.0 at each cut (user, Day 102 1:27: "un zoom continuo ligero").
    A single segment keeps its own push (1.0 -> push_to)."""
    if len(run) < 2:
        return
    total = sum(c.duration for c in run)
    end = 1 + (push_to - 1) * max(1.0, float(total / fps) / PUSH_RUN)
    at = 0
    for c in run:
        s0 = 1 + (end - 1) * at / max(1, total - 1)
        s1 = 1 + (end - 1) * (at + c.duration - 1) / max(1, total - 1)
        c.scale_keys = [(0, round(s0, 4)), (c.duration - 1, round(s1, 4))]
        at += c.duration


def build_timeline(plan: Plan, d: Digest, linked: list[MediaInfo], assets: dict[str, MediaInfo],
                   punch: float = 1.1, push_to: float = 1.06, voice_db: dict[int, float] | None = None,
                   outro: MediaInfo | None = None, outro_db: float = 0.0,
                   drop_in=None) -> tuple[Timeline, list[Placed]]:
    """V1 from the plan's segments (source-adjacent pieces are joined), b-roll on V2+.

    `linked`: the media each digest source plays from (originals or edit copies),
    by source index. `assets`: asset ID -> MediaInfo. `voice_db`: gain (dB) on the sound of the
    speech / nonspeech clips of each source index. `outro`: the digest's outro clip (whole, its own
    sound at `outro_db`), after the last segment. `drop_in`: the plan's drop-in, made ready by the caller
    (vedit.dropin.DropIn: its cutout, shadow and plate files), played first.
    """
    fps = d.frame_rate
    tl = Timeline(d.name, fps, d.size[0], d.size[1])
    placed: list[Placed] = []
    rec = 0
    if plan.drop_in:
        if drop_in is None:
            raise ValueError("the plan has a drop_in: build it with its files (vedit.dropin.DropIn)")
        from vedit import dropin
        rec = dropin.place(tl, drop_in)
        if voice_db and voice_db.get(drop_in.jump.source) and drop_in.media.audio:
            next(c for c in tl.clips if c.name == dropin.LANDING).volume_db = voice_db[drop_in.jump.source]
    prev: tuple[Clip, str | None] | None = None  # last V1 clip and the zoom of its segment
    push_runs: list[list[Clip]] = []  # V1 clips of consecutive speech segments with zoom "push", one run each
    for sid in (plan.hook.ids if plan.hook else []):  # the teaser: whole speech segments, before the rest
        seg = d.segment(sid)
        media = linked[seg.source]
        rate = media.frame_rate or fps
        start = rec
        pieces = [(a, b) for a, b in seg.clips if _tl_len(b - a, rate, fps) > 0]
        for k, (a, b) in enumerate(pieces, 1):
            n = _tl_len(b - a, rate, fps)
            c = Clip(media, "V1", rec, n, src_in=a, name=f"hook_{sid}" + (f"_{k}" if len(pieces) > 1 else ""))
            if voice_db and voice_db.get(seg.source) and media.audio:
                c.volume_db = voice_db[seg.source]
            z = plan.hook.zoom
            if z == "punch":
                c.scale = punch
            elif z == "push" and n > 1:
                c.scale_keys = [(0, 1.0), (n - 1, push_to)]
            else:
                c.scale = 1.0
            tl.clips.append(c)
            rec += n
        placed.append(Placed(sid, "hook", start, rec, plan.hook.zoom, plan.hook.reason, TEASER))
    for s in plan.segments:
        seg: DSegment = d.segment(s.id)
        media = linked[seg.source]
        rate = media.frame_rate or fps
        start = rec
        if seg.kind == "work":  # timelapse: the whole segment sped up, picture only (the music carries it)
            for a, b, sp, tag, n in seg_pieces(s, seg, d):
                c = Clip(media, "V1", rec, n, src_in=a, name=s.id, speed=sp, video_only=True,
                         volume_db=-96.0 if media.audio else None)
                if s.scale:
                    c.scale = s.scale
                    if s.position:
                        c.position = (s.position[0] / 100 * tl.width, s.position[1] / 100 * tl.height)
                elif s.zoom == "punch":
                    c.scale = punch
                elif s.zoom == "push" and n > 1:
                    c.scale_keys = [(0, 1.0), (n - 1, push_to)]
                else:
                    c.scale = 1.0  # no rule zooms on sped-up footage
                tl.clips.append(c)
                rec += n
            prev = None
            placed.append(Placed(s.id, s.role, start, rec, s.zoom, s.reason, "timelapse", round(sp, 2)))
            continue
        if seg.kind == "set":  # exercise set: the rep at normal speed, sped-up parts; picture only
            for a, b, sp, tag, n in seg_pieces(s, seg, d):
                c = Clip(media, "V1", rec, n, src_in=a, name=f"{s.id}_{tag}", speed=sp, video_only=True,
                         volume_db=-96.0 if media.audio else None)
                if s.scale:
                    c.scale = s.scale  # the plan's fixed framing for the whole set
                    if s.position:
                        c.position = (s.position[0] / 100 * tl.width, s.position[1] / 100 * tl.height)
                elif tag == "rep":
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
        clips = segment_clips(plan, s, d)
        muted = s.sound == "off"
        for k, (a, b) in enumerate(clips, 1):
            n = _tl_len(b - a, rate, fps)
            if n <= 0:
                continue
            last, last_zoom = prev if prev else (None, None)
            if (last is not None and last.media.path == media.path and s.zoom is None and last_zoom is None
                    and last.video_only == muted and last.src_in + last.src_frames(fps) == a):
                last.duration += n  # continuous source: no cut between these segments
                last.name = f"{last.name.split('-')[0].split('_')[0]}-{s.id}"
            else:
                name = s.id if len(clips) == 1 else f"{s.id}_{k}"
                c = Clip(media, "V1", rec, n, src_in=a, name=name)
                if muted:  # picture only, like a set: subtitles and ducking skip it (subtitles.retime)
                    c.video_only = True
                    c.volume_db = -96.0 if media.audio else None
                elif voice_db and voice_db.get(seg.source) and media.audio:
                    c.volume_db = voice_db[seg.source]
                if s.zoom == "punch":
                    c.scale = punch
                elif s.zoom == "push" and n > 1:
                    c.scale_keys = [(0, 1.0), (n - 1, push_to)]
                    if last is not None and last_zoom == "push" and push_runs and push_runs[-1][-1] is last:
                        push_runs[-1].append(c)
                    else:
                        push_runs.append([c])
                elif s.zoom == "none":
                    c.scale = 1.0  # blocks the zoom rules on this clip
                tl.clips.append(c)
                prev = (c, s.zoom)
            rec += n
        placed.append(Placed(s.id, s.role, start, rec, s.zoom, s.reason))

    for run in push_runs:
        _continue_push(run, push_to, fps)

    if outro is not None:
        n = _tl_len(outro.frames, outro.frame_rate or fps, fps)
        c = Clip(outro, "V1", rec, n, src_in=0, name="outro", scale=1.0)
        if outro.audio and outro_db:
            c.volume_db = outro_db
        tl.clips.append(c)
        rec += n

    by_id = {p.id: p for p in placed if p.show != TEASER}
    spans: dict[str, list[tuple[int, int]]] = {}
    for b in sorted(plan.broll, key=lambda b: (by_id[b.over].rec_in, b.offset)):
        p, m = by_id[b.over], assets[b.asset]
        rec_in = p.rec_in + round(b.offset * fps)
        dur_s = b.duration if b.duration is not None else float(Fraction(p.rec_out - rec_in) / fps)
        n = max(1, round(dur_s * fps))
        gap = p.rec_out - (rec_in + n)
        if gap and abs(gap) <= round(BROLL_SNAP * fps):
            n += gap  # ends a few frames off the segment's end: snap (no stray frame of the clip below)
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
        if b.scale is not None:
            c.frame_scale = b.scale
        if b.position is not None:
            c.position = (b.position[0] / 100 * tl.width, b.position[1] / 100 * tl.height)
        if m.audio:
            c.volume_db = -96.0  # b-roll sound off (raise it in Resolve if wanted)
        tl.clips.append(c)
    return tl, placed


def with_placeholders(plan: Plan) -> Plan:
    """The plan with every approved b-roll opportunity as a b-roll entry over its segment (asset = its W id),
    for a build whose assets map those ids to placeholder cards (vedit.placeholder)."""
    extra = [PlanBroll(asset=w.id, over=w.over, offset=w.offset, duration=w.seconds, reason=f"placeholder: {w.show}")
             for w in plan.broll_wanted if w.approved]
    if not extra:
        return plan
    p = plan.model_copy(deep=True)
    p.broll += extra
    return p


def describe_show(pc: Placed) -> str:
    if not pc.show:
        return ""
    return pc.show + (f" {pc.speed:g}x" if pc.speed else "")


def _zoom_or_scale(s: PlanSegment) -> str | None:
    """What the review table shows in its zoom column: the plan's zoom, or a set's fixed scale
    (+ "muted" for a segment with its sound off)."""
    z = f"x{s.scale:g}" if s.scale else s.zoom
    return f"{z or ''}{MUTED}" if s.sound == "off" else z


MUTED = "+muted"


def describe_zoom(z: str | None) -> str:
    if z and z.endswith(MUTED):
        base = describe_zoom(z[:-len(MUTED)] or None)
        return f"{base}, muted" if base else "muted"
    if z and z.startswith("x"):
        return z
    return {"punch": "punch", "push": "push", "none": "no zoom"}.get(z or "", "")
