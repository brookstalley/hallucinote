---
paths:
  - "src/hallucinote/{generators,melody,performance,recurrence,theory}/**"
  - "src/hallucinote/arrangement.py"
  - "src/hallucinote/authoring.py"
  - "src/hallucinote/kits.py"
  - "tests/unit/{generators,melody,performance,recurrence,theory}/**"
  - "examples/**"
  - "docs/song-*.md"
  - "skills/{compose-part,compose-review,mix-review,render-analyze,song-*}/**"
---
# Learnings — composition

- Variation ops are tiling-safe only on single-cycle motifs — `transpose`/`shift` may take tiled lists; `fragment`/`retrograde`/`augment`/`diminish` need ONE authored or registered motif cycle, never a generator's looped output.
- Generators degrade gracefully on OPTIONAL pads, raise on load-bearing ones — `kit.try_pitch_of(...)` for flourishes (open-hat lifts, crashes, fills), skipped when absent; `kit.pitch_of` / `kit.<pad>` for kick, snare, closed-hat.
- A caller that genuinely requires a flourish pad asserts it up front with `kit.assert_has(...)`.
- When the render is blocked, verify compositional changes on the render-free signals — `theory.lint`, `tools/melody_lens.py` and the song's shape tests validate, not just describe; use their deltas, then mark the result render-gated.
- A sampler/drum part's note mapping is only verifiable by rendering it — check per-stem RMS: clip, push and arrangement all report success while a note sent to an unmapped pad stays silent, and no symbolic gate sees it.
- A declared-vs-measured gap has two possible culprits — name which: record whether the DECLARATION or the WORK was wrong; tuning the declaration until the question disappears games the lens and leaves no trace.
- A correct automation arc is not evidence of an audible result — when a declared gesture "doesn't happen", measure the RENDERED AUDIO before diagnosing the mechanism; one read back exactly while its stem stayed bit-exact mono.
