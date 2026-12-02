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
| `segments[].zoom` | no | `punch` (fixed punch-in), `push` (slow push-in), `none` (no zoom). Omit it to let the zoom rules decide (usually best) |
| `segments[].show` | sets only | how an exercise set (`[set: ...]` in the digest) plays: `demo` (the first rep at normal speed, then the rest sped up: a new exercise), `fast` (all sped up, the default), `glimpse` (a short sped-up look from the middle: a repeated exercise). The digest shows each one's length |
| `segments[].speed` | sets only | speed of the sped-up part, 1.5-16 (default: the job's `workout.speed`, 4; glimpse 8) |
| `segments[].seconds` | sets only | timeline seconds for the sped-up part (demo/fast: the speed goes up to fit, up to 16x, then the end of the set is left out) or the glimpse length (default 1.5) |
| `cut[].ids` | yes | IDs or ranges left out |
| `cut[].reason` | yes | why |
| `broll[].asset` | yes | `Bnn` (video) or `Inn` (image) |
| `broll[].over` | yes | a segment of the plan; the b-roll starts with it |
| `broll[].offset` | no | seconds after that segment starts (default 0) |
| `broll[].duration` | no | seconds (default: to the end of the segment, or of the b-roll video) |
| `broll[].start` | no | seconds into the b-roll video (default 0) |
| `broll[].fit` | no | `fill` (default: crop to the frame) or `fit` (whole picture, bars) |
| `broll[].reason` | yes | why |
| `titles[].text` | yes | on-screen text (an editable Basic Title in Resolve, centred, on the track above the picture) |
| `titles[].over` | yes | a segment of the plan; the title starts with it |
| `titles[].offset` | no | seconds after that segment starts, or after `on_word` (default 0) |
| `titles[].part` | no | exercise sets: start with this part of the set, `rep`, `fast` or `glimpse` (and end with it unless `duration` says otherwise), e.g. the exercise name over its sped-up part |
| `titles[].on_word` | no | start when this word of the segment shows as a subtitle (e.g. the last word, for an end title) |
| `titles[].size` | no | ignored (kept for old plans): every title spans 70% of the width in portrait, 40% in landscape |
| `titles[].duration` | no | seconds (default: to the end of the segment; for the last segment, through `hold_end`) |
| `titles[].reason` | yes | why |
| `hold_end` | no | seconds after the last segment (e.g. under an end title; default 0, max 10). Counts toward the target. The music plays on and fades out |
| `hold` | no | what the hold shows: `black` (default, the user's choice) or `freeze` (a still of the last frame on V1) |

Titles look like the user's dia93 edit: Montserrat SemiBold, white, centred, sized to span 70% of the
frame width (portrait) or 40% (landscape). Free Resolve keeps the text and font but not the shadow, and
its size unit differs: the user adjusts titles from a template in Resolve (paste attributes).
| `low_confidence[]` | no | `{"id", "note"}`: choices the user should check |
| `notes` | no | anything else for the user |

The speaker's audio keeps playing under b-roll (b-roll sound is muted).
Exercise sets are picture only (their sound is off, the music carries them); the first rep of a
`demo` gets a slow push-in unless `zoom` says otherwise, sped-up parts get no rule zooms.
Music, beat sync, zooms and subtitles are added by the build from the job's
style; the plan does not place them.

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
| `update` | `id`, `role`?, `reason`?, `zoom`? (`rules` = let the rules decide), `show`?, `speed`? (`default`), `seconds`? (`none`) | change a used segment |
| `broll_add` | same fields as a `broll` entry | add b-roll |
| `broll_remove` | `asset`, `over` | remove b-roll |
| `flag` / `unflag` | `id`, `note` / `id` | low-confidence marks |
| `set` | `field` (`title`, `story`, `notes`), `value` | change a text field |
| `title` | `over`, `text`?, `to`? (move it over another segment), `part`? (`none` = the whole segment) | change the title over that segment |

Operations apply in order; `after` refers to the plan as it is at that point.
