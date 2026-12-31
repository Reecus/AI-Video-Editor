"""FCPXML 1.10 exporter for free DaVinci Resolve (File > Import > Timeline).

Structure verified in milestone 0 (docs/resolve_notes.md):
  - V1 clips are <asset-clip> elements on the <spine>; their audio follows them (A1).
  - Upper tracks are connected clips (lane=1, 2..) anchored to the spine
    item under them; their offset is in that parent's local (source) time.
  - Extra audio tracks are connected clips with negative lanes.
  - Zooms: <adjust-transform scale>, fixed or keyframed, times the clip's reframing
    scale (frame_scale); reframing offset as <adjust-transform position>. Volume: <adjust-volume>, fixed or
    keyframed (music ducking; keyframes still to be confirmed in Resolve, resolve_notes §13).
  - Titles (Timeline.titles) are connected <title> elements (Basic Title) on their lane.
  - Markers (Timeline.markers) are <marker> elements on the spine item under them.
  - Media is referenced by file:// URL, so the timeline points at the
    original footage wherever it is.

Embedded source timecode: an asset's `start` is the file's start timecode
and clip `start` values are in that time base (FCPXML convention).
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from vedit.probe import MediaInfo
from vedit.timeline import Clip, Timeline

COLOR_SPACE = "1-1-1 (Rec. 709)"
# Final Cut's Basic Title; free Resolve imports it as an editable text clip (milestone 0, resolve_notes §4).
BASIC_TITLE = ".../Titles.localized/Bumper:Opener.localized/Basic Title.localized/Basic Title.moti"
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


# FCPXML position unit, in timeline pixels: assumed 1% of the frame height (FCP convention).
# To be confirmed in Resolve with output/resolve_tests/reframe_test.fcpxml (resolve_notes §15).
POSITION_UNIT_OF_HEIGHT = 0.01


def position_attr(px: tuple[float, float], height: int) -> str:
    """Timeline-pixel offset -> FCPXML position value."""
    unit = height * POSITION_UNIT_OF_HEIGHT
    return f"{_g(px[0] / unit)} {_g(px[1] / unit)}"


def _g(x: float) -> str:
    return f"{round(x, 4):g}"


def lane_of(track: str, below: int = 0) -> int:
    """FCPXML lane: V2.. above the spine (1, 2..), V0 just below it (-1), audio A2.. under that."""
    n = int(track[1:])
    if track == "V0":
        return -1
    return n - 1 if track[0] == "V" else -(n - 1) - below


class _Builder:
    def __init__(self, tl: Timeline):
        self.tl = tl
        self.formats: dict[tuple, str] = {}
        self.format_xml: list[str] = []
        self.assets: dict[str, str] = {}
        self.asset_xml: list[str] = []
        self.effects: dict[str, str] = {}  # effect uid -> resource id
        self.effect_xml: list[str] = []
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

    def effect(self, uid: str, name: str) -> str:
        if uid not in self.effects:
            eid = f"fx{len(self.effects) + 1}"
            self.effects[uid] = eid
            self.effect_xml.append(f"    <effect id=\"{eid}\" name={quoteattr(name)} uid={quoteattr(uid)}/>")
        return self.effects[uid]

    def filters_xml(self, c: Clip, ind: str) -> list[str]:
        out = []
        for uid, name, params in c.filters:  # params: (name, value) or (name, key, value)
            ps = "".join(
                f"\n{ind}  <param name={quoteattr(p[0])}"
                + (f" key={quoteattr(p[1])}" if len(p) == 3 else "")
                + f" value={quoteattr(p[-1])}/>"
                for p in params
            )
            head = f"{ind}<filter-video ref=\"{self.effect(uid, name)}\" name={quoteattr(name)}"
            out.append(head + (f">{ps}\n{ind}</filter-video>" if ps else "/>"))
        return out

    def title_xml(self, t, ind: str, offset: Fraction, lane: int, offset_rate: Fraction | None) -> str:
        ref = self.effect(BASIC_TITLE, "Basic Title")
        self.n_styles = getattr(self, "n_styles", 0) + 1
        ts = f"ts{self.n_styles}"
        lines = [
            f'{ind}<title ref="{ref}" lane="{lane}" name={quoteattr(t.name or t.text)} '
            f'offset="{rt(offset, offset_rate, self.tl.fps)}" start="0s" '
            f'duration="{rt(Fraction(t.duration) / self.tl.fps, self.tl.fps)}">',
            f'{ind}  <text>',
            f'{ind}    <text-style ref="{ts}">{escape(t.text).replace(chr(10), "&#10;")}</text-style>',
            f'{ind}  </text>',
            f'{ind}  <text-style-def id="{ts}">',
            f'{ind}    <text-style font={quoteattr(t.font)} fontSize="{_g(t.size)}" fontFace={quoteattr(t.face)} '
            f'fontColor={quoteattr(t.color)} alignment="center"'
            + (' shadowColor="0 0 0 0.6" shadowOffset="10 315" shadowBlurRadius="16"' if t.shadow else "") + "/>",
            f'{ind}  </text-style-def>',
            *([f'{ind}  <adjust-transform position="0 {_g(round(-100 * t.y, 2))}"/>'] if t.y else []),
            f'{ind}</title>',
        ]
        return chr(10).join(lines)

    # ---------------------------------------------------------- clips

    def local_start(self, c: Clip) -> Fraction:
        """Clip start in its asset's time base (timecode + source in-point)."""
        if c.media.kind == "image":
            return Fraction(0)
        rate = c.media.frame_rate or self.tl.fps
        if self.retimed(c):  # local time of a sped-up clip: see timemap_xml
            return self.asset_start(c.media) + Fraction(c.src_in) / rate / self.exact_speed(c)
        return self.asset_start(c.media) + Fraction(c.src_in) / rate

    @staticmethod
    def retimed(c: Clip) -> bool:
        return c.speed != 1.0 and c.media.kind == "video"

    def exact_speed(self, c: Clip) -> Fraction:
        """Source seconds per timeline second, exactly (source frames / timeline frames)."""
        rate = c.media.frame_rate or self.tl.fps
        return Fraction(c.src_frames(self.tl.fps), c.duration) * self.tl.fps / rate

    def adjust_xml(self, c: Clip, ind: str) -> list[str]:
        out = []
        base = c.frame_scale or 1.0
        pos = position_attr(c.position, self.tl.height)
        if c.scale_keys or c.position_keys:
            start = self.local_start(c)

            def at(off: int) -> str:
                return rt(start + Fraction(off) / self.tl.fps, c.media.frame_rate, self.tl.fps)

            params = []
            if c.scale_keys:
                keys = "\n".join(f'{ind}      <keyframe time="{at(off)}" value="{_g(s * base)} {_g(s * base)}"/>'
                                 for off, s in c.scale_keys)
                params.append(f'{ind}  <param name="scale">\n{ind}    <keyframeAnimation>\n{keys}\n'
                              f"{ind}    </keyframeAnimation>\n{ind}  </param>\n")
                s0 = base
            else:
                s0 = (c.scale or 1.0) * base
            if c.position_keys:  # keyframed offset (the drop-in's falling cutout); same unit as `position`
                pos = position_attr(c.position_keys[0][1], self.tl.height)
                keys = "\n".join(f'{ind}      <keyframe time="{at(off)}" value="{position_attr(xy, self.tl.height)}"/>'
                                 for off, xy in c.position_keys)
                params.append(f'{ind}  <param name="position">\n{ind}    <keyframeAnimation>\n{keys}\n'
                              f"{ind}    </keyframeAnimation>\n{ind}  </param>\n")
            out.append(f'{ind}<adjust-transform position="{pos}" anchor="0 0" scale="{_g(s0)} {_g(s0)}">\n'
                       + "".join(params) + f"{ind}</adjust-transform>")
        elif c.scale is not None or c.frame_scale is not None or c.position != (0.0, 0.0):
            s = (c.scale or 1.0) * base
            out.append(f'{ind}<adjust-transform position="{pos}" anchor="0 0" scale="{_g(s)} {_g(s)}"/>')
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

    def timemap_xml(self, c: Clip, ind: str) -> list[str]:
        """Constant speed change (Clip.speed), anchored at the media's start A (resolve_notes §19).

        Local time A maps to media A, and local time runs `speed` times slower than the media, so
        the clip's local start is A + in/speed and its end maps to A + in + source length. Resolve
        computes the in-point as (start - first timept time) x speed: anchoring the map at the clip's
        own start (dia94 v001) made every sped-up clip play from the media's first frame.
        """
        if not self.retimed(c):
            return []
        rate = c.media.frame_rate or self.tl.fps
        a = self.asset_start(c.media)
        m = a
        t_end = self.local_start(c) + Fraction(c.duration) / self.tl.fps
        v_end = a + Fraction(c.src_in + c.src_frames(self.tl.fps)) / rate
        pt = lambda t, v: (f'{ind}  <timept time="{rt(t, rate, self.tl.fps)}" value="{rt(v, rate, self.tl.fps)}" '  # noqa: E731
                           f'interp="linear"/>')
        return [f"{ind}<timeMap>", pt(m, m), pt(t_end, v_end), f"{ind}</timeMap>"]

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
        if c.video_only and c.media.audio:
            attrs.append('srcEnable="video"')  # its sound is muted as well, in case this is ignored
        inner = self.timemap_xml(c, ind + "  ") + self.adjust_xml(c, ind + "  ") + children + self.filters_xml(c, ind + "  ")  # DTD order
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
    below = 1 if tl.track("V0") else 0
    for track in tl.tracks:
        if track == "V1":
            continue
        for c in tl.track(track):
            i = next(i for i, (r, d, _, _) in enumerate(spine) if r <= c.rec_in < r + d)
            r, _, start, parent = spine[i]
            offset = start + Fraction(c.rec_in - r) / fps  # in the parent's local time
            parent_rate = parent.media.frame_rate if parent else fps
            children[i].append(b.clip_xml(c, ind, offset, lane_of(track, below), [], parent_rate))

    for t in sorted(tl.titles, key=lambda t: t.rec_in):
        i = next(i for i, (r, d, _, _) in enumerate(spine) if r <= t.rec_in < r + d)
        r, _, start, parent = spine[i]
        offset = start + Fraction(t.rec_in - r) / fps
        parent_rate = parent.media.frame_rate if parent else fps
        children[i].append(b.title_xml(t, ind, offset, lane_of(t.track, below), parent_rate))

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

    resources = "\n".join(b.format_xml + b.asset_xml + b.effect_xml)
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
