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

## 9. Milestone 1: silence-cut timeline (to check)

Generate, then import with the same dialog settings as §3b:

```powershell
python -m vedit silence tests/media/clip_A_portrait.mp4 tests/media/clip_B_landscape.mp4 --format portrait --name m1_silence_test
# -> output/m1_silence_test/m1_silence_test_silence_v001.fcpxml
```

Expected: 1080×1920 @ 30 fps, 76.5 s (2295 frames), 18 clips on V1
(10 from CLIP A, 8 from CLIP B), audio on A1. The tone is on 4 s / off 2 s,
so every cut should land about 0.15 s after a tone ends and the next clip
should start about 0.15 s before the next tone. No beeps cut off.

| # | Check                                                                 | Result | Notes |
|---|-----------------------------------------------------------------------|--------|-------|
| 1 | Imports; 1080×1920 @ 30 fps; media online                             |        |       |
| 2 | 18 clips; clip 2 starts at CLIP A frame 175, clip 3 at 355            |        |       |
| 3 | No silence gaps longer than ~0.3 s; no tone cut off                   |        |       |
| 4 | Clip edges can be extended (handles from the original file)           |        |       |
| 5 | Real footage, path **outside the project with spaces/accents** (e.g. `D:/Mis Vídeos/...`): media online |  |  |
| 6 | Real camera/phone file **with embedded timecode** (e.g. iPhone MOV): cuts land on the right frames |  |  |
| 7 | Phone **portrait** footage (rotation metadata): shows upright, fills the frame |  |  |
| 8 | 29.97 fps footage: no drift at the end of a long take                 |        |       |

Rows 5–8 cover what synthetic media can't: vedit writes the asset `start`
as the file's start timecode (FCPXML convention), file URLs are
percent-encoded, and formats use the display size after rotation. If row
6 fails, the fix goes in `exporters/fcpxml.py` only.

## Environment notes

- FFmpeg 9.1 installed with `winget install Gyan.FFmpeg`. Open a new terminal
  to get it on PATH. The scripts also find it in the winget folder.
- `opentimelineio` 0.18.1 has no working build for Python 3.14 (missing
  `_opentime` extension). `.otio` files are written as plain JSON
  (`Clip.1`, `ExternalReference.1` schemas, readable by any OTIO version).
  Switch to the library later if it gets 3.14 wheels, or use a 3.12/3.13 venv.
