---
paths:
  - "src/hallucinote/**"
  - "tests/unit/db/**"
  - "hallucinote_mcp/src/hallucinote_mcp/server.py"
  - "hallucinote_mcp/src/hallucinote_mcp/server_side/**"
---
# Learnings — db

- A new authorable event kind must be registered in the tombstone-protection map — `_LATEST_ACTOR_EVENTS[<row_kind>]` in `build.py`; else a build-owned row with only that `sync`/`llm` edit is silently CASCADE-deleted next `build_session`.
- The schema canary checks column PRESENCE, not column DEFINITION — keep the `schema.sql` CREATE TABLE and `_ADDED_COLUMNS` clauses identical BY HAND, or fresh and migrated DBs silently enforce a different type, CHECK or FK.
- Open an existing song DB through `init_db` (migrate-on-open), never bare `connect()` — added columns migrate ONLY there, so a DB from an earlier release reads stale and crashes with `IndexError: No item with that key`.
