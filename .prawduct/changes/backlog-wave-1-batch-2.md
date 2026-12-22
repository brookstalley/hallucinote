---
schema: 1
type: feature
scope: backlog-wave-1-batch-2
date: 2026-09-23
title: Wave 1, batch 2: six more items, and the report schema moves to version 2
---
Five parallel delegates plus #261 after them, integrated here.

- **#258: a captured drum kit is reusable across songs.** An ACCEPTED capture records each
  Drum Rack's pads in a machine-local library (`~/.hallucinote/kits/`, outside every repo):
  `/song-snapshot` runs `hallucinote kits record` after the user says yes, and a rejected
  capture never reaches it. `load_kit(..., seed_from_library=True)` seeds a song that has
  none, and the song's own mapping always wins. `hallucinote kits list|record|forget`. The
  capture tests keep a local redirect of the library as a safety net. Push's pad probe does
  not feed the library yet (#576).
- **#311 and #312: install and mode switch.** On macOS the installer stages with Live open
  and asks for a restart afterwards; Windows still refuses. `/ableton-mode-switch` makes
  Live match whichever server is running, driven by a tested `switch-status` command.
- **#220: prose that names a device must be backed by one.** `hallucinote prose-drift` and
  every scaffolded song's build close report an instrument, audio effect, MIDI effect or
  drum device named in `build.py` prose that the snapshot and DB don't carry, or automation
  the song lacks. Chord, Pitch, Random, Scale and Velocity count only when the prose uses
  them as a device (owner ruling 2026-12-22); a bare sentence opener such as "Random on
  the hats." is the one known miss. It reports only, and a reasoned waiver silences a
  legitimate mention.
- **#292 A: declared pan is paired with the measured stereo image**, beside width. The
  report's `SCHEMA_VERSION` moves to "2" (`width_realizations` became `image_realizations`,
  and #502's `masking_ceiling_hz` rides the bump), so a version-1 baseline can no longer be
  diffed. `/mix-review` and `/render-analyze` say so. Utility's pan is `Balance`, which the
  issue's name list missed.
- **#455: evidence retention.** `hallucinote evidence list|prune|pin|unpin` sorts every
  mix-review run as cited, reachable, pinned or working, and prunes only working runs. A
  run a decision cites lives in `measurements/`. The punk-fate "after" report moved there.
  The keep window, not a run's `db_seq`, holds a DB state: being the newest run for its
  state no longer protects a run outside the window, which is what makes `prune` bound
  growth in the normal one-run-per-build loop. Report selection and song enumeration each
  have one owner now (`takes.report_files` / `report_db_seq`, `workspace.enumerate_song_slugs`).
- **#261: reference curves, machinery only.** `reference.py`, the generator CLI
  (`hallucinote reference-curves`), `songs.genre` with `set_song_genre`, and
  `MixReport.reference_curve_delta`. No curves ship until a maintainer runs the generator
  on a licensed corpus; until then every song gets a skip naming the available genres.

**Tests changed, and why none weakened.** The tour-freshness pair lock reads the before and
after reports by explicit path; its count check became two stricter ones plus a baseline
link check. `test_width_realization.py` was renamed to `test_image_realization.py` with every
test kept (checked by name). The analysis-handler test compares against the report's
current `SCHEMA_VERSION` rather than a literal `"1"`. One retention test's expectation was
inverted by the `db_seq` decision above (a newest-per-state run is now prunable outside
the window); the reason is in its commit. Two version-mismatch hint tests and one push-CLI
test pin `/ableton-mode-switch` exactly as strictly as they pinned `/ableton-mcp-install`,
because #312 moved the remediation there.

**PENDING OWNER VETO:** the evidence retention check accepts `docs/tour.md` as a citing
surface for the shipped example only (a caller-supplied root, not a special case).

**Unverified:** #292 A's pan parameter names and centre display, queued in
`operator-verification.md`.

## Consumer note
none: migrated from the legacy change log, which held no consumer note; replace this line with the note if consumers need one
