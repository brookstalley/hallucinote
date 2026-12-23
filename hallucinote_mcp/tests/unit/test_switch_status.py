"""``hallucinote-mcp switch-status`` — the cross-axis report behind /ableton-mode-switch.

Every test points the report at tmp User Libraries and tmp config dirs: nothing
here reads the machine's real Ableton User Library or Claude config.
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys

import pytest

from hallucinote_mcp import compute_version_for, install_ops as ops, install_paths as P
from hallucinote_mcp.cli import main, switch_status as S


def _working_git() -> str | None:
    """A git that actually runs. A present-but-broken one (macOS's /usr/bin/git
    shim before the Xcode licence is accepted) is treated as absent."""
    found = shutil.which("git")
    if found is None:
        return None
    try:
        ok = subprocess.run([found, "--version"], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return found if ok.returncode == 0 else None


_GIT = _working_git()
needs_git = pytest.mark.skipif(_GIT is None, reason="no working git on PATH")


@pytest.fixture(autouse=True)
def _no_live_probe(monkeypatch):
    # The Live probe shells out to pgrep/tasklist; the report's Live field is a
    # pass-through, so pin it rather than depend on what the machine runs.
    monkeypatch.setattr(P, "live_is_running", lambda: False)


def _git(root: pathlib.Path, *args: str) -> None:
    subprocess.run(
        [_GIT, "-C", str(root), *args],
        check=True, capture_output=True, text=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull},
    )


def _checkout(tmp_path: pathlib.Path, branch: str = "feature/switch") -> pathlib.Path:
    """A throwaway git checkout holding a uv.lock, on a branch the test controls."""
    root = tmp_path / "checkout"
    root.mkdir()
    (root / "uv.lock").write_text("", encoding="utf-8")
    _git(root, "init", "-q", "-b", branch)
    _git(root, "-c", "user.email=t@example.com", "-c", "user.name=t",
         "commit", "-q", "--allow-empty", "-m", "init")
    return root


def _server_pkg() -> tuple[str, str]:
    """The real package as the 'running server': (version, package_root)."""
    root = P.package_root()
    version = compute_version_for(root)
    assert version is not None
    return version, str(root)


def _vendored_library(tmp_path: pathlib.Path, name: str = "User Library") -> pathlib.Path:
    lib = tmp_path / name
    ops.vendor_remote_script(P.remote_script_install_dir(lib))
    return lib


def _report(**kw):
    kw.setdefault("config_dirs", [])
    return S.build_report(**kw)


# --- install_paths helpers ---------------------------------------------------


@needs_git
def test_project_branch_names_the_checked_out_branch(tmp_path):
    root = _checkout(tmp_path, branch="develop")
    assert P.project_branch(root) == "develop"


@needs_git
def test_project_branch_detached_head_is_none(tmp_path):
    root = _checkout(tmp_path)
    _git(root, "checkout", "-q", "--detach")
    assert P.project_branch(root) is None


@needs_git
def test_project_branch_ignores_an_enclosing_repository(tmp_path):
    """A plugin cache dir that happens to sit inside some git repo is NOT a
    checkout: git's upward walk must not lend it the enclosing branch."""
    root = _checkout(tmp_path)
    inner = root / "plugins" / "cache" / "hallucinote" / "1.9.0"
    inner.mkdir(parents=True)
    assert P.project_branch(inner) is None


def test_project_branch_none_root():
    assert P.project_branch(None) is None


def test_plugin_kind_marketplace_under_config_plugins(tmp_path):
    cfg = tmp_path / "cfg"
    root = cfg / "plugins" / "cache" / "hallucinote" / "hallucinote" / "1.9.0"
    root.mkdir(parents=True)
    # Even a git checkout inside the plugins tree is a marketplace install.
    (root / ".git").mkdir()
    assert P.plugin_kind(root, config_dirs=[cfg]) == "marketplace"


def test_plugin_kind_plugin_dir_for_a_checkout(tmp_path):
    root = tmp_path / "hallucinote"
    root.mkdir()
    (root / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")  # worktree shape
    assert P.plugin_kind(root, config_dirs=[tmp_path / "cfg"]) == "plugin-dir"


def test_plugin_kind_unknown_rather_than_guessed(tmp_path):
    root = tmp_path / "plain"
    root.mkdir()
    assert P.plugin_kind(root, config_dirs=[tmp_path / "cfg"]) == "unknown"
    assert P.plugin_kind(None, config_dirs=[]) == "unknown"


def test_plugin_data_root_from_the_server_interpreter(tmp_path):
    cfg = tmp_path / "cfg"
    python = cfg / "plugins" / "data" / "hallucinote-inline" / "venv" / "bin" / "python"
    assert P.plugin_data_root(python, config_dirs=[cfg]) == (
        cfg / "plugins" / "data" / "hallucinote-inline"
    )
    assert P.plugin_data_root(tmp_path / "bin" / "python", config_dirs=[cfg]) is None
    assert P.plugin_data_root(None, config_dirs=[cfg]) is None


def test_project_root_for_walks_to_uv_lock(tmp_path):
    root = tmp_path / "proj"
    pkg = root / "hallucinote_mcp" / "src" / "hallucinote_mcp"
    pkg.mkdir(parents=True)
    (root / "uv.lock").write_text("", encoding="utf-8")
    assert P.project_root_for(pkg) == root
    assert P.project_root_for(tmp_path / "nowhere") is None


def test_engine_module_origin_asks_the_interpreter():
    origin = P.engine_module_origin(sys.executable, module="json")
    assert origin is not None and origin.name == "__init__.py"
    assert origin.parent.name == "json"


def test_engine_module_origin_unknown_module_is_none():
    assert P.engine_module_origin(sys.executable, module="no_such_module_xyz") is None


def test_engine_module_origin_unrunnable_interpreter_is_none(tmp_path):
    assert P.engine_module_origin(tmp_path / "missing-python") is None
    assert P.engine_module_origin(None) is None


# --- the report --------------------------------------------------------------


def test_matching_vendored_version_is_in_sync(tmp_path):
    version, root = _server_pkg()
    lib = _vendored_library(tmp_path)
    report = _report(server_version=version, server_root=root, user_libraries=[lib])
    assert report["server"]["confirmed"] is True
    [cand] = report["remote_script"]["candidates"]
    assert cand["installed"] is True
    assert cand["matches_server"] is True
    assert cand["content_matches"] is True
    assert report["action"] == S.ACTION_IN_SYNC
    assert report["re_vendor_targets"] == []


def test_mismatched_vendored_version_needs_re_vendor(tmp_path):
    """Live's copy is behind a server that is current with its own source: a
    handshake-covered file differs in the vendored copy only."""
    version, root = _server_pkg()
    lib = _vendored_library(tmp_path)
    wire = P.remote_script_install_dir(lib) / "hallucinote_mcp" / "wire.py"
    wire.write_text(wire.read_text(encoding="utf-8") + "\n# older\n", encoding="utf-8")
    report = _report(server_version=version, server_root=root, user_libraries=[lib])
    [cand] = report["remote_script"]["candidates"]
    assert cand["matches_server"] is False
    assert report["action"] == S.ACTION_RE_VENDOR
    assert report["re_vendor_targets"] == [str(lib)]


def test_a_server_running_stale_code_needs_a_respawn_not_a_re_vendor(tmp_path):
    """The running process reports a version its own on-disk source no longer
    computes (the checkout moved after it started). A re-vendor from that source
    would be refused against the running version, so the action is a respawn."""
    _, root = _server_pkg()
    lib = _vendored_library(tmp_path)
    report = _report(
        server_version="0.0.0+someotherfp", server_root=root, user_libraries=[lib],
    )
    assert report["action"] == S.ACTION_RESPAWN
    assert report["re_vendor_targets"] == []
    assert "/mcp" in report["stale_server_hint"]


def test_content_drift_outside_the_handshake_needs_re_vendor(tmp_path):
    """Versions agree (the wire-shape files match) but a vendored file the
    handshake does not cover differs — Live would run code the server does not
    ship, so the switch is not done."""
    version, root = _server_pkg()
    lib = _vendored_library(tmp_path)
    client = P.remote_script_install_dir(lib) / "hallucinote_mcp" / "client.py"
    client.write_text(client.read_text(encoding="utf-8") + "\n# drift\n", encoding="utf-8")
    report = _report(server_version=version, server_root=root, user_libraries=[lib])
    [cand] = report["remote_script"]["candidates"]
    assert cand["matches_server"] is True
    assert cand["content_matches"] is False
    assert cand["live_side_drift"] == ["client.py"]
    assert report["action"] == S.ACTION_RE_VENDOR


def test_drift_confined_to_server_side_does_not_ask_for_a_re_vendor(tmp_path):
    """`server_side/` is vendored but only imported in Live, never run there, so
    an edit confined to it is not something a re-vendor and a Live restart
    would change — asking for one sends the user through a pointless restart."""
    version, root = _server_pkg()
    lib = _vendored_library(tmp_path)
    side = P.remote_script_install_dir(lib) / "hallucinote_mcp" / "server_side" / "analysis.py"
    side.write_text(side.read_text(encoding="utf-8") + "\n# drift\n", encoding="utf-8")
    report = _report(server_version=version, server_root=root, user_libraries=[lib])
    [cand] = report["remote_script"]["candidates"]
    assert cand["content_matches"] is True
    assert cand["live_side_drift"] == []
    assert report["action"] == S.ACTION_IN_SYNC


def test_unreadable_vendored_version_counts_as_mismatch(tmp_path):
    version, root = _server_pkg()
    lib = tmp_path / "User Library"
    pkg = P.remote_script_install_dir(lib) / "hallucinote_mcp"
    pkg.mkdir(parents=True)  # an install dir with no parseable __init__.py
    report = _report(server_version=version, server_root=root, user_libraries=[lib])
    [cand] = report["remote_script"]["candidates"]
    assert cand["installed"] is True and cand["version"] is None
    assert cand["matches_server"] is False
    assert report["action"] == S.ACTION_RE_VENDOR


def test_nothing_installed_is_not_a_re_vendor(tmp_path):
    version, root = _server_pkg()
    report = _report(
        server_version=version, server_root=root, user_libraries=[tmp_path / "empty"],
    )
    assert report["action"] == S.ACTION_NOT_INSTALLED
    assert report["re_vendor_targets"] == []


def test_only_mismatched_candidates_are_targets(tmp_path):
    version, root = _server_pkg()
    good = _vendored_library(tmp_path, "Good Library")
    stale = _vendored_library(tmp_path, "Stale Library")
    wire = P.remote_script_install_dir(stale) / "hallucinote_mcp" / "wire.py"
    wire.write_text(wire.read_text(encoding="utf-8") + "\n# older wire\n", encoding="utf-8")
    report = _report(
        server_version=version, server_root=root,
        user_libraries=[good, stale, tmp_path / "absent"],
    )
    assert report["action"] == S.ACTION_RE_VENDOR
    assert report["re_vendor_targets"] == [str(stale)]


def test_no_server_version_is_unknown_and_never_claims_a_match(tmp_path):
    """R6: without ableton://server/info the report must not fall back to the
    invoking interpreter — even over an install that WOULD match it."""
    lib = _vendored_library(tmp_path)
    report = _report(user_libraries=[lib])
    assert report["server"]["confirmed"] is False
    assert report["action"] == S.ACTION_UNKNOWN
    assert {"server", "remote_script"} <= set(report["unknown_axes"])
    [cand] = report["remote_script"]["candidates"]
    assert cand["installed"] is True
    assert cand["matches_server"] is None
    assert cand["content_matches"] is None
    assert report["re_vendor_targets"] == []


@needs_git
def test_server_checkout_and_branch_are_named(tmp_path):
    version, root = _server_pkg()
    checkout = _checkout(tmp_path, branch="feat/c4")
    report = _report(
        server_version=version, server_root=root,
        server_project_root=str(checkout), user_libraries=[],
    )
    server = report["server"]
    assert server["project_root"] == str(checkout)
    assert server["branch"] == "feat/c4"
    assert server["kind"] == "plugin-dir"


@needs_git
def test_detached_server_checkout_still_resolves_an_action(tmp_path):
    version, root = _server_pkg()
    checkout = _checkout(tmp_path)
    _git(checkout, "checkout", "-q", "--detach")
    lib = _vendored_library(tmp_path)
    report = _report(
        server_version=version, server_root=root,
        server_project_root=str(checkout), user_libraries=[lib],
    )
    assert report["server"]["branch"] is None
    assert report["action"] == S.ACTION_IN_SYNC


def test_project_root_derived_from_package_root_when_not_given(tmp_path):
    version, root = _server_pkg()
    report = _report(server_version=version, server_root=root, user_libraries=[])
    assert report["server"]["project_root"] == (
        str(P.project_root_for(root)) if P.project_root_for(root) else None
    )


def _fake_python(tmp_path: pathlib.Path, origin: pathlib.Path) -> pathlib.Path:
    exe = tmp_path / "fakebin" / "python"
    exe.parent.mkdir()
    exe.write_text(f"#!/bin/sh\necho '{origin}'\n", encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return exe


@pytest.mark.skipif(sys.platform == "win32", reason="shell-script interpreter stand-in")
def test_engine_from_the_server_checkout(tmp_path):
    version, root = _server_pkg()
    checkout = tmp_path / "checkout"
    origin = checkout / "src" / "hallucinote" / "__init__.py"
    origin.parent.mkdir(parents=True)
    origin.write_text("", encoding="utf-8")
    python = _fake_python(tmp_path, origin)
    report = _report(
        server_version=version, server_root=root, server_project_root=str(checkout),
        server_python=str(python), user_libraries=[],
    )
    assert report["engine"]["python"] == str(python)
    assert report["engine"]["hallucinote_origin"] == str(origin)
    assert report["engine"]["from_project_root"] is True
    assert "engine" not in report["unknown_axes"]


@pytest.mark.skipif(sys.platform == "win32", reason="shell-script interpreter stand-in")
def test_engine_from_a_different_checkout_is_flagged(tmp_path):
    version, root = _server_pkg()
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    elsewhere = tmp_path / "other" / "src" / "hallucinote" / "__init__.py"
    python = _fake_python(tmp_path, elsewhere)
    report = _report(
        server_version=version, server_root=root, server_project_root=str(checkout),
        server_python=str(python), user_libraries=[],
    )
    assert report["engine"]["from_project_root"] is False


def test_engine_unknown_without_server_python(tmp_path):
    version, root = _server_pkg()
    report = _report(server_version=version, server_root=root, user_libraries=[])
    assert report["engine"]["from_project_root"] is None
    assert "engine" in report["unknown_axes"]


def test_report_shape_and_json(tmp_path):
    version, root = _server_pkg()
    report = _report(server_version=version, server_root=root, user_libraries=[tmp_path])
    assert set(report) == {
        "server", "remote_script", "engine", "live", "platform",
        "action", "stale_server_hint", "re_vendor_targets", "unknown_axes",
    }
    assert set(report["server"]) == {
        "confirmed", "version", "package_root", "project_root", "branch", "kind",
        "plugin_data_root",
    }
    json.dumps(report)


# --- CLI ---------------------------------------------------------------------


def test_cli_dispatch_prints_json(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(P, "candidate_user_libraries", lambda: [tmp_path / "empty"])
    monkeypatch.setattr(P, "claude_config_dirs", lambda: [tmp_path / "cfg"])
    version, root = _server_pkg()
    code = main(["switch-status", "--server-version", version, "--server-root", root])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["action"] == S.ACTION_NOT_INSTALLED


def test_cli_without_server_reports_unknown(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(P, "candidate_user_libraries", lambda: [tmp_path / "empty"])
    monkeypatch.setattr(P, "claude_config_dirs", lambda: [tmp_path / "cfg"])
    assert main(["switch-status"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["action"] == S.ACTION_UNKNOWN


def test_cli_refuses_half_a_server_identity(capsys):
    """Version and root come from one resource read; one without the other is a
    usage error, not a half-confirmed server."""
    assert main(["switch-status", "--server-version", "1.0.0+abc"]) == 2
    assert "both or neither" in capsys.readouterr().err
