# Change Log — Hallucinote

<!-- Append new entries at the top. Each entry is a ## section.
     This file is separate from project-state.yaml to reduce merge conflicts
     when multiple branches add entries simultaneously.

     TAG-LINE FORM (canonical — the lifecycle tooling only reads this shape).
     One HTML comment at the HEAD of the entry body (before any prose), wrapping
     exactly this payload (NOTE: delimiters written as words, because a literal
     closing delimiter here would end THIS comment early — HTML comments do not
     nest, and that bug hid the paragraph below as visible body text):
         open-comment prawduct: type=<t> | scope=<tag> | release=<r> close-comment
     Pipe ` | ` separates keys; keys are freeform (unknown keys are preserved).
     A tag line placed after prose is treated as body text, not metadata.

     RETIRED KEYS — do not write these on a NEW entry. `chunks=<a,b,c>` (a COMMA
     list, never pipe) and `status=<s>` are both documented RETIRED in the
     plugin's lib/change_log.py: the derived-view regenerator that read them is
     gone and no gate, view or lint consumes either value. They are listed here
     only because older entries carry them and are preserved verbatim — this
     paragraph exists because the form above USED to advertise both, which is
     how a new entry came to be written with an invented `status=complete`.

     RELEASE VOCAB for in-flight work: an entry sitting on develop with no release
     cut carries NO `release=` key at all — that ABSENCE is the release-pending
     state, and it is what `check-releasability` enumerates. At release cut, ADD
     `release=vX.Y.Z`. Do not write a placeholder: the checker treats ANY value as
     "already released", so `release=unreleased` silently drops the entry's whole
     scope out of the pending set and the work never ships. (This supersedes the
     VEW-9QH4 placeholder convention, which four entries followed until 2026-08-10
     — the checker rejects it outright. Omitting the key satisfies the same
     original concern: no version is pre-bumped, and nothing is mislabelled as
     already shipped.) -->

## 2026-09-23 — Wave 1, Phase 2: no SQL runs outside `db/` (#486)

<!-- prawduct: type=chore | scope=486-raw-sql-reads -->

Every read in `src/hallucinote` now goes through `db/queries.py`, the read surface most
of the package already imported. Eight sites had been duplicating an existing function,
two of them the envelope-planner JOIN that `get_device_parent_chain` was written to
replace. The rest got new functions, each moving its SQL verbatim, so they return the
same rows in the same order. Three commits land it, so a bisect stays useful: the pure
substitutions, then the new functions, then the one behaviour change.

That change: `song-context --track` looked a track name up across every song in the DB
and took the first row, so a same-named track in another song could win. It now resolves
within the song named for the DB's directory, or else the DB's only song. When neither
settles it, it refuses and points at `--track-id`.

`tests/preferences/test_no_raw_sql_outside_db.py` closes the class. It walks the AST and
fails on any SQL call outside `db/` that no named exemption covers, and on an exemption
that no longer matches anything. There are three exemptions, each carrying its reason in
the test. The first is `markdown_refs`' projection rebuild, which is admitted for literal
writes only, so a read added there still fails. The second is `paths.song_dir_for_conn`'s
`PRAGMA`, because `paths.py` must import without `db/`. The third is
`sample_lens.constant_meter_rows`, which reads no database. The issue expected only the
first. The inventory had also grown from the issue's 22 sites to 32 by the time this ran.

The preferences norm and `data-model.md` § Direction now carry the read half with its own
reason: one place to find, fix and scope a query. The write half is unchanged.

## 2026-09-23 — Wave 1, batch 2: six more items, and the report schema moves to version 2

<!-- prawduct: type=feature | scope=backlog-wave-1-batch-2 -->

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
  every scaffolded song's build close report an instrument, audio effect or drum device
  named in `build.py` prose that the snapshot and DB don't carry, or automation the song
  lacks. MIDI effects are left out (their names are common words), so a phantom
  Arpeggiator is not caught: PENDING OWNER VETO. It reports only, and a reasoned
  waiver silences a legitimate mention.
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

## 2026-09-23 — Wave 1, batch 1: six backlog items land in parallel

<!-- prawduct: type=feature | scope=backlog-wave-1-batch-1 -->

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

## 2026-09-23 — Wave 1, Phase 0: one mechanical lint sweep, and #243's event pre-landed

<!-- prawduct: type=chore | scope=backlog-wave-1-phase-0 -->

ruff now enforces `I001` (grouped, sorted imports) and `UP` (PEP 604 unions, modern
imports) (#487). They landed as one `ruff check --fix` commit that reproduces
byte-for-byte from its parent, listed in `.git-blame-ignore-revs`. The full `E` set stays
off: every finding it would add is E501, and none is autofixable. Five sites where the
rewrite would change a runtime type object carry a reasoned `noqa`. The sweep touches
Remote Script fingerprint paths, so **a re-vendor is required** before the next Live
session (`operator-verification.md`).

A first version held the Live-vendored MCP package to a Python 3.7 lint target, on a
docstring's word that Live 11 was supported. The README supports Live 12 only (Python
3.11), and the package already needed 3.8, so the override was dropped and the stale
claim removed.

`BREAKPOINTS_REPLACED_IN_SPAN` was registered ahead of #243's mutator, so parallel
branches never both append to `events.py`. The report `SCHEMA_VERSION` bump the plan
also meant to pre-land was dropped: bumping it with no schema change would make every
existing report un-diffable (`compare.ensure_comparable`).

## 2026-09-22 — A ramp reaches Live as a ramp (#479)

<!-- prawduct: type=fix | scope=479-envelope-staircase -->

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
## 2026-11-09 — The suite runs on testament's container pool; numba's shared JIT cache no longer segfaults it

<!-- prawduct: type=chore | scope=testament-onboard -->

The repo now runs its tests on a testament pool (`testament run`) as well as by
hand. `.testament.toml` declares a container project that runs the same full
no-path suite CI runs, in `.devcontainer/Dockerfile`: `python:3.12-slim` plus
uv 0.11.8, both digest-pinned, non-root, with `git`, `tar` and `procps`.
`[setup]` syncs the workspace exactly as CI does
(`uv sync --all-packages --all-extras --locked`). `docs/testament.md` carries
testament's agent-instructions block, and `CLAUDE.md` points at it.
Testament is now the default for every test run: prawduct's declared
`test_command` is `testament run --junit-xml={junit_xml}`, so governance evidence
comes from the pool too, and `project-preferences.md`, `CONTRIBUTING.md` and the
2026-11-09 design decision say so. Local `uv run --frozen pytest` is the fallback.

The first pool run crashed nine librosa/numba audio tests with SIGSEGV (exit
139). The testament session diagnosed the cause: numba's on-disk JIT cache in
site-packages is written without a lock, so concurrent cold pytest processes
sharing one venv can point a signature at another signature's native code,
which numba loads unchecked. The crash showed 16 times per pool run with or
without testament's recorder, and 0 times with the fix. The fix: the root
`conftest.py` gives each pytest process its own `NUMBA_CACHE_DIR`, unless one is
already set. The race is the likely cause of the "unstable in containers"
notes that kept audio opt-out; those notes (root `conftest.py`, the `audio` marker in `pyproject.toml`) are corrected. A guard test (`tests/unit/audio/test_numba_cache_isolation.py`)
pins that numba reads the exported directory. A separate local crash is NOT
fixed: on macOS, a fresh venv segfaults numba tests under `pytest -n 2` or more,
with develop's conftest too, while `-n 1` passes; the pool does not hit it.
Full pool run after
`testament reset hallucinote`: 6636 passed, 2 skipped.

**Consumer note:** none; this is a test-infrastructure change. Each pytest process now JIT-compiles
librosa once, which costs about 1.5x the audio tests' time; an explicit
`NUMBA_CACHE_DIR` opts back into a shared cache.

## 2026-09-21 — Learnings move into the harness-loaded rules directory

<!-- prawduct: type=chore | scope=learnings-migrate-3.6 -->

Prawduct 3.6.1 loads standing rules from `.claude/rules/learnings/`, so the
102 rules in `.prawduct/learnings.md` were not in context for any session until
they moved. `prawduct-hook learnings-migrate --apply` wrote them to
`.claude/rules/learnings/core.md` (no topic mapped to an area glob, so all are
core). The tool does not carry the `learnings-detail.md` incident narratives
forward, so they are archived verbatim at
`.prawduct/artifacts/archive/learnings-detail.md`, where the two rules that cite
their narrative now point. Migration also dropped the space before three
leading-dot tokens (`.gitignore`, `.amxd`), restored by hand. References across
docs and comments now name `core.md`, except two comments in
`hallucinote_mcp/.../handlers/`: those files are in the MCP wire fingerprint, so
a comment edit would force a re-vendor; the quoted rule titles still resolve. `project-state.yaml`'s artifact
entry and the `.gitattributes` note on why learnings are not union-merged now
name the new home.

## 2026-09-12 — A release publishes its change log and resets it

<!-- prawduct: type=fix | scope=release-log-roll -->

The roll had an unsatisfiable rule and so it was never really done. Step 1 of the
release procedure said to move the oldest entries out "until the live log is
comfortably under the ceiling, keeping the last few releases for context" — and one
release of entries is larger than the whole 55 KB ceiling. Both halves could be
honoured exactly and still leave the log 2.5× over, which is what happened: v1.9.0
shipped and `change-log.md` stood at **142 KB**, 25 tagged entries of it, against a
55 KB nudge that then fires every session and means nothing.

**The fix is an ordering, not a redesign.** The reason the shipped entries could not
simply be folded at stamp time is real but narrow: `plan-backfill` reads `scope=` and
`release=` out of `change-log.md` (`lib/plan_backfill.py` → `shipped_scopes`) to decide
which build plans retire, and `check-releasability` reads it too. Fold at step 1 and the
plan sweep two steps later sees nothing to archive. So the roll moves to the **last act
of step 3**, once both hooks have read what they need — and then nothing downstream
wants those entries at all.

**The rule is now "every entry carrying `release=`", not "enough to get under the
ceiling".** A release publishes its entries and resets the file to its header. That
makes the file's size mean something it did not mean before: it measures *unreleased*
work, so the oversized nudge becomes a real signal that a lot is unshipped instead of a
guaranteed post-release artifact. The one safety assert is unchanged and is still the
only failure this step can cause — never move an entry without a `release=` key,
because that absence IS the release-pending marker.

Applied to the v1.9.0 backlog in the same change: 24 entries folded, `change-log.md`
**141 KB → 15 KB**, and both hooks verified to read identically across the move
(`check-releasability` still 1 release-pending scope; `plan-backfill` still names the
same one plan it refuses).

**One entry is held back by hand, and it is the known gap.** `scope=SMP-6V2K-W2` is
tagged `release=v1.9.0`, but its plan has an unticked operator-gated chunk (Chunk 17,
the Live session) that `plan-backfill` rightly refuses to archive without a person. The
archive is invisible to `shipped_scopes`, so folding that entry would leave the plan
with no automatic path to retirement ever. It stays in the live log until the chunk
closes. That blindness is a prawduct limitation rather than a Hallucinote one and is
filed upstream; the release doc now names the manual recovery
(`archive-plan --state completed --release vX.Y.Z`) for anyone who hits it.

Also corrected while here: the release checklist still told the operator to write
`status=shipped | release=vNEW`, and `status=` has been RETIRED since the derived-view
regenerator was removed — no gate, view or lint reads it, and the change-log header
documents it as a key not to write on a new entry.

## 2026-09-12 — One bar ruler: the arrangement places against the meter map

<!-- prawduct: type=feature | scope=meter-map-ruler -->

#566, and #567 with it. Hallucinote carried **two bar rulers**, and the schema
said so outright: `map` — a position resolved through `time_signature_map`,
which is how push resolves every bar position — and `uniform` — bars
accumulated against ONE `beats_per_bar` by `hallucinote.arrangement`, which
never read the map. They agree until a meter change, and `Arrangement`'s own
docstring predicted the failure it could not fix: in a 4/4 song turning 7/4 at
bar 9, the authoring class put bar 13 at beat 48 and push put it at 60.

On `alien` that was not hypothetical. One hand-placed 7/4 bar at 86 put an
instrument in the wrong place, and the song was rescued by spelling every
downstream section as `bar N + 0.75` against a 4/4 map — 89.75 and 113.75 for
chorus3 and the outro, which resolve to the right absolute beats and to the
wrong bar numbers forever.

**The deliverable was never a meter system.** The DB has accepted an arbitrary
map since #221 and push has always walked it. It was retiring the second ruler.

**`hallucinote.meter` is the one ruler**, a leaf module importing nothing else
in the package — which is what lets the authoring side and the sync side share
it without either depending on the other. `MeterMap` owns every bar↔beat
conversion; `sync.geometry` keeps its row-shaped signatures and delegates the
arithmetic. Extracting it fixed a latent inconsistency the two sides had between
them: the forward walk took the first map point's meter for the bars before it
while the inverse assumed 4/4, so on a map with no bar-1 row the pair were not
inverses. They are now, and a test says so in both directions.

**The arrangement declares the song's meter** — `Arrangement(meter="7/4")`,
`meter_change(at_bar=86, meter="7/4")`, or `section(..., meter="7/4")` as sugar
for a point at that section's start bar. A meter persists until the next point,
because that is what a map means; a borrowed bar is two points, not one, and the
docstring says so with that example. `plan()` walks the map, `PlacedSection`
carries `start_beat` and `length_beats` resolved through it, and
`beats_per_bar=` survives as the scalar spelling of the bar-1 default because a
song passes it.

**`materialize()` writes the declared map and then refuses to disagree with the
song.** The check runs BEFORE the write, and the reason is the bug the test
caught: `add_time_signature_point` UPDATES the row at a bar it already holds, so
an arrangement declaring 4/4 at bar 1 would have silently overwritten a song
declaring 3/4 there and read back perfect agreement. Every point the song
already holds must be one this arrangement declares, identically. Nothing in the
tree writes `bar_ruler="uniform"` any more — a test greps for a writer and
expects none — and the push planner's detector keeps it as provenance on rows
written before this.

**The read side landed with it**, per the BOTH-SIDES rule. The cost was far
below the 138 `beats_per_bar` call sites #566 sized it at, and the reason is
worth recording: most of those are not the song's ruler. The 74 in `generators/`
are a *pattern's* bar length — a per-call parameter a 7/4 bar should be able to
set freely. What genuinely mis-graded an odd bar was the four arrangement
bridges (three of which became correct for free once `PlacedSection` carried
beats) and one strong-beat predicate, which now reads the bar the note is in:
a 7/4 bar's strong beats are its 1 and its 4.5, where `start % beats_per_bar`
called its beat 4 strong because 4 divides the *song's* bar length.

**MIGRATION — `hallucinote.melody` breaks, deliberately and without a shim.**
`SectionMelody.beats_per_bar` (a float) becomes `bars` (a `BarGrid`), and
`analyze_harmony_fit(..., beats_per_bar=)` becomes `bars=`. Four songs in the
separate `hallucinote-songs` repo construct `SectionMelody(...)` directly and
none passes either keyword — every one relies on the 4/4 default, which
`bars=None` reproduces exactly — so nothing needs migrating today. A song that
does pass one changes:

    SectionMelody(..., beats_per_bar=n)
    ->  SectionMelody(..., bars=MeterMap.uniform(n).grid_for(start_bar, end_bar))

No compatibility shim: a scalar cannot say whether 3 beats is 3/4 or 6/8, and
accepting one back would re-admit the ambiguity the grid exists to remove.

One behaviour the grid had to be taught: `start % beats_per_bar` extrapolated
past the end of a section forever, and a grid that stopped at its last bar line
would silently re-grade any note overhanging the section's declared length —
which nothing filters, so overhanging notes are ordinary. The grid continues
the last bar's own meter instead.

**#567 — the alert stopped advising despair.** `plan_push_time_signature_map`
is the one place Live's meter reach limit is stated, and its advice — "the felt
meter has to live in note placement and accent" — predates #221 and was the
opposite of what the owner actually did for `alien`. It now says playback is
unaffected (every position is authored in absolute beats, which is the unit Live
anchors content in), names what is actually lost (Live's ruler and metronome),
and lists each non-bar-1 point as `bar N -> num/den` in bar order as an offered
hand-add. The reach limit itself is still stated, on the same channel — and so
is the open question: the alert says in as many words that whether inserting a
meter change leaves already-placed content where it is has not been checked
against a real set, and names the two-second check. It is the one place this
reaches a human, so it may say what is known and not what is assumed.

**One assumption is unsettled and is enqueued, not waived.** R1 rests on Live
anchoring arrangement content in beats, so that adding a meter change relabels
the ruler without moving what is placed. It gates the *advice*, not the
placement — the engine is correct in absolute beats either way — and
`operator-verification.md` METER-0912 is the two-minute check against `alien`'s
own set.

**Not in this branch, deliberately:** re-authoring `alien` on the map. It is
#566's last acceptance criterion, it lives in the separate `hallucinote-songs`
repo, and the owner declined it here.

**What the cumulative review changed, beyond paperwork.** Two findings were
worth the round. The first: the bundle moved the ruler in `src/` and amended the
design artifacts, and left every document that *instructs* the composing agent
still describing the two-ruler world — `docs/song-authoring-conventions.md`
(cited by seven skills) told an author "there is no setting that makes them
agree", and `skills/song-new` told it to carry the meter as felt groove. A
composing agent reads those, not the code. Swept.

The second: the R4 guard was point-in-time. `materialize()` checks map agreement
when it runs, so meter written AFTER positions exist was unguarded — and worse
than before this change, because those rows now carry `map` and push's
divergence detector drops `map` rows by design, where the same song's rows used
to say `uniform` and raise. Closed where the map changes rather than where the
positions are written: all three `time_signature_map` mutators — add, update and
remove — warn when a meter write actually moves an existing position's resolved
beat. The guard asks whether beats MOVE, not whether the map was touched; the
first cut asked the cheaper question and fired on four existing tests, which is
what a warning every build prints looks like before you catch it.

It covers all three because the finding was a CLASS and the first fix covered
one member — which the verify pass said out loud rather than passing.
`update_time_signature_point` has a live caller in `sync.pull.mix`, so an
`/ableton-pull` that changed a song's bar-1 meter would have re-timed an already
authored arrangement down the path nothing watched. That is why the guard takes
the RESULTING map rather than a point: a removal and a numerator edit are
ordinary members of it, not special cases.

## 2026-09-09 — A sample is now something the music can be derived from
<!-- prawduct: type=feature | scope=SMP-6V2K-W2 | release=v1.9.0 -->

SMP-6V2K wave 2, built by eleven parallel delegates on a file-disjoint partition and three
more in a second wave, integrated on `plan/smp-6v2k-w2`. What a song can now do with a
sample beyond placing it: **keep it** — `hallucinote asset add` normalizes a file under
`assets/sources/` and records its provenance in `assets/manifest.json`; `derive(line, ...)`
in `build.py` runs a recipe (trim, fade, normalize, reverse, pitch shift, stretch-to-bars,
chop-at-onsets, carve / vocode against a symbolic or measured reference) into a
content-addressed cache under `assets/derived/`, so a `reverse=1` row places the reversed
file in the session and the arrangement; **hear it** — a second audio front door
(`audio/sample_io.py`) and feature streams in seconds mapped to beats through the clip's
placement (F0, formants, energy and spectral descriptors, onsets and phrases), detectors
with musical gates, a follower generator that turns a contour into a part with the key as
a parameter, and `hallucinote sample-lens` / `/sample-lens` rendering the reading against
bars; **play it** — a Simpler row's `audio_file` is assigned on push (`assign_sample`, a
new `ableton_device` action; the wire fingerprint flipped) and captured back; and the mix
report can carry a per-turn speech-over-bed measurement (`speech_track=`), numbers only
under the 2026-08-10 analyzer-freeze ruling. Wave-1 leftovers closed: pull links the
audio clip it ingests (#507), the clip mutators refuse slot 0 (#473). Deferred at
dispatch: source separation (#266). The Live session (sampler, reverse, the #509 and
Sampler probes, the first hearing) RAN on 2026-09-09 against Live 12.4.5 —
`operator-verification.md` has it box by box and `lom-probe-results.md` rows
21-31 hold each verdict with its literal response. Sampler assignment and its
idempotence, the hand-drop capture round trip, and reverse in both the session
and the arrangement all passed. Two things did not and are recorded as open:
the symbolic carve was never pushed, and the first hearing's musical result was
not accepted by the operator ("it does not really read as tracking") — the
pipeline ran end to end on real material, the music did not land. R6.2 was
decided by ear: **Rubber Band**, which commits the R4.3 path to a non-Python
binary dependency. The CLIs shipped are `asset`, `derived`, `sample-lens` and
`stretch-ab`.

`SCHEMA_VERSION` does not move (D17): `SectionReport.intelligibility` defaults to `None`,
so a reader written against `"1"` still loads a report that carries it and still means the
same thing by every field it already knew. The bar for a bump is a change to what an
existing field MEANS, because bumping makes every existing report un-diffable
(`compare.ensure_comparable` refuses across versions).

One-time cache churn to expect: a file derived through `derived.derive` or a
`Recipe` before this landed was addressed without its reference fingerprint, so
it now resolves to a different address and the old file becomes an orphan.
`hallucinote derived prune` will list a long set the first time after this
change — that is the fix working, not a defect, and every file in it is
regenerable from its source and recipe.

`hallucinote derived prune` reads what the song's clips and devices point at, which is a
mixed set — a song references its ingested sources as well as its derived files — so an
addressed path naming nothing in the cache keeps nothing rather than raising. It refuses
outright when it cannot read the song's DB at all: an empty reference set is
indistinguishable from a complete one at the point where it would condemn every file in
the cache, and only one of those is an answer.

Tests consolidated: `test_reverse_is_refused_loudly_but_the_clip_is_still_placed` into
`tests/unit/sync/test_push_clips_reverse.py`, which pins the contract that replaced it;
three fixtures that used `slot=0` incidentally now use 1. `recipes.prune`'s contract
changed deliberately: it raised on an addressed path that named no derived file, which
contradicted its own docstring and made the CLI traceback on any song with a source.

## Older entries

Everything shipped in **v1.9.0 and earlier** lives in
[`change-log-archive.md`](change-log-archive.md), verbatim and unedited. It was moved
there, not deleted — git carries the full history either way. The release an entry
names, not its date, is what says where it lives.

**This file resets at every release.** The roll is the LAST act of the release
procedure's step 3 — after `plan-backfill` and `check-releasability` have read the tags
they need — and it moves *every* entry carrying a `release=` key, leaving this file
holding just its header plus whatever is release-pending. So the size of this file
measures **unreleased** work, which is what makes the `oversized_file_threshold_kb`
nudge worth listening to. See `docs/release-process.md` → step 3, *Roll the log*.

**Nothing release-pending is ever archived.** An entry with no `release=` key IS the
release-pending marker (see the format note at the top of this file), so the roll only
ever moves entries that already name the release that carried them.

One deliberate exception is held back by hand: **`scope=SMP-6V2K-W2`** is tagged
`release=v1.9.0` but stays above, because its build plan has an unticked
operator-gated chunk and `plan-backfill` reads `scope=`/`release=` out of THIS file
only — folding it would strand the plan with no automatic way to retire it. It rolls
once that chunk closes.
