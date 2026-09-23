"""Path helpers for the install / uninstall skills.

The skills ask Python "where are you installed, where's Live, what's already on
disk?" and copy files based on the answers. Centralizing this here keeps the
skill bodies from hardcoding package internals and makes the detection logic
testable.

Scope: read-only detection and path math. No filesystem mutation — the skills
do the copying / editing themselves, the helpers just hand them the answers.

The vendor-set definition (:func:`vendor_ignore` and the fingerprint helpers
beside it) belongs here for that reason: deciding *which* files an install would
ship is path math, while doing the shipping is ``install_ops``. Keeping the
answer in one place is what stops the copy, the completeness check and the
staleness report from describing three different trees.
"""
from __future__ import annotations

import collections.abc
import dataclasses
import fnmatch
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys

# Files at the package root (anchored) that must NOT be copied. The anchor
# is load-bearing: `server.py` exists both at the package root (FastMCP-
# dependent — Live's embedded Python can't import it) and inside
# `remote_script/` (the Control Surface entrypoint Live LOADS). An
# unanchored "server.py" exclude strips both — silently breaking the install.
REMOTE_SCRIPT_EXCLUDE_TOP_LEVEL_FILES: tuple[str, ...] = (
    "server.py",
)

# Directory names to exclude wherever they appear in the source tree.
REMOTE_SCRIPT_EXCLUDE_DIRS_ANY: tuple[str, ...] = (
    "cli",              # console-script entry; pulls in serve.py which imports server.py
    "tests",            # outside the package proper, but covered for safety
    "__pycache__",      # bytecode caches; never relevant on install
    "m4l",              # M4L device source — installed separately into
                        # `Presets/Audio Effects/Max Audio Effect/` via the
                        # install skill's analyzer-copy step. If included
                        # here, Live's browser indexes BOTH locations and
                        # shows the device twice, leading to "which one am
                        # I editing?" confusion (audio-analysis MVP Chunk 2
                        # sub-chunk 2B hit this — see .claude/rules/learnings/core.md).
)

# File globs to exclude wherever they appear.
REMOTE_SCRIPT_EXCLUDE_FILE_GLOBS_ANY: tuple[str, ...] = (
    "*.pyc",
)


# --- What gets vendored ----------------------------------------------------

def vendor_ignore(
    source_root: pathlib.Path | str,
) -> collections.abc.Callable[[str | os.PathLike[str], list[str]], set[str]]:
    """Build a ``shutil.copytree``-compatible ``ignore(dir, names)`` predicate.

    The single definition of *what the install vendors into Live*. Every reader
    of that question goes through here — the copy itself
    (:func:`install_ops.vendor_remote_script`), the completeness expectation
    (:func:`install_ops.verify_remote_script`) and the advisory content
    fingerprint below — so adding an exclude above changes all three at once
    instead of leaving one of them describing a tree that is no longer shipped.

    Reproduces rsync's anchoring in pure Python: the package-root ``server.py``
    (FastMCP-dependent — Live's embedded Python can't import it) is excluded
    **only at the source root**, so ``remote_script/server.py`` (the Control
    Surface entry point Live loads) survives. Directory names and ``*.pyc``
    globs are excluded anywhere.
    """
    root_resolved = pathlib.Path(source_root).resolve()

    def _ignore(dirpath: str | os.PathLike[str], names: list[str]) -> set[str]:
        out: set[str] = set()
        try:
            at_root = pathlib.Path(dirpath).resolve() == root_resolved
        except OSError:
            at_root = False
        for name in names:
            if at_root and name in REMOTE_SCRIPT_EXCLUDE_TOP_LEVEL_FILES:
                out.add(name)
            elif name in REMOTE_SCRIPT_EXCLUDE_DIRS_ANY:
                out.add(name)
            elif any(fnmatch.fnmatch(name, pat) for pat in REMOTE_SCRIPT_EXCLUDE_FILE_GLOBS_ANY):
                out.add(name)
        return out

    return _ignore


def vendored_files(root: pathlib.Path | str) -> list[tuple[str, pathlib.Path]]:
    """Every file a vendor of ``root`` would ship, as ``(relpath, path)``, sorted.

    ``relpath`` is POSIX-shaped and relative to ``root``, so the same key
    identifies a file in the source tree and in the vendored copy — that is what
    makes the two sides comparable path-by-path.
    """
    root = pathlib.Path(root)
    ignore = vendor_ignore(root)
    out: list[tuple[str, pathlib.Path]] = []

    def _reraise(err: OSError) -> None:
        # os.walk's default is to SWALLOW a directory-level error, which here
        # would silently shrink the file list — and every caller reads a short
        # list as a complete one. The fingerprint would hash a partial tree and
        # return a normal-looking value, so an unreadable directory present on
        # BOTH sides makes the two fingerprints agree and the advisory reports
        # "nothing to say" over a Live that is running stale code: the exact
        # silence this module exists to end. Re-raising turns it into the
        # OSError the callers already catch, which is what becomes
        # `content_read_error` in preflight.
        raise err

    for dirpath, dirnames, filenames in os.walk(root, onerror=_reraise):
        ignored = ignore(dirpath, list(dirnames) + list(filenames))
        dirnames[:] = [d for d in dirnames if d not in ignored]
        for fn in filenames:
            if fn in ignored:
                continue
            path = pathlib.Path(dirpath) / fn
            out.append((path.relative_to(root).as_posix(), path))
    out.sort(key=lambda item: item[0])
    return out


def _vendored_file_digest(path: pathlib.Path, rel: str) -> str:
    """One vendored file's digest, hashed through the shared normalization."""
    from . import hash_path_into

    hasher = hashlib.sha256()
    hash_path_into(hasher, path, rel)
    return hasher.hexdigest()


def vendored_content_fingerprint(pkg_root: pathlib.Path | str) -> str | None:
    """Advisory content fingerprint of the whole vendored tree at ``pkg_root``.

    Twelve hex chars of sha256 over every file :func:`vendored_files` would
    ship, or ``None`` when ``pkg_root`` isn't a readable directory.

    This is the **advisory** half of the drift story and is deliberately wider
    than the handshake's ``_FINGERPRINT_PATHS``: the install ships far more into
    Live than the wire-shape files — ``analyzer/`` (which Live *executes* during
    a render), ``resources/``, ``client.py`` — and an edit to any of those leaves
    Live running stale code while the handshake stays green. Comparing this
    fingerprint against the source tree's makes that staleness visible.

    It must never gate anything. The handshake stays the only hard contract, so
    a difference here is a *re-vendor recommendation*: pair it with
    :func:`vendored_content_diff` to say which files moved, because part of the
    vendored set (``server_side/``) is imported in Live but never executed there
    and its churn is uninteresting.

    Returns ``None`` rather than raising on an unreadable tree, matching
    :func:`hallucinote_mcp.compute_version_for`'s discipline — a detection
    helper must not be able to break the caller.
    """
    from . import hash_path_into

    pkg_root = pathlib.Path(pkg_root)
    try:
        if not pkg_root.is_dir():
            return None
        hasher = hashlib.sha256()
        for rel, path in vendored_files(pkg_root):
            hash_path_into(hasher, path, rel)
    except OSError:
        return None
    return hasher.hexdigest()[:12]


def vendored_content_diff(
    source_root: pathlib.Path | str,
    installed_pkg: pathlib.Path | str,
) -> tuple[str, ...] | None:
    """Vendored-relative paths whose bytes differ between source and install.

    Sorted, and covering both content drift and one-sided presence (a file the
    source ships that the install lacks, or a leftover the install still
    carries). This is what lets a reader tell ``analyzer/setup.py`` — code Live
    runs — from ``server_side/analysis.py``, which Live only imports, without a
    per-path severity table anyone would have to maintain.

    Returns ``None`` — never ``()`` — when either side isn't a readable
    directory, keeping :func:`vendored_content_fingerprint`'s never-raise
    discipline without inheriting the ambiguity an empty tuple would carry:
    ``()`` is a real answer meaning *the two trees agree*, and a caller handed
    it for an unreadable tree would report "nothing differs" about a comparison
    that never happened.
    """
    source_root = pathlib.Path(source_root)
    installed_pkg = pathlib.Path(installed_pkg)
    try:
        if not source_root.is_dir() or not installed_pkg.is_dir():
            return None
        src = dict(vendored_files(source_root))
        dst = dict(vendored_files(installed_pkg))
        differing = set(src) ^ set(dst)
        for rel in set(src) & set(dst):
            if _vendored_file_digest(src[rel], rel) != _vendored_file_digest(dst[rel], rel):
                differing.add(rel)
    except OSError:
        return None
    return tuple(sorted(differing))


# --- Package introspection -------------------------------------------------

def package_root() -> pathlib.Path:
    """Filesystem path to the installed ``hallucinote_mcp`` package."""
    import hallucinote_mcp

    init_path = pathlib.Path(hallucinote_mcp.__file__).resolve()
    return init_path.parent


def project_root() -> pathlib.Path | None:
    """The uv **project root** — the nearest ancestor of the package that holds a
    ``uv.lock`` (the dir the agent passes to ``uv run --project <X>``).

    In a plugin install this is ``${CLAUDE_PLUGIN_ROOT}`` (the bundled repo). The
    engine and the bridge share that one uv env (workspace ``--all-packages``), so
    the agent runs the engine as ``uv run --project <project_root> --frozen
    hallucinote …`` — no separate clone or PyPI install (PLUGIN-SELF-CONTAINED).
    Returns ``None`` when no ``uv.lock`` ancestor exists (e.g. a plain editable dev
    install), in which case the caller falls back to the ambient interpreter.
    """
    return project_root_for(package_root())


def project_root_for(pkg_root: pathlib.Path | str) -> pathlib.Path | None:
    """The uv project root of an arbitrary ``hallucinote_mcp`` package copy.

    The same ``uv.lock`` ancestor walk :func:`project_root` does for THIS
    process's package, applied to a path — so a CLI running in one copy can name
    the checkout another copy (the running server's) belongs to.
    """
    root = pathlib.Path(pkg_root)
    for parent in (root, *root.parents):
        if (parent / "uv.lock").is_file():
            return parent
    return None


def remote_script_stub_text() -> str:
    """The tiny ``__init__.py`` Live loads as the Control Surface entry point.

    Lives at ``<User Library>/Remote Scripts/Hallucinote/__init__.py``. Uses
    a **relative import** because Live's loader adds the ``Remote Scripts``
    directory to ``sys.path``, so ``Hallucinote`` is the importable package
    and ``hallucinote_mcp`` is its subpackage — not a top-level name on
    sys.path.
    """
    return (
        "# Auto-generated by /ableton-mcp-install — do not edit.\n"
        "# This stub re-exports the Control Surface entry point from the\n"
        "# vendored hallucinote_mcp package living next to this file.\n"
        "from __future__ import absolute_import\n"
        "\n"
        "from .hallucinote_mcp.remote_script import create_instance  # noqa: F401\n"
    )


# --- User Library detection ------------------------------------------------

def _windows_documents_candidates() -> list[pathlib.Path]:
    """Plausible Documents folders on Windows, most likely first.

    OneDrive redirection is the default on modern Windows 10/11 installs —
    Documents may resolve to ``%OneDrive%\\Documents`` rather than
    ``%USERPROFILE%\\Documents``. Some users opt out, some are mid-migration
    with both folders simultaneously populated. We probe all of them in a
    deterministic order so the install skill can pick the one Live is
    actually writing to.
    """
    seen: set[str] = set()
    out: list[pathlib.Path] = []

    def _add(p: pathlib.Path) -> None:
        key = str(p).lower()
        if key not in seen:
            seen.add(key)
            out.append(p)

    # Explicit OneDrive env vars set by the OneDrive client — most reliable
    # signal of where Documents currently lives.
    onedrive_env_active = False
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        val = os.environ.get(var)
        if val:
            _add(pathlib.Path(val) / "Documents")
            onedrive_env_active = True

    bases: list[pathlib.Path] = [pathlib.Path.home()]
    user_profile = os.environ.get("USERPROFILE")
    if user_profile:
        up = pathlib.Path(user_profile)
        if up not in bases:
            bases.append(up)

    for base in bases:
        # Probe `<base>/OneDrive/Documents` only if OneDrive is signalled —
        # by env var (active install) or by the directory existing on
        # disk. Avoids surfacing a stale empty dir on systems that
        # uninstalled OneDrive.
        candidate_od = base / "OneDrive" / "Documents"
        if onedrive_env_active or candidate_od.exists():
            _add(candidate_od)
        _add(base / "Documents")               # plain Documents

    return out


def candidate_user_libraries() -> list[pathlib.Path]:
    """All plausible User Library paths for this platform, in priority order.

    The install / uninstall skills use this to *probe* — if a candidate
    exists on disk it's treated as the User Library; otherwise the skill
    falls back to asking the user. The first entry is the canonical
    platform default (used when none of the candidates exist on disk).
    """
    if sys.platform == "darwin":
        return [pathlib.Path.home() / "Music" / "Ableton" / "User Library"]
    if sys.platform == "win32":
        return [
            doc / "Ableton" / "User Library"
            for doc in _windows_documents_candidates()
        ]
    # Linux: Live doesn't officially ship for Linux. Best guess for Wine /
    # CrossOver users; the skill warns rather than promising it works.
    return [pathlib.Path.home() / "Ableton" / "User Library"]


def default_user_library() -> pathlib.Path:
    """Best-effort User Library — first existing candidate, else platform default.

    The install skill uses this as the initial guess. The user can override
    if they've moved their User Library via Live's Preferences → Library
    → Location of User Library.
    """
    candidates = candidate_user_libraries()
    for cand in candidates:
        if cand.exists():
            return cand
    return candidates[0]


def remote_script_install_dir(user_library: pathlib.Path | str) -> pathlib.Path:
    """``<User Library>/Remote Scripts/Hallucinote``.

    Accepts ``str`` too — the install skill body interpolates user-typed
    paths into ``python -c`` invocations, so strings come in naturally.
    """
    return pathlib.Path(user_library) / "Remote Scripts" / "Hallucinote"


ANALYZER_AMXD_FILENAME = "HallucinoteAnalyzer.amxd"
"""The M4L device file shipped under `hallucinote_mcp/m4l/`. Filename
(minus extension) surfaces in Live as ``device.name`` on freshly-loaded
instances; `analyzer.setup.ensure_analyzers_loaded` detects existing
instances by requiring both ``device.class_display_name == "Max Audio
Effect"`` AND ``device.name`` matching this filename's stem."""


def analyzer_amxd_source_path() -> pathlib.Path:
    """Source location of the bundled ``HallucinoteAnalyzer.amxd``.

    The install skill copies from this path into the User Library's
    Max Audio Effect Presets directory. Keeping the path computation
    here (testable) so the skill body stays declarative.
    """
    return package_root() / "m4l" / ANALYZER_AMXD_FILENAME


def analyzer_install_dir(user_library: pathlib.Path | str) -> pathlib.Path:
    """Where Live looks for user-installed Max Audio Effect devices.

    ``<User Library>/Presets/Audio Effects/Max Audio Effect/`` — devices
    in this directory appear in Live's browser under
    ``Audio Effects > Max Audio Effect`` and can be loaded by
    ``browser.load_item`` from anywhere in the LOM tree.
    """
    return (
        pathlib.Path(user_library)
        / "Presets"
        / "Audio Effects"
        / "Max Audio Effect"
    )


def analyzer_install_target(user_library: pathlib.Path | str) -> pathlib.Path:
    """Full filesystem destination for the installed ``HallucinoteAnalyzer.amxd``."""
    return analyzer_install_dir(user_library) / ANALYZER_AMXD_FILENAME


def installed_analyzer_amxd(
    user_library: pathlib.Path | str,
) -> pathlib.Path | None:
    """Path to the installed analyzer if present in this User Library, else None.

    Used by the install skill to detect drift (vendored vs installed
    file size / modification time mismatch) and by the uninstall
    skill to know what to remove.
    """
    target = analyzer_install_target(user_library)
    return target if target.is_file() else None


def analyzer_fingerprint(path: pathlib.Path | str) -> str | None:
    """Content fingerprint of an ``.amxd`` device — 12 hex chars of sha256, or ``None``.

    The ``.amxd`` is a **binary container**, so this hashes the raw bytes
    directly and deliberately does *not* reuse the text-normalizing
    :func:`hallucinote_mcp.compute_version_for` path (which the Remote Script
    uses): CRLF→LF normalization would corrupt binary content, and that path's
    NUL-byte guard already excludes such files from line-ending munging. A pure
    byte hash is the correct fingerprint for a binary device.

    Returns ``None`` when ``path`` isn't a readable file (absent install or a
    permission error) so the caller can distinguish "not installed" from a real
    fingerprint — mirroring :func:`installed_remote_script_version`'s tri-state.
    The 12-char width matches the Remote Script fingerprint suffix for
    consistency in preflight output; collision risk at this width is negligible
    for the drift-detection use (the alternative on a hash clash is a redundant
    re-copy, never a silent skip of a genuinely-different device).
    """
    path = pathlib.Path(path)
    if not path.is_file():
        return None
    hasher = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                hasher.update(chunk)
    except OSError:
        return None
    return hasher.hexdigest()[:12]


def analyzer_source_fingerprint() -> str | None:
    """Fingerprint of the bundled source ``HallucinoteAnalyzer.amxd`` (or ``None``).

    The reference the install skill compares an installed device against — if it
    matches :func:`installed_analyzer_fingerprint` the device is byte-identical
    and the copy + overwrite prompt can be skipped entirely.
    """
    return analyzer_fingerprint(analyzer_amxd_source_path())


def installed_analyzer_fingerprint(
    user_library: pathlib.Path | str,
) -> str | None:
    """Fingerprint of the analyzer installed in ``user_library`` (or ``None`` if absent).

    Surfaced through preflight alongside :func:`analyzer_source_fingerprint` so
    the install skill can detect that the installed ``.amxd`` is byte-identical
    to (or has drifted from) the bundled source — parity with the Remote
    Script's ``matches_mcp_server`` drift signal, but for the binary device.
    """
    installed = installed_analyzer_amxd(user_library)
    if installed is None:
        return None
    return analyzer_fingerprint(installed)


def max_for_live_available(live_version: str | None = None) -> bool | None:
    """Best-effort probe for whether Max for Live (M4L) is available.

    The HallucinoteAnalyzer is an M4L device; without an M4L runtime
    Live can't load it. M4L is bundled with Live Suite AND sold as a paid
    add-on for Standard, so the question is whether M4L is present — NOT
    which edition is installed. A Standard owner with the add-on has it;
    inferring "no M4L" from "not Suite" tells them their purchase doesn't
    count. The install skill asks about M4L directly for that reason.

    Returns:
      - ``True``  — strong evidence M4L is installed (Live Suite preference
        file present, or platform-specific Max install detected).
      - ``False`` — strong evidence M4L is NOT installed. Note that a
        detected non-Suite edition is NOT by itself such evidence, per the
        add-on case above.
      - ``None``  — can't tell. Surface as "ask the user" in the skill;
        many setups (custom installs, Wine, etc.) defeat the heuristics.

    Today we return ``None`` unconditionally — the heuristics that
    distinguish Suite from Standard from Lite aren't reliable across
    Live versions, and a wrong ``False`` would refuse a valid install.
    The install skill prompts the user. This signature lets the skill
    body assume the contract for future tightening without re-wiring.
    """
    # `live_version` is reserved for future per-version probes (e.g.,
    # Live 12 surfaces edition info in a different file than Live 11).
    _ = live_version
    return None


def installed_remote_script_version(user_library: pathlib.Path | str) -> str | None:
    """The vendored Remote Script's ``__version__`` string, or ``None`` if absent.

    Reads ``<User Library>/Remote Scripts/Hallucinote/hallucinote_mcp/__init__.py``
    and parses ``BASE_VERSION`` + recomputes the content fingerprint via
    :func:`hallucinote_mcp.compute_version_for`. The result string is
    directly comparable to the running server's ``__version__`` — a match
    means the next runtime handshake will succeed.

    Surfaced through preflight (``remote_script.candidates[*].version``)
    so the install / uninstall skills can detect drift before Live
    rejects a dispatch (W12-D MCP/Live drift visibility).
    """
    from . import compute_version_for

    vendored_pkg = remote_script_install_dir(user_library) / "hallucinote_mcp"
    if not vendored_pkg.is_dir():
        return None
    return compute_version_for(vendored_pkg)


# --- Ableton Live detection ------------------------------------------------

def _live_preferences_root() -> pathlib.Path | None:
    """Root directory containing per-version Live preferences (or None)."""
    if sys.platform == "darwin":
        return pathlib.Path.home() / "Library" / "Preferences" / "Ableton"
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if not appdata:
            return None
        return pathlib.Path(appdata) / "Ableton"
    return None


def installed_live_versions() -> list[str]:
    """List installed Live versions, e.g. ``["11.3.21", "12.0.5"]``.

    Inferred from per-version preference directories (``Live X.Y.Z/``), which
    Live creates on first launch. An empty list means either no Live install
    or Live has never been launched on this machine — the skill asks in that
    case rather than guessing.
    """
    root = _live_preferences_root()
    if root is None or not root.exists():
        return []
    versions: list[str] = []
    prefix = "Live "
    for child in root.iterdir():
        if child.is_dir() and child.name.startswith(prefix):
            versions.append(child.name[len(prefix):])
    versions.sort()
    return versions


def live_log_path(version: str) -> pathlib.Path | None:
    """Path to Live's ``Log.txt`` for the given version, if locatable.

    Used by the install skill's troubleshooting section so the agent can
    point at the exact log rather than describing where it lives.
    """
    root = _live_preferences_root()
    if root is None:
        return None
    return root / f"Live {version}" / "Log.txt"


def live_is_running() -> bool | None:
    """``True`` if Live appears to be running, ``False`` if not, ``None`` if unknown.

    Best-effort: ``pgrep`` on macOS, ``tasklist`` on Windows. If the probe
    fails (binary missing, timeout, permission denied), returns ``None``
    rather than guessing. On macOS the install skill treats ``None`` like
    ``True`` — warn and proceed — because vendoring under a running Live is
    safe there and a full quit + reopen afterwards is required either way
    (``docs/known-issues.md``). On Windows, where an open handle can block the
    swap, ``True`` still refuses and ``None`` asks the user to confirm Live is
    quit.
    """
    if sys.platform == "darwin":
        try:
            out = subprocess.run(
                ["pgrep", "-i", "-f", "Ableton Live"],
                capture_output=True, text=True, timeout=5,
            )
        except (FileNotFoundError, subprocess.SubprocessError):
            return None
        if out.returncode == 0:
            return bool(out.stdout.strip())
        if out.returncode == 1:
            return False
        return None
    if sys.platform == "win32":
        try:
            # `tasklist /FI "IMAGENAME eq <pattern>"` doesn't support glob
            # wildcards in `eq` mode — the filter would silently match
            # nothing while the substring check below carries the actual
            # detection. Drop the (no-op) filter and substring-match the
            # full process list instead.
            out = subprocess.run(
                ["tasklist"],
                capture_output=True, text=True, timeout=5,
            )
        except (FileNotFoundError, subprocess.SubprocessError):
            return None
        if out.returncode != 0:
            return None
        # Live's process image is "Ableton Live <edition>.exe" (Suite,
        # Standard, etc.) — substring match is the structurally correct
        # detection without leaning on the tasklist filter.
        return "Ableton Live" in out.stdout
    return None


# --- Checkout identity (switch-status) ------------------------------------
#
# "Which copy is serving Live?" is answered by the running server itself
# (``ableton://server/info``). These helpers turn that answer into something a
# person can read — a checkout and a branch — without assuming a topology.

def project_branch(project_root: pathlib.Path | str | None) -> str | None:
    """The git branch checked out at ``project_root``, or ``None``.

    ``None`` when there is no root, when the root is not itself a git checkout
    (a ``.git`` directory, or the ``.git`` file a worktree carries), when HEAD
    is detached, or when git fails. The ``.git`` check is load-bearing: without
    it ``git -C`` walks upward and would report the branch of whatever
    repository happens to enclose a plugin cache directory.
    """
    if project_root is None:
        return None
    root = pathlib.Path(project_root)
    if not (root / ".git").exists():
        return None
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=5,
        )
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        return None
    if out.returncode != 0:
        return None
    branch = out.stdout.strip()
    # A detached HEAD reports the literal "HEAD" — not a branch name.
    if not branch or branch == "HEAD":
        return None
    return branch


def claude_config_dirs() -> list[pathlib.Path]:
    """Claude Code config directories that may hold installed plugins.

    ``$CLAUDE_CONFIG_DIR`` when set, then ``~/.claude``. Path math only: nothing
    here reads or writes them.
    """
    dirs: list[pathlib.Path] = []
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    if env:
        dirs.append(pathlib.Path(env).expanduser())
    dirs.append(pathlib.Path.home() / ".claude")
    return dirs


def _config_plugin_dirs(
    config_dirs: collections.abc.Iterable[pathlib.Path | str] | None,
) -> list[pathlib.Path]:
    """``<config>/plugins`` for each config dir, as written and as resolved.

    Both spellings, because a config dir reached through a symlink resolves to a
    different path than the one a plugin root was recorded under.
    """
    out: list[pathlib.Path] = []
    for cfg in (claude_config_dirs() if config_dirs is None else config_dirs):
        base = pathlib.Path(cfg) / "plugins"
        for cand in (base, base.resolve()):
            if cand not in out:
                out.append(cand)
    return out


def _is_under(path: pathlib.Path, parent: pathlib.Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def plugin_kind(
    project_root: pathlib.Path | str | None,
    *,
    config_dirs: collections.abc.Iterable[pathlib.Path | str] | None = None,
) -> str:
    """How the running server's copy got there: ``"marketplace"``,
    ``"plugin-dir"`` or ``"unknown"``.

    Inferred from the path, which is why ``"unknown"`` exists. A root inside a
    Claude config dir's ``plugins/`` tree is a marketplace install (checked
    first: a marketplace clone can itself be a git checkout). A root that is a
    git checkout anywhere else is a ``--plugin-dir`` source. Anything else —
    no root, a plain directory — is reported as unknown rather than guessed.
    """
    if project_root is None:
        return "unknown"
    root = pathlib.Path(project_root)
    candidates = {root, root.resolve()}
    for plugins in _config_plugin_dirs(config_dirs):
        if any(_is_under(r, plugins) for r in candidates):
            return "marketplace"
    if (root / ".git").exists():
        return "plugin-dir"
    return "unknown"


def plugin_data_root(
    python: pathlib.Path | str | None,
    *,
    config_dirs: collections.abc.Iterable[pathlib.Path | str] | None = None,
) -> pathlib.Path | None:
    """The plugin data dir (``<config>/plugins/data/<id>``) the server's
    interpreter lives in, or ``None``.

    The plugin launches its server from a venv under ``${CLAUDE_PLUGIN_DATA}``,
    so the interpreter path names the data dir for either kind of install. The
    interpreter itself is never resolved: a venv's ``python`` is a symlink to
    the base interpreter, and following it would leave the data dir behind.
    """
    if python is None:
        return None
    exe = pathlib.Path(os.path.abspath(python))
    candidates = [exe, exe.parent.resolve() / exe.name]
    for plugins in _config_plugin_dirs(config_dirs):
        data = plugins / "data"
        for cand in candidates:
            try:
                rel = cand.relative_to(data)
            except ValueError:
                continue
            if len(rel.parts) > 1:
                return data / rel.parts[0]
    return None


def engine_module_origin(
    python: pathlib.Path | str | None,
    module: str = "hallucinote",
) -> pathlib.Path | None:
    """Where ``python`` would import ``module`` from, or ``None`` if unknown.

    Asks the interpreter itself (``importlib.util.find_spec``, which locates the
    module without executing it) in isolated mode, so neither this shell's
    ``PYTHONPATH`` nor its working directory decides the answer. ``None`` when
    the interpreter cannot be run or cannot find the module.
    """
    if python is None:
        return None
    probe = (
        "import importlib.util, sys\n"
        "spec = importlib.util.find_spec(sys.argv[1])\n"
        "print(spec.origin if spec is not None and spec.origin else '')\n"
    )
    try:
        out = subprocess.run(
            [str(python), "-I", "-c", probe, module],
            capture_output=True, text=True, timeout=30,
        )
    except (FileNotFoundError, PermissionError, subprocess.SubprocessError, OSError):
        return None
    if out.returncode != 0:
        return None
    lines = out.stdout.strip().splitlines()
    origin = lines[-1].strip() if lines else ""
    return pathlib.Path(origin) if origin else None


# --- hallucinote-mcp command + MCP config detection -----------------------

def hallucinote_mcp_command() -> tuple[pathlib.Path | None, bool]:
    """Locate the ``hallucinote-mcp`` console script and report whether it's on PATH.

    Returns ``(path, on_path)``:
      - ``(Path, True)``  — found via ``shutil.which``; the MCP config can
        use the bare command name.
      - ``(Path, False)`` — found only in a venv's ``bin`` / ``Scripts`` dir
        that isn't on the user's PATH; the MCP config must use the absolute
        path or Claude Code won't be able to launch the server.
      - ``(None, False)`` — not found anywhere; the install skill must stop
        and tell the user to ``pip install hallucinote-mcp``.

    The tri-state matters because the previous "Path | None" return
    couldn't distinguish the venv-fallback case, leading the install skill
    to write a bare command into the config even when only an absolute
    path would resolve.
    """
    found = shutil.which("hallucinote-mcp")
    if found:
        return pathlib.Path(found).resolve(), True

    exe_dir = pathlib.Path(sys.executable).parent
    bin_name = "hallucinote-mcp.exe" if sys.platform == "win32" else "hallucinote-mcp"

    # Unix venvs put console scripts next to python; Windows venvs use
    # Scripts/ next to python.exe.
    candidates = [exe_dir / bin_name]
    if sys.platform == "win32":
        candidates.append(exe_dir / "Scripts" / bin_name)
    else:
        # Some Python installs (e.g., Homebrew) keep scripts in ../bin
        candidates.append(exe_dir.parent / "bin" / bin_name)

    for cand in candidates:
        if cand.exists():
            return cand.resolve(), False
    return None, False


def uv_runtime() -> tuple[pathlib.Path | None, str | None]:
    """Locate the ``uv`` binary and read its version. Returns ``(path, version)``.

    ``uv`` is the one prerequisite for the plugin-bundled MCP server: the plugin
    launches it with ``uv run --frozen --all-packages`` into a per-plugin env
    (INS-7V2D), so if ``uv`` isn't resolvable the server can't start. The install
    skill's preflight surfaces this so the user can ``brew install uv`` (or the
    curl bootstrap) before relying on the bridge.

    ``(None, None)`` when uv isn't found; ``(Path, None)`` when found but
    ``uv --version`` couldn't be read.

    Caveat: this probes the *install-process* PATH (``shutil.which``). Claude Code
    spawns stdio MCP servers with a sanitized environment, so uv being here is a
    strong proxy — but the authoritative "does the bridge launch?" check is the
    live spawn (tracked in operator-verification).
    """
    found = shutil.which("uv")
    if not found:
        return None, None
    path = pathlib.Path(found).resolve()
    try:
        out = subprocess.run(
            [str(path), "--version"], capture_output=True, text=True, timeout=5,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return path, None
    if out.returncode == 0:
        return path, (out.stdout.strip() or None)
    return path, None


def mcp_config_global_path() -> pathlib.Path:
    """``~/.claude.json`` — global Claude Code config."""
    return pathlib.Path.home() / ".claude.json"


def mcp_config_local_path(cwd: pathlib.Path | None = None) -> pathlib.Path:
    """``.mcp.json`` in ``cwd`` (defaults to the current working directory)."""
    base = cwd if cwd is not None else pathlib.Path.cwd()
    return base / ".mcp.json"


def _read_json(path: pathlib.Path) -> dict | None:
    """Parse a JSON file, returning ``None`` if missing or malformed.

    Distinguishing "missing" from "malformed" is done by the callers that
    care — :func:`malformed_mcp_config_files` does its own parse.

    `UnicodeDecodeError` (a `ValueError` subclass, not an `OSError`) needs
    its own clause: a config file written in a non-UTF-8 encoding is a
    "malformed" case from our perspective, not a crash one.
    """
    if not path.exists():
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return None
    return loaded if isinstance(loaded, dict) else None


@dataclasses.dataclass(frozen=True)
class MCPConfigEntry:
    """A located ``hallucinote-mcp`` entry inside a config file.

    ``json_pointer`` is the chain of keys to walk to reach the entry. The
    uninstall skill deletes the entry by walking the pointer; the install
    skill uses it to detect which scope an existing entry lives in before
    asking whether to replace.

    Examples:
        - ``("mcpServers", "hallucinote-mcp")`` — top-level entry in
          ``.mcp.json`` or in the global ``~/.claude.json``.
        - ``("projects", "/path/to/proj", "mcpServers", "hallucinote-mcp")``
          — per-project entry that ``claude mcp add`` writes to the global
          config when the user uses the default ``local`` scope.
    """

    path: pathlib.Path
    json_pointer: tuple[str, ...]

    def as_dict(self) -> dict:
        return {"path": str(self.path), "json_pointer": list(self.json_pointer)}


def existing_mcp_config_files(cwd: pathlib.Path | str | None = None) -> list[MCPConfigEntry]:
    """Located ``hallucinote-mcp`` entries across all known config scopes.

    Used by the uninstall skill to find every place we need to edit
    without asking the user. Scans:

    - ``.mcp.json`` in ``cwd`` (``mcpServers.hallucinote-mcp``).
    - ``~/.claude.json`` top-level (``mcpServers.hallucinote-mcp``) — used
      when the user opted into global scope during install.
    - ``~/.claude.json`` per-project
      (``projects.<cwd>.mcpServers.hallucinote-mcp``) — the default scope
      written by ``claude mcp add``. A previous version missed this and
      would silently orphan the registration.

    Each hit is a :class:`MCPConfigEntry` carrying the file path and the
    JSON pointer to walk. Malformed files are skipped — surface them via
    :func:`malformed_mcp_config_files` separately so the user can decide
    whether to fix or overwrite.
    """
    cwd = pathlib.Path(cwd) if cwd is not None else pathlib.Path.cwd()
    # `claude mcp add` records the project key as whatever cwd string was
    # active at the time, which may differ from the current invocation's
    # cwd by symlink resolution (macOS `/var` vs `/private/var`) or
    # Windows path-case. Try both the as-given and the resolved form so a
    # cwd-shape mismatch doesn't silently orphan an existing registration.
    cwd_candidates: list[str] = [str(cwd)]
    try:
        resolved = str(cwd.resolve())
    except OSError:
        resolved = None
    if resolved is not None and resolved not in cwd_candidates:
        cwd_candidates.append(resolved)
    out: list[MCPConfigEntry] = []

    # .mcp.json — top-level only (project files don't nest scopes).
    local_path = mcp_config_local_path(cwd)
    data = _read_json(local_path)
    if isinstance(data, dict):
        servers = data.get("mcpServers")
        if isinstance(servers, dict) and "hallucinote-mcp" in servers:
            out.append(MCPConfigEntry(local_path, ("mcpServers", "hallucinote-mcp")))

    # ~/.claude.json — top-level entry plus the per-project scope that
    # ``claude mcp add`` (the CLI) writes to by default.
    global_path = mcp_config_global_path()
    data = _read_json(global_path)
    if isinstance(data, dict):
        servers = data.get("mcpServers")
        if isinstance(servers, dict) and "hallucinote-mcp" in servers:
            out.append(MCPConfigEntry(global_path, ("mcpServers", "hallucinote-mcp")))
        projects = data.get("projects")
        if isinstance(projects, dict):
            for cwd_key in cwd_candidates:
                project = projects.get(cwd_key)
                if not isinstance(project, dict):
                    continue
                proj_servers = project.get("mcpServers")
                if isinstance(proj_servers, dict) and "hallucinote-mcp" in proj_servers:
                    out.append(MCPConfigEntry(
                        global_path,
                        ("projects", cwd_key, "mcpServers", "hallucinote-mcp"),
                    ))
                    break  # don't double-report the same registration
    return out


def malformed_mcp_config_files(cwd: pathlib.Path | str | None = None) -> list[pathlib.Path]:
    """Config files that exist but failed to parse as JSON.

    Surfaced by both skills so the user can fix them before we proceed —
    overwriting a malformed config could destroy hand-edited state. Only
    JSON-decode failures are reported; unreadable files (permission errors)
    surface later as the actual write attempt fails.
    """
    cwd = pathlib.Path(cwd) if cwd is not None else pathlib.Path.cwd()
    out: list[pathlib.Path] = []
    for path in (mcp_config_local_path(cwd), mcp_config_global_path()):
        if not path.exists():
            continue
        try:
            json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            # UnicodeDecodeError covers configs written in a non-UTF-8
            # encoding — treat them the same as JSON parse failures so
            # the user gets a single "malformed config" surface.
            out.append(path)
        except OSError:
            continue
    return out


__all__ = [
    "ANALYZER_AMXD_FILENAME",
    "MCPConfigEntry",
    "REMOTE_SCRIPT_EXCLUDE_DIRS_ANY",
    "REMOTE_SCRIPT_EXCLUDE_FILE_GLOBS_ANY",
    "REMOTE_SCRIPT_EXCLUDE_TOP_LEVEL_FILES",
    "analyzer_amxd_source_path",
    "analyzer_fingerprint",
    "analyzer_install_dir",
    "analyzer_install_target",
    "analyzer_source_fingerprint",
    "candidate_user_libraries",
    "claude_config_dirs",
    "default_user_library",
    "engine_module_origin",
    "existing_mcp_config_files",
    "hallucinote_mcp_command",
    "installed_analyzer_amxd",
    "installed_analyzer_fingerprint",
    "installed_live_versions",
    "installed_remote_script_version",
    "live_is_running",
    "live_log_path",
    "malformed_mcp_config_files",
    "max_for_live_available",
    "mcp_config_global_path",
    "mcp_config_local_path",
    "package_root",
    "plugin_data_root",
    "plugin_kind",
    "project_branch",
    "project_root",
    "project_root_for",
    "remote_script_install_dir",
    "remote_script_stub_text",
    "uv_runtime",
    "vendor_ignore",
    "vendored_content_diff",
    "vendored_content_fingerprint",
    "vendored_files",
]
