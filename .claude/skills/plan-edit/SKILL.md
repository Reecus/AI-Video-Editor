---
name: plan-edit
description: Make or revise the LLM edit plan for a vedit job (milestone 6) - digest, plan JSON, validation, user review, build. Use when the user asks to plan, pick the best moments, structure, cut down or re-order a video from a job file, or to change an existing edit plan.
---

# Plan an edit (vedit milestone 6)

You make the creative choices; Python does everything with frames.
Schema and rules: [docs/plan_schema.md](../../../docs/plan_schema.md). Read it first.

## New plan

1. `python -m vedit digest jobs/<job>.yaml`
   Transcribes if needed (cached) and writes `edit_plans/<name>/<name>_digest_<hash>.md`.
   It prints the path for the plan (`<name>_plan_vNNN.json`).
2. Workout jobs (`workout.sets: true`): read [docs/workout_template.md](../../../docs/workout_template.md)
   first and follow it (shape, titles, Day-1 b-roll, `music_changes`, asides as `low_confidence`, and the
   `drop_in` entrance when the digest lists `## Drop-in jumps`: skill `daily-workout`, phase 1 step 4).
   Read **only the digest .md**. Never read the digest .json, transcripts,
   ffprobe output or media: the .md has everything the plan needs.
3. Write the plan JSON to the printed path (a new file, never overwrite).
   Follow the brief and the target duration. Think about: the hook (first
   ~3 s), one clear line of story, cutting tangents, filler and weaker
   retakes (`~Sxxx`), ending on the payoff / call to action. Re-ordering is
   allowed; keep sentences that depend on each other together.
4. `python -m vedit plan edit_plans/<name>/<name>_plan_vNNN.json`
   Fix every ERROR it prints (edit your new file) and re-run until it says
   "plan OK". Warnings are for the user.
5. Show the user the review table it printed (order, durations, reasons,
   cuts, low-confidence items) in a short summary, and **ask for approval**.
   Do not build before the user approves.
6. After approval: `python -m vedit build edit_plans/<name>/<name>_plan_vNNN.json`
   The caption layer is a render: run without `--yes` first (it writes the
   timeline + SRT and skips the render), and only pass `--yes` if the user
   asks for the caption layer. `--captions off` skips it without asking.
   Tell the user the output path and the Resolve import steps it printed.
   It also writes `<name>_edit_vNNN_report.md`. Add `--preview` for a low-res
   MP4 to check first (asks; with `--yes` it renders, so pair it with `--captions off`
   unless the caption layer is wanted). The whole chain is the `preedit` skill.

## Revising a plan

When the user asks for changes, do not rewrite the plan. Write a revision
file `edit_plans/<name>/<name>_revision_vNNN.json` (next free number) with
the operations (schema doc, "Revisions"), then:

`python -m vedit plan <current plan> --revise <revision file>`

It applies the operations, validates and writes the next plan version.
Show the user the change log and the new total, and ask again before building.

## Token budget

One digest read + one plan write per video. For revisions, read only the
`vedit plan` output, not the digest again, unless you need segment text you
no longer have.
