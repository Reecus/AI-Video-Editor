"""Rule-based zooms on the main track (milestone 4). No LLM.

Three rules, applied to the V1 clips of a Timeline in this order (a clip gets
at most one of them):

  1. emphasis: a stressed word (clearly louder than the speech around it, or
     with "!" / a number), or, without a transcript, a loudness peak. The zoom
     lands just before the word and holds to the end of the phrase (at most
     `hold` s), then returns to the normal framing.
       style "cut":  the clip is split; the middle part gets a fixed scale
                     (a hard punch-in on the same continuous shot)
       style "push": keyframes ramp to the scale over `ramp` s, and back
  2. rhythm: every Nth clip gets a fixed punch-in, so consecutive jump cuts
     alternate framing (this hides the jump). Clips shorter than `punch_min`
     are left alone: on short pieces of one shot it reads as camera shake.
  3. slow push: clips longer than `push_min` s that have no zoom get a slow
     keyframed push-in over the whole clip, so long takes do not look static.
     The same goes for the pieces either side of an emphasis zoom, and a fixed
     punch-in held longer than `max_static` s keeps creeping in (punchy preset:
     something changes on screen every few seconds, for viewer retention).

Zooms are written as FCPXML adjust-transform (fixed scale or keyframes), both
confirmed in free Resolve (resolve_notes §8). Splits keep the source frames
contiguous, so words, captions and the "extend by dragging" handles are
unaffected.

Loudness: a 50 ms RMS envelope of the original audio from FFmpeg's astats
filter, cached per file in cache/loudness/. Window 0 starts at the source's
first video frame (same time base as silence detection and transcripts).
"""

from __future__ import annotations

import re
import statistics
from dataclasses import asdict, dataclass, field
from fractions import Fraction

from vedit import cache
from vedit.probe import MediaInfo
from vedit.subtitles import CLAUSE_END, SENTENCE_END, TlWord
from vedit.timeline import Clip, Timeline, split_clip
from vedit.tools import ffmpeg_stdout

ENV_STEP = 0.05  # s per loudness window
ENV_VERSION = 1
FLOOR_DB = -70.0  # digital silence is stored as this
SPEECH_DB = -50.0  # windows below this are not speech (ignored for baselines)

STYLES = ("subtle", "punchy")

PRESETS: dict[str, dict] = {
    "subtle": dict(
        punch=1.08, every=3,
        emphasis="auto", emphasis_style="push", emphasis_scale=1.08, emphasis_db=6.0, emphasis_gap=8.0,
        hold=3.0, ramp=0.4, push_to=1.04, push_min=6.0,
    ),
    "punchy": dict(
        punch=1.15, every=2,
        emphasis="auto", emphasis_style="cut", emphasis_scale=1.3, emphasis_db=4.0, emphasis_gap=3.5,
        hold=2.0, ramp=0.25, push_to=1.08, push_min=4.0, max_static=6.0,
    ),
}

# Frequent filler words that are never worth a zoom, even when shouted.
STOPWORDS = {
    "pero", "porque", "como", "este", "esta", "esto", "estos", "estas", "eso", "esos", "entonces", "pues",
    "para", "cuando", "donde", "también", "tambien", "bueno", "vale", "sobre", "desde", "hasta", "muy",
    "that", "this", "with", "because", "then", "just", "like", "what", "when", "where", "well", "from",
    "there", "they", "have", "about", "really", "okay",
}


@dataclass(frozen=True)
class ZoomParams:
    punch: float  # fixed scale for the every-Nth-cut rule
    every: int  # punch-in every Nth clip on V1 (0 = off)
    emphasis: str  # auto (words if transcript, else loudness) | words | loudness | off
    emphasis_style: str  # cut | push
    emphasis_scale: float
    emphasis_db: float  # a word must be this many dB louder than the speech around it
    emphasis_gap: float  # s, least time between two emphasis zooms
    hold: float  # s, longest an emphasis zoom is held
    ramp: float  # s, keyframe ramp for push-style emphasis
    push_to: float  # slow push on long clips ends at this scale (1.0 = off)
    push_min: float  # s, clips at least this long get the slow push
    min_part: float = 0.4  # s, no split leaves a piece shorter than this
    punch_min: float = 1.5  # s, shorter clips get no rhythm punch (a 1.08 in/out every second looks shaky)
    max_static: float = 0.0  # s, a fixed punch-in held longer creeps in further (0 = off)

    @classmethod
    def from_preset(cls, style: str, **overrides) -> ZoomParams:
        if style not in PRESETS:
            raise ValueError(f"unknown zoom style {style!r} (use off, {', '.join(STYLES)})")
        values = dict(PRESETS[style])
        values.update({k: v for k, v in overrides.items() if v is not None})
        p = cls(**values)
        for name in ("punch", "emphasis_scale", "push_to"):
            if not 1.0 <= getattr(p, name) <= 2.0:
                raise ValueError(f"zoom {name} must be between 1.0 and 2.0, got {getattr(p, name)}")
        if p.emphasis not in ("auto", "words", "loudness", "off"):
            raise ValueError(f"zoom emphasis must be auto, words, loudness or off, got {p.emphasis!r}")
        if p.emphasis_style not in ("cut", "push"):
            raise ValueError(f"zoom emphasis_style must be cut or push, got {p.emphasis_style!r}")
        return p


# ---------------------------------------------------------------- loudness


@dataclass
class Envelope:
    db: list[float]  # RMS level per window; window 0 starts at the first video frame
    step: float = ENV_STEP

    def level(self, t0: float, t1: float) -> float:
        """Loudest window overlapping [t0, t1) seconds."""
        a = max(0, int(t0 / self.step))
        b = min(len(self.db), max(a + 1, int(-(-t1 // self.step))))
        return max(self.db[a:b], default=FLOOR_DB)

    def at(self, k: int) -> float:
        return self.db[k] if 0 <= k < len(self.db) else FLOOR_DB


_PTS = re.compile(r"pts_time:\s*(-?[\d.]+)")
_RMS = re.compile(r"RMS_level=(\S+)")


def parse_astats(text: str, step: float = ENV_STEP) -> list[float]:
    """ametadata print output -> dB per window, indexed by pts_time / step."""
    out: dict[int, float] = {}
    k = None
    for line in text.splitlines():
        if m := _PTS.search(line):
            k = int(round(float(m.group(1)) / step))
        elif (m := _RMS.search(line)) and k is not None and k >= 0:
            try:
                v = float(m.group(1))
            except ValueError:
                v = FLOOR_DB
            out[k] = round(max(v, FLOOR_DB), 1) if v == v else FLOOR_DB  # nan -> floor
    n = max(out, default=-1) + 1
    return [out.get(i, FLOOR_DB) for i in range(n)]


def loudness(info: MediaInfo, audio_stream: int = 0, use_cache: bool = True) -> Envelope | None:
    """50 ms RMS envelope of one audio stream (cached). None if the file has no audio."""
    if not info.audio:
        return None
    if audio_stream >= len(info.audio):
        raise ValueError(f"{info.name}: audio stream {audio_stream} requested, file has {len(info.audio)}")
    key = f"{info.hash}_a{audio_stream}_rms{int(ENV_STEP * 1000)}ms"
    hit = cache.load("loudness", key) if use_cache else None
    if hit and hit.get("_v") == ENV_VERSION:
        db = hit["db"]
    else:
        n = int(round(16000 * ENV_STEP))
        text = ffmpeg_stdout([
            "-i", info.path, "-map", f"0:a:{audio_stream}", "-vn", "-sn", "-dn",
            "-af", "aresample=async=1:first_pts=0,aformat=channel_layouts=mono,aresample=16000,"
                   f"asetnsamples=n={n}:p=0,"
                   "astats=metadata=1:reset=1:measure_overall=RMS_level:measure_perchannel=none,"
                   "ametadata=mode=print:key=lavfi.astats.Overall.RMS_level:file=-",
            "-f", "null", "-",
        ])
        db = parse_astats(text)
        cache.save("loudness", key, {"_v": ENV_VERSION, "file": info.name, "step": ENV_STEP, "db": db})
    # Audio pts 0 -> shift so window 0 is the first video frame (as silence.detect / transcribe do).
    shift = int(round(info.video_start / ENV_STEP))
    db = db[shift:] if shift > 0 else [FLOOR_DB] * -shift + db
    return Envelope(db)


# ---------------------------------------------------------------- emphasis candidates


@dataclass
class Emphasis:
    frame: int  # timeline frame where the stressed sound starts
    end: int | None  # suggested end of the zoom (phrase end), timeline frame
    score: float
    reason: str


def _letters(text: str) -> int:
    return sum(ch.isalpha() for ch in text)


def word_candidates(words: list[TlWord], envs: dict[str, Envelope], fps: Fraction, p: ZoomParams) -> list[Emphasis]:
    """Stressed words: louder than the speech within ±10 s, or marked with ! / a number."""
    levels: list[float | None] = []
    for w in words:
        env = envs.get(w.source)
        if env is None:
            levels.append(None)
            continue
        dur = float(Fraction(w.end - w.start) / fps)
        levels.append(env.level(w.src_start, w.src_start + dur))

    out = []
    for i, w in enumerate(words):
        bare = w.text.strip("¡!¿?.,;:…\"'()«»").lower()
        digit = any(ch.isdigit() for ch in bare)
        excl = "!" in w.text or "¡" in w.text
        if not digit and (_letters(bare) < 4 or bare in STOPWORDS):
            continue
        loud = 0.0
        if levels[i] is not None:
            near = [lv for j, x in enumerate(words) if (lv := levels[j]) is not None and lv > SPEECH_DB
                    and x.source == w.source and abs(x.src_start - w.src_start) <= 10]
            if near:
                loud = levels[i] - statistics.median(near)
        score = loud + (4.0 if excl else 0.0) + (2.0 if digit else 0.0)
        if score < p.emphasis_db:
            continue
        why = [f"+{loud:.0f} dB"] if loud >= 1 else []
        why += ["!"] if excl else []
        why += ["number"] if digit else []
        out.append(Emphasis(w.start, _phrase_end(words, i), round(score, 1),
                            f"stressed word '{w.text}' ({', '.join(why)})"))
    return out


def _phrase_end(words: list[TlWord], i: int) -> int | None:
    """Timeline frame where the phrase of words[i] ends: an emphasis zoom holds to it."""
    end = None
    for x in words[i:]:
        if x.source != words[i].source:
            break
        end = x.end
        if x.seg_end or x.text.endswith(SENTENCE_END + CLAUSE_END):
            break
    return end


FORCED_SCORE = 99.0  # forced emphasis (e.g. the day number of a workout intro) beats every stressed word


def forced_candidates(words: list[TlWord], force: list[tuple[int, str]]) -> list[Emphasis]:
    """Emphasis zooms the build asks for: (index into words, why), e.g. the "101" of "Este es el día 101"
    in every workout video (user, Day 101: "me gustó mucho el zoom en el 101")."""
    return [Emphasis(words[i].start, _phrase_end(words, i), FORCED_SCORE, f"{why} '{words[i].text}'")
            for i, why in force if 0 <= i < len(words)]


def peak_candidates(tl: Timeline, envs: dict[str, Envelope], p: ZoomParams) -> list[Emphasis]:
    """Without a transcript: loudness peaks well above the source's typical speech level."""
    fps = tl.fps
    out = []
    baselines: dict[str, float] = {}
    block = max(1, round(0.5 / ENV_STEP))
    for path, env in envs.items():
        # Typical speech *peak*: the loudest window of each 0.5 s block. A plain median of all
        # windows would sit near the room tone and make every syllable look like a peak.
        peaks = [m for i in range(0, len(env.db), block) if (m := max(env.db[i:i + block])) > SPEECH_DB]
        if peaks:
            baselines[path] = statistics.median(peaks)
    need = p.emphasis_db + 2  # stricter: no word check
    for c in tl.track("V1"):
        env, base = envs.get(c.media.path), baselines.get(c.media.path)
        if env is None or base is None:
            continue
        rate = c.media.frame_rate or fps
        s0 = float(Fraction(c.src_in) / rate)
        s1 = s0 + float(Fraction(c.src_frames(fps)) / rate)
        k0, k1 = int(-(-s0 // env.step)), int(s1 / env.step)
        for k in range(k0, k1):
            v = env.at(k)
            if v - base < need or v < env.at(k - 1) or v < env.at(k + 1):
                continue
            onset = k
            while onset > k0 and k - onset < 8 and env.at(onset - 1) > base + 2:
                onset -= 1
            frame = c.rec_in + round((onset * env.step - s0) * fps / c.speed)
            out.append(Emphasis(min(max(frame, c.rec_in), c.rec_out - 1), None, round(v - base, 1),
                                f"loudness peak (+{v - base:.0f} dB)"))
    return out


def select(cands: list[Emphasis], tl: Timeline, p: ZoomParams) -> dict[int, Emphasis]:
    """Strongest candidates first, at least emphasis_gap apart, one per V1 clip.

    Returns {index of the V1 clip: emphasis}.
    """
    clips = tl.track("V1")
    gap = round(p.emphasis_gap * tl.fps)
    taken: dict[int, Emphasis] = {}
    for e in sorted(cands, key=lambda e: (-e.score, e.frame)):
        i = next((i for i, c in enumerate(clips) if c.rec_in <= e.frame < c.rec_out), None)
        if i is None or i in taken:
            continue
        if any(abs(e.frame - t.frame) < gap for t in taken.values()):
            continue
        taken[i] = e
    return taken


# ---------------------------------------------------------------- applying


@dataclass
class Zoom:
    clip: str
    rec_in: int
    rec_out: int
    kind: str  # emphasis | punch | push
    scale: float | None = None
    keys: list[tuple[int, float]] = field(default_factory=list)
    reason: str = ""


def _emphasis(c: Clip, e: Emphasis, p: ZoomParams, fps: Fraction) -> tuple[list[Clip], Zoom]:
    sec = lambda s: max(1, round(s * fps))  # noqa: E731
    min_part = sec(p.min_part)
    a = max(c.rec_in, e.frame - 2)  # land just before the word
    if a - c.rec_in < min_part:
        a = c.rec_in
    b = a + sec(p.hold)
    if e.end is not None:
        b = min(b, max(e.end, a + sec(0.6)))
    if c.rec_out - b < min_part:
        b = c.rec_out
    b = min(b, c.rec_out)
    s = p.emphasis_scale

    if p.emphasis_style == "push":
        ri, dur = c.rec_in, c.duration
        r = max(1, min(sec(p.ramp), b - a))
        keys = [(a - ri, 1.0), (a - ri + r, s)]
        if b < c.rec_out and b - ri + r <= dur - 1 and b - ri > a - ri + r:
            keys += [(b - ri, s), (b - ri + r, 1.0)]
        c.scale_keys = keys
        return [c], Zoom(c.name, c.rec_in, c.rec_out, "emphasis", keys=keys, reason=e.reason + ", push")

    parts = []
    rest = c
    if a > rest.rec_in:
        first, rest = split_clip(rest, a, fps, (c.name, c.name + "_z"))
        parts.append(first)
    else:
        rest.name = c.name + "_z" if b < c.rec_out else c.name
    if b < rest.rec_out:
        zoomed, after = split_clip(rest, b, fps, (rest.name, c.name + "_r"))
        parts += [zoomed, after]
    else:
        zoomed = rest
        parts.append(zoomed)
    zoomed.scale = s
    return parts, Zoom(zoomed.name, zoomed.rec_in, zoomed.rec_out, "emphasis", scale=s, reason=e.reason + ", cut")


def _push(c: Clip, p: ZoomParams, fps: Fraction, reason: str) -> Zoom | None:
    """Slow push-in over a long clip without a zoom (in place), or None when it is short."""
    if p.push_to > 1.0 and c.duration >= round(p.push_min * fps) and c.duration > 1:
        c.scale_keys = [(0, 1.0), (c.duration - 1, p.push_to)]
        return Zoom(c.name, c.rec_in, c.rec_out, "push", keys=c.scale_keys, reason=reason)
    return None


def _plan_zoom_next(v1: list[Clip], i: int, short: int) -> bool:
    """The next long clip after v1[i] already has a fixed zoom from the plan: a rhythm punch on v1[i]
    would leave no framing change at that cut."""
    for c in v1[i + 1:]:
        if c.duration >= short:
            return c.scale is not None and c.scale > 1.0
    return False


def apply(tl: Timeline, p: ZoomParams, emphases: dict[int, Emphasis]) -> list[Zoom]:
    """Set zooms on the V1 clips of `tl` (in place; emphasis may split clips)."""
    fps = tl.fps
    v1 = tl.track("V1")
    zooms: list[Zoom] = []
    new_v1: list[Clip] = []
    n_long = 0  # clips long enough to count for the rhythm
    short = round(p.punch_min * fps)

    def framing_end(clip: Clip | None) -> float:
        # A set / work segment / muted carrier is its own shot: its plan framing (a close x1.8 moved
        # down onto push-ups) is no rhythm zoom to keep; copying it cut his face off (user, Day 101 1:07).
        if clip is None or clip.video_only:
            return 1.0
        if clip.scale_keys:
            return clip.scale_keys[-1][1]
        return clip.scale or 1.0

    for i, c in enumerate(v1):
        if c.scale is not None or c.scale_keys:  # already has a zoom (e.g. from a plan): leave it
            new_v1.append(c)
            continue
        if i not in emphases and p.every and c.duration < short:
            # a short piece (often a filler cut inside a sentence) keeps the framing before it: framing
            # in / out / in again within a second looks like a stutter (user, dia_94_5 0:37)
            prev = framing_end(new_v1[-1] if new_v1 else None)
            if prev > 1.0:
                c.scale = prev
                zooms.append(Zoom(c.name, c.rec_in, c.rec_out, "punch", scale=prev,
                                  reason="short clip: keeps the framing before it"))
            new_v1.append(c)
            continue
        n_long += 1  # emphasis clips count too: they change the framing
        if i in emphases:
            parts, z = _emphasis(c, emphases[i], p, fps)
            new_v1 += parts
            zooms.append(z)
            if p.max_static:  # the long pieces either side of the zoom: a slow push too
                for part in parts:
                    if part.scale is None and not part.scale_keys:
                        zp = _push(part, p, fps, "piece around an emphasis zoom")
                        if zp:
                            zooms.append(zp)
        elif p.every and n_long % p.every == 0 and n_long and not _plan_zoom_next(v1, i, short):
            reason = f"every {p.every}{'nd' if p.every == 2 else 'rd' if p.every == 3 else 'th'} cut"
            if p.max_static and c.duration > round(p.max_static * fps) and p.push_to > 1.0:
                c.scale_keys = [(0, p.punch), (c.duration - 1, round(p.punch * p.push_to, 4))]
                zooms.append(Zoom(c.name, c.rec_in, c.rec_out, "punch", keys=c.scale_keys,
                                  reason=f"{reason}, creeping in (held over {p.max_static:g}s)"))
            else:
                c.scale = p.punch
                zooms.append(Zoom(c.name, c.rec_in, c.rec_out, "punch", scale=p.punch, reason=reason))
            new_v1.append(c)
        else:
            zp = _push(c, p, fps, f"long clip ({float(c.duration / fps):.1f}s)")
            if zp:
                zooms.append(zp)
            new_v1.append(c)
    tl.clips = new_v1 + [c for c in tl.clips if c.track != "V1"]
    zooms.sort(key=lambda z: z.rec_in)
    return zooms


def upscale_warnings(tl: Timeline, zooms: list[Zoom], fill: bool = False, base: float = 1.0) -> list[str]:
    """Zooms that enlarge a source beyond its own pixels (soft image).

    fill: the clips will be reframed to fill the frame (vedit.reframe), else fit-to-frame.
    base: extra scale the reframing puts on mismatched clips (blur mode's main picture zoom).
    """
    worst: dict[str, tuple[float, MediaInfo]] = {}
    by_name = {c.name: c for c in tl.track("V1")}
    for z in zooms:
        c = by_name.get(z.clip)
        if c is None or not c.media.width or not c.media.height:
            continue
        s = z.scale or max((v for _, v in z.keys), default=1.0)
        fit = min(tl.width / c.media.width, tl.height / c.media.height)
        if fill:
            fit = max(tl.width / c.media.width, tl.height / c.media.height)
        elif base > 1.0 and abs((c.media.width / c.media.height) / (tl.width / tl.height) - 1) > 0.02:
            fit *= min(base, max(tl.width / c.media.width, tl.height / c.media.height) / fit)
        if fit * s > worst.get(c.media.path, (1.0001, None))[0]:
            worst[c.media.path] = (fit * s, c.media)
    return [f"{m.name}: zooms enlarge the source up to {f:.2f}x its own pixels (softer image)"
            for f, m in worst.values()]


def plan(tl: Timeline, p: ZoomParams, envs: dict[str, Envelope], words: list[TlWord] | None,
         force: list[tuple[int, str]] | None = None) -> tuple[list[Zoom], str]:
    """Pick emphasis moments and apply all zoom rules. Returns (zooms, emphasis source used).

    force: (index into words, why) of words that always get an emphasis zoom (unless emphasis is off).
    """
    mode = p.emphasis
    if mode == "auto":
        mode = "words" if words else "loudness"
    if mode == "words" and words:
        cands = word_candidates(words, envs, tl.fps, p)
    elif mode == "loudness":
        cands = peak_candidates(tl, envs, p)
    else:
        mode = "off" if mode == "off" else "off (no transcript)"
        cands = []
    if force and words and p.emphasis != "off":
        cands = forced_candidates(words, force) + cands
    return apply(tl, p, select(cands, tl, p)), mode


def report(zooms: list[Zoom], p: ZoomParams, style: str, mode: str, warnings: list[str]) -> dict:
    return {"style": style, "params": asdict(p), "emphasis_from": mode, "warnings": warnings,
            "zooms": [asdict(z) for z in zooms]}
