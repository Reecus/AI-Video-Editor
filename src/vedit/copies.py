"""Edit-friendly copies (DNxHR in .mov) so free Resolve plays footage smoothly.

Free Resolve on Windows decodes H.264/H.265 on the CPU only, so long-GOP
camera files (phones, DJI, GoPro) stutter. DNxHR is intra-frame and plays easily.

Profiles:
  proxy  DNxHR LB, 8-bit 4:2:2, short side <= 1080 px. Small. For playback:
         attach them in Resolve (Proxy Media > Relink Proxy Media) and keep the originals
         on the timeline, so renders still use full quality.
  edit   Full resolution. DNxHR SQ for 8-bit sources, HQX (10-bit) for
         10-bit sources (e.g. D-Log / HLG). Large. For linking a timeline
         straight to the copies (`vedit silence --link copies`).

Every copy:
  - keeps the original file name (stem) and start timecode, so Resolve can
    match proxies to originals
  - is constant frame rate at the source's (snapped) rate, which also fixes
    variable-frame-rate phone footage
  - keeps all audio streams as PCM
  - is written to a temporary .partial file and only renamed after
    verification (frame count, fps, timecode)

Copies live in cache/edit_copies/<profile>/ (regenerable, git-ignored).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

from vedit import project
from vedit.probe import MediaInfo, probe
from vedit.timecode import fps_label
from vedit.tools import ToolError, find_exe

PROFILES = ("proxy", "edit")

# Approximate video bitrates at 1920x1080 @ 29.97 (Mbps), scaled by pixel rate.
_MBPS_1080P30 = {"dnxhr_lb": 45, "dnxhr_sq": 145, "dnxhr_hq": 220, "dnxhr_hqx": 220}
_PCM_MBPS_PER_CH = 48000 * 24 / 1e6


@dataclass
class CopyPlan:
    source: MediaInfo
    profile: str
    dest: Path
    width: int
    height: int
    dnxhr: str
    pix_fmt: str
    est_bytes: int
    exists: bool

    @property
    def scaled(self) -> bool:
        return (self.width, self.height) != (self.source.width, self.source.height)


def copies_dir(profile: str) -> Path:
    return project.project_dir("cache") / "edit_copies" / profile


def _even(x: float) -> int:
    return max(2, int(round(x / 2)) * 2)


def _is_10bit(pix_fmt: str | None) -> bool:
    return bool(pix_fmt) and bool(re.search(r"(p10|p12|p16)", pix_fmt))


def target_size(info: MediaInfo, profile: str) -> tuple[int, int]:
    w, h = info.width, info.height
    if profile == "proxy" and min(w, h) > 1080:
        k = 1080 / min(w, h)
        return _even(w * k), _even(h * k)
    return _even(w), _even(h)


def codec_for(info: MediaInfo, profile: str) -> tuple[str, str]:
    """(dnxhr profile, pixel format)."""
    if profile == "proxy":
        return "dnxhr_lb", "yuv422p"
    if _is_10bit(info.pix_fmt):
        return "dnxhr_hqx", "yuv422p10le"
    return "dnxhr_sq", "yuv422p"


def estimate_bytes(info: MediaInfo, w: int, h: int, dnxhr: str) -> int:
    rate = float(info.frame_rate or 30)
    video = _MBPS_1080P30[dnxhr] * (w * h * rate) / (1920 * 1080 * 29.97)
    audio = sum(a.channels or 2 for a in info.audio) * _PCM_MBPS_PER_CH
    return int((video + audio) * 1e6 / 8 * info.duration)


# ---------------------------------------------------------------- index (source hash -> copy file)


def _index_path(profile: str) -> Path:
    return copies_dir(profile) / "index.json"


def _load_index(profile: str) -> dict:
    p = _index_path(profile)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {}


def _save_index(profile: str, index: dict) -> None:
    project.write_cache(_index_path(profile), json.dumps(index, indent=1, ensure_ascii=False))


def _dest_for(info: MediaInfo, profile: str, index: dict) -> Path:
    """<stem>.mov, keeping the original name for proxy matching; suffix only on a name clash."""
    if info.hash in index:
        return copies_dir(profile) / index[info.hash]["file"]
    stem = Path(info.path).stem
    taken = {v["file"].lower() for v in index.values()}
    name = f"{stem}.mov"
    if name.lower() in taken:
        name = f"{stem}_{info.hash[:6]}.mov"
    return copies_dir(profile) / name


def find_copy(info: MediaInfo, profile: str) -> Path | None:
    """The verified copy of this source, if it exists."""
    entry = _load_index(profile).get(info.hash)
    if entry:
        p = copies_dir(profile) / entry["file"]
        if p.exists():
            return p
    return None


def plan(info: MediaInfo, profile: str) -> CopyPlan:
    if profile not in PROFILES:
        raise ValueError(f"unknown profile {profile!r} (use: {', '.join(PROFILES)})")
    if info.kind != "video":
        raise ValueError(f"{info.name}: only video files get edit copies")
    w, h = target_size(info, profile)
    dnxhr, pix = codec_for(info, profile)
    existing = find_copy(info, profile)
    dest = existing or _dest_for(info, profile, _load_index(profile))
    return CopyPlan(info, profile, dest, w, h, dnxhr, pix, estimate_bytes(info, w, h, dnxhr), existing is not None)


# ---------------------------------------------------------------- encode + verify


def ffmpeg_args(p: CopyPlan, out: Path) -> list[str]:
    m = p.source
    rate = m.frame_rate
    args = ["-hide_banner", "-nostdin", "-loglevel", "error", "-progress", "pipe:1", "-nostats",
            "-hwaccel", "auto", "-i", m.path,
            "-map", "0:v:0", "-map", "0:a?", "-map_metadata", "0",
            "-c:v", "dnxhd", "-profile:v", p.dnxhr, "-pix_fmt", p.pix_fmt,
            "-fps_mode", "cfr", "-r", f"{rate.numerator}/{rate.denominator}"]
    if p.scaled:
        args += ["-vf", f"scale={p.width}:{p.height}:flags=lanczos"]
    if m.audio:
        args += ["-c:a", "pcm_s24le"]
    if m.timecode:
        args += ["-timecode", m.timecode]
    return args + ["-f", "mov", str(out)]


def verify(src: MediaInfo, copy: MediaInfo, profile: str = "edit") -> list[str]:
    """Problems of a copy against its source. Proxies (playback only, relinked in Resolve) may differ by a
    frame, as variable-frame-rate sources may. Phone clips with irregular timestamps that are not flagged as
    VFR (compra_3: 1203 frames over 40.149 s; mod_2: r_frame_rate 120, 1573 frames -> 1575) gain a frame or
    two in the constant-rate copy: proxies allow 2 frames + 0.1% of the length (only playback uses them)."""
    problems = []
    if copy.frame_rate != src.frame_rate:
        problems.append(f"fps {copy.fps} != source {src.fps}")
    tolerance = 1 if src.vfr else 0
    if profile == "proxy":  # 0.15 s (mod_45, VFR at 26.658 fps: 929 -> 932) + 0.1% of the length
        fps = float(src.frame_rate or 30)
        tolerance = max(tolerance, 2, round(0.15 * fps)) + (src.frames or 0) // 1000
    if abs((copy.frames or 0) - (src.frames or 0)) > tolerance:
        problems.append(f"{copy.frames} frames != source {src.frames}")
    if src.timecode and copy.tc_frames != src.tc_frames:
        problems.append(f"timecode {copy.timecode} != source {src.timecode}")
    if len(copy.audio) != len(src.audio):
        problems.append(f"{len(copy.audio)} audio streams != source {len(src.audio)}")
    return problems


def make_copy(p: CopyPlan, on_progress=None) -> MediaInfo:
    """Encode one copy (skips if a verified copy exists). Returns the copy's MediaInfo."""
    if p.exists:
        return probe(p.dest)
    dest = project.check_writable(p.dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.stem + ".partial.mov")
    project.check_writable(partial)
    if partial.exists():
        partial.unlink()  # leftover from an interrupted run (ours, in cache/)

    total_us = max(1, int(p.source.duration * 1e6))
    proc = subprocess.Popen([find_exe("ffmpeg"), *ffmpeg_args(p, partial)], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    err: list[str] = []
    t = threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True)
    t.start()
    try:
        for line in proc.stdout:
            if line.startswith("out_time_us=") and on_progress:
                v = line.split("=", 1)[1].strip()
                if v.lstrip("-").isdigit():
                    on_progress(min(1.0, int(v) / total_us))
        proc.wait()
    except BaseException:
        proc.kill()
        proc.wait()
        partial.unlink(missing_ok=True)
        raise
    t.join(timeout=5)
    if proc.returncode != 0:
        partial.unlink(missing_ok=True)
        raise ToolError(f"ffmpeg failed on {p.source.name}:\n{''.join(err)[-2000:]}")

    info = probe(partial, use_cache=False)
    problems = verify(p.source, info, p.profile)
    if problems:
        partial.unlink(missing_ok=True)
        raise ToolError(f"copy of {p.source.name} failed verification: {'; '.join(problems)}")
    os.replace(partial, dest)

    index = _load_index(p.profile)
    index[p.source.hash] = {"file": dest.name, "source": p.source.path, "frames": info.frames,
                            "fps": info.fps, "size": [p.width, p.height], "codec": p.dnxhr}
    _save_index(p.profile, index)
    return probe(dest)


def free_bytes(folder: Path) -> int:
    folder = Path(folder)
    while not folder.exists():
        folder = folder.parent
    return shutil.disk_usage(folder).free


def describe(p: CopyPlan) -> str:
    m = p.source
    size = f"{m.width}x{m.height}" + (f" -> {p.width}x{p.height}" if p.scaled else "")
    return f"{size}  {fps_label(m.frame_rate)} fps  {p.dnxhr}"
