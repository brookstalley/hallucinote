---
paths:
  - "src/hallucinote/{audio,spectral,features,assets}/**"
  - "tests/unit/{audio,spectral,features,assets}/**"
  - "hallucinote_mcp/src/hallucinote_mcp/server_side/**"
  - "src/hallucinote/tools/captures_cli.py"
  - "tools/**"
  - "skills/{render-analyze,mix-review}/**"
---
# Learnings — audio-analysis

- DSP with a detection front-end: calibrate against real cases, don't assert from intuition — run them through the actual pipeline and read the numbers BEFORE writing assertions; onset/pitch/beat detection has latency and failure modes.
- A DEFECT detector's negative control must be real program material, not clean fixtures — a synthetic corpus is structurally incapable of containing the case that breaks you.
- DB-UUID → capture-surface-ID lifts must key by surface ID (`track:N` via `track_id_for_surface(track_index)`), never `row['id']` — and be tested with UUIDs distinct from the index, so a wrong-key no-op fails loudly.
- Honour the producer's trust flags — the capture manifest's `status`, `analyzer_not_terminal`, per-entry `terminal` (absence is fine) — and require an explicit `--allow-incomplete` to override them.
- A "no effect" verdict indicts the probe as much as the device — check that the PROBE can see the effect that device produces: a comb filter changes the stereo picture, so a centroid-only check calls a working flanger unrealized.
- An estimator that reports the FIRST threshold crossing is bimodal on multi-lobe material — anchor BOTH scans on the feature you mean and scan back from it, never forward from a window edge: a 1% lobe change moved a rise by 28 ms.
