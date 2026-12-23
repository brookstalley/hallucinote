---
paths:
  - "skills/**"
  - "hooks/**"
  - ".claude-plugin/**"
  - ".claude/hooks/**"
  - ".claude/settings.json"
  - "src/hallucinote/cli.py"
  - "src/hallucinote/tools/**"
  - "hallucinote_mcp/src/hallucinote_mcp/cli/**"
  - "hallucinote_mcp/src/hallucinote_mcp/install_*.py"
  - "hallucinote_mcp/src/hallucinote_mcp/mcp_config.py"
  - ".gitignore"
  - "uv.lock"
  - "pyproject.toml"
---
# Learnings — plugin-tooling

- Install/setup skills do filesystem mutations in tested Python, never hand-authored shell — call an atomic helper via a CLI subcommand; `rsync`/`rm`/JSON-edit shell in a SKILL.md is untestable and non-atomic.
- A permission to collaborate must restate precedence in the same breath ("but if the user directed it, or said they'll handle the rest, execute and hand back") — a bare "you may propose here" leaks into directed work as friction.
- A distribution artifact the product needs at install time must be TRACKED — check `.gitignore` before trusting it: `git ls-files --error-unmatch <file>`; a broad ignore (`uv.lock`, `dist/`) works locally and breaks every real clone.
- A Claude Code plugin's hook/manifest format: verify against the installed plugin cache (`~/.claude/plugins/cache/.../hooks/hooks.json`), not a docs/research agent's guess — a wrong hook silently never fires, with no error.
- A plugin MCP server's STARTUP timeout is `MCP_TIMEOUT` (ms, default 30000), not the per-server `timeout` field, which covers TOOL EXECUTION; a manifest cannot set it — only `env` in user or trusted-project `.claude/settings.json` can.
- A SessionStart hook cannot cover a slow MCP startup — it RACES the spawn and cannot block it; for a heavy first-run build the load-bearing fix is a generous `MCP_TIMEOUT`, and a pre-warm hook is only best-effort.
- A required CLI argument can forbid the stage that should supply it — before calling a missing step a discipline problem, check whether tooling makes it impossible: `/song-new` requiring tempo and meter forces invented values.
