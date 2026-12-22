---
paths:
  - ".prawduct/**"
  - "CLAUDE.md"
  - "docs/release-process.md"
---
# Learnings — governance

- A norm sweep must ask WHICH SIDE moved — the remedies are opposite: when the norm's why does not reach the sites it condemns, the statement drifted; when the why reaches them exactly, the code drifted.
- Amending a norm to match your own code, and refactoring code to satisfy wording nobody would write today, are both failures — both fixes are always available, so decide which side moved before reaching for either.
- Never rewrite an archived record to satisfy a live-surface check — that falsifies the record, which is the thing the check exists to protect.
- Human-authoring boundaries split the chunk — if a deliverable needs a proprietary editor (`.amxd`, Logic patch, image), split it BEFORE building: Claude lands contract + driver + verification math, a human the binary, Claude verifies + Critic.
- A backlog sweep parallelizes when you cluster by file-area and VERIFY-against-current-code before each fix — file-disjoint clusters, ONE workflow, one agent per area; refs drift, items get fixed out-of-band, framings can be backwards.
- Sweep collision rules: each agent edits only its area and CREATES new test files, never appends to a shared one; exactly ONE cluster owns `@given`/`@settings` edits; only the orchestrator touches backlog/change-log/build-plan.
- A build-plan "match the existing X" instruction can cite a precedent that doesn't exist — open X and confirm it does what the plan claims before mirroring it; following it blindly propagates the error or drops the real requirement.
- Build-plan chunk headings must be `### Chunk <id>: <name>` (h3 + colon), not `## Chunk X —` (h2 + em-dash) — `verify-chunk-refs` keys on both and reports "chunk not found" even when the Status title byte-matches.
- A criterion built from a symptom COUNT can fail by being satisfied — re-derive it per-symptom before treating a partial pass as failure; some of the symptoms may be the tool being right.
- Narrowing a norm right after review finds you violating it is the tell — stop: that amends the rule to fit your own work, and "the corpus violates it" is evidence about the corpus.
- Record who actually decided each clause of a norm, ship a narrowing as PENDING OWNER VETO rather than ratified, and let the owner rule — only the pending-veto record made one later rejection possible.
- A discriminating test must be run against the examples it is meant to separate — apply an operational test for a judgment call to your own banned AND permitted examples before shipping it; one that sounds discriminating can invert.
- A rule restated in N carriers is a rule that will drift in N-1 of them — restate it ONLY in its home artifact and have plan and change-log point at it; an archived plan's stale copy outlives the source.
- An append-only file whose sections share boilerplate cannot be edited by matching that boilerplate (a change-log's `**Re-vendor: REQUIRED.**`, a runbook's `## Rollback`) — splice by index against a parsed structure.
- Verify an edit to a repeated-entry file by re-deriving its structure after the LAST edit, not by reading the spot you touched — a verified repair was undone by the next edit in the same session.
