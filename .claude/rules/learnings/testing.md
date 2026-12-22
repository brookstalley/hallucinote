---
paths:
  - "tests/**"
  - "hallucinote_mcp/tests/**"
  - "conftest.py"
  - "pyproject.toml"
  - "hallucinote_mcp/pyproject.toml"
  - ".github/workflows/**"
---
# Learnings — testing

- A numba-JIT segfault (librosa's `pyin`) is usually its cache — re-run that one test with `NUMBA_CACHE_DIR=<empty dir>` before suspecting code; a pass means a stale cache: delete that library's `*.nbi`/`*.nbc` files in `.venv`.
- An archived record is not a live surface — path-shaped exemptions go stale the moment you archive: a lock scanning "every live surface" states its exemption as a RULE (`"/archive/" in path`), never a path list.
- Threading a new param means making the test doubles faithful — not weakening tests: extend each stub to the real signature (`def send(req, *, read_timeout=None)`) before reaching for a conditional that skips the new arg.
- Unit fakes that mirror an *assumed* Live API give false confidence — fakes must simulate the real API's quirks, not its documented shape; without a smoke test against real Live, the suite green-lights handlers that crash.
- A test asserting ambient git state is green on `push:` and red on `pull_request:` — CI checks PRs out DETACHED: fix the TEST (a throwaway repo with a branch it controls, `chdir` into it), not the probe.
- Reproduce a PR-only git-state failure with `git worktree add --detach`, and confirm the old test fails there first.
- A planted mutation proves nothing until you know WHERE it landed — assert it landed in the intended FUNCTION, not just that the file changed; a repeated anchor mutates the wrong call site.
- Treat an unexpected mutation survivor as a suspect harness before a suspect test — two same-size mutations of one module inside one mtime tick reuse the first run's `.pyc`.
