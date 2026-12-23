---
schema: 1
type: chore
scope: testament-onboard
date: 2026-11-09
title: The suite runs on testament's container pool; numba's shared JIT cache no longer segfaults it
---
The repo now runs its tests on a testament pool (`testament run`) as well as by
hand. `.testament.toml` declares a container project that runs the same full
no-path suite CI runs, in `.devcontainer/Dockerfile`: `python:3.12-slim` plus
uv 0.11.8, both digest-pinned, non-root, with `git`, `tar` and `procps`.
`[setup]` syncs the workspace exactly as CI does
(`uv sync --all-packages --all-extras --locked`). `docs/testament.md` carries
testament's agent-instructions block, and `CLAUDE.md` points at it.
Testament is now the default for every test run: prawduct's declared
`test_command` is `testament run --junit-xml={junit_xml}`, so governance evidence
comes from the pool too, and `project-preferences.md`, `CONTRIBUTING.md` and the
2026-11-09 design decision say so. Local `uv run --frozen pytest` is the fallback.

The first pool run crashed nine librosa/numba audio tests with SIGSEGV (exit
139). The testament session diagnosed the cause: numba's on-disk JIT cache in
site-packages is written without a lock, so concurrent cold pytest processes
sharing one venv can point a signature at another signature's native code,
which numba loads unchecked. The crash showed 16 times per pool run with or
without testament's recorder, and 0 times with the fix. The fix: the root
`conftest.py` gives each pytest process its own `NUMBA_CACHE_DIR`, unless one is
already set. The race is the likely cause of the "unstable in containers"
notes that kept audio opt-out; those notes (root `conftest.py`, the `audio` marker in `pyproject.toml`) are corrected. A guard test (`tests/unit/audio/test_numba_cache_isolation.py`)
pins that numba reads the exported directory. A separate local crash is NOT
fixed: on macOS, a fresh venv segfaults numba tests under `pytest -n 2` or more,
with develop's conftest too, while `-n 1` passes; the pool does not hit it.
A full pool run after
`testament reset hallucinote` passed; the evidence store holds the counts.

**Consumer note:** none; this is a test-infrastructure change. Each pytest process now JIT-compiles
librosa once, which costs about 1.5x the audio tests' time; an explicit
`NUMBA_CACHE_DIR` opts back into a shared cache.

## Consumer note
none: migrated from the legacy change log, which held no consumer note; replace this line with the note if consumers need one
