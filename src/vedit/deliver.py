"""Finished files next to the footage: Resolve files + the final video for TikTok / Instagram.

`vedit deliver <timeline.json> --to <media folder>` writes, inside that folder (vedit.project.check_delivery):

  Archivos de edición/  <name>.fcpxml (media paths unchanged; the rendered layers pointed at their copies here),
                        <name>.srt, <name>_subtitulos.mov (when the timeline has a caption layer),
                        <name>_timer.mov (when it has a timer layer),
                        <name>_reporte.md, creditos.txt (music credits)
  Export/               <name>.mp4 (the final video), descripcion.txt (text for the post)

Nothing there is overwritten: a file that exists gets `_v2`, `_v3`... (the folder keeps every delivery).

The final video (FINAL, researched 2026-12 from creator guides; TikTok and Instagram publish no bitrate):
1080x1920 (the timeline size), the timeline frame rate, H.264 High 4.2 in two passes at 16 Mbps
(max 20 Mbps; above the 10-15 / 8-12 Mbps the guides give, since both apps compress again), BT.709 tags,
AAC 320 kbps 48 kHz, loudness normalised to -14 LUFS / -1 dBTP (two-pass loudnorm), +faststart.
It is encoded from a full-size master made by vedit.preview (quality=MASTER) from the original media.

Profiles (`--profile`, talking-vlog; without one: the TikTok/Instagram final above, named <name>.mp4):
  tiktok / instagram: at most 1080 px on the short side (the apps re-compress anything bigger), 16 Mbps.
  youtube: the footage's own size (footage_size: the timeline's, or the camera's when it is bigger with the
  same shape, up to 4K; titles and subtitles drawn at it), at YouTube's recommended upload bitrates for
  SDR (support.google.com/youtube/answer/1722171, 2026-12) or a little above: 2160p 45 / 68 Mbps (30 / 60 fps),
  1440p 24 / 36, 1080p 16 / 24, smaller 8 / 12 (by the short side). H.264 level computed from the size and rate.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from vedit import project
from vedit.tools import ToolError, find_exe

EDIT_DIR, EXPORT_DIR = project.DELIVERY_DIRS


@dataclass(frozen=True)
class Final:
    video_kbps: int = 16000
    max_kbps: int = 20000
    buf_kbps: int = 32000
    audio_kbps: int = 320
    lufs: float = -14.0
    true_peak: float = -1.0
    lra: float = 11.0
    preset: str = "slow"
    size: tuple[int, int] | None = None  # scale the master to this (w, h); None = the timeline size
    level: str = "4.2"


FINAL = Final()
PROFILES = ("tiktok", "instagram", "youtube")
SOCIAL_SHORT = 1080  # px, short side for tiktok / instagram


def _even(x: float) -> int:
    return max(2, int(round(x / 2)) * 2)


def final_for(profile: str | None, width: int, height: int, fps: float) -> Final:
    """The final-video settings of a delivery profile for a timeline of this size and rate."""
    if profile is None:
        return FINAL
    if profile not in PROFILES:
        raise ValueError(f"unknown profile {profile!r} (use {', '.join(PROFILES)})")
    short, fast = min(width, height), fps > 31
    if profile in ("tiktok", "instagram"):
        size = None
        if short > SOCIAL_SHORT:
            k = SOCIAL_SHORT / short
            size = (_even(width * k), _even(height * k))
        level = "4.2"
        return Final(size=size, level=level)
    if short >= 2160:
        mbps = 68 if fast else 45
    elif short >= 1440:
        mbps = 36 if fast else 24
    elif short >= 1080:
        mbps = 24 if fast else 16
    else:
        mbps = 12 if fast else 8
    k = mbps * 1000
    mx, buf = round(k * 1.25), k * 2
    return Final(video_kbps=k, max_kbps=mx, buf_kbps=buf, level=h264_level(width, height, fps, mx, buf))


# H.264 levels (ITU-T H.264 Table A-1): max macroblocks per frame and per second, max bit rate and
# CPB size in kbit for the High profile (1.25 x the Main values, Table A-2).
_LEVELS = (("4.0", 8192, 245760, 25000, 31250), ("4.1", 8192, 245760, 62500, 78125),
           ("4.2", 8704, 522240, 62500, 78125), ("5.0", 22080, 589824, 168750, 168750),
           ("5.1", 36864, 983040, 300000, 300000), ("5.2", 36864, 2073600, 300000, 300000),
           ("6.0", 139264, 4177920, 300000, 300000), ("6.1", 139264, 8355840, 600000, 600000),
           ("6.2", 139264, 16711680, 1000000, 1000000))


def h264_level(width: int, height: int, fps: float, max_kbps: int, buf_kbps: int) -> str:
    """The lowest H.264 High level (from 4.0) that fits this size, rate and bit rate.

    Not only the usual sizes: 1728x3072 at 29.97 fps needs 5.1 (621k macroblocks/s, over 5.0's 590k).
    """
    mbs = -(-width // 16) * -(-height // 16)
    for name, fs, mbps, br, cpb in _LEVELS:
        if mbs <= fs and mbs * fps <= mbps and max_kbps <= br and buf_kbps <= cpb:
            return name
    return _LEVELS[-1][0]


YOUTUBE_MAX_SHORT = 2160  # px: the youtube final is never made larger than 4K


def footage_size(tl) -> tuple[int, int]:
    """The size of the youtube final: the main footage's own size when it is bigger than the timeline and has
    its shape (a 1080x1920 workout timeline on 1728x3072 DJI footage -> 1728x3072), else the timeline's.

    The master is then drawn at that size from the originals (titles and subtitles too), so the upload keeps
    the camera's detail: YouTube gives uploads above 1080p a better encode. Landscape footage on a portrait
    timeline (the blur reframe) has no detail to gain, so it keeps the timeline size.
    """
    use: dict[tuple[int, int], int] = {}
    for c in tl.track("V1"):
        if c.media.width and c.media.height:
            wh = (c.media.width, c.media.height)
            use[wh] = use.get(wh, 0) + c.duration
    if not use:
        return tl.width, tl.height
    mw, mh = max(use, key=use.get)
    if abs(mw / mh - tl.width / tl.height) > 0.01 or min(mw, mh) <= min(tl.width, tl.height):
        return tl.width, tl.height
    k = min(mw / tl.width, mh / tl.height, YOUTUBE_MAX_SHORT / min(tl.width, tl.height))
    return _even(tl.width * k), _even(tl.height * k)


def free_path(folder: Path, name: str) -> Path:
    """`folder/name`, or name_v2, _v3... when it exists (deliveries are never overwritten)."""
    p = folder / name
    stem, ext = p.stem, p.suffix
    k = 2
    while p.exists():
        p = folder / f"{stem}_v{k}{ext}"
        k += 1
    return p


# ---------------------------------------------------------------- text files


def music_credits(files: list[str], credits_text) -> tuple[str, list[str]]:
    """(credits block, files with no credit found). `credits_text(file)` reads a track's credits file.

    Epidemic Sound downloads (names starting 'ES_') are credited with the site, as the user did (Dia 92).
    """
    blocks, missing, epidemic = [], [], False
    for f in files:
        t = credits_text(f)
        if t:
            if t not in blocks:
                blocks.append(t.strip())
        elif Path(f).name.startswith("ES_"):
            epidemic = True
        else:
            missing.append(Path(f).name)
    if epidemic:
        blocks.append("https://www.epidemicsound.com")
    return ("Música:\n" + "\n".join(blocks)) if blocks else "", missing


def description(day: int, tagline: str | None, credits: str) -> str:
    """The post text, in the user's format (creditos.txt of the published days)."""
    head = f"Día {day}" + (f", {tagline.strip().rstrip('!')}!" if tagline else ",")
    parts = [f"{head} de ver si puedo ponerme mamey haciendo 20 minutos de ejercicio al día.",
             "¡Se aceptan comentarios constructivos!"]
    if credits:
        parts.append(credits)
    parts.append(f"#ejercicioencasa #dia{day} #motivacion")
    return "\n\n".join(parts) + "\n"


def post_text(post: str, credits: str) -> str:
    """The post text written by the skill (description + hashtags), with the credits added before the hashtags
    when its last paragraph is hashtags only."""
    parts = [x.strip() for x in post.strip().split("\n\n") if x.strip()]
    if credits:
        if parts and all(w.startswith("#") for w in parts[-1].split()):
            parts.insert(len(parts) - 1, credits)
        else:
            parts.append(credits)
    return "\n\n".join(parts) + "\n"


def stock_credits(media: list[str], stock_dir: Path) -> str:
    """Credit lines for the stock b-roll the timeline uses (cache/stock/<job>/credits.txt of scripts/stock_search.py)."""
    lines = []
    for m in media:
        p = Path(m)
        try:
            p.resolve().relative_to(stock_dir.resolve())
        except ValueError:
            continue
        cfile = p.parent / "credits.txt"
        if cfile.is_file():
            for line in cfile.read_text(encoding="utf-8").splitlines():
                name, _, credit = line.partition(": ")
                if name == p.name and credit and credit not in lines:
                    lines.append(credit)
    return ("B-roll:\n" + "\n".join(lines)) if lines else ""


def day_number(text: str) -> int | None:
    """The day from a folder or job name: 'Dia 95' / 'dia95' / 'Día 120' -> 95 / 95 / 120."""
    m = re.search(r"d[ií]a\s*_?(\d+)", text, re.IGNORECASE)
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------- Resolve files


def fcpxml_with_layer(text: str, old: Path, new: Path) -> str:
    """The FCPXML with a rendered layer's media URL (caption layer, timer layer) moved from `old` to `new`."""
    from vedit.exporters.fcpxml import file_url  # the exporter's own URL form

    a, b = file_url(old), file_url(new)
    if a not in text:
        raise ValueError(f"{old.name} is not referenced by the timeline")
    return text.replace(a, b)


# ---------------------------------------------------------------- final video


def _ffmpeg(args: list[str], cwd: Path, what: str) -> str:
    cmd = [find_exe("ffmpeg"), "-hide_banner", "-nostdin", "-y", *args]
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise ToolError(f"ffmpeg failed ({what}):\n{r.stderr[-2500:]}")
    return r.stderr


def measure_loudness(media: Path, f: Final | None = None, cwd: Path | None = None) -> dict:
    """loudnorm's first pass: the measured input_i / input_tp / input_lra / input_thresh / target_offset."""
    f = f or FINAL
    err = _ffmpeg(["-i", str(media), "-vn", "-af",
                   f"loudnorm=I={f.lufs}:TP={f.true_peak}:LRA={f.lra}:print_format=json", "-f", "null", "-"],
                  cwd or media.parent, "loudness measurement")
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", err, re.S)
    if not m:
        raise ToolError("ffmpeg loudnorm printed no measurement")
    return json.loads(m.group(0))


def loudnorm_filter(meas: dict, f: Final | None = None) -> str:
    f = f or FINAL
    return (f"loudnorm=I={f.lufs}:TP={f.true_peak}:LRA={f.lra}:measured_I={meas['input_i']}:"
            f"measured_TP={meas['input_tp']}:measured_LRA={meas['input_lra']}:"
            f"measured_thresh={meas['input_thresh']}:offset={meas['target_offset']}:linear=true,"
            f"aresample=48000")


def video_args(fps_num: int, fps_den: int, f: Final | None = None) -> list[str]:
    f = f or FINAL
    gop = round(2 * fps_num / fps_den)  # a keyframe every 2 s
    scale = ["-vf", f"scale={f.size[0]}:{f.size[1]}:flags=lanczos"] if f.size else []
    return [*scale, "-c:v", "libx264", "-preset", f.preset, "-profile:v", "high", "-level:v", f.level,
            "-b:v", f"{f.video_kbps}k", "-maxrate", f"{f.max_kbps}k", "-bufsize", f"{f.buf_kbps}k",
            "-pix_fmt", "yuv420p", "-g", str(gop), "-bf", "2",
            "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv"]


def encode_final(master: Path, out: Path, fps_num: int, fps_den: int, f: Final | None = None, on_stage=None) -> Path:
    """Two-pass H.264 + normalised AAC of `master` -> `out` (.mp4, a new file in a delivery folder)."""
    f = f or FINAL
    out = project.check_delivery(out)
    work = master.parent
    stage = on_stage or (lambda s: None)
    stage("loudness")
    meas = measure_loudness(master, f, work)
    v = video_args(fps_num, fps_den, f)
    stage("pass 1/2")
    _ffmpeg(["-i", str(master), "-an", *v, "-pass", "1", "-passlogfile", "x264", "-f", "null", "-"], work,
            "final video, pass 1")
    stage("pass 2/2")
    partial = work / "final.partial.mp4"
    _ffmpeg(["-i", str(master), *v, "-pass", "2", "-passlogfile", "x264",
             "-af", loudnorm_filter(meas, f), "-c:a", "aac", "-b:a", f"{f.audio_kbps}k", "-ar", "48000", "-ac", "2",
             "-movflags", "+faststart", partial.name], work, "final video, pass 2")
    out.parent.mkdir(parents=True, exist_ok=True)
    project.check_delivery(out)  # still new
    shutil.move(str(partial), str(out))
    return out


def check_final(path: Path) -> dict:
    """What the final file really is: size, video stream, bitrate and loudness (for the hand-over)."""
    r = subprocess.run([find_exe("ffprobe"), "-v", "error", "-show_entries",
                        "format=duration,bit_rate,size:stream=codec_type,codec_name,profile,width,height,"
                        "r_frame_rate,pix_fmt,bit_rate,sample_rate,channels",
                        "-of", "json", str(path)], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise ToolError(f"ffprobe failed on {path.name}: {r.stderr[-500:]}")
    info = json.loads(r.stdout)
    meas = measure_loudness(path, cwd=path.parent)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    a = next((s for s in info["streams"] if s["codec_type"] == "audio"), {})
    return {"duration": float(info["format"]["duration"]), "size": int(info["format"]["size"]),
            "kbps": round(int(info["format"]["bit_rate"]) / 1000), "video": v, "audio": a,
            "lufs": float(meas["input_i"]), "true_peak": float(meas["input_tp"])}
