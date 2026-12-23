---
schema: 1
type: fix
scope: backlog-wave-1-review-fixes
date: 2026-12-22
title: Wave 1 review round: what the Critic and the native review found, fixed
---
The whole-branch review of wave 1 found five blocking problems and six warnings, and a
second reviewer found five more. These are the fixes.

- **Prose-drift now checks MIDI effects (#220).** A phantom Arpeggiator in `build.py`
  prose is reported like any other device the snapshot and DB don't carry. Chord, Pitch,
  Random, Scale and Velocity count only when the prose uses them as a device; a bare
  sentence opener such as "Random on the hats." is the one accepted miss (owner ruling
  2026-12-22).
- **Two CLIs opened song DBs without migrating them.** `derived` and `prune-tracks` now
  open through `init_db`, and a preference test fails on any other bare open in the engine
  or the MCP package.
- **A pull straight after a push no longer destroys a ramp that ends at its clip's end.**
  The exemption is narrow: the last step may fall short of the clip end by one step width
  only, so a fade flattened by hand in Live is still pulled.
- **Auditioning a later section's scene no longer rewrites bar 1.** Pull does not store a
  tempo or meter that a later section authors; it warns instead, and the push alert says
  to push again before a render. Not built: a tempo/meter check before the render itself.
- **`--verify-perform` no longer passes a flat lane on a repeating ride.** With two or
  more samples it first reads the two points that best rule out a flat lane.
- **Reference curves refuse a mismatched analysis window or format**, naming the setting;
  `analyze` turns the refusal into a skip.
- **One curve range, one image-control table.** `envelope_curve.curve_range` replaces a
  private duplicate, and `IMAGE_CONTROLS` replaces two parallel maps; an omitted field is
  an error at import.
- **The project rules file is inside its size budget.** `core.md` holds the rules that
  apply everywhere; nine area files beside it load when a matching file is read. No rule
  was dropped, and each rule's full earlier text is archived.
- **Docs**: the release process describes change fragments, not the single log; the
  refresh steps are in the order they must run.

Known and accepted for now: the melody lens reports a false contour finding on an
equal-peak arch. Wave 2 fixes it with loop-aware segmentation.

## Consumer note
A reference-curve manifest with no `window` field no longer loads; regenerate the curve
with `hallucinote reference-curves`, which writes it. No re-vendor into Live is
needed: the wire fingerprint is unchanged.
