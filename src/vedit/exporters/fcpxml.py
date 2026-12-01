"""FCPXML 1.10 exporter for free DaVinci Resolve (File > Import > Timeline).

Structure verified in milestone 0 (docs/resolve_notes.md):
  - V1 clips are <asset-clip> elements on the <spine>; their audio follows them (A1).
  - Upper tracks are connected clips (lane=1, 2..) anchored to the spine
    item under them; their offset is in that parent's local (source) time.
  - Extra audio tracks are connected clips with negative lanes.
  - Zooms: <adjust-transform scale>, fixed or keyframed. Volume: <adjust-volume>, fixed or
    keyframed (music ducking; keyframes still to be confirmed in Resolve, resolve_notes §13).
  - Markers (Timeline.markers) are <marker> elements on the spine item under them.
  - Media is referenced by file:// URL, so the timeline points at the
    original footage wherever it is.

Embedded source timecode: an asset's `start` is the file's start timecode
and clip `start` values are in that time base (FCPXML convention).
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from xml.sax.saxutils import quoteattr

from vedit.probe import MediaInfo
from vedit.timeline import Clip, Timeline

COLOR_SPACE = "1-1-1 (Rec. 709)"
GAP_START = Fraction(3600)  # FCP convention for gap local time


class ExportError(ValueError):
    pass


def rt(x: Fraction, *rates: Fraction | None) -> str:
    """FCPXML rational time string.

    Written in frames of the first given rate that x is a whole number of
    frames in (e.g. "125/30s", "1001/30000s"), the form Final Cut writes and
    the milestone-0 files used. Falls back to the reduced fraction.
    """
    x = Fraction(x)
    if x == 0:
        return "0s"
    for rate in rates:
        if rate:
            frames = x * rate
            if frames.denominator == 1:
                return f"{frames.numerator * rate.denominator}/{rate.numerator}s"
    return f"{x.numerator}s" if x.denominator == 1 else f"{x.numerator}/{x.denominator}s"


def file_url(path: str | Path) -> str:
    return Path(path).resolve().as_uri()


def lane_of(track: str) -> int:
    n = int(track[1:])
    return n - 1 if track[0] == "V" else -(n - 1)


class _Builder:
    def __init__(self, tl: Timeline):
        self.tl = tl
        self.formats: dict[tuple, str] = {}
        self.format_xml: list[str] = []
        self.assets: dict[str, str] = {}
        self.asset_xml: list[str] = []
        self.seq_format = self._format(tl.width, tl.height, 1 / tl.fps)

    # ---------------------------------------------------------- resources

    def _format(self, w: int | None, h: int | None, frame_dur: Fraction | None) -> str:
        key = (w, h, frame_dur)
        if key in self.formats:
            return self.formats[key]
        fid = "fmt_seq" if not self.formats else f"fmt{len(self.formats)}"
        self.formats[key] = fid
        size = f' width="{w}" height="{h}"' if w and h else ""
        if frame_dur is None:
            self.format_xml.append(f'    <format id="{fid}" name="FFVideoFormatRateUndefined"{size} colorSpace="{COLOR_SPACE}"/>')
        else:
            self.format_xml.append(
                f'    <format id="{fid}" frameDuration="{rt(frame_dur, 1 / frame_dur)}"{size} colorSpace="{COLOR_SPACE}"/>'
            )
        return fid

    def asset_start(self, m: MediaInfo) -> Fraction:
        rate = m.frame_rate
        return Fraction(m.tc_frames) / rate if rate else Fraction(0)

    def asset(self, m: MediaInfo) -> str:
        if m.path in self.assets:
            return self.assets[m.path]
        aid = f"r{len(self.assets) + 1}"
        self.assets[m.path] = aid
        attrs = [f'id="{aid}"', f"name={quoteattr(Path(m.path).stem)}", f'start="{rt(self.asset_start(m), m.frame_rate, self.tl.fps)}"']
        if m.kind == "video":
            rate = m.frame_rate
            attrs.append(f'duration="{rt(Fraction(m.frames) / rate, rate)}"')
            attrs.append('hasVideo="1" videoSources="1"')
            attrs.append(f'format="{self._format(m.width, m.height, 1 / rate)}"')
        elif m.kind == "image":
            attrs.append('duration="0s" hasVideo="1" videoSources="1"')
            attrs.append(f'format="{self._format(m.width, m.height, None)}"')
        else:  # audio: duration rounded down to whole timeline frames
            frames = int(Fraction(m.duration).limit_denominator(1_000_000) * self.tl.fps)
            attrs.append(f'duration="{rt(Fraction(frames) / self.tl.fps, self.tl.fps)}"')
        if m.audio:
            a = m.audio[0]
            attrs.append(
                f'hasAudio="1" audioSources="{len(m.audio)}" audioChannels="{a.channels or 2}" audioRate="{a.sample_rate or 48000}"'
            )
        self.asset_xml.append(
            f"    <asset {' '.join(attrs)}>\n"
            f"      <media-rep kind=\"original-media\" src={quoteattr(file_url(m.path))}/>\n"
            f"    </asset>"
        )
        return aid

    # ---------------------------------------------------------- clips

    def local_start(self, c: Clip) -> Fraction:
        """Clip start in its asset's time base (timecode + source in-point)."""
        if c.media.kind == "image":
            return Fraction(0)
        rate = c.media.frame_rate or self.tl.fps
        return self.asset_start(c.media) + Fraction(c.src_in) / rate

    def adjust_xml(self, c: Clip, ind: str) -> list[str]:
        out = []
        if c.scale is not None:
            out.append(f'{ind}<adjust-transform position="0 0" anchor="0 0" scale="{c.scale:g} {c.scale:g}"/>')
        elif c.scale_keys:
            start = self.local_start(c)
            keys = "\n".join(
                f'{ind}      <keyframe time="{rt(start + Fraction(off) / self.tl.fps, c.media.frame_rate, self.tl.fps)}" value="{s:g} {s:g}"/>'
                for off, s in c.scale_keys
            )
            out.append(
                f'{ind}<adjust-transform position="0 0" anchor="0 0" scale="1 1">\n'
                f'{ind}  <param name="scale">\n{ind}    <keyframeAnimation>\n{keys}\n'
                f"{ind}    </keyframeAnimation>\n{ind}  </param>\n{ind}</adjust-transform>"
            )
        if c.volume_keys:  # keyframed level (music ducking, fades)
            start = self.local_start(c)
            keys = "\n".join(
                f'{ind}      <keyframe time="{rt(start + Fraction(off) / self.tl.fps, c.media.frame_rate, self.tl.fps)}" value="{db:g}dB"/>'
                for off, db in c.volume_keys
            )
            out.append(
                f'{ind}<adjust-volume amount="{c.volume_keys[0][1]:g}dB">\n'
                f'{ind}  <param name="amount">\n{ind}    <keyframeAnimation>\n{keys}\n'
                f"{ind}    </keyframeAnimation>\n{ind}  </param>\n{ind}</adjust-volume>"
            )
        elif c.volume_db is not None:
            out.append(f'{ind}<adjust-volume amount="{c.volume_db:g}dB"/>')
        return out

    def clip_xml(
        self, c: Clip, ind: str, offset: Fraction, lane: int | None, children: list[str],
        offset_rate: Fraction | None = None,
    ) -> str:
        attrs = [f'ref="{self.asset(c.media)}"']
        if lane is not None:
            attrs.append(f'lane="{lane}"')
        attrs += [
            f"name={quoteattr(c.name or Path(c.media.path).stem)}",
            f'offset="{rt(offset, offset_rate, self.tl.fps)}"',
            f'start="{rt(self.local_start(c), c.media.frame_rate, self.tl.fps)}"',
            f'duration="{rt(Fraction(c.duration) / self.tl.fps, self.tl.fps)}"',
        ]
        if lane is None:
            attrs.append('tcFormat="NDF"')
        if c.role:
            attrs.append(f"audioRole={quoteattr(c.role)}")
        inner = self.adjust_xml(c, ind + "  ") + children
        head = f"{ind}<asset-clip {' '.join(attrs)}"
        return head + (">\n" + "\n".join(inner) + f"\n{ind}</asset-clip>" if inner else "/>")


def export(tl: Timeline) -> str:
    """Timeline -> FCPXML 1.10 document text."""
    errors = tl.validate()
    if errors:
        raise ExportError("timeline is not valid:\n  " + "\n  ".join(errors))
    if tl.duration <= 0:
        raise ExportError("timeline is empty")
    b = _Builder(tl)
    fps = tl.fps

    # Spine: V1 clips with gaps filled, covering the whole timeline.
    spine: list[tuple[int, int, Fraction, Clip | None]] = []  # rec_in, duration, local start, clip
    pos = 0
    for c in tl.track("V1"):
        if c.rec_in > pos:
            spine.append((pos, c.rec_in - pos, GAP_START, None))
        spine.append((c.rec_in, c.duration, b.local_start(c), c))
        pos = c.rec_out
    if pos < tl.duration:
        spine.append((pos, tl.duration - pos, GAP_START, None))

    children: list[list[str]] = [[] for _ in spine]
    ind = " " * 14
    for track in tl.tracks:
        if track == "V1":
            continue
        for c in tl.track(track):
            i = next(i for i, (r, d, _, _) in enumerate(spine) if r <= c.rec_in < r + d)
            r, _, start, parent = spine[i]
            offset = start + Fraction(c.rec_in - r) / fps  # in the parent's local time
            parent_rate = parent.media.frame_rate if parent else fps
            children[i].append(b.clip_xml(c, ind, offset, lane_of(track), [], parent_rate))

    for frame, note in sorted(tl.markers):
        i = next(i for i, (r, d, _, _) in enumerate(spine) if r <= frame < r + d)
        r, _, start, parent = spine[i]
        at = start + Fraction(frame - r) / fps
        parent_rate = parent.media.frame_rate if parent else fps
        children[i].append(
            f'{ind}<marker start="{rt(at, parent_rate, fps)}" duration="{rt(1 / fps, fps)}" value={quoteattr(note)}/>'
        )

    items = []
    for (r, d, start, c), kids in zip(spine, children):
        if c is None:
            head = f'            <gap name="Gap" offset="{rt(Fraction(r) / fps, fps)}" start="{rt(start, fps)}" duration="{rt(Fraction(d) / fps, fps)}"'
            items.append(head + (">\n" + "\n".join(kids) + "\n            </gap>" if kids else "/>"))
        else:
            items.append(b.clip_xml(c, " " * 12, Fraction(r) / fps, None, kids))

    resources = "\n".join(b.format_xml + b.asset_xml)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE fcpxml>
<fcpxml version="1.10">
  <resources>
{resources}
  </resources>
  <library>
    <event name={quoteattr(tl.name)}>
      <project name={quoteattr(tl.name)}>
        <sequence format="{b.seq_format}" duration="{rt(Fraction(tl.duration) / fps, fps)}" tcStart="0s" tcFormat="NDF" audioLayout="stereo" audioRate="48k">
          <spine>
{chr(10).join(items)}
          </spine>
        </sequence>
      </project>
    </event>
  </library>
</fcpxml>
"""
