# Owner rulings

Dated rulings from the product owner, recorded verbatim in substance before the agent replies.
Newest last. A ruling here outranks an agent's memory of the conversation.

## 2026-12-22 — backlog wave 2 (owner: "yes to all — please proceed autonomously")

Given in answer to six numbered asks. Each ask and what the answer settles:

1. **PRs into `develop`** — the agent may open and merge PRs into `develop` as each backlog
   wave goes green, without asking each time. Never `main`, never a release. Standing for
   the backlog-wave work.
2. **Three repairs approved as a batch** — move the change record from `change-log.md` onto
   fragments, reconcile `.gitignore` with the session-file contract, and add the
   unloaded-plugin tripwire hook to `.claude/settings.json`.
3. **A Live session is on offer this week** — so wave C (work touching Live-executed code)
   is built now, and one attended sitting is planned: wave 1's verification entries starting
   with #487, then the probes for #535, #280, #240, #309, #531, #234 and #563.
4. **#455** — dropping the newest-per-`db_seq` protection is accepted, with `docs/tour.md`
   counted as a citing surface. The issue closes when wave 1 lands.
5. **#220** — MIDI effects are included in the build.py prose-drift check.
6. **#252 (scenario-eval harness)** — NOT settled. The ask was "should it continue?" with a
   recommendation to retire it, so "yes to all" reads either way. Nothing is retired or
   refreshed until the owner says which.

Also: "Protect your context, use subagents when necessary."

## 2026-12-22 — two lens rulings (owner: "Yes to both")

1. **Melody contour, whole line against phrases (#575)** — when a melody's phrases each
   match the declared contour but the line as a whole runs the other way, the lens still
   reports the mismatch, stating both measured facts (what the line does, what the phrases
   do). Phrase-level agreement never hides a whole-line mismatch.
2. **MIDI-effect prose-drift check (#220)** — the one known miss is accepted: for Chord,
   Pitch, Random, Scale and Velocity, a bare sentence opener such as "Random on the hats."
   goes unreported, because flagging it would flag every sentence that starts with one of
   those words.

## 2026-12-22 — norm health sweep approved (owner: "Yes to norm health")

The overdue norm health sweep (`/prawduct:janitor`) is to be run as part of this backlog
run. Timing was offered as "after wave 2 lands", so that it measures a settled tree rather
than one still being merged into; the owner's yes was to that offer.
