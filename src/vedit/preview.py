"""Low-res preview of a timeline with FFmpeg (milestone 7).

`<timeline>_preview.mp4`: a quick look at the cut before opening Resolve. It is
built from the clip layout in the timeline's `.json` report, the same data
the FCPXML was written from, and approximates what Resolve shows:

  - every picture at Resolve's fit-to-frame x its scale (frame_scale x zoom,
    keyframed zooms animated), moved by its position (timeline px, +y up);
  - V0 background copies blurred (in Resolve the user adds the blur by hand);
  - V2+ on top (b-roll, logo, the caption layer if rendered); with no caption
    layer the SRT is burned in plainly so the words can be checked;
  - V1 sound + audio tracks (music with its volume keyframes); muted clips silent.

Two passes keep it light for long silence-cut timelines: each stretch of V1
(with the V0 under it) is rendered on its own (one decoder at a time), the
stretches are joined, then upper tracks and audio are added in one pass.
Reads proxies from `vedit copies` when they exist (much faster than 4K).
Work files live in cache/preview/ and are removed when the preview is done.

`render(..., quality=MASTER)` runs the same two passes at full timeline size from the originals
(never proxies), with lanczos scaling and near-lossless H.264 + PCM sound in a .mkv: the master
that vedit.deliver encodes into the final video.
"""

from __future__ import annotations

import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from vedit import copies, project
from vedit.probe import MediaInfo
from vedit.timeline import Clip, Timeline
from vedit.tools import ToolError, find_exe

LONG_SIDE = 960
MUTED_DB = -60.0  # at or below this a clip's sound is treated as off


@dataclass(frozen=True)
class Quality:
    """How a render is made: the low-res preview, or the full-size master for the final video."""
    name: str
    proxies: bool  # decode proxies / edit copies when they exist
    full_size: bool  # the timeline's own size (else preview_size(long_side))
    scale_flags: str  # FFmpeg scaler (":flags=..." on every scale), "" = default (bicubic)
    piece_video: tuple[str, ...]  # pass 1 (pieces, .mkv)
    final_video: tuple[str, ...]  # pass 2
    final_audio: tuple[str, ...]
    container: tuple[str, ...]  # extra muxer args for pass 2


PREVIEW = Quality("preview", True, False, "", ("-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-g", "30"),
                  ("-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p"),
                  ("-c:a", "aac", "-b:a", "128k"), ("-movflags", "+faststart"))
MASTER = Quality("master", False, True, ":flags=lanczos",
                 ("-c:v", "libx264", "-preset", "fast", "-crf", "8", "-g", "30"),
                 ("-c:v", "libx264", "-preset", "medium", "-crf", "10", "-pix_fmt", "yuv420p"),
                 ("-c:a", "pcm_s16le"), ())


@dataclass
class Piece:
    rec_in: int
    duration: int
    fg: Clip | None  # V1
    bg: Clip | None  # V0


def preview_size(tl: Timeline, long_side: int = LONG_SIDE) -> tuple[int, int]:
    k = long_side / max(tl.width, tl.height)
    return max(2, round(tl.width * k / 2) * 2), max(2, round(tl.height * k / 2) * 2)


def pieces(tl: Timeline) -> list[Piece]:
    """The timeline cut at every V1/V0 clip edge: each piece has at most one picture and one background."""
    v1, v0 = tl.track("V1"), tl.track("V0")
    edges = {0, tl.duration}
    for c in v1 + v0:
        edges |= {c.rec_in, c.rec_out}
    edges = sorted(e for e in edges if 0 <= e <= tl.duration)

    def at(track: list[Clip], f: int) -> Clip | None:
        return next((c for c in track if c.rec_in <= f < c.rec_out), None)

    return [Piece(a, b - a, at(v1, a), at(v0, a)) for a, b in zip(edges, edges[1:]) if b > a]


def play_path(m: MediaInfo, proxies: bool = True) -> str:
    """The file to decode: a verified proxy/edit copy of the media when one exists (same frames, smaller)."""
    if m.kind == "video" and proxies:
        for profile in ("proxy", "edit"):
            p = copies.find_copy(m, profile)
            if p:
                return str(p)
    return m.path


# ---------------------------------------------------------------- expressions


def _num(x: float) -> str:
    return f"{x:.6f}".rstrip("0").rstrip(".") or "0"


def ramp_expr(keys: list[tuple[float, float]], var: str = "t") -> str:
    """Piecewise-linear value over `var` (default `t`, seconds) through (time, value) keys, held before/after.

    Written as a flat sum of gated segments (no nesting), so long key lists stay valid.
    """
    keys = sorted(keys)
    if len(keys) == 1:
        return _num(keys[0][1])
    t0, v0 = keys[0]
    tn, vn = keys[-1]
    t = var
    parts = [f"{_num(v0)}*lt({t},{_num(t0)})"]
    for (ta, va), (tb, vb) in zip(keys, keys[1:]):
        if tb <= ta:
            continue
        parts.append(f"gte({t},{_num(ta)})*lt({t},{_num(tb)})*({_num(va)}+{_num(vb - va)}*({t}-{_num(ta)})/{_num(tb - ta)})")
    parts.append(f"{_num(vn)}*gte({t},{_num(tn)})")
    return "+".join(parts)


def scale_at(c: Clip, offset: int, fps: Fraction) -> str | float:
    """Zoom of clip `c` for a piece starting `offset` timeline frames into it: a number, or an expression in t."""
    if c.scale_keys:
        return ramp_expr([((k - offset) / float(fps), s) for k, s in c.scale_keys])
    return c.scale or 1.0


def volume_filter(c: Clip, offset: int, fps: Fraction) -> str | None:
    if c.volume_keys:
        db = ramp_expr([((k - offset) / float(fps), v) for k, v in c.volume_keys])
        return f"volume='pow(10,({db})/20)':eval=frame"
    if c.volume_db is not None and c.volume_db != 0:
        return f"volume={c.volume_db:g}dB"
    return None


def has_sound(c: Clip) -> bool:
    if c.video_only or not c.media.audio:
        return False
    if c.volume_db is not None and c.volume_db <= MUTED_DB and not c.volume_keys:
        return False
    return True


def placed(c: Clip, offset: int, tl: Timeline, size: tuple[int, int], label_in: str, label_out: str,
           blur: float = 0.0, q: Quality = PREVIEW, t0: int | None = None) -> tuple[str, str, str]:
    """Filters that size a clip like Resolve (fit x frame_scale x zoom) -> (chain, x expr, y expr).

    `t0`: the timeline frame where the overlay's t is 0 (keyframed position): the piece start by default
    (pass 1); 0 in pass 2, whose layers run on timeline time."""
    W, H = size
    k = W / tl.width
    mw, mh = c.media.width or tl.width, c.media.height or tl.height
    base = min(W / mw, H / mh) * (c.frame_scale or 1.0)
    s = scale_at(c, offset, tl.fps)
    px, py = c.position
    bw, bh = max(2, round(mw * base / 2) * 2), max(2, round(mh * base / 2) * 2)
    if c.scale_keys and not px and not py and bw >= W and bh >= H:
        # Keyframed zoom on a picture that covers the frame: scale once, then zoom with sub-pixel sampling
        # (perspective, frame `in` of the piece). Resizing every frame to whole even pixels makes slow
        # pushes wobble. Only the centre (the part inside the frame) has to survive, so cropping is fine.
        z = ramp_expr([(k - offset, v) for k, v in c.scale_keys], var="in")
        m = f"(1-1/({z}))/2"
        persp = (f"perspective=x0='W*{m}':y0='H*{m}':x1='W*(1-{m})':y1='H*{m}':"
                 f"x2='W*{m}':y2='H*(1-{m})':x3='W*(1-{m})':y3='H*(1-{m})':interpolation=linear:eval=frame")
        scale = f"scale={bw}:{bh}{q.scale_flags},{persp}"
    elif c.scale_keys and not px and not py:
        # Keyframed zoom on a picture smaller than the frame (the blur reframe's main picture): the same
        # sub-pixel zoom, on a transparent canvas the size of the frame (at the top zoom's resolution, so
        # the zoomed picture keeps its detail), then down to the frame. Resizing the picture itself to
        # whole even pixels every frame made pushes look choppy (user, dia_94_5).
        top = max(1.0, max(v for _, v in c.scale_keys))
        cw, ch = max(2, round(W * top / 2) * 2), max(2, round(H * top / 2) * 2)
        # Scale with the picture's own aspect, then CROP what overflows the canvas (it is outside the
        # frame anyway). Clamping the scale to the canvas squashed wide pictures (user, dia_94_5).
        pw, ph = max(2, round(mw * base * top / 2) * 2), max(2, round(mh * base * top / 2) * 2)
        z = ramp_expr([(k - offset, v) for k, v in c.scale_keys], var="in")
        m = f"(1-1/({z}))/2"
        persp = (f"perspective=x0='W*{m}':y0='H*{m}':x1='W*(1-{m})':y1='H*{m}':"
                 f"x2='W*{m}':y2='H*(1-{m})':x3='W*(1-{m})':y3='H*(1-{m})':interpolation=linear:eval=frame")
        crop = f",crop={min(pw, cw)}:{min(ph, ch)}" if pw > cw or ph > ch else ""
        scale = (f"scale={pw}:{ph}{q.scale_flags}{crop},format=yuva444p,"
                 f"pad={cw}:{ch}:(ow-iw)/2:(oh-ih)/2:color=black@0,{persp},scale={W}:{H}{q.scale_flags}")
    elif isinstance(s, str):
        sw, sh = f"'max(2,trunc({_num(mw * base)}*({s})/2)*2)'", f"'max(2,trunc({_num(mh * base)}*({s})/2)*2)'"
        scale = f"scale=w={sw}:h={sh}:eval=frame{q.scale_flags}"
    else:
        scale = f"scale={max(2, round(mw * base * s / 2) * 2)}:{max(2, round(mh * base * s / 2) * 2)}{q.scale_flags}"
    # pictures (RGB) to YUV with the video's matrix: the default (BT.601) shifts their colours against the
    # footage, which shows where a still meets its own clip (the drop-in's plate and cutout at the landing)
    conv = "scale=out_color_matrix=bt709:out_range=tv,format=yuva444p," if c.media.kind == "image" else ""
    chain = f"[{label_in}]{conv}{scale}" + (f",gblur=sigma={_num(blur)}" if blur else "") + f"[{label_out}]"
    x = f"(W-w)/2{px * k:+.2f}"
    y = f"(H-h)/2{-py * k:+.2f}"
    if c.position_keys:  # keyframed offset (the drop-in's falling cutout), timeline px, +y up
        start = c.rec_in + offset if t0 is None else t0
        xs = ramp_expr([((c.rec_in + f - start) / float(tl.fps), xy[0] * k) for f, xy in c.position_keys])
        ys = ramp_expr([((c.rec_in + f - start) / float(tl.fps), xy[1] * k) for f, xy in c.position_keys])
        x, y = f"(W-w)/2+({xs})", f"(H-h)/2-({ys})"
    return chain, x, y


def _input(c: Clip, offset: int, dur: int, fps: Fraction, q: Quality = PREVIEW) -> list[str]:
    """FFmpeg input args for `dur` timeline frames of clip `c`, starting `offset` frames into it."""
    secs = _num(dur / float(fps) * c.speed + 0.05)
    if c.media.kind == "image":
        return ["-loop", "1", "-framerate", f"{fps.numerator}/{fps.denominator}", "-t", secs, "-i", play_path(c.media, q.proxies)]
    rate = c.media.frame_rate or fps
    start = Fraction(c.src_in) / rate + Fraction(offset) / fps * Fraction(c.speed).limit_denominator(10000)
    return ["-ss", _num(float(start)), "-t", secs, "-i", play_path(c.media, q.proxies)]


# ---------------------------------------------------------------- pass 1: V1 + V0


TAGS = "setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709"


def piece_job(p: Piece, tl: Timeline, size: tuple[int, int], out: Path, q: Quality = PREVIEW) -> list[str]:
    """FFmpeg args rendering one piece (picture over blurred background, its sound) to `out` (.mkv)."""
    fps = tl.fps
    W, H = size
    r = f"{fps.numerator}/{fps.denominator}"
    d = _num(p.duration / float(fps))
    args: list[str] = []
    g = [f"color=c=black:s={W}x{H}:r={r}:d={d}[base]"]
    last = "base"
    n_in = 0
    sources: dict[tuple, int] = {}
    speeds: dict[int, float] = {}

    def source(c: Clip) -> int:
        nonlocal n_in
        key = (c.media.path, c.src_in - c.rec_in, c.speed)  # same media and sync: one decoder
        if key not in sources:
            speeds[n_in] = c.speed
            args.extend(_input(c, p.rec_in - c.rec_in, p.duration, fps, q))
            sources[key] = n_in
            n_in += 1
        return sources[key]

    layers = [(p.bg, H * 0.02), (p.fg, 0.0)]
    uses: dict[int, int] = {}
    order = []
    for c, blur in layers:
        if c is not None:
            i = source(c)
            uses[i] = uses.get(i, 0) + 1
            order.append((c, blur, i))
    split_left: dict[int, list[str]] = {}
    for i, n in uses.items():
        labels = [f"s{i}_{j}" for j in range(n)]
        sp = speeds.get(i, 1.0)
        head = f"[{i}:v]setpts=(PTS-STARTPTS)/{_num(sp)},fps={r}" if sp != 1.0 else f"[{i}:v]fps={r},setpts=PTS-STARTPTS"
        g.append(head + (f",split={n}" if n > 1 else "") + "".join(f"[{x}]" for x in labels))
        split_left[i] = labels
    for j, (c, blur, i) in enumerate(order):
        chain, x, y = placed(c, p.rec_in - c.rec_in, tl, size, split_left[i].pop(0), f"l{j}", blur, q)
        g.append(chain)
        g.append(f"[{last}][l{j}]overlay=x='{x}':y='{y}':eof_action=repeat[o{j}]")
        last = f"o{j}"
    # the same colour tags on every piece: a piece made from a picture came out untagged, and the change
    # mid-stream made pass 2 rebuild its filters and drop the frames after it (setpts=N restarted)
    g.append(f"[{last}]format=yuv420p,{TAGS}[v]")

    if p.fg is not None and has_sound(p.fg):
        i = source(p.fg)
        vol = volume_filter(p.fg, p.rec_in - p.fg.rec_in, fps)
        g.append(f"[{i}:a:0]aresample=48000,aformat=channel_layouts=stereo" + (f",{vol}" if vol else "")
                 + f",apad,atrim=0:{d}[a]")
    else:
        g.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{d}[a]")
    graph = out.with_suffix(".txt")
    graph.write_text(";\n".join(g), encoding="utf-8")
    return args + ["-/filter_complex", graph.name, "-map", "[v]", "-map", "[a]", "-frames:v", str(p.duration),
                   *q.piece_video, "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", out.name]


# ---------------------------------------------------------------- pass 2: upper tracks + audio


WEIGHTS = {"thin": 100, "extralight": 200, "light": 300, "regular": 400, "medium": 500, "semibold": 600,
           "bold": 700, "extrabold": 800, "black": 900}


def subtitle_style(style: dict | None, size: tuple[int, int], family: str | None = None,
                   face: str | None = None) -> str:
    """libass force_style approximating a caption look (vedit.captions) for the burned-in SRT.

    SRT is scaled from a 288-line script; sizes are converted from px on a 1080-wide frame.
    """
    W, H = size
    if not style:
        return "Fontname=Arial Black,Fontsize=13,Bold=1,Outline=2,Shadow=0,Alignment=2,MarginV=60"
    unit = 288 / H
    px = style.get("size", 70) * min(W, H) / 1080  # like vedit.captions.Renderer: px on a 1080 short side
    fs = px * unit
    pos = style.get("position") or 0.70
    margin = max(0, round((1 - pos) * 288 - fs * 0.62))
    weight = WEIGHTS.get((face or "").lower().replace(" ", ""), 400)
    parts = [f"Fontname={family or 'Arial'}", f"Bold={weight if weight != 400 else 0}", f"Fontsize={fs:.1f}",
             "Alignment=2", f"MarginV={margin}",
             "PrimaryColour=&H00FFFFFF", "Shadow=0"]
    bg = style.get("background")
    if bg:
        alpha = 255 - int(bg[7:9], 16) if len(bg) == 9 else 0  # ASS alpha: 00 opaque, FF clear
        rgb = bg[1:7]
        ass = f"&H{alpha:02X}{rgb[4:6]}{rgb[2:4]}{rgb[0:2]}"
        parts += ["BorderStyle=3", f"OutlineColour={ass}", f"BackColour={ass}",
                  f"Outline={px * style.get('box_pad', 0.22) * unit:.1f}"]
    else:
        parts += [f"Outline={max(1, round(style.get('stroke', 4) * W / 1080 * unit))}", "OutlineColour=&H00000000"]
    return ",".join(parts)


def final_job(tl: Timeline, size: tuple[int, int], joined: str, srt: str | None,
              title_files: list[tuple[str, str]] = (), srt_style: str | None = None,
              caption_layer: str | None = None, timer_layer: str | None = None,
              q: Quality = PREVIEW) -> tuple[list[str], list[str], list[str]]:
    """(input args, filter graph lines, output args) for joining the pieces + upper tracks + audio."""
    fps = tl.fps
    r = f"{fps.numerator}/{fps.denominator}"
    total = _num(tl.duration / float(fps))
    args = ["-f", "concat", "-safe", "0", "-i", joined]
    # Frame-exact time on every layer: the joined pieces carry ms timestamps (14.314 s for frame 429), which
    # put an upper clip starting at 429/29.97 = 14.3143 s one frame late (a flash of V1 under b-roll).
    tb = f"{fps.denominator}/{fps.numerator}"
    g = [f"[0:v]settb=expr={tb},setpts=N[m0]"]
    last = "m0"
    n = 1

    def window(a: int, b: int) -> str:  # frames a..b-1, half a frame of margin on both sides
        return f"between(t,{_num((a - 0.5) / float(fps))},{_num((b - 0.5) / float(fps))})"

    uppers = [t for t in tl.tracks if t[0] == "V" and int(t[1:]) >= 2]
    audio_in = []

    def overlay(c: Clip) -> None:
        nonlocal last, n
        args.extend(_input(c, 0, c.duration, fps, q))
        chain, x, y = placed(c, 0, tl, size, f"p{n}", f"q{n}", q=q, t0=0)
        g.append(f"[{n}:v]fps={r},settb=expr={tb},setpts=N+{c.rec_in}[p{n}]")
        g.append(chain)
        g.append(f"[{last}][q{n}]overlay=x='{x}':y='{y}':enable='{window(c.rec_in, c.rec_out)}'"
                 f":eof_action=pass[u{n}]")
        last = f"u{n}"
        if has_sound(c):
            audio_in.append((n, c))
        n += 1

    from vedit.behind import PREFIX as FRONT
    fronts = []  # cut-outs of him in front of a title (vedit.behind): drawn after the titles
    for t in uppers:
        for c in tl.track(t):
            if c.name.startswith(FRONT + " "):
                fronts.append(c)
            else:
                overlay(c)
    for t in (t for t in tl.tracks if t[0] == "A"):
        for c in tl.track(t):
            if c.media.audio:
                args += _input(c, 0, c.duration, fps, q)
                audio_in.append((n, c))
                n += 1
    k = size[0] / tl.width
    for i, (t, (txt, font)) in enumerate(zip(sorted(tl.titles, key=lambda t: t.rec_in), title_files)):
        shadow = (f"shadowcolor=black@0.55:shadowx={max(1, round(8 * k))}:shadowy={max(1, round(10 * k))}:"
                  if t.shadow else "")
        g.append(f"[{last}]drawtext=textfile={txt}:fontfile={font}:fontsize={_num(t.size * k)}:fontcolor=white:"
                 f"{shadow}text_align=C:x=(w-text_w)/2:y=(h-text_h)/2{f'+{_num(t.y)}*h' if t.y else ''}:enable='{window(t.rec_in, t.rec_out)}'[t{i}]")
        last = f"t{i}"
    for c in fronts:
        overlay(c)
    if caption_layer:  # the subtitles drawn in the job's look, at preview size (same code as the real layer)
        args += ["-i", caption_layer]
        g.append(f"[{last}][{n}:v]overlay=0:0:eof_action=pass[cl]")
        last = "cl"
        n += 1
    if timer_layer:  # the workout timer, drawn at preview size (same code as the real layer)
        args += ["-i", timer_layer]
        g.append(f"[{last}][{n}:v]overlay=0:0:eof_action=pass[tm]")
        last = "tm"
        n += 1
    style = srt_style or subtitle_style(None, size)
    vf = f"[{last}]" + (f"subtitles=filename={srt}:fontsdir=.:force_style='{style}'," if srt else "") + "format=yuv420p[v]"
    g.append(vf)
    mix = ["[0:a]anull[a0]"]
    for j, (i, c) in enumerate(audio_in, 1):
        vol = volume_filter(c, 0, fps)
        ms = round(c.rec_in / float(fps) * 1000)
        mix.append(f"[{i}:a:0]aresample=48000,aformat=channel_layouts=stereo,"
                   f"atrim=0:{_num(c.duration / float(fps))}" + (f",{vol}" if vol else "")
                   + f",adelay={ms}:all=1[a{j}]")
    g += mix
    labels = "".join(f"[a{j}]" for j in range(len(audio_in) + 1))
    g.append(f"{labels}amix=inputs={len(audio_in) + 1}:normalize=0:duration=first,atrim=0:{total}[a]")
    return args, g, ["-map", "[v]", "-map", "[a]", "-frames:v", str(tl.duration),
                     *q.final_video, *q.final_audio, *q.container]


def title_font(t) -> Path:
    """A font file close to the title's font (Arial Bold -> arialbd.ttf), for the preview only."""
    from vedit.captions import find_font
    base = t.font.lower().replace(" ", "")
    bold = "bold" in t.face.lower()
    names = [f"{t.font} {t.face}", f"{t.font}-{t.face}", t.font]
    names += ([f"{base}bd", f"{base}b"] if bold else []) + [base, "arialbd" if bold else "arial"]
    for name in names:
        try:
            return find_font(name)
        except ValueError:
            continue
    raise ValueError(f"no font found for the title preview ({t.font} {t.face})")


# ---------------------------------------------------------------- run


def _run(args: list[str], cwd: Path, total_s: float | None = None, on_progress=None) -> None:
    cmd = [find_exe("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error", "-y"]
    if on_progress and total_s:
        cmd += ["-progress", "pipe:1", "-nostats"]
    cmd += args
    proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace")
    err: list[str] = []
    t = threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True)
    t.start()
    for line in proc.stdout:
        if on_progress and total_s and line.startswith("out_time_us="):
            try:
                on_progress(min(1.0, int(line.split("=")[1]) / 1e6 / total_s))
            except ValueError:
                pass
    proc.wait()
    t.join(timeout=5)
    if proc.returncode != 0:
        raise ToolError(f"ffmpeg failed making the preview (in {cwd}):\n{''.join(err)[-2500:]}")


def _caption_layer(cues: list[tuple[int, int, str]], style: dict, tl: Timeline, size: tuple[int, int],
                   work: Path) -> str | None:
    """The subtitles as a transparent layer at preview size, drawn by vedit.captions (None if the font is missing)."""
    from dataclasses import fields

    from vedit import captions
    from vedit.subtitles import Cue, TlWord

    known = {f.name for f in fields(captions.CaptionStyle)}
    st = captions.CaptionStyle(**{k: v for k, v in style.items() if k in known})
    try:
        r = captions.Renderer(st, *size)
    except ValueError:
        return None
    cs = []
    for a, b, text in cues:
        line = text.replace(chr(10), " ")
        cs.append(Cue(a, b, [TlWord(a, b, line, 1.0, "", 0.0)]))
    captions.render_overlay(r, cs, tl.duration, tl.fps, work / "captions.mov")
    return "captions.mov"


def _timer_layer(timer: dict, tl: Timeline, size: tuple[int, int], work: Path) -> str:
    """The workout timer (report `timer`: runs of timeline frames) as a transparent layer at preview size."""
    from vedit import captions
    from vedit import timer as tm

    st = timer.get("style") or {}
    r = tm.Renderer(tm.TimerStyle(**{k: st[k] for k in ("show_rest", "total_x", "total_y", "rest_y") if k in st}), *size)
    rs = [tm.Run(*x) for x in timer["runs"]]

    def pieces():
        if rs[0].a > 0:
            yield rs[0].a, r.blank()
        yield from tm.frames(r, rs, 0)
        if tl.duration > rs[-1].b:
            yield tl.duration - rs[-1].b, r.blank()

    captions.encode_layer(pieces(), tl.duration, tl.fps, work / "timer.mov", what="timer layer")
    return "timer.mov"


def render(tl: Timeline, out: Path, *, srt: Path | None = None, srt_style: dict | None = None,
           cues: list[tuple[int, int, str]] | None = None, timer: dict | None = None,
           long_side: int = LONG_SIDE, workers: int = 2, on_progress=None, quality: Quality = PREVIEW,
           size: tuple[int, int] | None = None) -> Path:
    """Render the low-res preview of `tl` to `out` (.mp4). Never overwrites.

    quality=MASTER: full timeline size from the originals, near lossless, to `out` (.mkv); long_side ignored.
    `size` (any quality): render at this (w, h) instead, the timeline's shape at another scale (the youtube
    master at the camera's size, vedit.deliver.footage_size); every layer is placed and drawn at it.

    Subtitles: with `cues` (start, end, text) and a caption look (`srt_style`, a CaptionStyle as a dict)
    they are drawn exactly like the caption layer, at preview size; otherwise `srt` is burned in plainly.
    """
    out = project.check_writable(out)
    if out.exists():
        raise project.UnsafeWriteError(f"refusing to overwrite existing output: {out}")
    if tl.duration <= 0:
        raise ValueError("timeline is empty")
    q = quality
    if size is None:
        size = (tl.width, tl.height) if q.full_size else preview_size(tl, long_side)
    work = project.check_writable(project.project_dir("cache") / "preview" / out.stem)
    if work.exists():
        shutil.rmtree(work)  # leftovers of an interrupted run (ours, under cache/)
    work.mkdir(parents=True)
    ps = pieces(tl)
    progress = on_progress or (lambda stage, x: None)
    done = [0]

    def one(i_p):
        i, p = i_p
        name = work / f"piece_{i:04d}.mkv"
        _run(piece_job(p, tl, size, name, q), work)
        done[0] += p.duration
        progress("pieces", done[0] / tl.duration)
        return name.name

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        names = list(ex.map(one, enumerate(ps, 1)))
    (work / "pieces.txt").write_text("".join(f"file '{n}'\n" for n in names), encoding="utf-8")

    sub = None
    family = face = None
    layer = None
    if cues and srt_style:
        layer = _caption_layer(cues, srt_style, tl, size, work)
    if layer is None and srt is not None and srt.exists():
        shutil.copyfile(srt, work / "subs.srt")
        sub = "subs.srt"
        if srt_style and srt_style.get("font"):
            try:  # the look's font next to the SRT (libass fontsdir), by its family name
                from PIL import ImageFont

                from vedit.captions import find_font
                f = find_font(srt_style["font"])
                shutil.copyfile(f, work / f"subfont{f.suffix}")
                family, face = ImageFont.truetype(str(f), 20).getname()
            except (ValueError, OSError):
                family = None
    title_files = []
    for i, t in enumerate(sorted(tl.titles, key=lambda t: t.rec_in)):
        (work / f"title{i}.txt").write_text(t.text, encoding="utf-8", newline="\n")  # \r\n = an empty line
        font = title_font(t)
        shutil.copyfile(font, work / f"title{i}{font.suffix}")
        title_files.append((f"title{i}.txt", f"title{i}{font.suffix}"))
    timer_file = _timer_layer(timer, tl, size, work) if timer and timer.get("runs") else None
    partial = f"preview.partial{out.suffix}"
    args, graph, tail = final_job(tl, size, "pieces.txt", sub, title_files,
                                  subtitle_style(srt_style, size, family, face) if srt_style else None, layer,
                                  timer_file, q)
    (work / "final.txt").write_text(";\n".join(graph), encoding="utf-8")
    _run(args + ["-/filter_complex", "final.txt"] + tail + [partial], work, tl.duration / float(tl.fps),
         lambda x: progress("final", x))
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(work / partial), str(out))
    shutil.rmtree(work, ignore_errors=True)
    return out
