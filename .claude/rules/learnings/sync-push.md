---
paths:
  - "src/hallucinote/sync/**"
  - "src/hallucinote/capture.py"
  - "tests/unit/sync/**"
  - "tests/unit/capture/**"
  - "skills/ableton-push/**"
  - "skills/ableton-pull/**"
  - "hallucinote_mcp/src/hallucinote_mcp/handlers/**"
---
# Learnings — sync-push

- Sync planner discipline: when emitting a `ToolCall` for an MCP tool with no `ALIASES_TODAY` entry, verify the actual MCP signature against the planner's args before considering the planner complete.
- Round-trip pull's default-detection rests on the external system's default — "NULL ≡ default" only works if you KNOW it: live-probe it, or narrow the pull to the default-INDEPENDENT case so it can't churn the store.
- Severity-tier surfacing channels at the source, not by location — when one channel carries operator signal and internal diagnostics, give the producer a distinct method per audience; don't filter by phase at the consumer.
- Removing a guard means re-raising its signal on the channel that reaches a human — in `sync/push` that is `plan.alert()` (drained into the push report), never `plan.warn()` (writes `PushPlan.notes`, never drained).
- The replacement for a removed refusal must DISCRIMINATE — condition on the affected cases, not the mere presence of the risky state — and its test asserts on `plan.alerts`; reading the plan object passes either way.
- An `*_index` field crossing layers must say PHYSICAL or ORDINAL where the boundary is specified — `ableton_links.ableton_index` is Live's physical `device_index`, equal to DB `position` only while unauthored devices sit last.
- Test the state where physical and ordinal index DISAGREE — in the window where a chain rebuild leaves the analyzer at the head, a writer that stored the position sent `set_parameter` to the neighbouring device.
