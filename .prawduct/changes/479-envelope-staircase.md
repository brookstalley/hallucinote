---
schema: 1
type: fix
scope: 479-envelope-staircase
date: 2026-09-22
title: A ramp reaches Live as a ramp (#479)
---
Live 12.4 draws envelopes only as steps, so the session-clip push wrote an authored
two-point `linear` ramp as ONE flat step at its first value, and the push reported
ok. `linear` is the DB default, so this was every ramp on the preferred route. The
push now renders ramping segments into a 1/16-beat staircase sampled from the
authored curve (`sync/envelope_curve.py`, a leaf both push and pull import). The DB
keeps the authored breakpoints: the staircase exists only on the wire. Pull asks
whether what Live holds is a step-sampling OF the authored curve. That covers any
step width, one unset stretch before a ride that starts mid-clip, and an older push's
bare points. So a pull after a push is a no-op instead of replacing two authored
rows with seventeen `hold` ones. A parity test holds the curve shapes to the
perform route's interpolator, and pull's check runs through that same function.

The alternative not taken is recorded in the module: Live 12.4's `create_event`
writes real curved segments on this route, and #298 plans that writer. Its write
round trip is unproven, so the staircase is what ships until #298 replaces it.

The plan-time "lossy on push" warn is gone; a note gives the resolution instead.
A ramp too long for the wire cap is sent with a wider step, and that is an **alert**
naming the resolution used, because it is a fidelity loss the author did not choose.
An envelope whose every value equals the target's DB static value is not written,
because Live discards it and the push would report ok over nothing. The push CLEARS
that target instead, so a ride an earlier push left in the clip stops playing. That
is an alert too. Pull still reads the envelope: an empty read-back is what push left,
so it is a no-op rather than a deletion of the authored row, and a ride someone draws
over it in Live lands normally. `hold`-only
envelopes go out exactly as before.

**Tests changed, and why none weakened.** Nine push tests asserted the full call for a
default-`linear` ramp sent as two points, which is the defect itself. They now pin the
staircase, written out from the lerp definition in the test rather than by calling the
renderer. The four lossy-warn tests became staircase-note tests on the same inputs; the
dedup one had to vary its values, because a `linear` envelope that never changes value
is no longer a ramp. The sample-window test now asserts its authored edges are a subset
of the wire points, which is its stated claim, rather than the whole list.

**Unmeasured:** the 1/16-beat step is a choice, not a measured Live limit, and the
flat-at-static alert rests on the #471 reporter's observation. Both have boxes in
`operator-verification.md` under #479.

**Review dispositions.**

**rev-20260923T000529Z-1d56ad11** — 2026-09-23T00:10:31Z

| Finding | Severity | State | Detail |
|---|---|---|---|
| R-1 | blocking | fixed | Pull still overwrites an authored ramp with the staircase when the ramp starts after its covering clip's start |
| R-2 | warning | fixed | Declining a flat-at-static envelope skips the clear that write_envelope performs, so a previously pushed ride keeps playing in Live |
| R-3 | note | accepted | Fixed, not deferred: holds_authored_curve now calls sample_authored_curve on pull's production path (confirmed by rev-20260923T001908Z-295ad401 under R-10). Recorded as accept only because that verify pass resolved against its own predecessor. |
| R-4 | warning | accepted | Fixed in 564f83ef: push clears a flat-at-static envelope and pull reads it, treating an empty read-back as a no-op and a drawn ride as an edit. rev-20260923T002349Z-7cc196e6 reviewed exactly that change with 0 findings. |
| R-5 | warning | fixed | pull/envelopes.py re-declares by copy two facts the staircase no-op depends on: the session-clip kind set and push's wire conversion |
| R-6 | note | accepted | The two predicates differ only for segments shorter than 1e-6 beat, which no authoring path produces; unifying them means reaching into the render verifier, which this change does not otherwise touch. Worth doing when that module is next opened. |
| R-7 | note | accepted | Fixed, not deferred: staircase_matches is gone; holds_authored_curve looks up held values by bisect and scans only the small authored list per change. Covered by rev-20260923T001908Z-295ad401. |
| R-8 | note | fixed-unreviewed | fixed in `.prawduct/artifacts/research-envelope-lom-gaps.md` |
| R-9 | warning | fixed | The staircase was chosen without recording #298's curved create_event write as an alternative, and the new module states a 'can't' that the project's own probe contradicts |
| R-10 | warning | fixed | scope-trace: pull's no-op match depends on the current step constants, not on the authored curve, and sample_authored_curve (the recorded design's comparator) has no production caller |
| R-11 | warning | fixed | Records Pass: operator-verification box 3 uses a probe that cannot fail. `exists: false` reads the same whether Live discarded the flat envelope or kept it |
| R-12 | note | accepted | #479 is marked shipped via /prawduct:backlog when this branch reaches develop, per the skill's when-to-mark-shipped rule; it is on the wave-1 integration branch until then. |
| R-13 | note | accepted | Recorded on #298 itself via /prawduct:backlog update: R9's gated warn is gone, and render_staircase / holds_authored_curve are what a curved writer replaces or keeps passing. |
| R-14 | note | accepted | Informational cross-check; no action requested. |
| R-15 | note | fixed-unreviewed | fixed in `.claude/rules/learnings/core.md` |
| R-16 | note | accepted | Informational priors listing; nothing re-raised. |

**16 findings** (1 blocking, 6 warning, 9 note) — accepted: 8, fixed: 6, fixed-unreviewed: 2.

**rev-20260923T001908Z-295ad401** — 2026-09-23T00:20:59Z

_No findings._

_Observations — read, not owed. Answering one is optional._

| Observation | State | Detail |
|---|---|---|
| O-1 | accepted | An incident figure inside the rule's own example; nothing reads it, and it is stated as approximate. |
| O-2 | accepted | Fixed anyway while the file was open for R-4: the helper docstring now says the write draws steps. |

**No findings** — a clean pass.
**2 observations demoted** — 2 answered. An observation gates nothing; answering one is optional.

**rev-20260923T002349Z-7cc196e6** — 2026-09-23T00:24:27Z

_No findings._

_Observations — read, not owed. Answering one is optional._

| Observation | State | Detail |
|---|---|---|
| O-1 | accepted | Docstring nuance only; the comment at the new branch states the rule. Fix when pull/envelopes.py is next opened. |

**No findings** — a clean pass.
**1 observation demoted** — 1 answered. An observation gates nothing; answering one is optional.

## Consumer note
none: migrated from the legacy change log, which held no consumer note; replace this line with the note if consumers need one
