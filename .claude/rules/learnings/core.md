# Learnings — core

**Reading a rule is not applying it.** For any rule below that bears on the decision in front of you, name the rule and say what it changes about that decision — or say that it does not apply, which is also an answer.

Each rule is one line of at most 250 characters. This file is capped at 12 KB, so a new rule is paid for by merging or retiring one, or goes in an area file.

Rules for part of the tree live beside this file, loaded when a matching file is read; open the one that fits before work that reads none: `live-api` (Live, Remote Script, MCP handlers), `m4l`, `sync-push`, `db`, `audio-analysis`, `composition`, `testing`, `governance` (plans, norms, records), `plugin-tooling` (skills, hooks, install).

- A recorded "can't" is a dated claim — re-verify (platform OR code) before designing around it; when a user or your own reasoning challenges a recorded limitation, VERIFY against the live system before defending from the artifact.
- External platform/LOM verdict ("X is not supported / forever-manual"): RE-PROBE the platform directly — verdicts are VERSION-SENSITIVE, an update can silently fix a true one, and the stale "can't" spreads into code, skills and workarounds.
- Treat any probe-confirmable platform/API fact as must-verify, never recall, and record the build a capability claim was verified against — a build-less verdict is untrustable on a later build.
- Internal stale comment/docstring asserting a limitation of OUR OWN code: verify against the actual code path before believing it — code outgrows its comments.
- A green change-log/PR gate is not a pushed gate — gates read LOCAL commits, `gh pr merge` squashes ORIGIN: re-push after any commit before merging, above all the change-log entry a gate just forced (PR #540 merged without its entry).
- Before merging: `test "$(git rev-parse HEAD)" = "$(git rev-parse origin/$(git branch --show-current))"` — refuse to merge unless they match.
- After merging, read the merge commit's second parent (`git log -1 --format=%P`) and confirm it is the commit you reviewed, not merely a commit on your branch.
- Treat a `git branch -d` refusal on a branch you believe is merged as a finding, never as friction — reflexive `-D` would have destroyed the only copy of an unpushed commit (PR #540).
- Newly enabling a capability doesn't update the guards that predated it — grep for every skip, carve-out and comment keyed on the old "can't" and audit it: the master-track exclusion became a bug once master chains were pushable.
- A "trivial" fix can key off a value another layer's policy depends on — trace the field's consumers first: always bumping `updates_written` to 1 would have defeated the stale-lane gate that reads 0 as "re-perform".
- Pattern sweeps are tree-wide or they don't count — when changing a convention (a kind, name or shape), grep every reference before declaring the sweep done; a partial one ships self-contradicting docs.
- A finding that says CLASS is telling you it is a sweep — its file list is examples: re-run the finding's own reason as a search and fix what that returns; fixing only the named sites leaves the silent path open.
- When a doc or duplicated contract IS the deliverable, lock it with a drift/parity test — doc ↔ source in both directions, or every duplicate emits the identical thing; it only stays true if a test exercises it.
- A staleness/version signature must be content-derived (hash the source), never hand-bumped — a forgotten bump is the exact failure the signature exists to catch.
- Freezing a shared interface? Census every consumer against authoritative sources first — code and platform API, not memory or a count — to find one needing what it can't express; "5 node features" missed ~3 shipped and forced wire changes.
- When the user asks "is there a 6th/7th hiding?" about an interface you are freezing, that IS the consumer census — do it; an incomplete one bakes in a gap that forces a re-flip.
- An honest read-back of the wrong property is the hardest bug to see — when a write should change a BEHAVIOUR, verify the realized effect, not the property you wrote; ask at design time which property the behaviour actually reads.
- Link, don't summarize — when an artifact needs a fact that lives in another artifact, file or code path, link to the source; don't restate the fact in this artifact's prose.
- Splitting a monolith into a package: the facade contract is every name, private ones included — BEFORE moving anything, grep the whole tree for every name imported from it; `__init__.py` must re-export them all.
- A behavior-preserving module split adds zero tests and changes zero test files — the suite is the oracle; a break is a missing re-export or a circular import, never a reason to touch the test.
- When a capability ships, audit the planning + intent artifacts (vision, conventions, per-song annotations, intent docs) — stale intent actively misguides the read-side tools that consume it.
- Detect a running process with the framework's probe (`python -m hallucinote_mcp.cli preflight` → `live.is_running`) or `pgrep -x "Live"` — never `ps | grep name`, which counts the grep itself.
- The toolkit removes bookkeeping — its absence is never a limit on the art: hand-author what's missing (notes, breakpoints, chains are plain lists) or build it; never scope the request down or silently substitute a lesser effect.
- A file-mutating tool that errors mid-run is not a clean no-op — VERIFY the file's actual state before retrying or proceeding; a crash can leave a partial mutation with real data loss, not a rollback.
- For bulk structural edits (section moves, reindents, multi-item status flips) prefer a deterministic, idempotent script you can re-verify (parse → transform by id → assert no dupes/leaks) over an LLM multi-edit that can die halfway.
- In a git worktree, pin `pythonpath` in pytest config (root `["src", "hallucinote_mcp/src"]`; hallucinote_mcp `["src", "../src"]`) — else the primary's editable `.pth` makes bare `pytest` and every hook silently test the PRIMARY tree.
- Never `pip install -e` inside a worktree — it repoints the SHARED editable install that the live `--plugin-dir` MCP server serves.
- A bug report's proposed fixes may be PARTIALLY shipped by a later, unrelated feature — grep the CURRENT code for EACH sub-fix before sizing and reframe the residual honestly (twice a "ready" item was 60-80% done).
- Critic-clean is not PR-ready — still run the independent PR reviewer before merge: Critic judges the diff in isolation; the reviewer catches unchanged-but-should-have-changed siblings and "hypothetical" edges that are reachable.
- A structural gate that keeps getting carved around needs escalation, not another carve-out — when the same broken hook recurs across PRs, get it fixed upstream; every exception trains you to override the gate.
- Guards sharing one unverified premise don't corroborate each other — checks derived from one source file are wrong together: an incomplete render yields a short but valid WAV that every derived guard agrees on.
- A comment asserting how an external tool fails is a test, not a comment — pin it if a guard rests on it: ffmpeg on an out-of-range seek exits 0, stderr empty, with ~428 bytes of valid mp3, so re-measure duration, not non-emptiness.
- Verify a from-scratch reproduction, not a re-push onto matching state — push into an EMPTY target: matching state skips the work and reports OK, hiding bugs that no re-push or code reading had found.
- A test you have not seen fail is not evidence — plant the failure: verify each guard or scanner RED on what it should catch, and that it does not OVER-drop legitimate fixtures; a scan can look thorough and match nothing, forever.
- Prose naming a mechanism reads as a decision — when a stage cannot decide, mark it explicitly OPEN: DESCRIBED-BUT-UNBUILT is the one defect class with no symptoms; the build runs clean and the push reports OK.
- Check whether a rule describes the tooling before obeying it — when a written rule and the implementation disagree, verify which one describes THIS repo and record the departure rather than silently matching either.
- `skipped (idempotent)` is two different outcomes wearing one word — work already done elsewhere, or a precondition probe that failed; only the warnings separate them, so read the warning block before concluding anything.
- A delegate in a shared clone must never `git stash` — the stash is per-CLONE, so a `pop` reaches into another session's uncommitted work undetectably; read a pre-fix baseline with `git show HEAD:<path> > <path>`.
- A backlog item is a claim with a timestamp, not a finding — read the code it describes before building: three of six items in one audit were wrong about it, and an audit repeating an item's framing inherits its errors.
- A report that documents two measurement passes is documenting which one you may cite — find the pass the production path corresponds to before believing the headline; the refutation can sit inside the report.
- Run the type checker the way CI runs it, or its green means nothing — `uv run --no-sync mypy`, no file arguments, never `mypy <files I touched>`: per-file runs hid a develop error for a day and a half behind three branches.
- Any whole-project gate (a linter with per-directory rules, a suite with cross-module fixtures): check what the gate checks, or do not call it green.
- A segfaulting suite reports a SMALLER suite — a total far below the last known, or xdist `INTERNALERROR ... KeyError: <WorkerController>`, is a crash: a worker died and every test it held went unreported.
- A delegate's "proposed" deviation is a claim — test its boundary before integrating: run the case where the new rule changes the outcome; three plausible ones in one wave (2026-09) were defects.
- A collision/ordering guarantee needs a test per visit-order, and a single pass can't encode "this class always wins" — claim all of the winning class in a PRE-PASS before the rest, and test BOTH visit orders.
- Pulling enforcement earlier shadows a downstream guard — flip the tests that asserted the downstream error to the new, earlier one, AND add a raw-bypass test that still exercises the shadowed layer, or its coverage rots.
- Detection that replaces a user question must enumerate every state the user would have known to mention — including the ones that look the same from outside.
