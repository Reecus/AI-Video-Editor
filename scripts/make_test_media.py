"""Generate synthetic test media for the Resolve import test (milestone 0).

Every clip has its name, source timecode and source frame number burned in,
so after importing a timeline into Resolve you can check that each cut starts
on exactly the right source frame.

Output goes to tests/media/ (git-ignored, re-creatable at any time):

  clip_A_portrait.mp4    1080x1920, 30 fps, 60 s, H.264 + stereo "speech" tones
  clip_B_landscape.mp4   1920x1080, 30 fps, 45 s, H.264 + stereo tones
  broll.mp4              1920x1080, 30 fps, 10 s, no audio
  music_120bpm.wav       30 s, 48 kHz stereo, kick on every beat (0.5 s)
  music_100bpm_long.wav  75 s, 100 BPM (beat 0.6 s), accent every 4 beats (milestone 5)
  ruler_landscape.mp4    1920x1080, 3 s, x-pixel labels every 60 px (reframe calibration)
  center_mark.png        1080x1920 RGBA, red line at the centre (reframe calibration)
  logo.png               600x600 RGBA with transparent background
  overlay_prores4444.mov 1080x1920, 5 s, ProRes 4444 with alpha
  overlay_png.mov        1080x1920, 5 s, PNG-in-MOV with alpha
  speech_es.mp4          1080x1920, 30 fps, Spanish TTS speech with pauses (milestone 3).
                         Windows only (System.Speech voice "Helena"/any es-* voice); skipped elsewhere.

The "speech" audio is a tone that is on for 4 s and off for 2 s, so the same
clips can be reused later to test silence detection.

Usage:  python scripts/make_test_media.py [--out tests/media] [--force]
"""

from __future__ import annotations

import argparse
import glob
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FPS = 30
FONT = "C\\:/Windows/Fonts/arial.ttf" if os.name == "nt" else "DejaVuSans"


def find_ffmpeg() -> str:
    """Locate ffmpeg: $FFMPEG, then PATH, then the winget install folder."""
    candidates = [os.environ.get("FFMPEG"), shutil.which("ffmpeg")]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates += glob.glob(
            os.path.join(local, "Microsoft", "WinGet", "Packages", "Gyan.FFmpeg*", "*", "bin", "ffmpeg.exe")
        )
    for c in candidates:
        if c and Path(c).exists():
            return c
    sys.exit("ffmpeg not found. Install it (winget install Gyan.FFmpeg) or set FFMPEG=path\\to\\ffmpeg.exe")


def burn_in(label: str, size: int) -> str:
    """drawtext filters: label, source timecode and frame number."""
    common = f"fontfile='{FONT}':fontcolor=white:borderw=4:bordercolor=black"
    return ",".join(
        [
            f"drawtext={common}:fontsize={size}:text='{label}':x=(w-tw)/2:y=h*0.18",
            f"drawtext={common}:fontsize={size}:text='%{{pts\\:hms}}':x=(w-tw)/2:y=h*0.42",
            f"drawtext={common}:fontsize={size}:text='frame %{{frame_num}}':x=(w-tw)/2:y=h*0.60",
        ]
    )


def speech_tone(duration: int, base_hz: int) -> str:
    # 4 s on / 2 s off; pitch steps every 6 s so positions are audible.
    expr = f"0.25*sin(2*PI*({base_hz}+40*mod(floor(t/6)\\,5))*t)*lt(mod(t\\,6)\\,4)"
    return f"aevalsrc=exprs='{expr}|{expr}':s=48000:d={duration}"


def jobs(out: Path) -> list[tuple[str, list[str]]]:
    h264 = ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-g", str(FPS)]
    aac = ["-c:a", "aac", "-b:a", "192k"]
    overlay_vf = (
        f"color=c=black@0.0:s=1080x1920:r={FPS}:d=5,format=rgba,"
        "drawbox=x=60:y=1450:w=960:h=220:color=0xFFCC00@0.85:t=fill:replace=1,"
        "drawbox=x='60+mod(t*300\\,900)':y=1400:w=60:h=60:color=0xFF3366@1.0:t=fill:replace=1,"
        f"drawtext=fontfile='{FONT}':fontsize=64:fontcolor=black:text='OVERLAY %{{pts\\:hms}}':x=(w-tw)/2:y=1525"
    )
    return [
        (
            "clip_A_portrait.mp4",
            ["-f", "lavfi", "-i", f"testsrc2=s=1080x1920:r={FPS}:d=60,{burn_in('CLIP A', 110)}",
             "-f", "lavfi", "-i", speech_tone(60, 300), *h264, *aac, "-shortest"],
        ),
        (
            "clip_B_landscape.mp4",
            ["-f", "lavfi", "-i",
             f"testsrc2=s=1920x1080:r={FPS}:d=45,hue=h=120,{burn_in('CLIP B', 90)}",
             "-f", "lavfi", "-i", speech_tone(45, 500), *h264, *aac, "-shortest"],
        ),
        (
            "broll.mp4",
            ["-f", "lavfi", "-i", f"smptehdbars=s=1920x1080:r={FPS}:d=10,{burn_in('B-ROLL', 90)}", *h264, "-an"],
        ),
        (
            "music_120bpm.wav",
            ["-f", "lavfi", "-i",
             "aevalsrc=exprs='0.7*sin(2*PI*55*t)*exp(-14*mod(t\\,0.5))"
             "+0.3*sin(2*PI*1800*t)*exp(-60*mod(t\\,2))|"
             "0.7*sin(2*PI*55*t)*exp(-14*mod(t\\,0.5))"
             "+0.3*sin(2*PI*1800*t)*exp(-60*mod(t\\,2))':s=48000:d=30",
             "-c:a", "pcm_s16le"],
        ),
        (
            # milestone 5: longer, other tempo (beat 0.6 s), bar accent (hi click) every 2.4 s
            "music_100bpm_long.wav",
            ["-f", "lavfi", "-i",
             "aevalsrc=exprs='0.7*sin(2*PI*55*t)*exp(-12*mod(t\\,0.6))"
             "+0.3*sin(2*PI*1800*t)*exp(-60*mod(t\\,2.4))':s=48000:d=75",
             "-ac", "2", "-c:a", "pcm_s16le"],
        ),
        (
            # reframe calibration (resolve_notes §15): a label every 60 px of x
            "ruler_landscape.mp4",
            ["-f", "lavfi", "-i", f"color=c=0x202020:s=1920x1080:r={FPS}:d=3," + ",".join(
                f"drawbox=x={x}:y=0:w=3:h=1080:color=white@0.9:t=fill,"
                f"drawtext=fontfile='{FONT}':fontsize=30:fontcolor=yellow:text='{x}':x={x}+6:y={180 + (x // 60 % 4) * 200}"
                for x in range(0, 1920, 60)), *h264, "-an"],
        ),
        (
            "center_mark.png",
            ["-f", "lavfi", "-i",
             "color=c=black@0.0:s=1080x1920,format=rgba,"
             "drawbox=x=538:y=0:w=4:h=1920:color=red@1.0:t=fill:replace=1",
             "-frames:v", "1"],
        ),
        (
            "logo.png",
            ["-f", "lavfi", "-i",
             "color=c=black@0.0:s=600x600,format=rgba,"
             "drawbox=x=50:y=50:w=500:h=500:color=0xFF7A00@0.9:t=fill:replace=1,"
             f"drawtext=fontfile='{FONT}':fontsize=120:fontcolor=white:text='LOGO':x=(w-tw)/2:y=(h-th)/2",
             "-frames:v", "1"],
        ),
        (
            "overlay_prores4444.mov",
            ["-f", "lavfi", "-i", overlay_vf,
             "-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "-vendor", "apl0"],
        ),
        (
            "overlay_png.mov",
            ["-f", "lavfi", "-i", overlay_vf, "-c:v", "png", "-pix_fmt", "rgba"],
        ),
    ]


SPEECH_SSML = """<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="es-ES">
Hola a todos, bienvenidos al canal. <break time="1500ms"/>
Hoy vamos a probar los subtítulos automáticos. <break time="1500ms"/>
¿Funciona bien la transcripción? <break time="1200ms"/>
Muchas gracias y nos vemos mañana.
</speak>"""

SPEECH_WORDS = ["hola", "bienvenidos", "subtítulos", "transcripción", "gracias", "mañana"]


def make_speech(out: Path, ffmpeg: str, force: bool) -> None:
    """speech_es.mp4: Spanish TTS (Windows SAPI) over a burned-in test video."""
    target = out / "speech_es.mp4"
    if target.exists() and not force:
        print("skip  speech_es.mp4 (exists, use --force to re-create)")
        return
    if os.name != "nt":
        print("skip  speech_es.mp4 (needs Windows System.Speech)")
        return
    wav = out / "speech_es_tts.wav"
    ssml = out / "speech_es.ssml"
    ssml.write_text(SPEECH_SSML, encoding="utf-8")
    ps = (
        "Add-Type -AssemblyName System.Speech;"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        "$v = $s.GetInstalledVoices() | ? { $_.VoiceInfo.Culture.Name -like 'es-*' } | select -First 1;"
        "if (-not $v) { exit 3 };"
        "$s.SelectVoice($v.VoiceInfo.Name);"
        f"$s.SetOutputToWaveFile('{wav}');"
        f"$s.SpeakSsml([IO.File]::ReadAllText('{ssml}'));"
        "$s.Dispose()"
    )
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps])
    ssml.unlink(missing_ok=True)
    if r.returncode != 0 or not wav.exists():
        print("skip  speech_es.mp4 (no Spanish System.Speech voice installed)")
        return
    print("make  speech_es.mp4")
    # 1 s of silence before the speech, so word times are not at 0.
    subprocess.run([
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(wav), "-f", "lavfi", "-i", f"testsrc2=s=1080x1920:r={FPS},{burn_in('SPEECH', 110)}",
        "-filter_complex", "[0:a]adelay=1000:all=1,apad=pad_dur=1,aresample=48000[a]",
        "-map", "1:v", "-map", "[a]", "-shortest",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-g", str(FPS),
        "-c:a", "aac", "-b:a", "192k", str(target),
    ], check=True)
    wav.unlink(missing_ok=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(ROOT / "tests" / "media"))
    ap.add_argument("--force", action="store_true", help="re-create files that already exist")
    args = ap.parse_args()

    out = Path(args.out).resolve()
    if out == (ROOT / "input").resolve() or (ROOT / "input").resolve() in out.parents:
        sys.exit("Refusing to write into input/ (read-only originals).")
    out.mkdir(parents=True, exist_ok=True)
    ffmpeg = find_ffmpeg()

    for name, ff_args in jobs(out):
        target = out / name
        if target.exists() and not args.force:
            print(f"skip  {name} (exists, use --force to re-create)")
            continue
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *ff_args, str(target)]
        print(f"make  {name}")
        subprocess.run(cmd, check=True)
    make_speech(out, ffmpeg, args.force)
    print(f"done -> {out}")


if __name__ == "__main__":
    main()
