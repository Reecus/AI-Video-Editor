"""Music on the timeline (milestone 5): cuts on beats, music track, ducking. No LLM.

Beat sync moves each cut between two V1 clips onto the nearest beat (or bar
start) of the music, within limits that never cost speech:
  - later (up to `max_extend`): the outgoing clip is extended into the
    material the silence cut removed (source frames no other clip uses)
  - earlier (up to `max_trim`): the outgoing clip's tail is trimmed, never
    closer than `speech_margin` to its last word; without a transcript only
    into the silence padding
Everything after a moved cut ripples (all tracks, markers). Cuts with no
beat in reach stay where they are and are reported.

The music clip goes on the first free audio track from A2, starting at timeline
frame 0 at `start` seconds into the track, cut at the end of the V1 edit.
Its level is `volume_db` under speech; with ducking and a transcript it rises
to `gap_db` in pauses of `min_gap` s or more (volume keyframes). It fades out
when the track is cut short.

Long videos (job music.playlist): several tracks back to back on A2/A3 (alternating, so each crossfade is
two overlapping clips), looping from the first when the edit is longer. The ducking is worked out once
for the whole edit and each track gets its part of it, plus its crossfade ramps.

Track changes (plan `music_changes`): instead of each track playing to its end, track i+1 starts at a
given timeline frame (e.g. the chill intro track hands over to the workout track when the watch
starts), crossfading around it.

`end` (both): where the music stops, e.g. before an outro clip with its own sound; it fades out there.

Credits and copyright notes: a music file may have a credits file next to it (credits.txt, creditos.txt
or credit.txt). Besides the licence text, the user writes their own notes there; a note about a
copyright problem ("tiktok tiene pedos", "no usar") flags the track (`track_status`). No credits file =
fine to use (user, 2026-12-08).
"""

from __future__ import annotations

import bisect
import re
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from pathlib import Path

from vedit.beats import BeatGrid
from vedit.probe import MediaInfo
from vedit.subtitles import TlWord
from vedit.timeline import Clip, Timeline

SYNC_MODES = ("off", "beat", "bar")
SYNC_STYLE = {"off": "off", "cuts-on-beat": "beat", "cuts-on-bar": "bar"}  # job style.music_sync values
SILENT_DB = -60.0


CREDIT_FILES = ("credits.txt", "creditos.txt", "credit.txt")
# The user's notes in credits files that mark a copyright problem (Spanish slang: "tiene pedos" = has trouble)
ISSUE_RE = re.compile(r"pedo|no usar|no recomend|recomendable no|\bcopyright\b|reclam|\bclaim|\bstrike|bloque|silenciad|\bmuted",
                      re.I)
# The user's own short notes (not licence text): kept out of the video description
NOTE_RE = re.compile(r"^\s*(tiktok|youtube|instagram|tiene|pedos|recomendable|no usar)\b", re.I)


def credits_file(music_file: str | Path) -> Path | None:
    """The credits file next to a music file (credits.txt, creditos.txt or credit.txt), or None."""
    folder = Path(music_file).parent
    for name in CREDIT_FILES:
        if (folder / name).is_file():
            return folder / name
    return None


@dataclass(frozen=True)
class TrackStatus:
    file: str
    status: str  # ok (no credits file) | credited (licence text, no problem noted) | flagged (problem noted)
    credits: str | None = None  # the credits file
    notes: tuple[str, ...] = ()  # the user's notes that flag it
    epidemic: bool = False  # an Epidemic Sound track (ES_ file or an epidemicsound.com credit): the user subscribes


def track_status(music_file: str | Path) -> TrackStatus:
    """Whether a music track is safe to use, from the credits file next to it (see the module doc)."""
    path = Path(music_file)
    cf = credits_file(path)
    text = cf.read_text(encoding="utf-8-sig", errors="replace") if cf else ""
    epidemic = path.name.startswith("ES_") or "epidemicsound.com" in text.lower()
    if cf is None:
        return TrackStatus(str(path), "ok", None, (), epidemic)
    notes = tuple(line.strip() for line in text.splitlines() if ISSUE_RE.search(line))
    return TrackStatus(str(path), "flagged" if notes else "credited", str(cf), notes, epidemic)


AUDIO_EXT = {".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac", ".opus"}


def library(root: str | Path) -> list[TrackStatus]:
    """Every audio file under `root` with its status. A track is also flagged when a file of the same
    name elsewhere in the library is flagged (the same song, copied to another folder)."""
    files = sorted(f for f in Path(root).rglob("*") if f.suffix.lower() in AUDIO_EXT and f.is_file())
    out = [track_status(f) for f in files]
    bad = {Path(t.file).name.lower(): t for t in out if t.status == "flagged"}
    for i, t in enumerate(out):
        twin = bad.get(Path(t.file).name.lower())
        if t.status != "flagged" and twin is not None:
            out[i] = TrackStatus(t.file, "flagged", t.credits, (f"same file as {twin.file}: {'; '.join(twin.notes)}",),
                                 t.epidemic)
    return out


@dataclass(frozen=True)
class MusicParams:
    sync: str = "off"  # off | beat | bar
    start: float | str = 0.0  # s into the track, or first-beat | first-bar
    volume_db: float = -18.0  # music level under speech
    gap_db: float = -8.0  # music level in pauses (ducking)
    ducking: bool = True
    min_gap: float = 1.5  # s of no speech that brings the music up (shorter pauses: no pumping)
    ramp: float = 0.3  # s, ducking ramps
    fade_out: float = 1.5  # s, when the music is cut before its end (0 = off)
    max_extend: float = 0.4  # s, how far a cut may move later (with max_trim: about one beat at 100+ BPM)
    max_trim: float = 0.1  # s, how far a cut may move earlier
    speech_margin: float = 0.06  # s kept after the last word when trimming

    def __post_init__(self):
        if self.sync not in SYNC_MODES:
            raise ValueError(f"music sync must be one of {', '.join(SYNC_MODES)}, got {self.sync!r}")
        if isinstance(self.start, str) and self.start not in ("first-beat", "first-bar"):
            raise ValueError(f"music start must be seconds, first-beat or first-bar, got {self.start!r}")


def start_seconds(grid: BeatGrid, p: MusicParams) -> float:
    if p.start == "first-beat":
        return grid.beats[0] if grid.beats else 0.0
    if p.start == "first-bar":
        return grid.downbeats[0] if grid.downbeats else 0.0
    return float(p.start)


def beat_frames(grid: BeatGrid, start_s: float, fps: Fraction, bars: bool = False) -> list[int]:
    """Beats (or bar starts) as timeline frames, for music starting at frame 0 at start_s."""
    times = grid.downbeats if bars else grid.beats
    return sorted({round((t - start_s) * fps) for t in times if t >= start_s - 0.5 / float(fps)})


# ---------------------------------------------------------------- beat sync


@dataclass
class CutMove:
    clip: str  # the outgoing clip
    before: int  # cut frame before syncing (original timeline)
    after: int  # cut frame after syncing (new timeline)
    delta: int  # frames added (+) or trimmed (-) at the end of the clip
    on_beat: bool
    note: str = ""  # why it was not moved


def extend_limits(tl: Timeline, words_by_source: dict[str, list] | None = None, margin: float = 0.06) -> list[int]:
    """Per V1 clip: timeline frames it can grow at its end without reusing source frames.

    With words (source-time Word lists by media path), a clip also stops
    `margin` before the next word after it: material a plan cut may be speech.
    """
    fps = tl.fps
    v1 = tl.track("V1")
    out = []
    for c in v1:
        rate = c.media.frame_rate or fps
        src_out = c.src_in + c.src_frames(fps)
        later = [o.src_in for o in v1 if o is not c and o.media.path == c.media.path and o.src_in >= src_out]
        if words_by_source and (ws := words_by_source.get(c.media.path)):
            out_s = float(Fraction(src_out) / rate)
            nxt = [w.start for w in ws if (w.start + w.end) / 2 >= out_s]
            if nxt:
                later.append(max(src_out, int((min(nxt) - margin) * rate)))
        limit = min(later, default=c.media.frames if c.media.frames is not None else src_out)
        out.append(max(0, int(float(Fraction(limit - src_out) * fps / rate) / c.speed)))
    return out


def trim_limits(tl: Timeline, words: list[TlWord] | None, p: MusicParams, padding: float) -> list[int]:
    """Per V1 clip: timeline frames that can be trimmed from its end without cutting speech."""
    fps = tl.fps
    margin = round(p.speech_margin * fps)
    out = []
    for c in tl.track("V1"):
        if words is None:
            limit = round(padding * fps) - margin  # only the padding is known to be silence
        else:
            ends = [w.end for w in words if c.rec_in <= w.start < c.rec_out]
            limit = c.rec_out - max(ends) - margin if ends else c.duration
        out.append(max(0, min(limit, c.duration - 1)))
    return out


def sync_cuts(tl: Timeline, beats: list[int], extend: list[int], trim: list[int], p: MusicParams) -> list[CutMove]:
    """Move V1 cuts onto beats (in place, rippling everything after each moved cut)."""
    fps = tl.fps
    max_e, max_t = round(p.max_extend * fps), round(p.max_trim * fps)
    v1 = tl.track("V1")
    others = [c for c in tl.clips if c.track != "V1"]
    moves: list[CutMove] = []
    ripple: list[tuple[int, int]] = []  # (original cut frame, frames added there)
    shift = 0
    for i, c in enumerate(v1):
        c.rec_in += shift
        if i == len(v1) - 1:
            break
        cut = c.rec_out
        lo, hi = cut - min(trim[i], max_t), cut + min(extend[i], max_e)
        reach = beats[bisect.bisect_left(beats, lo):bisect.bisect_right(beats, hi)]
        if not reach:
            ended = not beats or cut > beats[-1] + max_e
            moves.append(CutMove(c.name, cut - shift, cut, 0, False,
                                 "music has ended" if ended else "no beat in reach"))
            continue
        b = min(reach, key=lambda x: (abs(x - cut), x))
        d = b - cut
        c.duration += d
        if c.scale_keys:  # keep zoom keys inside the clip
            c.scale_keys = [(o, s) for o, s in c.scale_keys if o < c.duration] or c.scale_keys[:1]
        moves.append(CutMove(c.name, cut - shift, b, d, True))
        if d:
            ripple.append((cut - shift, d))
        shift += d

    def remap(frame: int) -> int:
        return frame + sum(d for at, d in ripple if at <= frame)

    for c in others:
        c.rec_in = remap(c.rec_in)
    tl.markers = [(remap(f), note) for f, note in tl.markers]
    return moves


# ---------------------------------------------------------------- music track


def free_audio_track(tl: Timeline) -> str:
    n = 2
    while tl.track(f"A{n}"):
        n += 1
    return f"A{n}"


def speech_spans(words: list[TlWord], join: int) -> list[tuple[int, int]]:
    spans: list[list[int]] = []
    for w in sorted(words, key=lambda w: w.start):
        if spans and w.start - spans[-1][1] < join:
            spans[-1][1] = max(spans[-1][1], w.end)
        else:
            spans.append([w.start, w.end])
    return [(a, b) for a, b in spans]


def _level_at(keys: list[tuple[int, float]], frame: int) -> float:
    if frame <= keys[0][0]:
        return keys[0][1]
    for (f0, v0), (f1, v1) in zip(keys, keys[1:]):
        if f0 <= frame <= f1:
            return v0 + (v1 - v0) * (frame - f0) / max(f1 - f0, 1)
    return keys[-1][1]


def volume_keys(length: int, words: list[TlWord] | None, p: MusicParams, fps: Fraction,
                fade: bool) -> list[tuple[int, float]]:
    """Ducking + fade-out keyframes (offsets in the music clip). [] = a fixed level is enough."""
    r = max(1, round(p.ramp * fps))
    keys: list[tuple[int, float]] = [(0, p.volume_db)]
    if p.ducking and words:
        spans = [(a, b) for a, b in speech_spans(words, round(p.min_gap * fps)) if a < length]
        edges = [0] + [x for a, b in spans for x in (a, b)] + [length]
        gaps = [(edges[k], edges[k + 1]) for k in range(0, len(edges), 2)]
        keys = []
        for g0, g1 in gaps:
            if g1 - g0 < round(p.min_gap * fps):
                continue
            if g0 == 0:
                keys += [(0, p.gap_db)]
            else:
                keys += [(g0, p.volume_db), (g0 + r, p.gap_db)]
            if g1 < length:
                keys += [(g1 - r, p.gap_db), (g1, p.volume_db)]
        if not keys or keys[0][0] != 0:
            keys.insert(0, (0, p.volume_db))
    if fade and p.fade_out > 0:
        f0 = max(1, length - round(p.fade_out * fps))
        level = _level_at(keys, f0)
        keys = [k for k in keys if k[0] < f0] + [(f0, level), (length - 1, SILENT_DB)]
    clean: dict[int, float] = {}
    for off, db in keys:
        clean[min(max(off, 0), length - 1)] = db
    out = sorted(clean.items())
    return [] if len(out) == 1 else out


@dataclass
class MusicPlacement:
    track: str
    file: str
    start_s: float
    frames: int
    volume_db: float
    keys: int
    warnings: list[str] = field(default_factory=list)


def _edit_end(tl: Timeline) -> int:
    return max([c.rec_out for c in tl.track("V1")] + [tl.min_duration], default=tl.duration)  # through a black hold


def place(tl: Timeline, info: MediaInfo, grid: BeatGrid, p: MusicParams, words: list[TlWord] | None,
          end: int | None = None) -> MusicPlacement:
    """Add the music clip under the V1 edit (in place), up to `end` (default: the end of the edit)."""
    fps = tl.fps
    start_s = start_seconds(grid, p)
    src_in = round(start_s * fps)  # audio clips count source time in timeline frames
    avail = int(Fraction(info.duration).limit_denominator(1_000_000) * fps) - src_in
    if avail <= 0:
        raise ValueError(f"music start {start_s:g}s is past the end of {info.name}")
    end = _edit_end(tl) if end is None else end
    length = min(avail, end)
    warnings = []
    if avail < end:
        warnings.append(f"{info.name} is shorter than the edit: music ends at {float(avail / fps):.1f}s "
                        f"of {float(end / fps):.1f}s")
    keys = volume_keys(length, words, p, fps, fade=avail > length or end < _edit_end(tl))
    track = free_audio_track(tl)
    tl.clips.append(Clip(info, track, 0, length, src_in=src_in, name=Path(info.path).stem, role="music",
                         volume_db=p.volume_db, volume_keys=keys))
    return MusicPlacement(track, info.path, round(start_s, 3), length, p.volume_db, len(keys), warnings)


def _crossfade_db(x: float) -> float:
    """Level (dB) of a fade-in at x = 0..1 of the crossfade (equal power: -3 dB in the middle)."""
    import math
    g = math.sin(x * math.pi / 2)
    return max(SILENT_DB, 20 * math.log10(g)) if g > 0 else SILENT_DB


def _slots(infos: list[MediaInfo], fps: Fraction, end: int, cf: int,
           changes: list[int] | None) -> list[tuple[int, int, int, list[str]]]:
    """(track index, timeline start, length, warnings) of each playlist clip. Without `changes` the tracks
    play to their end back to back (looping); with them track i+1 starts at changes[i] (crossfade centred
    there) and each track is cut where the next one takes over."""
    avail = [int(Fraction(i.duration).limit_denominator(1_000_000) * fps) for i in infos]
    out = []
    if changes is not None:
        if len(changes) > len(infos) - 1:
            raise ValueError(f"{len(changes)} music change(s) need {len(changes) + 1} tracks in assets.music, "
                             f"the job has {len(infos)}")
        if any(b <= a for a, b in zip([0] + changes, changes)) or (changes and changes[-1] >= end):
            raise ValueError("music changes must be in playing order, inside the edit")
        bounds = [0] + [max(0, c - cf // 2) for c in changes]
        for k, rec in enumerate(bounds):
            stop = changes[k] + (cf - cf // 2) if k < len(changes) else end
            length, warn = stop - rec, []
            if avail[k] < length:
                warn.append(f"{infos[k].name} is {avail[k] / float(fps):.1f}s, shorter than its part "
                            f"({length / float(fps):.1f}s): silence after it")
                length = avail[k]
            out.append((k, rec, length, warn))
        if len(infos) > len(changes) + 1:
            out[-1][3].append(f"{len(infos) - len(changes) - 1} track(s) of assets.music not used (no change for them)")
        return out
    rec, i = 0, 0
    while rec < end:
        length = min(avail[i % len(infos)], end - rec)
        if length < max(cf * 2, round(fps)) and out:
            break  # too short a tail for another track: the previous one is already fading out at the end
        warn = [f"{infos[i % len(infos)].name} played again (the playlist is shorter than the edit)"] if i >= len(infos) else []
        out.append((i % len(infos), rec, length, warn))
        if rec + length >= end:
            break
        rec += length - cf
        i += 1
    return out


def place_playlist(tl: Timeline, infos: list[MediaInfo], p: MusicParams, words: list[TlWord] | None,
                   crossfade: float, end: int | None = None, changes: list[int] | None = None) -> list[MusicPlacement]:
    """Tracks back to back from timeline frame 0 to `end` (default: the end of the edit), alternating two
    audio tracks so each pair overlaps by `crossfade` s; the list repeats when the edit is longer.
    `changes`: timeline frames where the next track takes over (see _slots)."""
    if not infos:
        raise ValueError("music playlist: no tracks")
    fps = tl.fps
    end = _edit_end(tl) if end is None else end
    cf = round(crossfade * fps)
    # one level curve for the whole edit: ducking under speech, fade-out at the end
    total = volume_keys(end, words, p, fps, fade=True) or [(0, p.volume_db), (end - 1, p.volume_db)]
    tracks = [free_audio_track(tl)]
    tracks.append(f"A{int(tracks[0][1:]) + 1}")
    out: list[MusicPlacement] = []
    slots = _slots(infos, fps, end, cf, changes)
    for n, (ti, rec, length, warn) in enumerate(slots):
        info = infos[ti]
        first, last = rec == 0, n == len(slots) - 1
        level = lambda f: _level_at(total, f)  # noqa: E731
        offs = sorted({0, length - 1} | {k - rec for k, _ in total if rec <= k < rec + length}
                      | ({round(cf * x / 4) for x in range(5)} if not first and cf else set())
                      | ({length - 1 - round(cf * x / 4) for x in range(5)} if not last and cf else set()))
        keys = []
        for off in offs:
            if not 0 <= off < length:
                continue
            db = level(rec + off)
            if not first and cf and off < cf:
                db += _crossfade_db(off / cf)
            if not last and cf and off > length - 1 - cf:
                db += _crossfade_db((length - 1 - off) / cf)
            keys.append((off, round(max(SILENT_DB, db), 2)))
        track = tracks[len(out) % 2]
        tl.clips.append(Clip(info, track, rec, length, src_in=0, name=Path(info.path).stem, role="music",
                             volume_db=p.volume_db, volume_keys=keys))
        out.append(MusicPlacement(track, info.path, 0.0, length, p.volume_db, len(keys), warn))
    return out


def report(grid: BeatGrid, p: MusicParams, placement: MusicPlacement, moves: list[CutMove] | None,
           fps: Fraction) -> dict:
    d = {"file": placement.file, "params": asdict(p), "placement": asdict(placement),
         "beats": {"tempo": grid.tempo, "steady": grid.steady, "beats": len(grid.beats),
                   "bar_confidence": grid.bar_confidence}}
    if moves is not None:
        d["sync"] = {
            "mode": p.sync, "cuts": len(moves), "on_beat": sum(m.on_beat for m in moves),
            "frames_added": sum(m.delta for m in moves),
            "moves": [asdict(m) for m in moves],
        }
    return d
