---
schema: 1
type: feature
scope: backlog-wave-1-batch-1
date: 2026-09-23
title: Wave 1, batch 1: six backlog items land in parallel
---
Six items from the wave-1 plan were built by parallel delegates in their own worktrees and
integrated here. The coordinator applied every change a delegate needed in a file it did
not own.

- **#502, the air band stops at what was measured.** Masking labels no longer claim
  `air (8k-20k)`: the ceiling comes from the live `BarkMap` (15.5 kHz at 44.1/48 kHz,
  Nyquist below ~31 kHz), and each section's report states it as `masking_ceiling_hz`.
  The field is additive, so `SCHEMA_VERSION` does not move here; C9 owns this release's
  one bump. `bark.bark_ceiling_hz` is the single derivation #261 will reuse.
- **#243, sections share an envelope by span.** `replace_breakpoints_in_span` lets two
  sections author disjoint spans of one timeline. Overlapping spans in one build raise,
  and so does mixing a whole-timeline `replace_breakpoints` with span writes on one
  envelope in one build, in either order, because either would be last-writer-wins. The
  decision (one timeline per Live lane) is recorded in `project-state.yaml`.
- **#239, songs declare constraints and the framework runs them.** New pure package
  `hallucinote.constraint`, with `Arrangement.section_constraint_inputs()`. The context
  carries the section's `BarGrid`, not a `beats_per_bar` number, because #566 retired that
  scalar after the issue was written. The strong-beat rule now has one statement,
  `meter.is_strong_offset`, which both the grid and the lens call.
- **#499, looped phrases are graded per phrase.** A line that loops a phrase is graded
  against its phrases, because looping hides the shape from the whole-line reading (two
  arches read as a valley, four as level). A line "loops" when a phrase recurs (same shape,
  same crest pitch) or the whole line reads level. A single arch that segmentation happens
  to split is still graded whole.
- **#478, `--verify-perform`.** An opt-in read-back that seeks the stopped transport across
  each recorded perform arc and compares the reading with the authored curve. A
  divergence blocks the phase and is not fingerprinted. Its premise (a stopped-transport
  seek makes a parameter read its lane) is unproven in Live and queued in
  `operator-verification.md`.
- **#250 and #259.** Pull reports the arrangement loop region and does not store it.
  Section tempo and meter are written to each section's session scene, which covers
  session-view launches only; the arrangement and renders still play the bar-1 values.
  Pull's `execute` path had been dropping the bar-1 signature on every run (the dict
  shape was never parsed), and it now reads it.

**Tests changed, and why none weakened.** Every change adds tests. C11 moved
`BREAKPOINTS_REPLACED_IN_SPAN` from the smoke test's `UNEMITTED` set to NOT_YET_FOLDED
with a payload-derived reason, which is the hand-off that guard exists to force.

**Unverified:** #478's premise and #259's scene writes, both queued in
`operator-verification.md`. A refused scene write would halt the scenes phase before
clips run, so #259's first box gates every push.

## Consumer note
none: migrated from the legacy change log, which held no consumer note; replace this line with the note if consumers need one
