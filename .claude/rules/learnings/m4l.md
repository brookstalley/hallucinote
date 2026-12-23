---
paths:
  - "hallucinote_mcp/src/hallucinote_mcp/m4l/**"
  - "hallucinote_mcp/src/hallucinote_mcp/analyzer/**"
  - "hallucinote_mcp/src/hallucinote_mcp/handlers/device.py"
  - "hallucinote_mcp/src/hallucinote_mcp/install_paths.py"
  - "hallucinote_mcp/src/hallucinote_mcp/install_ops.py"
  - "hallucinote_mcp/tests/unit/test_analyzer_*.py"
  - "src/hallucinote/analyzer_*.py"
  - "skills/ableton-mcp-install/**"
---
# Learnings — m4l

- Live parameters are float / int / enum only — strings need an out-of-band channel: `live.text` shows a string in the UI, but the Remote Script cannot `set_parameter` it and automation cannot carry it.
- Live's Remote Script API surfaces parameters by short name, not long name — address `ableton_device` `set_parameter`/`get_parameters` by the patch's `parameter_shortname`; the `parameter_longname` appears only in Live's UI list.
- sfrecord~ control API: bare integers (1 / 0), not `record N` — `1` starts, `0` stops AND finalizes the WAV header; there is no `close`, `stop` or `record 0`, and `record 1` is a fixed 1 ms capture.
- M4L Int parameter range capped at 256 — use Float + Unit Style Int: Live encodes Int automation as one byte, so `Range: 11000 11400` silently clamps to `11000 11255`, with no error.
- M4L device source belongs in `Presets/Audio Effects/Max Audio Effect/`, not Remote Scripts, nor anywhere else under `<User Library>` — Live's browser indexes every copy, and users drag in a stale one whose Max edits never show.
- M4L `[value]` doesn't emit on write — use `[i]` / `[f]` for cold-inlet storage (`[expr]` cold inlets, `[gate]` control): it only emits when banged; they emit on every write but lose named sharing across patchers.
- M4L `[value <name>]` is GLOBAL-by-name across all device instances — never use for per-instance state, the LAST writer silently wins; feed the value straight to its consumer, or use `[zl reg]`, `[coll]` or a `[message]` box.
- M4L `live.toggle` outlet emits int (0/1) directly — no `[== on]` shim needed: `[== on]` coerces `on` to 0 and INVERTS the value; wire the outlet straight to `[i]` storage or the trigger chain.
- M4L `live.observer` needs runtime `property <name>` message; outputs bare value — an `@property` attribute silently never fires, and a downstream `[route <prop>]` filters everything out.
- M4L patcher editor and Live runtime fight over udpreceive — close the editor before testing: each binds the port, so OSC lands unpredictably, `live.observer` may not fire, and saves don't reliably reach the running instance.
- M4L device identity is in `device.name`, not `device.class_display_name` — the name is the .amxd filename; the class is "Max Audio Effect" for every M4L effect, so matching identity on it is always False; keep it only as a secondary anchor.
- M4L devices installed under User Library require `preset_query`, not `kind=`, in `ableton_device(action='load')`: `{'root': 'user_library', 'pattern': <name>, 'path_prefix': [<path>]}` — still pass `kind`; it walks only built-in roots.
- M4L `[peakamp~]` is self-clocked via a reporting-interval arg, not banged — `[peakamp~ <ms>]` auto-emits the peak and resets; with no arg it may never emit.
- M4L `[average~]` has one inlet, not two — window-size message shares the signal inlet: send the int sample count (non-`~` connection) to the inlet the `~` signal enters; Max tells them apart by type.
- M4L `[expr]` function vocabulary is narrow — no conditionals, no min/max; use `[clip <floor> <ceiling>]` upstream for log-of-zero protection: `if`, `max` and `min` are not found and `? :` is unreliable, whatever Max's docs list.
