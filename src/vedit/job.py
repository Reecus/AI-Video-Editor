"""Job files: per-edit instructions (jobs/<name>.yaml).

Media can be anywhere on disk. Each media entry is a file, a folder or a glob
pattern (see vedit.media). Relative paths resolve against `media_root` when
it is set, otherwise against the project root.

    name: 2026-11-28_vlog              # optional, defaults to the file name
    media_root: D:/Footage/2026-11-28  # optional base for relative paths
    sources: [raw/]                    # main footage, in this order
    assets:
      broll:  [D:/Stock/city/]
      images: [D:/Brand/logo.png]
      music:  [D:/Music/track.mp3]
      sfx:    [D:/SFX/whoosh/]
      outro:  D:/Exports/teaser.mp4      # played whole after the plan, with its own sound
    format: portrait                   # portrait | landscape | square
    silence: {padding: 0.2}            # overrides the pace preset
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from vedit import media, project

FORMATS: dict[str, tuple[int, int]] = {
    "portrait": (1080, 1920),
    "landscape": (1920, 1080),
    "square": (1080, 1080),
}

# Which file kinds each asset group accepts.
ASSET_KINDS = {"broll": "video", "images": "image", "music": "audio", "sfx": "audio", "outro": "video"}


def _as_list(v):
    if v is None:
        return []
    return [v] if isinstance(v, (str, Path)) else list(v)


class Assets(BaseModel):
    model_config = ConfigDict(extra="forbid")
    broll: list[str] = Field(default_factory=list)
    images: list[str] = Field(default_factory=list)
    music: list[str] = Field(default_factory=list)
    sfx: list[str] = Field(default_factory=list)
    outro: list[str] = Field(default_factory=list)  # a finished clip played whole after the plan (see `outro`)

    @field_validator("broll", "images", "music", "sfx", "outro", mode="before")
    @classmethod
    def _lists(cls, v):
        return _as_list(v)  # allow a single path instead of a list


class SilenceSettings(BaseModel):
    """Overrides for the pace preset. Omitted values come from the preset."""
    model_config = ConfigDict(extra="forbid")
    threshold_db: float | None = Field(None, le=0, description="audio below this level is silence (dBFS)")
    min_silence: float | None = Field(None, gt=0, description="shortest silence that gets cut (s)")
    padding: float | None = Field(None, ge=0, description="audio kept on each side of speech (s)")
    min_clip: float | None = Field(None, ge=0, description="drop kept pieces shorter than this (s)")
    audio_stream: int = Field(0, ge=0, description="which audio stream to analyse (0 = first)")
    # Talking videos (user, 2026-12-20): fillers ("eeh") are voiced, so the silence cut keeps them, and
    # Whisper writes no word for them: they are the wordless gaps between words.
    word_gap: float | None = Field(None, gt=0, description="cut wordless gaps between words longer than this "
                                   "(s), even when not silent: fillers ('eeh'); none = keep them")
    sentence_gap: float | None = Field(None, gt=0, description="pause that ends a digest segment (s, default 0.8); "
                                       "shorter = finer segments, so repeated takes become their own segments")


class EditCopies(BaseModel):
    """Edit-friendly DNxHR copies (see vedit.copies)."""
    model_config = ConfigDict(extra="forbid")
    profile: Literal["proxy", "edit"] = "proxy"
    link: Literal["original", "copies"] = "original"  # what the exported timeline points at


class TranscribeSettings(BaseModel):
    """Local Whisper transcription (see vedit.transcribe). Language comes from the job's `language`."""
    model_config = ConfigDict(extra="forbid")
    model: str = "large-v3-turbo"  # tiny | base | small | medium | large-v3 | large-v3-turbo | path
    device: Literal["auto", "cuda", "cpu"] = "auto"
    compute_type: str | None = None  # default: int8_float16 on GPU, int8 on CPU
    beam_size: int = Field(5, ge=1, le=10)
    vad: bool = True  # skip non-speech (fewer hallucinated words)
    prompt: str | None = None  # vocabulary hints: names, brands, jargon
    audio_stream: int | None = Field(None, ge=0)  # default: silence.audio_stream


class CaptionSettings(BaseModel):
    """Overrides for the caption preset chosen in style.captions (see vedit.captions)."""
    model_config = ConfigDict(extra="forbid")
    font: str | None = None
    size: int | None = Field(None, gt=0)
    uppercase: bool | None = None
    color: str | None = None
    highlight: Literal["color", "box", "none"] | None = None
    highlight_color: str | None = None
    highlight_text: str | None = None
    stroke: int | None = Field(None, ge=0)
    stroke_color: str | None = None
    position: float | None = Field(None, gt=0, lt=1)
    max_width: float | None = Field(None, gt=0, le=1)
    max_lines: int | None = Field(None, ge=1, le=4)
    max_words: int | None = Field(None, ge=1)  # words per cue; when set, applies to the SRT too (1 = word by word)
    background: str | None = None  # "#RRGGBBAA" box behind each line (boxed preset)
    delay: float | None = Field(None, ge=-1, le=1)  # s: subtitles appear this much after the words (SRT too)
    max_word: float | None = Field(None, gt=0)  # s: longer words are shown only for their last seconds
    pause_break: float | None = Field(None, gt=0)  # s: a pause this long starts a new cue (several words per cue)
    srt_max_chars: int | None = Field(None, ge=10)  # SRT line length (default by format)


class ZoomSettings(BaseModel):
    """Overrides for the zoom preset chosen in style.zooms (see vedit.zooms)."""
    model_config = ConfigDict(extra="forbid")
    punch: float | None = Field(None, ge=1, le=2)  # fixed scale for the every-Nth-cut rule
    every: int | None = Field(None, ge=0)  # punch-in every Nth clip (0 = off)
    emphasis: Literal["auto", "words", "loudness", "off"] | None = None
    emphasis_style: Literal["cut", "push"] | None = None
    emphasis_scale: float | None = Field(None, ge=1, le=2)
    emphasis_db: float | None = Field(None, ge=0)  # how much louder than the speech around it
    emphasis_gap: float | None = Field(None, gt=0)  # s between emphasis zooms
    hold: float | None = Field(None, gt=0)  # s, longest emphasis zoom
    ramp: float | None = Field(None, gt=0)  # s, push-style ramp
    push_to: float | None = Field(None, ge=1, le=2)  # slow push on long clips (1 = off)
    push_min: float | None = Field(None, gt=0)  # s, clip length that gets the slow push
    max_static: float | None = Field(None, ge=0)  # s a fixed punch-in may hold before it creeps in (0 = off)


class MusicSettings(BaseModel):
    """Music track and beat sync (see vedit.music). The file is assets.music[track]."""
    model_config = ConfigDict(extra="forbid")
    track: int = Field(0, ge=0)  # which file of assets.music
    start: float | Literal["first-beat", "first-bar"] | None = None  # s into the track (default 0)
    volume_db: float | None = Field(None, le=12)  # music level under speech
    gap_db: float | None = Field(None, le=12)  # music level in pauses (ducking)
    ducking: bool | None = None
    min_gap: float | None = Field(None, gt=0)  # s of no speech that brings the music up
    fade_out: float | None = Field(None, ge=0)  # s
    max_extend: float | None = Field(None, ge=0)  # s a cut may move later to reach a beat
    max_trim: float | None = Field(None, ge=0)  # s a cut may move earlier (never into speech)
    # Several tracks (long videos): every file of assets.music in order, back to back with crossfades,
    # looping when the edit is longer. Beat sync is off with a playlist.
    playlist: bool = False
    crossfade: float = Field(3.0, ge=0, le=15)  # s two playlist tracks overlap
    # A track whose credits file carries the user's own note about a copyright problem ("pedos con
    # tiktok", "no usar"...) is refused unless this is on (vedit.music.track_status).
    allow_flagged: bool = False


class WorkoutSettings(BaseModel):
    """Exercise videos (see vedit.motion): wordless stretches with repeating movement become `set`
    segments (kept whole, not silence-cut), with their first rep found from the picture."""
    model_config = ConfigDict(extra="forbid")
    sets: bool = False  # find exercise sets in the wordless stretches
    min_set: float = Field(6.0, gt=0)  # s, shortest stretch searched for a set
    speed: float = Field(4.0, ge=1.5, le=16)  # default speed of the sped-up part of a set
    glimpse: float = Field(1.5, gt=0, le=6)  # s on the timeline for a set shown as a glimpse
    glimpse_speed: float = Field(8.0, ge=1.5, le=16)
    timer: bool = False  # off by default (user, 2026-12-12: a real watch on camera instead); the timer layer (total white, rest red) over the plan's `timer` range (vedit.timer)
    timer_rest: bool = True  # the red rest line under the total; false: the total only (user, Day 100)
    # centre of the white line, fractions of the width / height (default top centre, as in Dia92); Day 100:
    # [0.17, 0.14], top left, over the wall (he stood close to the camera: top centre covered his head)
    timer_position: tuple[float, float] = (0.5, 0.15)
    # drop-in intro (vedit.dropin): look for a jump filmed before he first speaks in each clip, and the empty
    # room to drop him into (a person model checks a few frames: about a minute per clip with a jump)
    drop_in: bool = True


class TimelapseSettings(BaseModel):
    """Build / process videos (vedit.digest `work` segments): everything without speech is kept whole
    (no silence cut) as `work` segments of at most `chunk` seconds, which the plan plays sped up."""
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    min_work: float = Field(4.0, gt=0)  # s: shorter wordless stretches stay with the speech (silence-cut)
    chunk: float = Field(30.0, ge=5, le=300)  # s of source per work segment (longer stretches are split)
    speed: float = Field(8.0, ge=1, le=100)  # default speed of a work segment


class OutroSettings(BaseModel):
    """The finished clip in assets.outro, played whole after the plan with its own sound."""
    model_config = ConfigDict(extra="forbid")
    volume_db: float = Field(0.0, ge=-60, le=12)  # its own sound
    silence: float = Field(1.0, ge=0, le=10)  # s of no music right before it (the music fades out first)
    music_fade: float = Field(4.0, ge=0, le=20)  # s the music fades out before that silence


class TranscriptFix(BaseModel):
    """A correction of what Whisper heard, applied wherever the transcript is used (never in the cache).

    replace: words Whisper wrote (matched ignoring case and punctuation) -> `text`, same timing.
    at: [start, end] seconds in `source` where `text` was said (speech Whisper missed or garbled,
        e.g. under noise); its words are spread over the range and replace anything heard there.
    drop: true (with `source`, and `at` for a range, else the whole source): Whisper's words there are not
        speech (background audio, a hallucination) and are removed.
    """
    model_config = ConfigDict(extra="forbid")
    text: str | None = Field(None, min_length=1)
    replace: str | None = None
    at: tuple[float, float] | None = None
    source: str | None = None  # file name (or stem); required with `at`, optional with `replace` (all sources)
    drop: bool = False

    @model_validator(mode="after")
    def _one_kind(self):
        if self.drop:
            if self.source is None or self.replace is not None or self.text is not None:
                raise ValueError("a 'drop' fix takes 'source' (and optionally 'at'), no 'replace' or 'text'")
            if self.at is not None and not 0 <= self.at[0] < self.at[1]:
                raise ValueError(f"bad 'at' range {list(self.at)} (start < end, seconds)")
            return self
        if self.text is None:
            raise ValueError("a transcript fix needs 'text' (or 'drop: true')")
        if (self.replace is None) == (self.at is None):
            raise ValueError("a transcript fix needs exactly one of 'replace' or 'at'")
        if self.at is not None:
            if self.source is None:
                raise ValueError("a transcript fix with 'at' needs 'source' (the file name)")
            if not 0 <= self.at[0] < self.at[1]:
                raise ValueError(f"bad 'at' range {list(self.at)} (start < end, seconds)")
        return self


class Style(BaseModel):
    model_config = ConfigDict(extra="allow")  # later milestones add keys
    pace: Literal["relaxed", "normal", "fast"] = "normal"
    zooms: str = "off"  # off | subtle | punchy
    # caption look (vedit.captions presets): boxed (default: the user's own style) | word-highlight | box |
    # clean | off. It also sets the SRT's timing and words per cue (boxed: one word, 0.13 s later).
    captions: str = "boxed"
    music_sync: Literal["off", "cuts-on-beat", "cuts-on-bar"] = "off"
    subtitles: bool = True  # False: no SRT (the transcript still drives ducking, zooms and titles)
    # True: subtitles also show while a plan title is on screen. Default (user, 2026-12-08): no subtitles
    # under a title, the title already says it.
    subtitles_under_titles: bool = False
    # footage of another shape than the timeline (landscape on portrait): the whole picture over a
    # blurred copy of itself (blur, a render), fill the frame following the face (face), centre crop
    # (center), or Resolve's fit with bars (fit)
    reframe: Literal["blur", "face", "center", "fit"] = "blur"
    reframe_zoom: float = Field(2.0, ge=1.0, le=4.0)  # blur: main picture size (1 = whole picture, fit)


class Job(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    media_root: str | None = None
    sources: list[str] = Field(min_length=1)
    assets: Assets = Field(default_factory=Assets)
    format: Literal["portrait", "landscape", "square"] = "landscape"
    resolution: tuple[int, int] | None = None  # overrides the format's default size, e.g. [2160, 3840]
    fps: str | None = None  # default: frame rate of the first source
    target_duration: str | None = None
    language: str | None = None
    style: Style = Field(default_factory=Style)
    silence: SilenceSettings = Field(default_factory=SilenceSettings)
    edit_copies: EditCopies = Field(default_factory=EditCopies)
    transcribe: TranscribeSettings = Field(default_factory=TranscribeSettings)
    captions: CaptionSettings = Field(default_factory=CaptionSettings)
    zooms: ZoomSettings = Field(default_factory=ZoomSettings)
    music: MusicSettings = Field(default_factory=MusicSettings)
    workout: WorkoutSettings = Field(default_factory=WorkoutSettings)
    timelapse: TimelapseSettings = Field(default_factory=TimelapseSettings)
    outro: OutroSettings = Field(default_factory=OutroSettings)
    voice_db: float = Field(0.0, ge=-20, le=24)  # gain on the speech clips (a quiet voice under the music)
    # Loudness target for speech (LUFS, e.g. -20): each spoken segment is measured and gets its own gain
    # (on top of voice_db, at most +30 dB in total, Resolve's clip limit). None = off.
    voice_lufs: float | None = Field(None, ge=-40, le=-8)
    transcript_fixes: list[TranscriptFix] = Field(default_factory=list)
    brief: str | None = None

    @field_validator("sources", mode="before")
    @classmethod
    def _src(cls, v):
        return _as_list(v)

    @field_validator("assets", "style", "silence", "edit_copies", "transcribe", "captions", "zooms", "music", "workout",
                     "timelapse", "outro", mode="before")
    @classmethod
    def _empty_section(cls, v):
        return {} if v is None else v  # a section with every key commented out

    @field_validator("fps", mode="before")
    @classmethod
    def _fps_str(cls, v):
        return None if v is None else str(v)

    @property
    def size(self) -> tuple[int, int]:
        return tuple(self.resolution) if self.resolution else FORMATS[self.format]


@dataclass
class ResolvedJob:
    job: Job
    name: str
    path: Path | None
    sources: list[Path]
    assets: dict[str, list[Path]] = field(default_factory=dict)
    roots: list[Path] = field(default_factory=list)  # original-media locations


class JobError(ValueError):
    pass


def load_job(path: Path) -> Job:
    path = Path(path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as e:
        raise JobError(f"cannot read job file {path}: {e}") from e
    try:
        return Job.model_validate(data)
    except ValidationError as e:
        raise JobError(f"invalid job file {path}:\n{e}") from e


def resolve(job: Job, job_path: Path | None = None, register: bool = True) -> ResolvedJob:
    """Find all media files of a job. Reports every missing path at once."""
    base = project.root()
    if job.media_root:
        base = media.expand(job.media_root, project.root())
        if not base.is_dir():
            raise JobError(f"media_root is not a folder: {base}")

    problems: list[str] = []
    roots: list[Path] = []
    try:
        sources, r = media.collect(job.sources, "video", base)
        roots += r
    except media.MediaPathError as e:
        sources = []
        problems += [f"sources: {p}" for p in e.problems]

    assets: dict[str, list[Path]] = {}
    for group, kind in ASSET_KINDS.items():
        specs = getattr(job.assets, group)
        if not specs:
            continue
        try:
            assets[group], r = media.collect(specs, kind, base)
            roots += r
        except media.MediaPathError as e:
            problems += [f"assets.{group}: {p}" for p in e.problems]

    if problems:
        raise JobError("media paths could not be resolved:\n  " + "\n  ".join(problems))
    if register:
        project.register_media_roots(roots)
    name = job.name or (job_path.stem if job_path else sources[0].stem)
    return ResolvedJob(job=job, name=_safe_name(name), path=job_path, sources=sources, assets=assets, roots=roots)


def _safe_name(name: str) -> str:
    bad = '<>:"/\\|?*'
    return "".join("_" if c in bad or ord(c) < 32 else c for c in name).strip(" .") or "job"
