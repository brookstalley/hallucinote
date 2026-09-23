"""``hallucinote-mcp switch-status`` — which checkout is driving Live, and does Live match it?

The report behind ``/ableton-mode-switch``. It puts the three coupling axes of
``docs/dev-vs-use-coexistence.md`` side by side:

1. **server** — the running MCP server's identity, taken from
   ``ableton://server/info`` and passed in on the command line, named as a
   checkout (project root + git branch) rather than only a fingerprint;
2. **remote_script** — the vendored Remote Script in each User Library candidate
   and whether it matches that server;
3. **engine** — the interpreter the server runs and whether it imports
   ``hallucinote`` from that same checkout.

It then says what to do: ``in-sync``, ``re-vendor`` (the skill calls the
existing ``install-remote-script``; this module never mutates anything), or
``not-installed`` (a first install, which is ``/ableton-mcp-install``'s job).

The server's identity is **never inferred from this process**. When the skill
could not read ``ableton://server/info``, the report says the server is unknown
and withholds every verdict that depends on it: falling back to the invoking
interpreter would report a match the report cannot verify, which is the exact
mismatch this command exists to clear.

Read-only; safe to run repeatedly.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

from .. import install_paths as P, stale_server_process_hint

ACTION_IN_SYNC = "in-sync"
# Vendored into Live but only imported there, never executed: drift here is
# not something a re-vendor + Live restart changes (install_paths docstrings).
_IMPORT_ONLY = "server_side/"
ACTION_RE_VENDOR = "re-vendor"
# The RUNNING server's code no longer matches its own on-disk source (the
# checkout was switched or pulled after it started). A re-vendor from that
# source would be refused against the running version, and a Live restart
# changes nothing: the fix is `/mcp` to respawn the server, then run again.
ACTION_RESPAWN = "respawn-server"
ACTION_NOT_INSTALLED = "not-installed"
ACTION_UNKNOWN = "unknown: server not reachable"


def _server_block(
    *,
    server_version: str | None,
    server_root: str | None,
    server_project_root: str | None,
    server_python: str | None,
    config_dirs=None,
) -> dict:
    confirmed = server_version is not None and server_root is not None
    project_root: pathlib.Path | None
    if server_project_root is not None:
        project_root = pathlib.Path(server_project_root)
    elif server_root is not None:
        # Older servers report no project_root; the uv.lock walk the server
        # itself does gives the same answer from its package_root.
        project_root = P.project_root_for(server_root)
    else:
        project_root = None
    data_root = P.plugin_data_root(server_python, config_dirs=config_dirs)
    return {
        "confirmed": confirmed,
        "version": server_version,
        "package_root": server_root,
        "project_root": str(project_root) if project_root is not None else None,
        "branch": P.project_branch(project_root),
        "kind": P.plugin_kind(project_root, config_dirs=config_dirs),
        "plugin_data_root": str(data_root) if data_root is not None else None,
    }


def _remote_script_block(
    *,
    server_version: str | None,
    server_root: str | None,
    user_libraries: list[pathlib.Path],
) -> dict:
    source_fp = (
        P.vendored_content_fingerprint(server_root) if server_root is not None else None
    )
    candidates: list[dict] = []
    for lib in user_libraries:
        rs_dir = P.remote_script_install_dir(lib)
        vendored_pkg = rs_dir / "hallucinote_mcp"
        installed = vendored_pkg.is_dir()
        version = P.installed_remote_script_version(lib) if installed else None
        content_fp = P.vendored_content_fingerprint(vendored_pkg) if installed else None
        # An install whose version cannot be computed is broken, not current:
        # it cannot pass the handshake, so it counts as a mismatch.
        matches_server = (
            None if (not installed or server_version is None)
            else version is not None and version == server_version
        )
        # The handshake covers only the wire-shape files. The rest of the
        # vendored tree (analyzer/, resources/, client.py) can differ while the
        # versions agree, and then Live runs code the server does not ship.
        # `server_side/` is vendored but only IMPORTED in Live, never run there,
        # so a drift confined to it is not one a re-vendor and a Live restart
        # would change: it does not count.
        content_matches: bool | None = (
            content_fp == source_fp
            if (content_fp is not None and source_fp is not None)
            else None
        )
        live_drift: list[str] = []
        if content_matches is False and server_root is not None:
            diff = P.vendored_content_diff(server_root, vendored_pkg)
            if diff is not None:
                live_drift = [rel for rel in diff if not rel.startswith(_IMPORT_ONLY)]
                content_matches = not live_drift
        candidates.append({
            "user_library": str(lib),
            "remote_script_dir": str(rs_dir),
            "installed": installed,
            "version": version,
            "matches_server": matches_server,
            "content_matches": content_matches,
            "live_side_drift": live_drift,
        })
    return {
        "source_content_fingerprint": source_fp,
        "candidates": candidates,
    }


def _engine_block(*, server_python: str | None, project_root: str | None) -> dict:
    origin = P.engine_module_origin(server_python) if server_python else None
    from_project_root: bool | None
    if origin is None or project_root is None:
        from_project_root = None
    else:
        try:
            origin.resolve().relative_to(pathlib.Path(project_root).resolve())
            from_project_root = True
        except ValueError:
            from_project_root = False
    return {
        "python": server_python,
        "hallucinote_origin": str(origin) if origin is not None else None,
        "from_project_root": from_project_root,
    }


def _needs_revendor(cand: dict) -> bool:
    return cand["installed"] and (
        cand["matches_server"] is False or cand["content_matches"] is False
    )


def build_report(
    *,
    server_version: str | None = None,
    server_root: str | None = None,
    server_project_root: str | None = None,
    server_python: str | None = None,
    user_libraries: list[pathlib.Path] | None = None,
    config_dirs=None,
) -> dict:
    """The switch-status report as a JSON-encodable dict.

    ``server_*`` are the fields of ``ableton://server/info``; ``version`` and
    ``root`` (its ``package_root``) must be given together or not at all.
    ``user_libraries`` and ``config_dirs`` default to the machine's own and
    exist so tests never read a real User Library or Claude config.
    """
    libs = (
        P.candidate_user_libraries() if user_libraries is None else list(user_libraries)
    )
    server = _server_block(
        server_version=server_version,
        server_root=server_root,
        server_project_root=server_project_root,
        server_python=server_python,
        config_dirs=config_dirs,
    )
    remote_script = _remote_script_block(
        server_version=server_version if server["confirmed"] else None,
        server_root=server_root if server["confirmed"] else None,
        user_libraries=libs,
    )
    engine = _engine_block(
        server_python=server_python, project_root=server["project_root"],
    )

    unknown_axes: list[str] = []
    if not server["confirmed"]:
        # Without a confirmed server the vendored copy has nothing to be
        # compared against, so its match is unknown too — not "fine".
        unknown_axes.extend(["server", "remote_script"])
    if engine["from_project_root"] is None:
        unknown_axes.append("engine")

    targets: list[str] = []
    stale_hint = (
        stale_server_process_hint(server_version, pathlib.Path(server_root))
        if server["confirmed"] and server_version and server_root
        else None
    )
    if not server["confirmed"]:
        action = ACTION_UNKNOWN
    elif stale_hint is not None:
        action = ACTION_RESPAWN
    elif not any(c["installed"] for c in remote_script["candidates"]):
        action = ACTION_NOT_INSTALLED
    else:
        targets = [
            c["user_library"] for c in remote_script["candidates"] if _needs_revendor(c)
        ]
        action = ACTION_RE_VENDOR if targets else ACTION_IN_SYNC

    return {
        "server": server,
        "remote_script": remote_script,
        "engine": engine,
        "live": {"is_running": P.live_is_running()},
        "platform": sys.platform,
        "action": action,
        "stale_server_hint": stale_hint,
        "re_vendor_targets": targets,
        "unknown_axes": unknown_axes,
    }


def run_switch_status(args: list[str]) -> int:
    """Print the switch-status report. Exit 0 on success, 2 on a usage error."""
    parser = argparse.ArgumentParser(
        prog="hallucinote-mcp switch-status",
        description=(
            "Report which checkout the running MCP server comes from (project "
            "root + git branch), whether the Remote Script vendored into Live "
            "matches it, and whether the server's interpreter imports the "
            "hallucinote engine from that same checkout. Pass the fields of "
            "ableton://server/info; without them the server is reported as "
            "unknown and no match is claimed. Read-only."
        ),
    )
    parser.add_argument(
        "--server-version", default=None,
        help="`version` from ableton://server/info.",
    )
    parser.add_argument(
        "--server-root", default=None,
        help=(
            "`package_root` from ableton://server/info — the same value "
            "install-remote-script takes as --from-package-root."
        ),
    )
    parser.add_argument(
        "--server-project-root", default=None,
        help=(
            "`project_root` from ableton://server/info. Omit when the server "
            "reports none; it is then derived from --server-root."
        ),
    )
    parser.add_argument(
        "--server-python", default=None,
        help="`python` from ableton://server/info — enables the engine axis.",
    )
    try:
        ns = parser.parse_args(args)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2

    if (ns.server_version is None) != (ns.server_root is None):
        print(
            "switch-status: --server-version and --server-root come from the "
            "same ableton://server/info read; pass both or neither",
            file=sys.stderr,
        )
        return 2

    report = build_report(
        server_version=ns.server_version,
        server_root=ns.server_root,
        server_project_root=ns.server_project_root,
        server_python=ns.server_python,
    )
    print(json.dumps(report, indent=2))
    return 0


__all__ = [
    "ACTION_IN_SYNC",
    "ACTION_NOT_INSTALLED",
    "ACTION_RE_VENDOR",
    "ACTION_UNKNOWN",
    "build_report",
    "run_switch_status",
]
