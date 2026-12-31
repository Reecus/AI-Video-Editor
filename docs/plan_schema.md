# Edit plan schema (milestone 6)

The LLM reads the digest (`edit_plans/<name>/<name>_digest_<hash>.md`) and
writes a plan that **names segment IDs and asset IDs only**. Python turns
them into frames (`vedit build`). Validation: `python -m vedit plan <file>`.

## Rules

1. Use only segment IDs (`S001`...) and asset IDs (`B01`, `I01`) from the digest.
2. Never write timestamps or frame numbers. The only numbers are the b-roll
   `offset` / `duration` / `start` (seconds, inside the limits below).
3. **Every segment is accounted for**: it is in `segments` (used) or in `cut`
   (with a reason). Ranges like `"S020-S031"` are fine in `cut`.
4. A reason for every used segment and every cut.
5. Stay under the target duration (up to +10% is accepted; the digest shows
   each segment's duration). Beat sync later adds a few frames.
6. `~S004` in the digest means "nearly repeats S004" (a retake or false start):
   use the better take, not both. `?n` = n words Whisper was unsure about.
7. Mark doubtful choices in `low_confidence` (they are shown to the user).
8. Output JSON only, exactly this schema (unknown keys are errors).

## Plan: `edit_plans/<name>/<name>_plan_vNNN.json`

```json
{
  "version": 1,
  "digest": "294cb7fa",
  "title": "Day 93: trust me",
  "story": "Hook with the claim, then why there is no footage, payoff joke, sign-off.",
  "segments": [
    {"id": "S011", "role": "hook", "reason": "a precise, funny claim (19 min 29 s)", "zoom": "punch"},
    {"id": "S012", "role": "context", "reason": "why there is no gym footage"}
  ],
  "cut": [
    {"ids": ["S001-S002"], "reason": "silent setup, no speech"},
    {"ids": ["S007"], "reason": "filler ('sale vale')"}
  ],
  "broll": [
    {"asset": "B01", "over": "S012", "reason": "show the hotel while he explains", "offset": 0.5, "duration": 2.0}
  ],
  "low_confidence": [
    {"id": "S004", "note": "first take of the same line as S013, maybe stronger"}
  ],
  "notes": "Optional remarks for the user."
}
```

| key | required | meaning |
|---|---|---|
| `version` | no | always 1 |
| `digest` | yes | the digest hash (title line of the digest) |
| `title` | no | working title |
| `story` | yes | the structure in one or two sentences |
| `segments` | yes | used segments **in playing order** (re-ordering is allowed) |
| `segments[].id` | yes | segment ID |
| `segments[].role` | no | hook, context, point, story, payoff, cta, outro... |
| `segments[].reason` | yes | why it is in, at this place |
| `segments[].zoom` | no | `punch` (fixed punch-in), `push` (slow push-in), `none` (no zoom). Omit it to let the zoom rules decide (usually best). Consecutive speech segments with `push`: one continuous push-in across their cuts (it does not go back to 1.0 at each cut), one push every 8 s of the run, e.g. a light creep over a 15 s talk to camera (user, Day 102) |
| `segments[].show` | sets only | how an exercise set (`[set: ...]` in the digest) plays: `demo` (the first rep at normal speed, then the rest sped up: a new exercise), `fast` (all sped up, the default), `glimpse` (a short sped-up look from the middle: a repeated exercise). The digest shows each one's length |
| `segments[].speed` | sets, work | sets: speed of the sped-up part, 1.5-16 (default: the job's `workout.speed`, 4; glimpse 8). Work: the segment's speed, 1-100 (default: the job's `timelapse.speed`, 8) |
| `segments[].seconds` | sets, work | sets: timeline seconds for the sped-up part (demo/fast: the speed goes up to fit, up to 16x, then the end of the set is left out) or the glimpse length (default 1.5). Work: the segment's length on the timeline (the speed follows, up to 100x, then its end is left out); not with `speed` |
| `segments[].trim_start` / `trim_end` | speech, no speech | seconds of the segment's kept material left out at its start / end (0-10): a stumble or false start inside a segment, e.g. `"trim_start": 0.85` for a half-said "ay-" before "Ayer". Subtitles, b-roll and titles follow the shorter segment |
| `segments[].scale` | sets, work | a fixed scale about the frame centre on the whole segment (1-2), in place of `zoom` (not with it), e.g. `1.5` on every other round: a close shot between wide ones, so a run of repeated rounds does not look all the same (Day 100). The review table shows it in the zoom column (`x1.5`) |
| `segments[].position` | with `scale` | `[x, y]` offset after the scale, in % of the frame's width / height (+x right, +y up), at most `(scale - 1) x 50` each way (the frame edge stays covered), e.g. `[0, -12]` with `1.5`: the picture moves down so the head stays in the close shot when he stands up |
| `segments[].sound` | speech, no speech | `"off"`: the segment plays picture only, like a set: no voice, no subtitles, no music ducking (the music carries it), e.g. a spoken round count that only carries a b-roll of the round (Day 101: its own sound was odd) |
| `segments[].join_next` | speech, no speech | `true`: no cut into the next plan segment: the source between the two plays too (at most 5 s; the next segment must follow it in the same source), e.g. him walking up to the camera between two lines, which the silence cut removed (Day 102). Not with `trim_end` |
| `cut[].ids` | yes | IDs or ranges left out |
| `cut[].reason` | yes | why |
| `broll[].asset` | yes | `Bnn` (video) or `Inn` (image) |
| `broll[].over` | yes | a segment of the plan; the b-roll starts with it |
| `broll[].offset` | no | seconds after that segment starts (default 0) |
| `broll[].duration` | no | seconds (default: to the end of the segment, or of the b-roll video) |
| `broll[].start` | no | seconds into the b-roll video (default 0) |
| `broll[].fit` | no | `fill` (default: crop to the frame) or `fit` (whole picture, bars) |
| `broll[].scale` | no | extra scale on top of `fit` (about the frame centre), e.g. `1.92` to make the Day-1 body as tall as today's |
| `broll[].position` | no | `[x, y]` offset after the scale, in % of the frame's width / height (+x right, +y up), e.g. `[14.5, -1.5]`: lines a shot up with the one next to it (Day 1 vs today's silhouette) |
| `broll[].reason` | yes | why |
| `titles[].text` | yes | on-screen text (an editable Basic Title in Resolve, centred, on the track above the picture) |
| `titles[].over` | yes | a segment of the plan; the title starts with it |
| `titles[].offset` | no | seconds after that segment starts, or after `on_word` (default 0) |
| `titles[].part` | no | exercise sets: start with this part of the set, `rep`, `fast` or `glimpse` (and end with it unless `duration` says otherwise), e.g. the exercise name over its sped-up part |
| `titles[].on_word` | no | start when this word of the segment shows as a subtitle (e.g. the last word, for an end title) |
| `titles[].size` | no | ignored (kept for old plans): every title spans 70% of the width in portrait, 40% in landscape |
| `titles[].duration` | no | seconds (default: to the end of the segment; for the last segment, through `hold_end`) |
| `titles[].sub` | no | a smaller second line under the title (45% of its size), the title itself does not move, e.g. `"otra vez..."` under `"DÍA 97"`. Its own Basic Title on the next track, moved down with `adjust-transform` (Resolve import of a title's position not checked yet) |
| `titles[].sub_offset` | no | seconds after the title starts when `sub` appears (default 0); it ends with the title |
| `titles[].y` | no | the title's centre as a share of the frame height from the top, 0.1-0.9 (default 0.5, centred), e.g. `0.4` |
| `titles[].until` | no | a later segment of the plan: the title lasts until it ends (in place of `duration`; not with `part`) |
| `titles[].behind` | no | `true`: he passes under the title and stands up in front of it. From the frame he is fully under its letters, a cut-out of him plays above it until it ends (vedit.behind: BiRefNet on the original + a clean plate of the room; minutes on the CPU the first time, cached). **Only when the user asks for it** (he films the gesture on purpose: Day 102). The build looks for the pass under and leaves the title in front when there is none. Usually with `y` (the title high enough that he really gets under it) and `until` (it stays behind him while he talks) |
| `titles[].reason` | yes | why |
| `hold_end` | no | seconds after the last segment (e.g. under an end title; default 0, max 10). Counts toward the target. The music plays on and fades out |
| `hold` | no | what the hold shows: `black` (default, the user's choice) or `freeze` (a still of the last frame on V1) |
| `music_changes` | no | job `music.playlist` only: segment IDs where the next track of `assets.music` starts (crossfade centred there), e.g. `["S014"]` to hand the chill intro track over to the workout track at the watch shot. Without it the tracks play to their end back to back |
| `timer` | no | workout videos: `{"start": "<watch-start segment>", "end": "<first segment without it, e.g. the after poses>"}` (`end` null = to the end). The timer layer: total time since the watch started (white) and accumulated rest (red), real recorded time (faster in sped-up clips), frozen after the last set. A workout plan without it gets a warning (job `workout.timer: false` turns it off) |

Titles look like the user's dia93 edit: Montserrat SemiBold, white, centred, sized to span 70% of the
frame width (portrait) or 40% (landscape). Free Resolve keeps the text and font but not the shadow, and
its size unit differs: the user adjusts titles from a template in Resolve (paste attributes).
| `hook` | no | talking videos: `{"ids": ["S041"], "reason": "...", "zoom": "punch"}`: a teaser before the first segment. 1-3 **speech** segments from later in the video, played whole (so it starts and ends on a pause), with a punch-in by default (`zoom`: `punch` / `push` / `none`). Each is also in `segments` (it plays again in its place) or in `cut` (it plays only as the teaser). Under 6 s is best (a warning above). B-roll and titles over that segment go to its own place, not the teaser |
| `drop_in` | no | workout videos: `{"jump": "J1", "reason": "...", "seconds": 0.4, "plate": "P1"}`: the intro hook. He falls from above the frame into the empty room and lands, then the plan's first segment ("Hoy es el día N..."). `jump`: one of the digest's **Drop-in jumps** (a jump he filmed before he first speaks); the plan proposes the likeliest and the user picks from the demos `vedit dropin <plan .json>` renders, one per jump (the plan's own with its plate and fall). `seconds`: the fall, 0.25-0.5 (default 0.4, gravity). `plate`: the empty-room shot behind the fall (default the jump's P1, best light). Played first, before a `hook`; 0.2 s of empty room + the fall + the landing until he is steady (the digest's landing length). The footage must have the timeline's shape |
| `low_confidence[]` | no | `{"id", "note"}`: choices the user should check |
| `notes` | no | anything else for the user |

The speaker's audio keeps playing under b-roll (b-roll sound is muted).
**Work segments** (`[work: ...]` in the digest, job `timelapse.enabled`): build / process footage
without speech, kept whole (no silence cut) in pieces of at most `timelapse.chunk` s. The digest gives
each one's length at normal speed, how much moves in it (`motion`: still <1, calm <6, busy <15, then very
busy / camera moving) and how different its end looks from its start (`change`: progress, or a camera
move), and its length at the default speed. Play each at a `speed` or in `seconds`: still or repetitive
stretches fast (or cut), detailed or satisfying work slower. They are picture only (the music carries
them) and get no rule zooms.

**Outro** (job `assets.outro`): a finished clip the build plays whole after the last segment, with its
own sound; the digest names it, and its length counts toward the target. The music fades out before it
(job `outro.music_fade`, then `outro.silence` s of quiet). A title over the last segment ends with it.

Exercise sets are picture only (their sound is off, the music carries them); the first rep of a
`demo` gets a slow push-in unless `zoom` says otherwise, sped-up parts get no rule zooms.
Music, beat sync, zooms and subtitles are added by the build from the job's
style; the plan does not place them (only `music_changes`). Subtitles are left out while a title is on
screen (job `style.subtitles_under_titles: false`, the default).

**Asides** (workout videos, [workout_template.md](workout_template.md)): short jokes and comments are kept
with `role: "aside"` and listed in `low_confidence` (`aside: keep or cut at preview`): the user decides
at the preview.

## Revisions: `edit_plans/<name>/<name>_revision_vNNN.json`

Changes are requested as a list of operations, never as a rewritten plan.
`python -m vedit plan <plan> --revise <revision>` applies them, checks the
result and writes the next plan version (`--dry-run` to preview).

```json
{
  "base": "dia93_plan_v001.json",
  "request": "shorter, and start with the 100% line",
  "ops": [
    {"op": "move", "id": "S018", "after": null},
    {"op": "remove", "id": "S014", "reason": "repeats the point of S013"},
    {"op": "update", "id": "S018", "role": "hook", "zoom": "punch"}
  ]
}
```

| op | fields | effect |
|---|---|---|
| `remove` | `id`, `reason` | take a segment out (it goes to `cut` with the reason; its b-roll goes too) |
| `insert` | `id`, `after` (ID or null = first), `reason`, `role`?, `zoom`? | add a segment (taken out of `cut`) |
| `move` | `id`, `after` (ID or null = first) | re-order |
| `replace` | `id`, `by`, `reason` | swap in another segment at the same place (a better take) |
| `update` | `id`, `role`?, `reason`?, `zoom`? (`rules` = let the rules decide), `show`?, `speed`? (`default`), `seconds`? (`none`), `trim_start`? / `trim_end`? (`none`), `scale`? / `position`? (`none`), `sound`? (`off` / `on`), `join_next`? (`true` / `false`) | change a used segment (set or work: speed / seconds / scale; speech: trims, sound, join) |
| `broll_add` | same fields as a `broll` entry | add b-roll |
| `broll_remove` | `asset`, `over` | remove b-roll |
| `flag` / `unflag` | `id`, `note` / `id` | low-confidence marks |
| `set` | `field` (`title`, `story`, `notes`, `music_changes`, `timer`, `hook`, `drop_in`), `value` | change a text field, the music changes (a list of IDs), the timer (`{start, end}` or null), the hook (`{ids, reason, zoom?}` or null) or the drop-in (`{jump, reason, seconds?, plate?}` or null) |
| `title` | `over`, `text`?, `to`? (move it over another segment), `part`? (`none` = the whole segment), `duration`? (s; `none` = to the segment's / part's end), `sub`? (`none` removes it), `sub_offset`?, `y`? (`none` = centred), `until`? (`none`), `behind`? (`true` / `false`) | change the title over that segment |

Operations apply in order; `after` refers to the plan as it is at that point.
