---
schema: 1
type: fix
scope: release-log-roll
date: 2026-09-12
title: A release publishes its change log and resets it
---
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

## Consumer note
none: migrated from the legacy change log, which held no consumer note; replace this line with the note if consumers need one
