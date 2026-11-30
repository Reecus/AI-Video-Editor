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
    format: portrait                   # portrait | landscape | square
    silence: {padding: 0.2}            # overrides the pace preset
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from vedit import media, project

FORMATS: dict[str, tuple[int, int]] = {
    "portrait": (1080, 1920),
    "landscape": (1920, 1080),
    "square": (1080, 1080),
}

# Which file kinds each asset group accepts.
ASSET_KINDS = {"broll": "video", "images": "image", "music": "audio", "sfx": "audio"}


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

    @field_validator("broll", "images", "music", "sfx", mode="before")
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


class EditCopies(BaseModel):
    """Edit-friendly DNxHR copies (see vedit.copies)."""
    model_config = ConfigDict(extra="forbid")
    profile: Literal["proxy", "edit"] = "proxy"
    link: Literal["original", "copies"] = "original"  # what the exported timeline points at


class Style(BaseModel):
    model_config = ConfigDict(extra="allow")  # later milestones add keys
    pace: Literal["relaxed", "normal", "fast"] = "normal"
    zooms: str = "off"
    captions: str = "off"
    music_sync: str = "off"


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
    brief: str | None = None

    @field_validator("sources", mode="before")
    @classmethod
    def _src(cls, v):
        return _as_list(v)

    @field_validator("assets", "style", "silence", "edit_copies", mode="before")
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
