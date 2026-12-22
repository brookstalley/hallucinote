---
schema: 1
type: chore
scope: backlog-wave-1-phase-0
date: 2026-09-23
title: "Wave 1, Phase 0: one mechanical lint sweep, and #243's event pre-landed"
---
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

## Consumer note
none: migrated from the legacy change log, which held no consumer note; replace this line with the note if consumers need one
