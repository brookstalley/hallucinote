---
paths:
  - "hallucinote_mcp/**"
  - "src/hallucinote/sync/**"
  - "src/hallucinote/capture.py"
  - "src/hallucinote/tools/capture_cli.py"
  - "tests/integration/**"
  - "tests/unit/sync/**"
  - "tests/unit/capture/**"
---
# Learnings — live-api

- When a foreign-API field's read SHAPE is documented loosely or not at all, STUB LOUD (raise) until a real probe pins it — do NOT guess the shape to "unblock"; proving the field settable does not prove its shape.
- Inverting a black-box formatter: validate a monotonic proxy, don't enumerate formats — parse a numeric proxy, sample to VALIDATE it is monotonic over the domain, then bisect; refuse when it isn't.
- Never use `is` for Live API object identity — Live re-wraps objects on every property access, so scanning `song.X`/`track.X` for `obj is new_obj` is False for the same object and the handler fails silently or drops a field.
- Live API: trust the side effect, not the getter readback — do NOT verify a write (above all transport, `current_song_time`) by reading the property back in the same callback; inspect the effect (`song.cue_points` after a cue toggle).
- Arming Live's record STARTS the transport — so position before you arm: positioning after aims at a MOVING playhead (2.8 beats on after 1 s, Live 12.4), and a stop is no escape hatch because it disarms `record_mode`.
- A field that is 1 whenever ANY prior state exists cannot verify THIS pass — it reports the target's STATE, not your OPERATION: verify with a count the operation owns, and state the verdict, not two fields that can disagree.
- A realtime / long-playback MCP action needs a read-timeout policy entry — else the default socket timeout fires mid-operation, reads as a connection error and discards its result; its internal deadline does not protect the wire.
- Apply a read-timeout policy at the layer EVERY recv route shares — `server.handle_tool_call`'s agent-forward AND `push_cli`'s direct `client.send` are independent, so an entry on one leaves the other on the bare default.
- Multi-write Live handlers resolve everything before writing anything — validate ALL inputs before ANY write; a mid-sequence raise leaves Live half-mutated while the agent reads the error as "nothing changed".
- A handler-signature migration must grep `<handler>(` across ALL source in both packages and run the WHOLE suite — a wire/sync census misses in-process callers (`analyzer/setup.py`, `handlers/render.py`, the pull planner).
- Keep a schema-arg-parity canary test — it catches producer/schema drift instantly when a handler's signature changes.
- Load a device INTO a rack chain with `Chain.insert_device(<browser display name>, index=-1)` at any depth, not `browser.load_item`, which only ever appends to the track's main device chain, whatever is selected.
- A fake that encodes how Live RESPONDS is unproven until operator-verified — one shipped the rack-chain load bug GREEN; keep the fail-loud runtime post-condition ("did not append") that actually caught it.
- Presence — even a change-listener — is NOT settability: `ableton_probe(action='set', …)` the exact WRITE path on a scratch set BEFORE designing the schema/handler; macro names have a listener yet raise on set.
- A param's CAPTURE discriminator must be PROBED on the live witness, not assumed from its name/behavior — `is_quantized` was False on the Wavetable `LFO 1 S. Rate` it was meant to catch; the real one is raw range ≠ [0,1].
- A Live-side change OUTSIDE `_FINGERPRINT_PATHS` (e.g. `analyzer/setup.py`) ships silently — the handshake reports `matched` against a STALE Remote Script: force the re-vendor (`/ableton-mode-switch`, then quit and reopen Live).
- When a change outside `_FINGERPRINT_PATHS` needs a forced re-vendor, say so in its operator-verification entry — nothing else will tell the operator.
- An expensive restart/reload cycle (Live relaunch, MCP re-vendor, Max patcher reload) only pays off if you batch every fix into it — read the code for EVERY fix you can find first, then land them all in one cycle.
