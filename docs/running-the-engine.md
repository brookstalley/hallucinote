# Running the engine (the `hallucinote` CLI)

The composing engine ships **inside the plugin**. The plugin's uv environment holds
both the MCP bridge and the `hallucinote` package (one `uv sync --all-packages`), so
there is **no separate engine install** — no clone, no PyPI. Skills run engine
commands with the **plugin's own interpreter**, the one the bridge server is already
running in.

## The invocation

1. **Resolve the interpreter once per session.** Read `ableton://server/info` → its
   `python` field (the running server's interpreter, inside the prewarmed plugin env).
   Call it `$PY`.
2. **Run any engine command with it:**

   ```bash
   "$PY" -m hallucinote.cli <command> [args]
   ```

   This executes in the **same env as the bridge** — guaranteed version-synced, no
   env to build, and it works even when the plugin root is read-only. Your **cwd
   stays the songs workspace**, so `--song <slug>` and relative paths resolve there.

To run a song's `build.py` (it imports `hallucinote`), run it with the same interpreter:

```bash
"$PY" songs/<slug>/build.py [--reset]
```

## Commands

| `hallucinote.cli <command>` | was |
|---|---|
| `push …`        | `python -m hallucinote.sync.push_cli …` |
| `pull …`        | `python -m hallucinote.sync.pull_cli …` |
| `compat …`      | `python -m hallucinote.sync.compat …` |
| `capture …`     | `python -m hallucinote.tools.capture_cli …` |
| `captures …`    | `python -m hallucinote.tools.captures_cli …` (render-take retention: list/prune/pin) |
| `context …`     | `python -m hallucinote.tools.song_context …` |
| `decisions …`   | `python -m hallucinote.tools.decisions_cli …` |
| `melody …` / `recurrence …` | the symbolic lenses (`tools.melody_lens` / `tools.recurrence_lens`) |
| `asset add|list|verify …` | a song's audio sources and their provenance manifest (`tools.asset_ingest`) |
| `derived verify|prune …` | the derived-audio cache under `assets/derived/` (`tools.derived_cli`) |
| `sample-lens …` | read a line against bars before composing to it (`tools.sample_lens`) |
| `stretch-ab …` | render one stretch/pitch move through every backend, to listen to (`tools.stretch_ab`) |
| `reindex …` / `scaffold …` / `inventory …` | `tools.reindex_markdown` / `tools.scaffold_song` / `hallucinote.inventory` |
| `evidence list\|prune\|pin\|unpin …` | a song's mix-review runs and why each is kept (cited, reachable, pinned) or prunable; prune is a dry run without `--apply` (`tools.evidence_cli`) |
| `reference-curves --corpus <dir> --metadata <tracks.csv>` | maintainer-only: rebuild the shipped per-genre tonal-balance curves from a licensed local corpus; rejects every track outside the allowed licence tiers (`tools.build_reference_curves`) |
| `kits list` / `kits record <captured_session.json> [--song <name>]` / `kits forget <identity>\|--all` | this machine's captured drum-kit pad layouts, recorded from an accepted snapshot (`/song-snapshot` runs `kits record`) and reused by `load_kit(..., seed_from_library=True)` (`hallucinote.kit_library`) |
| `init-workspace` | scaffold a songs workspace (`hallucinote.toml`, `.gitignore`, `git init`) in the cwd |
| `overview-drift <slug>` | report a `<slug>.md` Structure table or `build.py` docstring layout that has drifted from the form the DB carries (reports only; never rewrites). Songs scaffolded from 2026-08-11 run this at their build close automatically — this is the on-demand path for older ones. |
| `prose-drift <slug>` | report `build.py` prose — docstrings and comments — that names a Live instrument, audio effect or drum device (MIDI effects are not checked) the song does not build, or says a device is automated when it carries no envelope. Checked against `captured_session.json` and the DB; the device vocabulary is the machine's browser inventory cache (`inventory refresh`), so with no cache it exits 2 rather than reading as clean. Exit 1 on a finding. A legitimate mention takes `# hallucinote:allow device-prose -- <why>` on its line or alone on the line before; a marker without a reason is itself reported. Reports only; songs scaffolded from 2026-09-23 run it at their build close. |
| `verify-arrangement` | audit the DB arrangement against Live (exit 1 on divergence) |
| `chain-rebuild …` | swap or reorder a device without destroying the chain below it — captures the chain, journals it to disk before the first delete, deletes descending, reloads in the DB's `position` order and restores every surviving device's parameters, refusing to report success until Live reads back equal. `--resume auto` replays a journal an interrupted run left. |
| `prune-tracks …` | remove a track row a capture snapshot no longer defines, after showing every child row that goes with it (`tools.prune_tracks_cli`) |
| `verify-scaffold <slug>` | run a scaffolded song's shape checks in-process — builds it against a throwaway DB (the song's own is untouched) and exits 1 on a failed check. `/song-new` step 4 runs this; it needs no pytest, which the plugin's inline env does not ship. |
| `tuning-pull …` | capture Live's loaded alternate tuning onto a song (`/tuning-pull`'s apply step) |

`"$PY" -m hallucinote.cli --help`, or `… <command> --help`, prints the menu. (A
`hallucinote` console script is also registered in the env for interactive use, but
skills invoke via `"$PY" -m hallucinote.cli` because `$PY` is the one path
`ableton://server/info` hands them.)

## Capture retention (render takes)

Each render writes one take to `songs/<slug>/captures/<ts>/` — a 32-bit-float
WAV per track, return and master, roughly 23 MB per surface-minute, so a
full-length multi-track song costs gigabytes per take. A rolling window runs
automatically **at render start**: it keeps the **2 newest takes already on
disk** and removes the rest, then the render writes its own — so a song settles
at **3 takes** after each render. (`captures prune --song <slug> --keep 2` run
on its own leaves 2, because no new take follows it.)

Deleting an old take is safe because the durable measurement is the MixReport
in `songs/<slug>/analysis/` — analysis reads a take once and writes a
self-contained JSON, and baseline comparison (`compare_to`) resolves against
those JSONs, never the audio. Reports are never swept; what a sweep costs is
re-analyzing that specific take with different parameters.

To keep a reference take permanently, pin it — `"$PY" -m hallucinote.cli
captures pin songs/<slug>/captures/<ts>` (pinned takes are skipped by every
sweep and don't consume a keep slot). An unpinned take survives the next two
renders and is removed at the start of the third. `captures list` shows what's
on disk; `captures prune --song <slug> --dry-run` previews a sweep without
deleting. (These are `hallucinote.cli` subcommands — run them with `$PY` as
above; a bare `hallucinote` is not on PATH, and a silent `command not found` on
`pin` means the take it was meant to protect is swept at a later render.)

`HALLUCINOTE_CAPTURE_KEEP` changes the window and `HALLUCINOTE_CAPTURE_SWEEP=0`
turns the automatic sweep off. Both are read by the **MCP server process**, so
to affect the automatic sweep they must be set in the `env` block of this
server's entry in the user's Claude settings — exporting them in a terminal
reaches the CLI but not the server. The server logs `retention sweep disabled`
at INFO when the opt-out reached it, so the setting confirms itself.

## Why the interpreter, not `uv run`

`"$PY"` is the server's own `sys.executable`, so it *is* the prewarmed env — nothing
to resolve or build. `uv run --project <root>` would instead create/reuse uv's
default `<root>/.venv`, which is a **different** env from the bridge's and fails to
write under a read-only plugin root. Using the server's interpreter sidesteps both.
