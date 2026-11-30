"""Write the milestone-0 Resolve import test files (FCPXML, OTIO, SRT).

These are the "hand-made" test timelines from the roadmap. They are generated
by this script only because FCPXML/OTIO need absolute media paths, which
depend on where the repo is checked out. The structure is written out
explicitly below, with no timeline model or exporter yet. Finding out what
Resolve accepts is the point of this test.

Run scripts/make_test_media.py first.

Output (output/resolve_tests/):
  test_core.fcpxml      main test: cuts, punch-in, keyframed zoom, music,
                        image on V2, b-roll on V2, alpha overlays on V3
  test_extras.fcpxml    riskier features in a separate file so they can't
                        break the core import: title, FCPXML caption,
                        <video> still, position/opacity, cross dissolve
  test_core.otio        same timeline as test_core.fcpxml, target_url = file:// URLs
  test_core_paths.otio  same, target_url = plain Windows paths
  subtitles_es.srt      one cue per cut, timeline-relative, UTF-8 with accents

Timeline: 1080x1920 (portrait), 30 fps, 16 s (480 frames).

  rec frames  V1 (A1 audio follows)         V2              V3
  0-120       clip A src 60-180, plain      logo 30-150
  120-240     clip A src 600-720, 115 %                     overlay_prores 180-330
  240-360     clip A src 960-1080, 100->130 % keyframed
  360-480     clip B (landscape) src 180-300 broll 400-480  overlay_png 330-450
  A2: music_120bpm.wav 0-480 at -12 dB
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import quoteattr

ROOT = Path(__file__).resolve().parents[1]
FPS = 30
W, H = 1080, 1920
TOTAL = 480  # frames


# ---------------------------------------------------------------- media + edit


@dataclass
class Media:
    key: str
    file: str
    width: int | None
    height: int | None
    frames: int | None  # None for stills
    video: bool = True
    audio: bool = False


MEDIA = {
    "clipA": Media("clipA", "clip_A_portrait.mp4", 1080, 1920, 60 * FPS, audio=True),
    "clipB": Media("clipB", "clip_B_landscape.mp4", 1920, 1080, 45 * FPS, audio=True),
    "broll": Media("broll", "broll.mp4", 1920, 1080, 10 * FPS),
    "music": Media("music", "music_120bpm.wav", None, None, 30 * FPS, video=False, audio=True),
    "logo": Media("logo", "logo.png", 600, 600, None),
    "ovl_prores": Media("ovl_prores", "overlay_prores4444.mov", 1080, 1920, 5 * FPS),
    "ovl_png": Media("ovl_png", "overlay_png.mov", 1080, 1920, 5 * FPS),
}


@dataclass
class Item:
    media: str
    rec_in: int  # timeline frame
    src_in: int  # source frame
    dur: int  # frames
    name: str
    scale: float | None = None  # fixed punch-in
    scale_keys: list[tuple[int, float]] = field(default_factory=list)  # (src frame, scale)
    volume_db: float | None = None


V1 = [
    Item("clipA", 0, 60, 120, "cut1_plain"),
    Item("clipA", 120, 600, 120, "cut2_punch_in_115", scale=1.15),
    Item("clipA", 240, 960, 120, "cut3_keyframed_zoom", scale_keys=[(960, 1.0), (1080, 1.3)]),
    Item("clipB", 360, 180, 120, "cut4_landscape_source"),
]
V2 = [
    Item("logo", 30, 0, 120, "logo_png"),
    Item("broll", 400, 30, 80, "broll"),
]
V3 = [
    Item("ovl_prores", 180, 0, 150, "overlay_prores4444"),
    Item("ovl_png", 330, 0, 120, "overlay_png"),
]
A2 = [Item("music", 0, 0, TOTAL, "music_120bpm", volume_db=-12.0)]

SRT_CUES = [
    (6, 114, "Corte 1: sin zoom. ¿Se ve bien?"),
    (126, 234, "Corte 2: punch-in fijo al 115 %"),
    (246, 354, "Corte 3: zoom animado 100 → 130 %"),
    (366, 474, "Corte 4: clip horizontal en timeline vertical (ñ, á, é)"),
]


# ---------------------------------------------------------------- helpers


def t(frames: int) -> str:
    """FCPXML rational time."""
    return "0s" if frames == 0 else f"{frames}/{FPS}s"


def file_url(p: Path) -> str:
    return p.resolve().as_uri()  # file:///E:/...


def srt_time(frames: int) -> str:
    ms = round(frames * 1000 / FPS)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def parent_for(rec_in: int) -> Item:
    for it in V1:
        if it.rec_in <= rec_in < it.rec_in + it.dur:
            return it
    raise ValueError(rec_in)


def anchored_offset(item: Item) -> tuple[Item, int]:
    """Connected clips are positioned in their parent's source time."""
    parent = parent_for(item.rec_in)
    return parent, parent.src_in + (item.rec_in - parent.rec_in)


# ---------------------------------------------------------------- FCPXML


def fcpxml_resources(media_dir: Path, keys: list[str]) -> str:
    lines = [
        f'    <format id="fmt_seq" frameDuration="1/{FPS}s" width="{W}" height="{H}" colorSpace="1-1-1 (Rec. 709)"/>',
        f'    <format id="fmt_land" frameDuration="1/{FPS}s" width="1920" height="1080" colorSpace="1-1-1 (Rec. 709)"/>',
        '    <format id="fmt_still" name="FFVideoFormatRateUndefined" width="600" height="600" colorSpace="1-1-1 (Rec. 709)"/>',
    ]
    for key in keys:
        m = MEDIA[key]
        fmt = ""
        if m.video:
            fmt = {1920: "fmt_land", 1080: "fmt_seq", 600: "fmt_still"}[m.width]
            fmt = f' format="{fmt}"'
        dur = t(m.frames) if m.frames else "0s"
        audio = ' hasAudio="1" audioSources="1" audioChannels="2" audioRate="48000"' if m.audio else ""
        video = ' hasVideo="1" videoSources="1"' if m.video else ""
        lines.append(
            f'    <asset id="{key}" name="{Path(m.file).stem}" start="0s" duration="{dur}"{video}{audio}{fmt}>\n'
            f'      <media-rep kind="original-media" src={quoteattr(file_url(media_dir / m.file))}/>\n'
            f"    </asset>"
        )
    return "\n".join(lines)


def adjust_xml(item: Item, indent: str) -> str:
    out = []
    if item.scale:
        out.append(f'{indent}<adjust-transform position="0 0" anchor="0 0" scale="{item.scale} {item.scale}"/>')
    elif item.scale_keys:
        keys = "\n".join(
            f'{indent}      <keyframe time="{t(f)}" value="{s} {s}"/>' for f, s in item.scale_keys
        )
        out.append(
            f'{indent}<adjust-transform position="0 0" anchor="0 0" scale="1 1">\n'
            f'{indent}  <param name="scale">\n'
            f"{indent}    <keyframeAnimation>\n{keys}\n{indent}    </keyframeAnimation>\n"
            f"{indent}  </param>\n"
            f"{indent}</adjust-transform>"
        )
    if item.volume_db is not None:
        out.append(f'{indent}<adjust-volume amount="{item.volume_db:g}dB"/>')
    return "\n".join(out)


def connected_xml(item: Item, lane: int, indent: str) -> str:
    _, offset = anchored_offset(item)
    role = ' audioRole="music"' if MEDIA[item.media].video is False else ""
    adj = adjust_xml(item, indent + "  ")
    body = f">\n{adj}\n{indent}</asset-clip>" if adj else "/>"
    return (
        f'{indent}<asset-clip ref="{item.media}" lane="{lane}" name="{item.name}" '
        f'offset="{t(offset)}" start="{t(item.src_in)}" duration="{t(item.dur)}"{role}{body}'
    )


def fcpxml_document(name: str, resources: str, spine: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE fcpxml>
<fcpxml version="1.10">
  <resources>
{resources}
  </resources>
  <library>
    <event name="vedit_resolve_test">
      <project name="{name}">
        <sequence format="fmt_seq" duration="{t(TOTAL)}" tcStart="0s" tcFormat="NDF" audioLayout="stereo" audioRate="48k">
          <spine>
{spine}
          </spine>
        </sequence>
      </project>
    </event>
  </library>
</fcpxml>
"""


def build_core_fcpxml(media_dir: Path) -> str:
    connected: dict[str, list[str]] = {it.name: [] for it in V1}
    ind = " " * 14
    for lane, items in ((1, V2), (2, V3), (-1, A2)):
        for it in items:
            parent, _ = anchored_offset(it)
            connected[parent.name].append(connected_xml(it, lane, ind))

    spine = []
    for it in V1:
        inner = [x for x in (adjust_xml(it, ind),) if x] + connected[it.name]
        open_tag = (
            f'            <asset-clip ref="{it.media}" name="{it.name}" offset="{t(it.rec_in)}" '
            f'start="{t(it.src_in)}" duration="{t(it.dur)}" tcFormat="NDF"'
        )
        spine.append(open_tag + (">\n" + "\n".join(inner) + "\n            </asset-clip>" if inner else "/>"))
    return fcpxml_document("vedit_test_core", fcpxml_resources(media_dir, list(MEDIA)), "\n".join(spine))


def build_extras_fcpxml(media_dir: Path) -> str:
    """Riskier FCPXML features, each one isolated and named so it's easy to see what survived."""
    res = fcpxml_resources(media_dir, ["clipA", "logo"])
    res += (
        '\n    <effect id="fx_title" name="Basic Title" '
        'uid=".../Titles.localized/Bumper:Opener.localized/Basic Title.localized/Basic Title.moti"/>'
        '\n    <effect id="fx_dissolve" name="Cross Dissolve" '
        'uid="FxPlug:4731E73A-8DAC-4113-9A30-AE85B1761265"/>'
    )
    # Two spine clips with a 1 s cross dissolve centred on the cut at frame 240.
    # Clip 1: rec 0-240 (src 60-300). Clip 2: rec 240-480 (src 900-1140).
    spine = f"""            <asset-clip ref="clipA" name="x1_title_caption_still" offset="0s" start="{t(60)}" duration="{t(240)}" tcFormat="NDF">
              <title ref="fx_title" lane="1" name="x_title_basic" offset="{t(90)}" start="0s" duration="{t(90)}">
                <text>
                  <text-style ref="ts1">TÍTULO DE PRUEBA</text-style>
                </text>
                <text-style-def id="ts1">
                  <text-style font="Arial" fontSize="96" fontFace="Bold" fontColor="1 1 1 1" alignment="center"/>
                </text-style-def>
              </title>
              <caption lane="2" name="x_caption_srt" offset="{t(90)}" duration="{t(90)}" role="SRT?captionFormat=SRT.es">
                <text placement="bottom">
                  <text-style ref="cs1">Subtítulo FCPXML (caption)</text-style>
                </text>
                <text-style-def id="cs1">
                  <text-style font=".AppleSystemUIFont" fontSize="13" fontFace="Regular" fontColor="1 1 1 1" backgroundColor="0 0 0 1"/>
                </text-style-def>
              </caption>
              <video ref="logo" lane="3" name="x_still_video_element" offset="{t(150)}" start="0s" duration="{t(120)}"/>
            </asset-clip>
            <transition name="x_cross_dissolve" offset="{t(225)}" duration="{t(30)}">
              <filter-video ref="fx_dissolve" name="Cross Dissolve"/>
            </transition>
            <asset-clip ref="clipA" name="x2_position_opacity" offset="{t(240)}" start="{t(900)}" duration="{t(240)}" tcFormat="NDF">
              <adjust-transform position="20 -15" anchor="0 0" scale="1.2 1.2" rotation="5"/>
              <adjust-blend amount="0.5"/>
            </asset-clip>"""
    return fcpxml_document("vedit_test_extras", res, spine)


# ---------------------------------------------------------------- OTIO (raw JSON, no library needed)


def rt(v: int) -> dict:
    return {"OTIO_SCHEMA": "RationalTime.1", "rate": float(FPS), "value": float(v)}


def tr(start: int, dur: int) -> dict:
    return {"OTIO_SCHEMA": "TimeRange.1", "duration": rt(dur), "start_time": rt(start)}


def otio_clip(item: Item, media_dir: Path, path_style: str) -> dict:
    m = MEDIA[item.media]
    p = (media_dir / m.file).resolve()
    target = p.as_uri() if path_style == "url" else str(p)
    md: dict = {}
    if item.scale or item.scale_keys:
        # OTIO has no standard transform schema; recorded only so the intent is visible.
        md["vedit"] = {"scale": item.scale, "scale_keys": item.scale_keys}
    return {
        "OTIO_SCHEMA": "Clip.1",
        "name": item.name,
        "source_range": tr(item.src_in, item.dur),
        "media_reference": {
            "OTIO_SCHEMA": "ExternalReference.1",
            "name": m.file,
            "target_url": target,
            "available_range": tr(0, m.frames) if m.frames else None,
            "metadata": {},
        },
        "effects": [],
        "markers": [],
        "metadata": md,
    }


def otio_gap(dur: int) -> dict:
    return {"OTIO_SCHEMA": "Gap.1", "name": "", "source_range": tr(0, dur), "effects": [], "markers": [], "metadata": {}}


def otio_track(name: str, kind: str, items: list[Item], media_dir: Path, path_style: str) -> dict:
    children, pos = [], 0
    for it in sorted(items, key=lambda i: i.rec_in):
        if it.rec_in > pos:
            children.append(otio_gap(it.rec_in - pos))
        children.append(otio_clip(it, media_dir, path_style))
        pos = it.rec_in + it.dur
    return {
        "OTIO_SCHEMA": "Track.1",
        "name": name,
        "kind": kind,
        "children": children,
        "source_range": None,
        "effects": [],
        "markers": [],
        "metadata": {},
    }


def build_otio(media_dir: Path, path_style: str) -> str:
    tracks = [
        otio_track("V1", "Video", V1, media_dir, path_style),
        otio_track("V2", "Video", V2, media_dir, path_style),
        otio_track("V3", "Video", V3, media_dir, path_style),
        otio_track("A1", "Audio", V1, media_dir, path_style),  # dialogue follows the V1 cuts
        otio_track("A2", "Audio", A2, media_dir, path_style),
    ]
    doc = {
        "OTIO_SCHEMA": "Timeline.1",
        "name": f"vedit_test_core_otio_{path_style}",
        "global_start_time": rt(0),
        "metadata": {"vedit": {"resolution": [W, H], "fps": FPS}},
        "tracks": {
            "OTIO_SCHEMA": "Stack.1",
            "name": "tracks",
            "children": tracks,
            "source_range": None,
            "effects": [],
            "markers": [],
            "metadata": {},
        },
    }
    return json.dumps(doc, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------- SRT


def build_srt() -> str:
    blocks = [f"{i}\n{srt_time(a)} --> {srt_time(b)}\n{text}\n" for i, (a, b, text) in enumerate(SRT_CUES, 1)]
    return "\n".join(blocks)


# ---------------------------------------------------------------- main


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--media", default=str(ROOT / "tests" / "media"))
    ap.add_argument("--out", default=str(ROOT / "output" / "resolve_tests"))
    args = ap.parse_args()

    media_dir, out = Path(args.media).resolve(), Path(args.out).resolve()
    missing = [m.file for m in MEDIA.values() if not (media_dir / m.file).exists()]
    if missing:
        raise SystemExit(f"Missing test media in {media_dir}: {missing}. Run scripts/make_test_media.py first.")
    out.mkdir(parents=True, exist_ok=True)

    files = {
        "test_core.fcpxml": build_core_fcpxml(media_dir),
        "test_extras.fcpxml": build_extras_fcpxml(media_dir),
        "test_core.otio": build_otio(media_dir, "url"),
        "test_core_paths.otio": build_otio(media_dir, "path"),
        "subtitles_es.srt": build_srt(),
    }
    for name, text in files.items():
        (out / name).write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {out / name}")


if __name__ == "__main__":
    main()
