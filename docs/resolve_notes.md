# Resolve import notes (milestone 0)

What free DaVinci Resolve accepts through *File → Import → Timeline*.
Later milestones choose the exporter format, zoom method and caption
method from these results.

- **Resolve version:** 21.1 free (build 21.1.10010, from the Windows uninstall registry; confirm in *Help → About*)
- **Date tested:** 2026-11-29
- **Test files:** `output/resolve_tests/` (generated, git-ignored)

## 1. Prepare

```powershell
python scripts/make_test_media.py      # synthetic clips -> tests/media/
python scripts/make_resolve_tests.py   # FCPXML/OTIO/SRT -> output/resolve_tests/
```

Every test clip shows its **name, source timecode and source frame number**
burned in, so you can check cut accuracy by looking at the viewer.

## 2. Expected timeline

1080×1920, 30 fps, 16 s (480 frames). Times are on the timeline (record side).

| Time      | V1                                      | V2              | V3                        | Audio |
|-----------|-----------------------------------------|-----------------|---------------------------|-------|
| 0–4 s     | CLIP A, src 00:00:02 (frame 60), plain  | LOGO 1–5 s      |                           | A1: clip tone · A2: music −12 dB, 0–16 s |
| 4–8 s     | CLIP A, src 00:00:20 (frame 600), **115 %** |             | ProRes overlay 6–11 s     | |
| 8–12 s    | CLIP A, src 00:00:32 (frame 960), **100 → 130 % animated** |  |                       | |
| 12–16 s   | CLIP B (landscape), src 00:00:06 (frame 180) | B-ROLL 13.3–16 s | PNG overlay 11–15 s   | |

Subtitles (`subtitles_es.srt`): one Spanish cue per cut (accents, ñ, ¿, →).

## 3. Import steps (one new, empty project per file)

1. **FCPXML core:** *File → Import → Timeline…* → `test_core.fcpxml`.
   In the import dialog, write down which options exist and keep these on:
   *Automatically set project settings*, *Automatically import source clips into media pool*,
   *Use sizing information*. Turn off *Use color information*.
2. **FCPXML extras:** same, with `test_extras.fcpxml`.
3. **OTIO:** *File → Import → Timeline…* → `test_core.otio`. If media comes in
   offline, try `test_core_paths.otio` (plain Windows paths instead of `file:///` URLs).
4. **SRT:** with the core timeline open, *File → Import → Subtitle…* → `subtitles_es.srt`
   (or import it into the Media Pool and drag it onto the timeline). Check that cue 1
   starts at 0.2 s. If the timeline starts at 01:00:00:00, check whether the cues are
   placed relative to the timeline start.

## 3b. Import dialogs as observed (Resolve 21.1)

**Load XML… (FCPXML)**: these options are available:
- *Import timeline* (picks a timeline from the file; ours shows `vedit_test_core`)
- *Timeline name*
- *Timeline start timecode*: defaults to **01:00:00:00**
- *Automatically set project settings* ✔
- *Automatically import source clips into media pool* ✔
- *Ignore file extensions when matching*
- *Use sizing information* ✔
- *Use color information* ✘
- *Import multi-channel audio tracks as linked groups*
- *Set timeline resolution to*: 1080 × 1920, read from the file
- *Mixed frame rate format*: Final Cut Pro X

These are greyed out:
- *Link to source camera files*
- *Import log messages as markers*
- *Timeline frame rate*: 30, read from the file
- the drop-frame, interlace and EDL options

**Load OTIO**: the same dialog, but more is greyed out:
- *Import timeline*
- *Timeline start timecode* (00:00:00:00)
- *Use sizing information*
- *Use color information*
- *Mixed frame rate format*

The resolution has to be typed in by hand. Because *Use sizing information* is greyed out, OTIO cannot carry zooms or transforms into Resolve at all.

## 4. Results: FCPXML core (`test_core.fcpxml`)

> Overall result reported by the user: imports fine and the tests look good.
> The rows below were not filled in one by one. Confirmed individually:
> #6 (Zoom 1.15), #7 (keyframes 1.0 → 1.3), #14 and #15 (both overlays have
> transparent backgrounds), and the SRT import (timing and characters). The
> extras Basic Title also imports well.
>
> **Milestone 0 closed 2026-11-29.**

| # | Check                                                                 | Result (✅/⚠️/❌) | Notes |
|---|-----------------------------------------------------------------------|-------------------|-------|
| 1 | Imports without error; timeline is 1080×1920 @ 30 fps                 |                   |       |
| 2 | Media links online (no relink needed)                                 |                   |       |
| 3 | Cut 1 first frame shows CLIP A **frame 60**; cut 2 **600**; cut 3 **960**; cut 4 CLIP B **180** |  |  |
| 4 | Cuts land exactly at 0 / 4 / 8 / 12 s (frames 0/120/240/360)          |                   |       |
| 5 | Can extend a cut by dragging its edge (handles from original media)   |                   |       |
| 6 | Cut 2 fixed punch-in: Inspector → Zoom = 1.15                         |                   |       |
| 7 | Cut 3 keyframed zoom: keyframes present, animates 1.0 → 1.3           |                   |       |
| 8 | Cut 4 landscape clip: how it's conformed (fit / fill / crop)          |                   |       |
| 9 | Dialogue audio on A1, follows the cuts                                |                   |       |
| 10| Music on its own track, starts at 0, lasts 16 s                       |                   |       |
| 11| Music volume −12 dB survived                                          |                   |       |
| 12| LOGO PNG on V2 at 1–5 s, transparent background                       |                   |       |
| 13| B-roll on V2 at 13.3–16 s, starts at B-ROLL frame 30                  |                   |       |
| 14| ProRes 4444 overlay on V3 at 6–11 s, **alpha transparent**            |                   |       |
| 15| PNG-in-MOV overlay on V3 at 11–15 s, **alpha transparent**            |                   |       |
| 16| Track order / names as expected (V1–V3, A1–A2)                        |                   |       |

## 5. Results: FCPXML extras (`test_extras.fcpxml`)

| # | Check                                                    | Result | Notes |
|---|----------------------------------------------------------|--------|-------|
| 1 | Imports at all (if not: which element broke it?)         |        |       |
| 2 | Basic Title → becomes editable Text/Text+? Text kept?    |        |       |
| 3 | FCPXML `<caption>` (SRT role) → subtitle track?          |        |       |
| 4 | `<video>` still element (LOGO at 5–9 s)                  |        |       |
| 5 | Cross dissolve at 8 s (1 s long)                         |        |       |
| 6 | Clip 2: position offset, scale 1.2, rotation 5°          |        |       |
| 7 | Clip 2: opacity 50 %                                     |        |       |

## 6. Results: OTIO (`test_core.otio` / `test_core_paths.otio`)

| # | Check                                                    | Result | Notes |
|---|----------------------------------------------------------|--------|-------|
| 1 | Imports; which path style links media (URL / plain path) |        |       |
| 2 | Timeline resolution (OTIO has no standard field: expect it to be wrong) | |  |
| 3 | Cuts and source frames correct (same as FCPXML #3–4)     |        |       |
| 4 | V2/V3 items, gaps respected                              |        |       |
| 5 | A1 + A2 audio present                                    |        |       |
| 6 | Zoom: expected **lost** (no OTIO transform schema)       |        |       |
| 7 | Volume: expected **lost**                                |        |       |
| 8 | PNG still: duration correct?                            |        |       |

## 7. Results: SRT

| # | Check                                                    | Result | Notes |
|---|----------------------------------------------------------|--------|-------|
| 1 | Imports onto a subtitle track, text editable             |        |       |
| 2 | Timing matches cuts (cue n inside cut n)                 |        |       |
| 3 | UTF-8 characters correct (¿ ñ á é →)                     |        |       |

## 8. Decisions (fill in after testing)

- **Primary timeline format:** **FCPXML 1.10** (decided 2026-11-29). OTIO is
  not used for the timeline: its import dialog disables sizing information,
  so zooms and transforms would be lost.
- **Punch-in zoom method:** FCPXML `adjust-transform` scale. Confirmed: cut 2 shows Zoom 1.15.
- **Animated zoom method:** FCPXML `adjust-transform` keyframes. Confirmed: cut 3 animates 1.0 → 1.3.
- **Styled caption layer codec:** ProRes 4444 is the default (standard in
  Resolve, smaller files). PNG-MOV is the fallback. Both overlays came in
  with transparent backgrounds.
- **Plain subtitles:** a separate SRT file imported into Resolve. Confirmed:
  the cue timing and UTF-8 characters are correct. The FCPXML Basic Title in
  `test_extras.fcpxml` also imports well, so it can be used for on-screen
  titles.
- **Resolve quirks to handle in the exporter:**
  - Resolve sets the timeline start to 01:00:00:00 unless the user changes it.
    Anything placed in absolute timecode, such as SRT cues and markers, has to
    take that start into account.
  - The import should use *Use sizing information* on and *Use color information* off.

## 9. Milestone 1: silence-cut timeline

Generate, then import with the same dialog settings as §3b:

```powershell
python -m vedit silence tests/media/clip_A_portrait.mp4 tests/media/clip_B_landscape.mp4 --format portrait --name m1_silence_test
# -> output/m1_silence_test/m1_silence_test_silence_v001.fcpxml
```

Expected: 1080×1920 @ 30 fps, 76.5 s (2295 frames), 18 clips on V1
(10 from CLIP A, 8 from CLIP B), audio on A1. The tone is on 4 s / off 2 s,
so every cut should land about 0.15 s after a tone ends and the next clip
should start about 0.15 s before the next tone. No beeps cut off.

> **Tested 2026-11-30 with real footage** (`output/dia93/dia93_silence_v001.fcpxml`):
> two DJI clips, 4K 10-bit HEVC, 29.97 fps, drop-frame timecode
> (05:26:59;16), in `E:/Proyectos/Ejercicio/Dias 91 a 120/Dia 93` (path
> outside the project, with spaces). User result: imports and looks right
> ("looks great"). The rows were not checked one by one; rows 1–6 are
> covered by that overall result. The synthetic `m1_silence_test` timeline
> was not imported. **Milestone 1 closed 2026-11-30.**

| # | Check                                                                 | Result | Notes |
|---|-----------------------------------------------------------------------|--------|-------|
| 1 | Imports; correct resolution and fps; media online                     | ✅ (overall) | dia93, 1920×1080 @ 29.97 |
| 2 | Cuts start on the right source frames                                 | ✅ (overall) |       |
| 3 | No long silences left; no speech cut off                              | ✅ (overall) |       |
| 4 | Clip edges can be extended (handles from the original file)           | ✅ (overall) |       |
| 5 | Path **outside the project with spaces**: media online                | ✅     | `Dias 91 a 120/Dia 93`; accents not tested |
| 6 | Camera file **with embedded timecode**: cuts land on the right frames | ✅     | DJI, 29.97 drop-frame TC |
| 7 | Phone **portrait** footage (rotation metadata): shows upright, fills the frame | not tested | needs a phone clip |
| 8 | 29.97 fps footage: no drift at the end of a **long** take             | not tested | dia93 takes are < 1 min |

How the exporter handles real footage (confirmed by rows 5–6): the asset
`start` is the file's start timecode (FCPXML convention; drop-frame TC is
converted to a frame count), file URLs are percent-encoded, and formats use
the display size after rotation. Any fix for rows 7–8 goes in
`exporters/fcpxml.py` only.

Known gap, not a Resolve issue: a short noise between two pauses (breath,
click) can survive as a tiny clip (dia93: 0.43 s at 2.0 s in clip 0056).
Possible fix later: merge silences separated by less than ~0.2 s of sound,
or raise `min_clip`.

## 10. Milestone 2: edit copies

```powershell
python -m vedit copies "<footage folder>" --profile proxy        # asks before encoding
python -m vedit silence "<footage folder>" --name m2 --link copies
```

> **Tested 2026-11-30 with the dia93 clips:** proxies made with
> `vedit copies ... --profile proxy` (2 files, 349 MB, 17 s, 3.6× realtime
> for 4K HEVC). The dia93 timeline (originals) was imported and the proxies
> attached with *Relink Proxy Media*. User result: "looks good".
> **Milestone 2 closed 2026-11-30.**

| # | Check                                                                 | Result | Notes |
|---|-----------------------------------------------------------------------|--------|-------|
| 1 | Timeline linked to copies (`--link copies`) imports, media online, plays smoothly | not tested | fallback; `output/dia93_on_proxies/` exists |
| 2 | Same cuts as the original-linked timeline                             | not tested | (only relevant to row 1) |
| 3 | Proxy copy of 4K footage on a 1080p timeline: framed the same as the original | not tested | (only relevant to row 1) |
| 4 | Originals timeline + Media Pool right-click → *Proxy Media → Relink Proxy Media…*, folder `cache/edit_copies/proxy`: Resolve matches the proxies | ✅ | Resolve 21.1 has no plain "Link Proxy Media" entry |
| 5 | With proxies linked: playback works                                   | ✅ (overall) |  |
| 6 | Render (Deliver) uses the originals when proxies are linked           | not tested | Resolve's default; check on the first real export |

**Decision:** the standard workflow is *timeline on the originals + proxies
attached with Relink Proxy Media*. Linking the timeline to copies
(`--link copies`) stays as the fallback.

## 11. Milestone 3: subtitles + caption layer

```powershell
python -m vedit subtitles "E:/Proyectos/Ejercicio/Dias 91 a 120/Dia 93" --name dia93 --language es --dry-run
python -m vedit subtitles "E:/Proyectos/Ejercicio/Dias 91 a 120/Dia 93" --name dia93 --language es   # asks before rendering
# -> output/dia93/dia93_subs_v001.fcpxml / .srt / _captions.mov / .json
```

Import: *File → Import → Timeline…* the `.fcpxml` (same settings as §3b),
then *File → Import → Subtitle…* the `.srt` (or drag it from the Media Pool
onto the timeline).

**Placing the SRT (2026-11-30, user report):** dragging the subtitle clip onto
the timeline seems to put the *first cue* at the drop point (the empty time
before it is not kept). The milestone-0 SRT started at 0.2 s, so this was not
noticed then. vedit now prints the drop timecode (e.g. `01:00:08:17`), stores
it in the report (`srt_drop_at`), and puts a marker "SRT: drop subtitles here"
on the timeline at that frame: drag the subtitle clip so its start snaps to it.

| # | Check                                                                 | Result | Notes |
|---|-----------------------------------------------------------------------|--------|-------|
| 1 | Caption layer on V2 from the first frame, whole timeline, transparent |        |       |
| 2 | Highlighted word changes in sync with speech, also after jump cuts    |        |       |
| 3 | SRT on a subtitle track, cues in sync with the cut (not the raw take) |        | timeline starts at 01:00:00:00 |
| 4 | Accents / ñ / ¿ correct in both                                       |        |       |
| 5 | Caption text size and position look right (landscape and portrait)  |        | try `--format portrait` |
| 7 | FCPXML marker "SRT: drop subtitles here" imported at the first cue    | ✘?     | 2026-12-08: `<marker>` inside an asset-clip did not show in Resolve 21.1 (dia95 set check). EDL "Timeline Markers from EDL" is the fallback (scripts/set_check_timeline.py); not yet confirmed |
| 8 | SRT dropped at that marker: all cues in sync                          |        |       |
| 6 | Report's dropped words: really cut speech? (dia93: "19" at 0:12.6 of 0056) |   |       |

## 12. Milestone 4: zooms

```powershell
python -m vedit zooms "E:/Proyectos/Ejercicio/Dias 91 a 120/Dia 93" --name dia93 --language es --zooms punchy
python -m vedit zooms "E:/Proyectos/Ejercicio/Dias 91 a 120/Dia 93" --name dia93 --language es --zooms subtle
# -> output/dia93/dia93_zooms_v001.fcpxml (punchy) / _v002.fcpxml (subtle) + .json (every zoom and its reason)
```

Import with the §3b settings (*Use sizing information* **on**: the zooms are
sizing). Times below are on the timeline from its start (01:00:00:00 in Resolve).

v001 (punchy): slow push 1.0 → 1.08 on clip 1 (0:00–0:08.5), punch-ins 1.15 at
0:08.48, 0:20.15, 0:47.81, 0:50.75; emphasis cuts 1.3 at 0:25.06 'fueron',
0:30.26 'pude', 0:43.08 'tengo', 0:49.05 '100' (clips named `..._z`, then `..._r` back to 1.0).
v002 (subtle): keyframed emphasis 1.0 → 1.08 → 1.0 at 0:26.39 'pude' and 0:49.05 '100'.

> **Tested 2026-12-01:** both timelines imported; user result: "I really liked
> it!" Rows not checked one by one. **Milestone 4 closed 2026-12-01.**

| # | Check                                                                 | Result | Notes |
|---|-----------------------------------------------------------------------|--------|-------|
| 1 | Imports; 18 clips on V1 (v001), no gaps, audio continuous over the `_z`/`_r` splits | ✅ (overall) |  |
| 2 | Punch-in clips: Inspector → Zoom 1.15, centred                        |        |       |
| 3 | Emphasis `_z` clips: Zoom 1.3, the zoom lands on the word (not late, not early) |  |  |
| 4 | Slow push / subtle emphasis: keyframes present, animates smoothly (no ease surprises) |  |  |
| 5 | 4K source on the 1080p timeline: zoomed shots stay sharp              |        |       |
| 6 | Taste: amount and rhythm of zooms OK for `punchy` / `subtle`?         | ✅     | "I really liked it" |

## 13. Milestone 5: music, cuts on beats, ducking

```powershell
python scripts/make_test_media.py   # adds tests/media/music_100bpm_long.wav (75 s, 100 BPM, accent every 4 beats)
python -m vedit music "E:/Proyectos/Ejercicio/Dias 91 a 120/Dia 93" --name dia93 --language es --music tests/media/music_100bpm_long.wav --zooms subtle
# -> output/dia93/dia93_music_v001.fcpxml + .json (beat moves, music placement)
```

Import with the §3b settings. The test track is a kick every 0.6 s with a
high click on every 4th beat, so cuts on beats are easy to hear and see in
the A2 waveform.

Expected: music on A2 from 0:00 to the end (52.6 s), -8 dB at the start
(no speech until 8.4 s), -18 dB under speech, back up in the long pauses
(16.5–21.8 s, 25.4–27.3 s, 40.1–42.0 s, 46.7–49.4 s), fade out over the last
1.5 s. Cuts on a beat (timeline time): 8.41, 18.59, 20.99, 26.39, 42.01,
47.98, 49.18, 50.98 s. Not moved: 20.09, 20.52 (breath clips), 45.15.

| # | Check                                                                 | Result | Notes |
|---|-----------------------------------------------------------------------|--------|-------|
| 1 | Imports; music on its own audio track (A2), media online              |        |       |
| 2 | **Volume keyframes** on the music clip survive (Inspector / clip volume curve shows ramps) |  | unknown so far: if lost, the level is the first key (-8 dB) |
| 3 | Ducking sounds right: music down under speech, up in the pauses, no pumping |  |  |
| 4 | Fade out at the end                                                   |        |       |
| 5 | Cuts land on kicks (scrub: cut frame = start of a kick in the A2 waveform) |    |       |
| 6 | Moved cuts: no speech clipped at the end of a clip, no odd extra pause |       | moves are -2..+6 frames |
| 7 | Zooms and the rest still right after the ripple                       |        |       |

If row 2 fails: fallback is a fixed level (`music: {ducking: false}`) or
splitting the music clip per level; decide after the test.

## 14. Milestone 6: timeline from an LLM plan

```powershell
python -m vedit digest jobs/dia93.yaml                         # edit_plans/dia93/dia93_digest_<hash>.md
python -m vedit plan edit_plans/dia93/dia93_plan_v007.json     # review table
python -m vedit build edit_plans/dia93/dia93_plan_v007.json    # -> output/dia93/dia93_edit_v003.fcpxml + .srt
```

Import `output/dia93/dia93_edit_v003.fcpxml` with the §3b settings, then the
`.srt` (drop at the SRT marker, 01:00:00:24). The plan re-orders the two
takes: take 2 (DJI_0056) opens, take 1 (DJI_0055) is in the middle, take 2
closes. The b-roll is the synthetic SMPTE-bars clip (landscape) and the logo.

Expected order (V1): S010 "Ya terminé mis 20 minutos..." (0:00), S011
"...fueron 19 minutos con 29 segundos" (punch 1.08, "19" now audible), S003-S004
"En el hotel de Japón / Y no se puede grabar" (one clip), S006, S016, S017
(slow push), S018 "Un 100% mejor cada día" (starts with "Un"), S019 sign-off.
24.4 s in total. B01 bars on V2 from ~9.0 s for 2.5 s; logo on V2 over the
sign-off.

| # | Check                                                                 | Result | Notes |
|---|-----------------------------------------------------------------------|--------|-------|
| 1 | Imports; clips in the plan's order, both takes online                 |        |       |
| 2 | Clip names show the segment IDs (`S010`, `S003-S004`...)               |        |       |
| 3 | B-roll on V2 **fills** the portrait frame (scale 3.16: bars cropped left/right, no black bars) |  | Resolve fit-to-frame + scale; if wrong, fill math in plan.fill_scale |
| 4 | Logo on V2 over the sign-off, whole (fit), transparent background     |        |       |
| 5 | Story: no half words at the cuts; "19" and "Un" audible; nothing from cut lines leaks in |  |  |
| 6 | Plan zooms: S011 punch-in, S017 slow push                              |        |       |
| 7 | Music, beat sync, subtitles as in §11-§13                              |        |       |
| 8 | Taste: is the plan a useful first cut for the story?                  |        |       |

Not covered by the test media: b-roll with its own sound (muted at -96 dB
on the clip).

## 15. Reframing: landscape footage on a portrait timeline

> **Tested 2026-12-01 (calibration).** Labels under the red line: 930, 720,
> 1140, 780. So: 1 position unit = 1% of the frame height (20 units moved
> the picture 210 ruler px; predicted 216), and the position is **not**
> multiplied by the zoom (x1.5: 150 px, predicted 144). Unexplained: at
> position 0 the centre is 930, not 960 (~30 source px = ~3% of the frame
> width to the left). Matters only for `face`/`center`.
>
> **dia93 `face` framing (edit_v004): rejected by the user.** From 3:24 to
> 6:20 (clip S011) the face is lost: the camera moves in that shot (face x
> 0.46 -> 0.87 -> 0.40) and a 9:16 crop of 16:9 shows only the middle third,
> so a fixed crop cannot hold it, and the 3x crop magnifies every movement.
> Also awkward to adjust by hand: the transform box is the whole 3.16x
> picture. Default changed to `blur` (§16); `face` / `center` stay as options.

Without reframing Resolve fits a 16:9 clip into the 9:16 frame (a strip with
black bars). vedit now fills the frame (scale on top of the fit: 3.1605 for
16:9 -> 9:16) and moves the picture so the face stays in it
(`style.reframe: auto | face | center | fit`, `--reframe`). The offset is
written as `<adjust-transform position>`, whose unit Resolve has never been
tested on (§5 row 6 was not filled). Assumed: 1 unit = 1% of the frame height.

**Step 1, calibration** (settles the unit):

```powershell
python scripts/make_test_media.py      # ruler_landscape.mp4 + center_mark.png
python scripts/make_reframe_test.py    # -> output/resolve_tests/reframe_test_v001.fcpxml
```

Import (sizing on). Four 2 s clips of a ruler (labels = source x pixels)
under a red centre line on V2. Note the label under the red line:

| # | Clip | Position written | Label if 1% of height (assumed) | Other readings | Result |
|---|------|------------------|----------------------------------|----------------|--------|
| 1 | pos_0 | 0 0 | 960 | anything else: the fill itself is off | |
| 2 | pos_+20 | 20 0 | 744 | 838 = 1% of width, 949 = pixels, 1176 = sign flipped | |
| 3 | pos_-20 | -20 0 | 1176 | | |
| 4 | pos_+20_x1.5 | 20 0, scale x1.5 | 816 | 744 = position is scaled with the zoom | |

Also check row 1 fills the frame (no black bars). If the unit differs: change
`POSITION_UNIT_OF_HEIGHT` (or the conversion) in `vedit/exporters/fcpxml.py`.

**Step 2, dia93** `output/dia93/dia93_edit_v004.fcpxml` (the plan of §14, reframed):
take 2 (hotel room) is framed on the face (5 clips on the take's framing,
S011 on its own, with the punch-in also centring vertically); take 1 (gym, low
angle) had too few reliable face detections and is a centre crop.

| # | Check | Result | Notes |
|---|-------|--------|-------|
| 1 | Every clip fills the portrait frame, no bars | | |
| 2 | Face in frame and roughly centred on every clip (take 1: centre crop OK?) | | |
| 3 | Zooms (S011 punch, S017 push, the '100' emphasis) still look right on top | | |
| 4 | Image sharpness OK (4K source: the crop still has 1215x2160 source pixels) | | |

## 16. Blurred background (default `style.reframe: blur`)

The usual TikTok/Instagram look for landscape footage: the whole picture
(Resolve's own fit, Zoom 1.0 in the Inspector, punch-ins 1.08) over a blurred
copy of itself filling the frame. Nothing is rendered: every main clip gets a
second copy of the **same clip** on the track below (FCPXML lane -1), scaled
to fill (3.1605), sound off (`srcEnable="video"`, and -96 dB in case that is
ignored). FCPXML cannot carry the blur, so it is added in Resolve, once:

1. Click one background clip (the lowest video track, names end in ` bg`).
   Effects > Open FX > Resolve FX Blur > **Gaussian Blur**: drag it onto
   that clip. Set the strength (e.g. 0.5–0.7) in Inspector > Effects.
2. With that clip selected: Ctrl+C.
3. Select all the other background clips (click the first, Shift+click the
   last on that track), then Ctrl+Alt+V (*Paste Attributes*) > tick
   **Plug-ins** > Apply.

> **Tested 2026-12-01 (edit_v005, whole picture):** "looks good", but too much
> background border. The main picture now gets `style.reframe_zoom` (default
> **2**: Inspector Zoom 2.0, punch-ins 2.16; `--reframe-zoom`, 1 = whole
> picture, capped at the fill). Re-check with `dia93_edit_v006.fcpxml`.

`output/dia93/dia93_edit_v005.fcpxml` (the plan of §14 with backgrounds):

| # | Check | Result | Notes |
|---|-------|--------|-------|
| 1 | Imports; the backgrounds are on a video track **below** the main clips (lane -1) | | if they land above: tell me |
| 2 | Main clips: v005 whole picture (Zoom 1.0); v006 Zoom 2.0 (2.16 on the S011 punch-in), border size OK? | | |
| 3 | Backgrounds fill the frame, line up with the clips above (same cut points) | | |
| 4 | Backgrounds are silent: no extra audio track, or one at -96 dB | | `srcEnable` honoured? |
| 5 | Gaussian Blur + Paste Attributes works on all background clips | | |
| 6 | Proxies (Relink Proxy Media) also cover the background clips | | same media |

## 17. Does Resolve import a blur from FCPXML?

> **Tested 2026-12-01: no.** None of the clips was blurred. FCPXML cannot
> carry the blur: the background blur stays a manual step in Resolve
> (Gaussian Blur on one ` bg` clip + Paste Attributes, §16). The exporter's
> `Clip.filters` support stays, unused, for later tests (or the Studio API).

If it does, `blur` mode can add the blur itself (no manual Paste Attributes).

```powershell
python scripts/make_blur_test.py   # -> output/resolve_tests/blur_test_v001.fcpxml
```

Four 2 s clips of the ruler (filled to the frame). Clip 1 has no filter;
2-4 carry Final Cut Pro's Gaussian Blur (`<filter-video>`, effect uid
`.../Filters.localized/Blur.localized/Gaussian.effectBundle`) written as found
in public FCPXML references (unverified; the sources disagree on the Amount key).

| # | Clip | Blurred? | Effect listed in Inspector > Effects? |
|---|------|----------|----------------------------------------|
| 1 | 1_reference_no_blur | (no) | |
| 2 | 2_gaussian_key_9999-100 (Amount 50) | | |
| 3 | 3_gaussian_key_radius (Amount 50) | | |
| 4 | 4_gaussian_defaults | | |

Also note: does the import fail or warn because of the effect?

If none is blurred, the reverse check: put Resolve's Gaussian Blur on a clip,
*File > Export > Timeline...* as FCPXML 1.10 into
`output/resolve_tests/resolve_blur_export.fcpxml`. It shows whether Resolve
writes its own effects into FCPXML at all, and in what form.



- FFmpeg 9.1 installed with `winget install Gyan.FFmpeg`. Open a new terminal
  to get it on PATH. The scripts also find it in the winget folder.
- `opentimelineio` 0.18.1 has no working build for Python 3.14 (missing
  `_opentime` extension). `.otio` files are written as plain JSON
  (`Clip.1`, `ExternalReference.1` schemas, readable by any OTIO version).
  Switch to the library later if it gets 3.14 wheels, or use a 3.12/3.13 venv.

## 18. The user's finished dia93 edit (2026-12-01)

The user adjusted `dia93_edit_v008` in Resolve and rendered
`E:/Proyectos/Ejercicio/Dias 91 a 120/Dia 93/Dia93.mov` (read-only; the job's
sources are now `DJI_*.MP4` so the render is not picked up). Measured on the
render (frame-exact against our preview; picture, cuts, zooms and framing unchanged):

- **Subtitles** (Resolve subtitle track, burned in): one word at a time, as
  spoken (not uppercase), Montserrat SemiBold, cap height 75 px (~104 px font),
  white, on a black 50% rounded box 137 px high (fixed, centred on the capitals),
  ~23 px wider than the text each side, centred at y 1535 (80% of 1920).
- **Timing:** every cue 4 frames (0.13 s) later than our SRT; "19" (Whisper
  stretched it over the pause, 2.2 s) shown only around when it is said; the
  estimated "haciendo" cue removed.
- **Titles:** "DÍA 93*" (the correction joke) 1.27-4.64 s, ~210 px, centred,
  soft drop shadow; "Continuará..." ~105 px from the last word ("siguiente")
  to the end.
- **End:** 2 s of black (not a frozen frame), the music going on and fading out.

Now the defaults: caption preset `boxed` (vedit.captions), title look
(Montserrat SemiBold + shadow), plan `hold: black`, `titles[].on_word`,
`titles[].size`. Rebuild check: `dia93_edit_v009` (plan v010) matches the render
at the sampled frames.

| # | Check (next Resolve import) | Result | Notes |
|---|-----------------------------|--------|-------|
| 1 | Titles come in as Montserrat SemiBold (FCPXML `font` + `fontFace`) | ✅ | |
| 2 | Title drop shadow imported (`shadowColor/Offset/BlurRadius`) | ❌ | user adds it from a template (paste attributes) |
| 3 | FCPXML title `fontSize` 210/105 gives about the sizes above | ❌ too big | unit differs; titles now sized to 70%/40% of the width for our own renders; user adjusts in Resolve |
| 4 | Black hold: spine gap at the end, music runs to the end | | |

## 19. Speed changes (workout videos, 2026-12-01)

Exercise sets play their first rep at normal speed and the rest sped up (plan `show: demo`), see
`vedit.motion` / `vedit.digest.set_pieces`. A sped-up clip (`Clip.speed`) is written as a constant
FCPXML retime: the clip's local time starts at its media start M and runs at timeline speed, and

```xml
<asset-clip ... start="M" duration="D" srcEnable="video">
  <timeMap>
    <timept time="M" value="M" interp="linear"/>
    <timept time="M+D" value="M+D*speed" interp="linear"/>
  </timeMap>
  <adjust-transform .../> <adjust-volume amount="-96dB"/>
</asset-clip>
```

Sped-up and rep clips are picture only (`srcEnable="video"` and -96 dB). The preview renders them with
`setpts`.

**dia94_edit_v001 (first import, user's render `Dai94_edit1.mov`):** the speed was right, but every
sped-up clip played from the media's first frame (the watch at 0:00 instead of the set). Matching the
render's frames to the source showed Resolve takes the in-point as **(clip start - first timept time) x
speed**; v001 anchored the map at the clip's own start (`time=M value=M`), so that was 0. Since v002
the map is anchored at the media start A (`time=A value=A`, end point `time=start+duration`,
`value=A+in+source length`) and `start = A + in/speed`: the same in-point under Resolve's formula and
under FCPXML's "local time -> media time" reading. Check again on the v002 import.

| # | Check (dia94_edit_v002 import) | Result | Notes |
|---|-----------------------------|--------|-------|
| 0 | Sped-up sets show the set (not the watch at the clip start) | | v001: ❌ all from 0:00 |

Earlier checks:

| # | Check (next Resolve import, dia94) | Result | Notes |
|---|-----------------------------|--------|-------|
| 1 | Sped-up clips play at the planned speed (Clip Attributes / Retime shows e.g. 600%) and the right part of the set | | |
| 2 | No gaps or overlaps around the sped-up clips (timeline length = the report's) | | |
| 3 | Set clips are silent (srcEnable video / -96 dB) | | |
| 4 | Zooms (push on the rep) and the blurred-background copy (V0) follow the speed | | |

If Resolve ignores `timeMap`, fall back to jump cuts (short pieces of the set at normal speed) in the
exporter only (rule 7).

## 20. dia94 feedback: Text+ titles, voice under the music (2026-12-02)

The user rendered `dia94_edit_v002` ("pretty good") and changed two things by hand in Resolve. No rebuild;
recorded here for the next videos.

### Multi-line titles (2026-12-15, Resolve import not checked yet)

A title too long for one line at a readable size is wrapped by the build (`vedit.cli._title_layout`: lines
fill up to 70% of the width, at least ~87 px on a 1080-wide frame, a break before a bracket, e.g.
"15 Goblet squats" / "(+6 kg)"); a plan title may also carry its own `\n`. The FCPXML writes the break as
`&#10;` inside the Basic Title's `<text-style>`, centred. **To check at the next import:** does Resolve's
Text clip show two centred lines (and with what line spacing)? The preview draws them with drawtext
(`text_align=C`, title text files written with LF: a CRLF shows as an empty line).

### Titles as Text+ (or MultiText) instead of Text

Our titles are FCPXML Basic Titles (`<title>` with `Basic Title.moti`), which free Resolve imports as the
plain **Text** generator (§4): text and font come in, the shadow does not (§18). The user prefers **Text+**
(Fusion title, or **MultiText**) for more control. What we know and what is open:

- FCPXML has no element for Resolve's Fusion titles; a `<title>` is the only text it carries, and Resolve
  maps it to Text. Whether a `<title>` whose `ref` names a Resolve generator ("Text+") imports as Text+ is
  **untested** (same kind of experiment as the blur filter, §17, which failed). Worth one test file.
- Until then, a manual route: in Resolve make one Text+ title with the look (Montserrat SemiBold, shadow),
  save it as a template, and put it over each imported Text clip, copying the text. The edit report
  (`<timeline>_report.md`) lists every title with its text and time to make that quick.
- Other options if the test fails: titles left out of the FCPXML and only listed (text + timecode) in the
  report, or titles rendered as a transparent overlay like the caption layer (a render: against the
  user's "no renders" preference, so only on request).

| # | Check | Result | Notes |
|---|-------|--------|-------|
| 1 | A `<title>` referencing a "Text+" effect uid imports as Text+ with its text | | to test |

### Voice level against the music

With the default `music.volume_db: -18` (music under speech) the quiet dia94 voice sat too low; the user
turned the voice up in Resolve. What can be changed now, per job (no code change):

```yaml
music:
  volume_db: -22     # music under speech: lower it for a quiet voice (default -18)
  gap_db: -8         # music where nobody speaks (sets, pauses)
  min_gap: 1.5       # s without speech before the music comes back up
```

or once on the command line: `python -m vedit build <plan> --music-volume -22`.

Not possible yet: **raising the voice itself**. The exporter already writes a level on any clip
(`Clip.volume_db` -> `<adjust-volume>`), so a job setting such as `voice_db: 4` (gain on the V1 speech
clips) would be a small addition; Resolve's clip volume goes up to +30 dB per clip. Loudness
normalisation (measure the speech with FFmpeg `loudnorm`/EBU R128 and set the gain so speech sits at a
target, e.g. -16 LUFS for shorts) would make it automatic. Both done since 2026-12-02: job `voice_db` and
`voice_lufs` (§21).

## 21. Build timelapse, music playlist, outro clip (terrario, 2026-12-02)

New for long build videos (job `timelapse`, `music.playlist`, `assets.outro`, `voice_lufs`; plan_schema.md):

- **Work segments** are written like sped-up sets (§19): constant `timeMap`, picture only, -96 dB. Speeds go
  up to 100x (sets: 16x). Phone footage is often variable frame rate: the in-points of sped-up clips are
  not frame-exact, which does not matter in a timelapse.
- **Playlist**: tracks alternate on A2/A3 and overlap by `crossfade` s; each clip carries its share of the
  ducking curve plus an equal-power fade in/out (volume keyframes, §13).
- **Outro**: the last V1 clip, whole, with its own sound (`outro.volume_db`). The music stops
  `outro.silence` s before it, after a `outro.music_fade` s fade.
- **Voice**: `voice_lufs` measures the speech the plan uses in each source (FFmpeg ebur128) and sets that
  gain on the source's speech clips (`<adjust-volume>`, at most +30 dB).

| # | Check (terrario_edit_v001 import) | Result | Notes |
|---|-------------------------------|--------|-------|
| 1 | Work clips play at their speed (e.g. 40x, 100x) and show the right part of the source | | §19 anchor fix |
| 2 | Rotated phone clips (rot 180 / portrait) appear upright | | |
| 3 | Playlist: both music tracks present, crossfades audible, no level jumps | | |
| 4 | The music fades out and stops before the outro; the outro's own music plays at full level | | |
| 5 | Speech clips carry their gain (Inspector > Audio > Volume) | | |
| 6 | Black box PNG (V2) over mod_44 covers the cabinet | | |

## 22. Drop-in intro: Position keyframes, cutout PNG, shadow layer (2026-12-29)

The workout intro hook (vedit.dropin, plan `drop_in`, workout_template.md): he falls from above the frame
into the empty room and lands. First use of **Position keyframes** (only Scale keyframes were checked, §13).

- **V1** `dropin_plate`: the empty room for 0.2 s + the fall. A shot of the clip at scale 1 (sound -96 dB)
  when its light is within 1.5% of the landing frame and nothing moves in it, else a PNG still of it
  with the light matched zone by zone (`<edit>_dropin_plate.png`).
- **V3** `dropin_cutout`: the contact frame cut out (RGBA PNG at the clip's size, `<edit>_dropin_cutout.png`),
  `<adjust-transform position="0 Y0">` with a `<param name="position">` keyframe per frame (gravity), from
  `Y0` (his feet just above the top edge, % of the frame height, +y up) down to `0 0` at its last frame.
- **V2** `dropin_shadow`: his shadow, transparent ProRes 4444 (`<edit>_dropin_shadow.mov`), fading in over
  the fall's last 60%.
- **V1** `dropin_landing`: the clip from the contact frame until he is steady, then the plan's first segment.
- The preview converts pictures with the BT.709 matrix and tags every piece BT.709: an untagged picture
  piece made pass 2 rebuild its filters and drop every frame after it (fixed 2026-12-29).

| # | Check (first build with a `drop_in`) | Result | Notes |
|---|--------------------------------------|--------|-------|
| 1 | The cutout falls (Inspector > Transform > Position Y animates, keyframes on every frame of the fall) | | the first Position keyframes |
| 2 | On its last frame it sits where he lands: no jump at the cut to `dropin_landing` | | if off: the position unit (§15) or anchor |
| 3 | No colour or light jump between the PNG cutout / plate still and the clip (8-bit PNG vs 10-bit HEVC) | | fallback: ProRes 4444 instead of PNG |
| 4 | The shadow layer is transparent and fades in | | |
| 5 | The PNG plate still lasts its whole duration (18 frames at 29.97) | | |

## 23. Title behind him: twin clip above the title (2026-12-30)

He ducks under a title and stands up in front of it (vedit.behind, plan `titles[].behind`, Day 102). A title
is a Basic Title; Resolve cannot mask it with the clip, so his cut-out plays above it as a second clip.

- **V1** the clip (here `S005-S006`, one take thanks to `join_next`), with its zoom keyframes.
- **V2** the title (`DÍA 102`), moved up with `<adjust-transform position="0 10">` (40% of the height).
- **V(top)** `delante <V1 clip>`: the clip's twin, a transparent ProRes 4444 at the original's size
  (`<edit>_delante_1.mov`): the same offset, length and Scale keyframes as the V1 clip, empty except from
  the switch frame to the title's end, and only in a band of 6% of the height around the letters. Colour:
  RGB 16-bit -> BT.709 yuva444p10, tagged BT.709 (matches the clip below within 1-3 levels).

| # | Check (first build with `behind`) | Result | Notes |
|---|-----------------------------------|--------|-------|
| 1 | The twin sits exactly on the clip (no double edge on his outline while the zoom moves) | | the same keyframes on both: if Resolve eases them differently, set both to linear |
| 2 | No colour patch around him in the band (twin vs clip) | | grade the clip: copy the grade to the twin |
| 3 | The title's height after import matches the preview (Basic Title position, §18) | | a moved title only matters outside the 6% band |
