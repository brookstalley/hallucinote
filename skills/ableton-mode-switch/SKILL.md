---
name: ableton-mode-switch
description: Make Ableton Live match whichever Hallucinote server is running now — the one-command crossing between developing Hallucinote and making music with it (or between any two checkouts). Reports which checkout and branch is serving Live, re-vendors the Remote Script from that server's own copy only if it does not already match, and prints the Live restart and /mcp reconnect steps only the user can do. Use when switching between a dev checkout and a stable/music one, after launching Claude Code with a different --plugin-dir, when a push or pull fails with a version mismatch, or when asked "which worktree is Live on?". For a first-time setup use /ableton-mcp-install instead.
---

# /ableton-mode-switch

Live loads exactly one Hallucinote Remote Script, and it must fingerprint-match
the MCP server Claude Code is running. Crossing between checkouts — a dev
`--plugin-dir`, a stable worktree, the marketplace plugin — therefore always means
**re-vendor the Remote Script to the running server, then restart Live**
(`docs/dev-vs-use-coexistence.md`). This skill does the part an agent can do, and
hands over the part it cannot.

It is **symmetric**: "make Live match whatever server is running now". Going to
dev and going back to music are the same operation. It does not switch the
plugin (only the user can relaunch Claude Code with a different `--plugin-dir`),
does not quit or launch Live, does not touch git, and does not assume any
topology.

Every filesystem mutation goes through the existing, tested
`install-remote-script` subcommand. This skill never hand-authors a copy and has
no vendor path of its own.

## Step 1 — Read the running server's identity

Read the MCP resource **`ableton://server/info`**. It answers from the server
process alone, with Live open or closed. Keep:

- `version` → `SERVER_VERSION`
- `package_root` → `SERVER_ROOT`
- `project_root` → `SERVER_PROJECT_ROOT` (may be `null`)
- `python` → `SERVER_PYTHON` (absent on older servers)

**If the read fails** (the server is not connected, or predates the resource),
do **not** substitute the shell's own `python -m hallucinote_mcp` copy — that is
a guess about which server is running, and a wrong guess re-creates the mismatch
this skill exists to clear. Run Step 2 without the server flags: the report says
the server is unknown. Tell the user which axes are unknown, ask them to run
`/mcp` to connect `hallucinote-mcp`, and stop there.

## Step 2 — Report the three axes

```bash
python -m hallucinote_mcp.cli switch-status --server-version "<SERVER_VERSION>" --server-root "<SERVER_ROOT>" --server-project-root "<SERVER_PROJECT_ROOT>" --server-python "<SERVER_PYTHON>"
```

Leave out `--server-project-root` when it was `null`, and `--server-python` when
the resource had no `python`. `--server-version` and `--server-root` go together
or not at all.

Tell the user, in a few lines, what the report says:

- **Which checkout is serving Live** — `server.project_root` and `server.branch`.
  Say it as a place: *"the server is your `develop` checkout at
  `~/source/hallucinote`"*. `server.kind` is `plugin-dir` (a checkout loaded with
  `--plugin-dir`), `marketplace` (an installed plugin; name
  `server.plugin_data_root` if present) or `unknown` (say so; don't guess). A
  `null` branch means a detached HEAD or a checkout git could not read — the
  project root still names it.
- **The Remote Script** — each `remote_script.candidates[*]` with
  `installed: true`: its `version`, and whether it `matches_server`. A
  `content_matches: false` beside a matching version means files outside the
  handshake differ, so Live would run code this server does not ship. Name them
  from `live_side_drift`. Drift confined to `server_side/` is not listed and does
  not count, because Live imports those files but never runs them.
- **The engine** — `engine.from_project_root`. `true`: the server's interpreter
  imports `hallucinote` from the same checkout, so `build.py` runs that
  checkout's generators. `false`: say where it comes from
  (`engine.hallucinote_origin`); the engine is its own axis and this skill does
  not change it. `null`: unknown.
- Anything in `unknown_axes`, by name.

## Step 3 — Act on `action`

- **`in-sync`** → say so, and re-vendor nothing. If a mismatch error is what
  brought the user here, Live is probably still running code it loaded before
  the last vendor: skip to Step 4.
- **`re-vendor`** → check Live first, the same way `/ableton-mcp-install` does:
  - macOS (`platform == "darwin"`) with `live.is_running` `true` or `null`: say
    that Live is open, that the vendor is safe while it runs, and that Live must
    be fully quit and reopened afterwards. Then proceed.
  - Windows (and any platform other than macOS) with Live running: stop and ask
    the user to quit Live first; with `null`, ask them to confirm it is quit.

  Then, for each path in `re_vendor_targets`:

  ```bash
  python -m hallucinote_mcp.cli install-remote-script --user-library "<target>" --from-package-root "<SERVER_ROOT>" --require-server-version "<SERVER_VERSION>" --force
  ```

  `--force` is right without a confirmation prompt: the target already holds a
  Hallucinote Remote Script, and replacing it with the running server's copy is
  the whole request. `--from-package-root` and `--require-server-version` make
  the command vendor exactly the server's copy, and refuse without touching
  anything if that copy does not compute `SERVER_VERSION`. Check the JSON:
  `ok: true`, `verify.ok: true`, `vendored_version == SERVER_VERSION`. On
  anything else, stop and show the `error` / `missing` / `unexpected` fields; the
  previous install is intact.
- **`respawn-server`** → the running MCP server's code no longer matches its own
  on-disk source: the checkout was switched or pulled after the server started.
  Vendoring from that source would be refused against the running version, and
  restarting Live changes nothing. Re-vendor nothing. Relay `stale_server_hint`,
  ask the user to run `/mcp` (or restart Claude Code), and then run this skill
  again: the respawned server reports its real version and the switch continues.
- **`not-installed`** → nothing to switch. This is a first install: run
  `/ableton-mcp-install`, which also handles the analyzer, the startup timeout and
  the Ableton Preferences click.
- **`unknown: server not reachable`** → Step 1 already stopped you here.

## Step 4 — Hand over the restart

The agent cannot restart Live or respawn the MCP server, and the switch is not
done until both have happened. **Do not report the switch as done** until the
user has restarted Live and reconnected. Render this checklist as Markdown, not
inside a code fence, checking only what you actually did:

- [x] ~~**Me** — Remote Script re-vendored from `<SERVER_ROOT>` (`<branch or kind>`) — vendored `<vendored_version>` == running server `<SERVER_VERSION>`~~
- [ ] **You** — Quit Ableton Live fully (⌘Q, not just the window) and reopen it — Live loads the Remote Script only at startup
- [ ] **You** — Run `/mcp` → `hallucinote-mcp` → reconnect

Leave the first line out when nothing was re-vendored (`in-sync`). Keep the
other two either way: when `in-sync` followed a mismatch error, the restart is
the fix.

Then, as plain prose: once Live is back up and `/mcp` has reconnected, the first
Live call runs the version handshake; if it still reports a mismatch, run this
skill again and read the report.

## Edge cases

- **Two User Libraries** (e.g. OneDrive and local Documents on Windows):
  `re_vendor_targets` lists only the ones that differ. Re-vendor each.
- **The wrong checkout is serving Live.** This skill makes Live match the running
  server; it cannot change which server that is. Tell the user to relaunch Claude
  Code with the `--plugin-dir` they want, then run this skill again.
- **The analyzer device** is not part of a switch. If `/ableton-mcp-install`'s
  preflight shows it out of date, that skill replaces it.
