"""Retention window over capture takes (`hallucinote.takes`).

The sweep deletes multi-gigabyte directories, so these tests pin the guards as
hard as the happy path: what must survive, what must never be reachable, and
that planning writes nothing.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from hallucinote import takes as T


def _make_take(
    root: Path,
    name: str,
    *,
    captured_at: str | None = None,
    wav_bytes: int = 1024,
    pinned: bool = False,
    status_state: str | None = None,
    manifest: bool = True,
) -> Path:
    """Build a take dir shaped like a real render's output."""
    take = root / name
    take.mkdir(parents=True)
    if manifest:
        payload = {"schema_version": "1", "song_slug": "demo"}
        if captured_at is not None:
            payload["captured_at"] = captured_at
        (take / T.MANIFEST_FILENAME).write_text(json.dumps(payload), encoding="utf-8")
    (take / "master.wav").write_bytes(b"\0" * wav_bytes)
    if pinned:
        (take / T.PIN_FILENAME).write_text("", encoding="utf-8")
    if status_state is not None:
        (take / T.STATUS_FILENAME).write_text(
            json.dumps({"state": status_state}), encoding="utf-8"
        )
    return take


# --- listing + ordering ----------------------------------------------------


def test_list_takes_orders_by_manifest_captured_at_not_dir_name(tmp_path):
    """A hand-named dir must not shadow a newer timestamped render.

    'v' (0x76) sorts above every '2026…' (0x32), so name-ordering would put the
    hand-named take first and the sweep would delete the genuinely newest
    render. Ordering keys on the manifest's captured_at instead.
    """
    _make_take(tmp_path, "v4-seam-verse2", captured_at="20260101T000000Z")
    _make_take(tmp_path, "20260607T035338Z", captured_at="20260607T035338Z")

    ordered = [t.path.name for t in T.list_takes(tmp_path)]

    assert ordered == ["20260607T035338Z", "v4-seam-verse2"]


def test_list_takes_ignores_dirs_without_a_manifest(tmp_path):
    """A stray directory is not a take, so the sweep can never reach it."""
    _make_take(tmp_path, "20260607T000000Z", captured_at="20260607T000000Z")
    (tmp_path / "scratch-notes").mkdir()
    (tmp_path / "scratch-notes" / "keep-me.txt").write_text("x", encoding="utf-8")

    assert [t.path.name for t in T.list_takes(tmp_path)] == ["20260607T000000Z"]


def test_list_takes_returns_empty_for_missing_root(tmp_path):
    assert T.list_takes(tmp_path / "nope") == []


def test_take_size_counts_the_whole_directory(tmp_path):
    take = _make_take(tmp_path, "20260607T000000Z", wav_bytes=2048)
    (take / "track-01.wav").write_bytes(b"\0" * 4096)

    (listed,) = T.list_takes(tmp_path)

    # 2048 + 4096 WAV bytes plus the manifest's own bytes.
    assert listed.size_bytes > 6144


# --- keep-window classification --------------------------------------------


def test_plan_sweep_keeps_the_newest_n_and_sweeps_the_rest(tmp_path):
    for i in range(4):
        _make_take(tmp_path, f"take-{i}", captured_at=f"2026060{i}T000000Z")

    plan = T.plan_sweep(tmp_path, keep=2)

    assert [t.path.name for t in plan.kept] == ["take-3", "take-2"]
    assert [t.path.name for t in plan.sweep] == ["take-1", "take-0"]


def test_plan_sweep_with_keep_zero_sweeps_every_unprotected_take(tmp_path):
    _make_take(tmp_path, "take-0", captured_at="20260601T000000Z")
    _make_take(tmp_path, "take-1", captured_at="20260602T000000Z")

    plan = T.plan_sweep(tmp_path, keep=0)

    assert len(plan.sweep) == 2
    assert plan.kept == ()


def test_plan_sweep_rejects_a_negative_keep(tmp_path):
    with pytest.raises(ValueError, match="keep must be >= 0"):
        T.plan_sweep(tmp_path, keep=-1)


def test_plan_sweep_writes_nothing(tmp_path):
    for i in range(4):
        _make_take(tmp_path, f"take-{i}", captured_at=f"2026060{i}T000000Z")
    before = sorted(p.name for p in tmp_path.iterdir())

    plan = T.plan_sweep(tmp_path, keep=1)

    assert len(plan.sweep) == 3
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_reclaimable_bytes_sums_only_the_swept_takes(tmp_path):
    _make_take(tmp_path, "take-0", captured_at="20260601T000000Z", wav_bytes=5000)
    _make_take(tmp_path, "take-1", captured_at="20260602T000000Z", wav_bytes=9000)

    plan = T.plan_sweep(tmp_path, keep=1)

    assert plan.reclaimable_bytes == plan.sweep[0].size_bytes
    assert plan.reclaimable_bytes < 9000  # take-1 survived, so its bytes aren't counted


# --- the guards ------------------------------------------------------------


def test_pinned_take_survives_past_the_window(tmp_path):
    _make_take(tmp_path, "take-0", captured_at="20260601T000000Z", pinned=True)
    for i in range(1, 4):
        _make_take(tmp_path, f"take-{i}", captured_at=f"2026060{i}T000000Z")

    plan = T.plan_sweep(tmp_path, keep=1)

    assert "take-0" in [t.path.name for t in plan.kept]
    assert "take-0" not in [t.path.name for t in plan.sweep]


def test_pinned_take_does_not_consume_a_keep_slot(tmp_path):
    """Pinning a reference take must not silently evict a working one."""
    _make_take(tmp_path, "pinned", captured_at="20260601T000000Z", pinned=True)
    _make_take(tmp_path, "older", captured_at="20260602T000000Z")
    _make_take(tmp_path, "newer", captured_at="20260603T000000Z")

    plan = T.plan_sweep(tmp_path, keep=2)

    # Both unpinned takes fit the window of 2; the pin is additional, not a
    # competitor for a slot, so nothing is swept at all.
    assert plan.sweep == ()
    assert {t.path.name for t in plan.kept} == {"pinned", "older", "newer"}


def test_in_flight_take_is_never_swept(tmp_path):
    _make_take(
        tmp_path, "running", captured_at="20260601T000000Z", status_state="running"
    )
    _make_take(tmp_path, "newer", captured_at="20260603T000000Z")

    plan = T.plan_sweep(tmp_path, keep=1)

    assert plan.sweep == ()


def test_terminal_status_take_is_sweepable(tmp_path):
    """state=done means the render is over — retention applies normally."""
    _make_take(tmp_path, "done", captured_at="20260601T000000Z", status_state="done")
    _make_take(tmp_path, "newer", captured_at="20260603T000000Z")

    plan = T.plan_sweep(tmp_path, keep=1)

    assert [t.path.name for t in plan.sweep] == ["done"]


def test_force_overrides_the_in_flight_guard(tmp_path):
    """A render that died leaves state=running forever; force clears it."""
    _make_take(
        tmp_path, "stale", captured_at="20260601T000000Z", status_state="running"
    )
    _make_take(tmp_path, "newer", captured_at="20260603T000000Z")

    plan = T.plan_sweep(tmp_path, keep=1, force=True)

    assert [t.path.name for t in plan.sweep] == ["stale"]


def test_protected_dir_is_never_swept(tmp_path):
    """The render path protects the dir it is about to write into."""
    incoming = _make_take(tmp_path, "incoming", captured_at="20260601T000000Z")
    for i in range(3):
        _make_take(tmp_path, f"take-{i}", captured_at=f"2026060{i + 2}T000000Z")

    plan = T.plan_sweep(tmp_path, keep=1, protect=(incoming,))

    assert "incoming" not in [t.path.name for t in plan.sweep]


def test_protect_matches_through_an_unresolved_path(tmp_path):
    """A protect entry with '..' segments must still match the take it names."""
    _make_take(tmp_path, "incoming", captured_at="20260601T000000Z")
    _make_take(tmp_path, "newer", captured_at="20260609T000000Z")
    indirect = tmp_path / "newer" / ".." / "incoming"

    plan = T.plan_sweep(tmp_path, keep=1, protect=(indirect,))

    assert plan.sweep == ()


# --- execution -------------------------------------------------------------


def test_execute_sweep_removes_planned_takes_and_leaves_the_rest(tmp_path):
    for i in range(4):
        _make_take(tmp_path, f"take-{i}", captured_at=f"2026060{i}T000000Z")
    plan = T.plan_sweep(tmp_path, keep=2)

    result = T.execute_sweep(plan)

    assert sorted(p.name for p in tmp_path.iterdir()) == ["take-2", "take-3"]
    assert len(result.removed) == 2
    assert result.freed_bytes > 0
    assert result.failures == ()


def test_execute_sweep_collects_failures_without_aborting(tmp_path, monkeypatch):
    """One stuck directory must not strand the rest of the reclaimable space."""
    for i in range(3):
        _make_take(tmp_path, f"take-{i}", captured_at=f"2026060{i}T000000Z")
    plan = T.plan_sweep(tmp_path, keep=0)
    doomed = plan.sweep[-1].path  # the oldest

    real_rmtree = T.shutil.rmtree

    def _flaky(path, *a, **kw):
        if Path(path) == doomed:
            raise OSError("Device or resource busy")
        return real_rmtree(path, *a, **kw)

    monkeypatch.setattr(T.shutil, "rmtree", _flaky)
    result = T.execute_sweep(plan)

    assert len(result.removed) == 2
    assert [p for p, _ in result.failures] == [doomed]
    assert doomed.exists()


def test_execute_sweep_on_an_empty_plan_is_a_no_op(tmp_path):
    _make_take(tmp_path, "only", captured_at="20260601T000000Z")
    plan = T.plan_sweep(tmp_path, keep=5)

    result = T.execute_sweep(plan)

    assert result.removed == ()
    assert result.freed_bytes == 0
    assert (tmp_path / "only").exists()


def test_sweep_only_reaches_immediate_subdirs_of_the_captures_root(tmp_path):
    """A song's durable files sit beside captures/ and must be unreachable."""
    song = tmp_path / "songs" / "demo"
    captures = song / "captures"
    captures.mkdir(parents=True)
    (song / "captured_session.json").write_text("{}", encoding="utf-8")
    (song / "build.py").write_text("# build", encoding="utf-8")
    (song / "analysis").mkdir()
    (song / "analysis" / "20260607T000000Z.json").write_text("{}", encoding="utf-8")
    for i in range(3):
        _make_take(captures, f"take-{i}", captured_at=f"2026060{i}T000000Z")

    T.execute_sweep(T.plan_sweep(captures, keep=0))

    assert (song / "captured_session.json").exists()
    assert (song / "build.py").exists()
    assert (song / "analysis" / "20260607T000000Z.json").exists()
    assert list(captures.iterdir()) == []


# --- slug → root is the choke point before any delete ----------------------


@pytest.mark.parametrize(
    "bad",
    [
        "/etc",                 # absolute: pathlib join DISCARDS the songs root
        "../../../tmp",         # dot-dot: walks out of the songs tree
        "demo/../../elsewhere",
        "..",
        "Demo",                 # uppercase — not a real slug
        "with space",
        ".hidden",
    ],
)
def test_captures_root_for_slug_refuses_an_unsafe_slug(bad, monkeypatch, tmp_path):
    """A slug reaches a recursive delete, so it must be a safe path segment.

    `Path("songs") / "/etc"` is `/etc` — an absolute slug silently replaces the
    songs root and would aim the sweep at an unrelated directory.
    """
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="invalid slug"):
        T.captures_root_for_slug(bad)


def test_captures_root_for_slug_resolves_a_good_slug(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HALLUCINOTE_SONGS_ROOT", raising=False)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)

    root = T.captures_root_for_slug("demo")

    assert root.parts[-3:] == ("songs", "demo", "captures")


def test_an_absolute_slug_cannot_aim_the_sweep_outside_the_song_tree(
    monkeypatch, tmp_path,
):
    """End-to-end: the escape the validation exists to close."""
    monkeypatch.chdir(tmp_path)
    victim = tmp_path / "victim"
    _make_take(victim, "precious", captured_at="20260601T000000Z")

    with pytest.raises(ValueError, match="invalid slug"):
        T.captures_root_for_slug(str(victim))

    assert (victim / "precious").exists()


# --- configuration ---------------------------------------------------------


def test_keep_from_env_reads_the_variable(monkeypatch):
    monkeypatch.setenv(T.ENV_KEEP, "5")
    assert T.keep_from_env() == 5


def test_keep_from_env_defaults_when_unset(monkeypatch):
    monkeypatch.delenv(T.ENV_KEEP, raising=False)
    assert T.keep_from_env() == T.DEFAULT_KEEP


@pytest.mark.parametrize("raw", ["", "two", "-1", "3.5"])
def test_keep_from_env_falls_back_on_a_bad_value(monkeypatch, raw):
    """A typo'd env var must never widen the sweep — it falls back, not to 0."""
    monkeypatch.setenv(T.ENV_KEEP, raw)
    assert T.keep_from_env() == T.DEFAULT_KEEP


@pytest.mark.parametrize("raw", ["0", "false", "no", "off", "OFF"])
def test_sweep_disabled_by_env(monkeypatch, raw):
    monkeypatch.setenv(T.ENV_SWEEP, raw)
    assert T.sweep_enabled() is False


@pytest.mark.parametrize("raw", ["1", "true", "yes", "anything"])
def test_sweep_enabled_by_default_and_for_other_values(monkeypatch, raw):
    monkeypatch.setenv(T.ENV_SWEEP, raw)
    assert T.sweep_enabled() is True


def test_sweep_enabled_when_unset(monkeypatch):
    monkeypatch.delenv(T.ENV_SWEEP, raising=False)
    assert T.sweep_enabled() is True


# --- import hygiene --------------------------------------------------------


def test_module_imports_without_the_numpy_analysis_stack():
    """The MCP server imports this on the render path and is stdlib-only at
    startup — so `takes` must not drag in numpy/librosa the way
    `hallucinote.audio` does."""
    code = (
        "import sys;"
        "sys.modules['numpy'] = None;"
        "sys.modules['librosa'] = None;"
        "import hallucinote.takes as t;"
        "print(t.DEFAULT_KEEP)"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")},
    )

    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == str(T.DEFAULT_KEEP)


def test_format_bytes_scales_units():
    assert T.format_bytes(512) == "512 B"
    assert T.format_bytes(2048) == "2.0 KB"
    assert T.format_bytes(5 * 1024**2) == "5.0 MB"
    assert T.format_bytes(3 * 1024**3) == "3.0 GB"


# --- report retention: the reachability sweep over analysis/ ---------------


def _report(
    directory: Path,
    name: str,
    *,
    db_seq: object = None,
    baseline: str | None = None,
    body: str | None = None,
) -> Path:
    """Write a MixReport-shaped JSON. ``baseline`` is a basename in the same
    song's analysis/ dir, recorded song-relative the way `portable_path` does."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    if body is not None:
        path.write_text(body, encoding="utf-8")
        return path
    payload: dict = {"schema_version": "1", "song_slug": "demo", "db_seq": db_seq}
    if baseline is not None:
        payload["compare_to"] = {"baseline": {"ref": f"analysis/{baseline}"}}
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _names(runs) -> list[str]:
    return [r.path.name for r in runs]


def _disposition(plan, name):
    return next(r for r in (*plan.kept, *plan.sweep) if r.path.name == name)


def test_a_compare_to_baseline_is_never_swept(tmp_path):
    """THE regression: a sweep that deletes a baseline leaves a delta report
    pointing at a path that no longer exists. B is the one run the window
    keeps; A is neither in the window nor the newest run for its db_seq (C
    is), so nothing but B's compare_to protects it — and C, which nothing
    protects, goes."""
    analysis = tmp_path / "analysis"
    _report(analysis, "20260101T000000Z.json", db_seq=1)  # A
    _report(analysis, "20260102T000000Z.json", db_seq=1)  # C — newest for seq 1
    _report(analysis, "20260103T000000Z.json", db_seq=2,
            baseline="20260101T000000Z.json")  # B

    plan = T.plan_report_sweep(analysis, keep=1, cited={})
    T.execute_sweep(plan)

    assert _names(plan.sweep) == ["20260102T000000Z.json"]
    a = _disposition(plan, "20260101T000000Z.json")
    assert (a.disposition, a.reason) == (
        T.REACHABLE, "compare_to baseline of 20260103T000000Z.json",
    )
    ref = json.loads((analysis / "20260103T000000Z.json").read_text())[
        "compare_to"]["baseline"]["ref"]
    assert (tmp_path / ref).is_file()


def test_runs_at_distinct_db_seqs_are_bounded_by_the_window(tmp_path):
    """The mix-review loop's shape: every run follows a build, so every run has
    its own db_seq and is the newest for it. The window must still bound them —
    a sweep that protected the newest run per db_seq would keep all of these,
    report "nothing to prune", and let analysis/ grow a run a session."""
    analysis = tmp_path / "analysis"
    for seq in range(1, 6):
        _report(analysis, f"2026010{seq}T000000Z.json", db_seq=seq)

    plan = T.plan_report_sweep(analysis, keep=2, cited={})

    assert _names(plan.kept) == ["20260105T000000Z.json", "20260104T000000Z.json"]
    assert {r.reason for r in plan.kept} == {"within the keep window"}
    assert _names(plan.sweep) == [
        "20260103T000000Z.json", "20260102T000000Z.json", "20260101T000000Z.json",
    ]
    assert {r.disposition for r in plan.sweep} == {T.WORKING}


def test_re_analyses_of_one_db_state_share_the_window(tmp_path):
    """The window counts runs, not DB states: with keep=0 nothing protects any
    of three re-analyses of one state, the newest included."""
    analysis = tmp_path / "analysis"
    for i in range(3):
        _report(analysis, f"2026010{i}T000000Z.json", db_seq=5)

    plan = T.plan_report_sweep(analysis, keep=0, cited={})

    assert plan.kept == ()
    assert len(plan.sweep) == 3


def test_compare_to_seq_still_resolves_the_same_file_for_every_state_in_the_window(
    tmp_path,
):
    """The guarantee the window gives `compare_to=<seq>`: for every DB state
    with a run inside the window, the resolver selects the same file after the
    sweep as before it. Here the window holds seq 3's two re-analyses and
    seq 2's newest run, so seq 2's older run goes and `compare_to=2` still
    selects the kept one; seq 1 fell out of the window and refuses loudly
    rather than resolving to something else."""
    from hallucinote.audio.compare import resolve_baseline

    analysis = tmp_path / "analysis"
    _report(analysis, "20260101T000000Z.json", db_seq=1)
    _report(analysis, "20260102T000000Z.json", db_seq=2)
    _report(analysis, "20260103T000000Z.json", db_seq=2)
    _report(analysis, "20260104T000000Z.json", db_seq=3)
    _report(analysis, "20260105T000000Z.json", db_seq=3)
    before = {seq: resolve_baseline(analysis, seq) for seq in (1, 2, 3)}

    plan = T.plan_report_sweep(analysis, keep=3, cited={})
    T.execute_sweep(plan)

    assert _names(plan.sweep) == ["20260102T000000Z.json", "20260101T000000Z.json"]
    for seq in (2, 3):
        assert resolve_baseline(analysis, seq) == before[seq]
    with pytest.raises(ValueError, match=r"db_seq=1;.*\[2, 3\]"):
        resolve_baseline(analysis, 1)


def test_an_older_state_resolves_to_a_run_that_survives_for_another_reason(tmp_path):
    """Outside the window a state keeps only what is protected on its own terms.
    Seq 1's newest run goes; its older, pinned run stays, and `compare_to=1`
    resolves to that one — the documented fallback, not a silent loss."""
    from hallucinote.audio.compare import resolve_baseline

    analysis = tmp_path / "analysis"
    pinned = _report(analysis, "20260101T000000Z.json", db_seq=1)
    _report(analysis, "20260102T000000Z.json", db_seq=1)
    _report(analysis, "20260103T000000Z.json", db_seq=2)
    T.report_pin_path(pinned).write_text("")

    plan = T.plan_report_sweep(analysis, keep=1, cited={})
    T.execute_sweep(plan)

    assert _names(plan.sweep) == ["20260102T000000Z.json"]
    assert resolve_baseline(analysis, 1) == pinned


def test_report_files_lists_reports_oldest_first_and_nothing_else(tmp_path):
    """The one definition of "a report in this directory", which both the
    resolver's candidates and a sweep's runs come from: every *.json file but
    the heartbeat, in name (chronological) order."""
    analysis = tmp_path / "analysis"
    _report(analysis, "20260102T000000Z.json")
    _report(analysis, "20260101T000000Z.json")
    (analysis / "status.json").write_text(json.dumps({"state": "done"}))
    T.report_pin_path(analysis / "20260101T000000Z.json").write_text("")
    (analysis / "notes.txt").write_text("x")
    (analysis / "folder.json").mkdir()

    assert [p.name for p in T.report_files(analysis)] == [
        "20260101T000000Z.json", "20260102T000000Z.json",
    ]
    assert T.report_files(tmp_path / "missing") == []
    assert T.report_files(str(analysis)) == T.report_files(analysis)


@pytest.mark.parametrize(("report", "expected"), [
    ({"db_seq": 7}, 7),
    ({"db_seq": 0}, 0),
    ({"db_seq": True}, None),
    ({"db_seq": False}, None),
    ({"db_seq": "7"}, None),
    ({"db_seq": 7.0}, None),
    ({"db_seq": None}, None),
    ({}, None),
    ([], None),
    ("7", None),
])
def test_report_db_seq_keys_only_on_an_int_that_is_not_a_bool(report, expected):
    """`True` would otherwise match seq 1, and a hand-edited string or float
    names no DB state."""
    assert T.report_db_seq(report) == expected


def test_a_sweep_labels_runs_with_the_shared_db_seq_key(tmp_path):
    analysis = tmp_path / "analysis"
    _report(analysis, "20260101T000000Z.json", db_seq=7)
    _report(analysis, "20260102T000000Z.json", db_seq=True)
    _report(analysis, "20260103T000000Z.json", db_seq="7")
    (analysis / "status.json").write_text(json.dumps({"state": "done"}))

    plan = T.plan_report_sweep(analysis, keep=0, cited={})

    runs = {r.path.name: r.db_seq for r in (*plan.kept, *plan.sweep)}
    assert runs == {
        "20260101T000000Z.json": 7,
        "20260102T000000Z.json": None,
        "20260103T000000Z.json": None,
    }


def test_a_pinned_run_is_never_swept_and_does_not_consume_a_keep_slot(tmp_path):
    analysis = tmp_path / "analysis"
    for i in range(3):
        _report(analysis, f"2026010{i}T000000Z.json")
    T.report_pin_path(analysis / "20260102T000000Z.json").write_text("")

    plan = T.plan_report_sweep(analysis, keep=1, cited={})

    assert _names(plan.kept) == ["20260102T000000Z.json", "20260101T000000Z.json"]
    assert _disposition(plan, "20260102T000000Z.json").disposition == T.PINNED
    assert _names(plan.sweep) == ["20260100T000000Z.json"]


def test_the_pin_marker_is_not_itself_a_run(tmp_path):
    analysis = tmp_path / "analysis"
    run = _report(analysis, "20260101T000000Z.json")
    T.report_pin_path(run).write_text("")

    plan = T.plan_report_sweep(analysis, keep=0, cited={})

    assert _names((*plan.kept, *plan.sweep)) == ["20260101T000000Z.json"]


def test_a_cited_run_is_never_swept(tmp_path):
    analysis = tmp_path / "analysis"
    _report(analysis, "20260101T000000Z.json")
    _report(analysis, "20260102T000000Z.json")

    plan = T.plan_report_sweep(
        analysis, keep=0, cited={"20260101T000000Z.json": "decisions/03-x.md"},
    )

    run = _disposition(plan, "20260101T000000Z.json")
    assert run.disposition == T.CITED
    assert "decisions/03-x.md" in run.reason
    assert "copy it into measurements/" in run.reason
    assert _names(plan.sweep) == ["20260102T000000Z.json"]


def test_an_externally_reachable_run_is_never_swept(tmp_path):
    analysis = tmp_path / "analysis"
    _report(analysis, "20260101T000000Z.json")

    plan = T.plan_report_sweep(
        analysis, keep=0, cited={},
        reachable={"20260101T000000Z.json": "compare_to baseline of measurements/m.json"},
    )

    assert plan.sweep == ()
    assert _disposition(plan, "20260101T000000Z.json").disposition == T.REACHABLE


def test_a_run_kept_by_the_window_keeps_its_baseline(tmp_path):
    """Reachability is computed over what the plan KEEPS, so a working run the
    window keeps protects its baseline — while a skipped middle run goes."""
    analysis = tmp_path / "analysis"
    _report(analysis, "20260100T000000Z.json")
    _report(analysis, "20260101T000000Z.json")
    _report(analysis, "20260102T000000Z.json", baseline="20260100T000000Z.json")

    plan = T.plan_report_sweep(analysis, keep=1, cited={})

    assert _names(plan.sweep) == ["20260101T000000Z.json"]
    assert _disposition(plan, "20260100T000000Z.json").disposition == T.REACHABLE


def test_a_reachable_run_does_not_consume_a_keep_slot(tmp_path):
    """Like a pin: protecting a baseline must not silently evict a working run."""
    analysis = tmp_path / "analysis"
    _report(analysis, "20260100T000000Z.json")
    _report(analysis, "20260101T000000Z.json")
    holder = _report(analysis, "20260102T000000Z.json", db_seq=1,
                     baseline="20260101T000000Z.json")
    T.report_pin_path(holder).write_text("")

    plan = T.plan_report_sweep(analysis, keep=1, cited={})

    assert plan.sweep == ()
    assert _disposition(plan, "20260101T000000Z.json").disposition == T.REACHABLE
    assert _disposition(plan, "20260100T000000Z.json").reason == "within the keep window"


def test_a_window_runs_baseline_does_not_consume_a_keep_slot(tmp_path):
    """The same holds when the holder is itself only in the window: C takes a
    slot, its baseline B is reachable rather than working, and the second slot
    goes to A."""
    analysis = tmp_path / "analysis"
    _report(analysis, "20260100T000000Z.json")                            # A
    _report(analysis, "20260101T000000Z.json")                            # B
    _report(analysis, "20260102T000000Z.json", baseline="20260101T000000Z.json")  # C

    plan = T.plan_report_sweep(analysis, keep=2, cited={})

    assert plan.sweep == ()
    b = _disposition(plan, "20260101T000000Z.json")
    assert (b.disposition, b.reason) == (
        T.REACHABLE, "compare_to baseline of 20260102T000000Z.json",
    )
    assert _disposition(plan, "20260100T000000Z.json").reason == "within the keep window"


def test_reachability_is_transitive(tmp_path):
    analysis = tmp_path / "analysis"
    _report(analysis, "20260100T000000Z.json")
    _report(analysis, "20260101T000000Z.json", baseline="20260100T000000Z.json")
    holder = _report(analysis, "20260102T000000Z.json", db_seq=9,
                     baseline="20260101T000000Z.json")
    T.report_pin_path(holder).write_text("")

    plan = T.plan_report_sweep(analysis, keep=0, cited={})

    assert plan.sweep == ()
    assert _disposition(plan, "20260100T000000Z.json").reason == (
        "compare_to baseline of 20260101T000000Z.json"
    )


def test_a_swept_runs_baseline_is_not_protected_by_it(tmp_path):
    """A run the sweep removes names nothing any more — its baseline is
    working unless something KEPT reaches it."""
    analysis = tmp_path / "analysis"
    _report(analysis, "20260100T000000Z.json")
    _report(analysis, "20260101T000000Z.json", baseline="20260100T000000Z.json")

    plan = T.plan_report_sweep(analysis, keep=0, cited={})

    assert _names(plan.sweep) == ["20260101T000000Z.json", "20260100T000000Z.json"]


def test_an_unreadable_report_refuses_the_sweep_and_names_it(tmp_path):
    analysis = tmp_path / "analysis"
    _report(analysis, "20260101T000000Z.json")
    _report(analysis, "20260102T000000Z.json", body="{not json")

    with pytest.raises(T.SweepRefused, match="20260102T000000Z.json"):
        T.plan_report_sweep(analysis, keep=0, cited={})


def test_an_analysis_in_flight_refuses_unless_forced(tmp_path):
    analysis = tmp_path / "analysis"
    _report(analysis, "20260101T000000Z.json")
    _report(analysis, "20260102T000000Z.json")
    (analysis / "status.json").write_text(json.dumps({"state": "running"}))

    with pytest.raises(T.SweepRefused, match="in flight"):
        T.plan_report_sweep(analysis, keep=0, cited={})

    plan = T.plan_report_sweep(analysis, keep=0, cited={}, force=True)
    assert _names(plan.sweep) == ["20260102T000000Z.json", "20260101T000000Z.json"]


def test_plan_report_sweep_writes_nothing(tmp_path):
    analysis = tmp_path / "analysis"
    for i in range(3):
        _report(analysis, f"2026010{i}T000000Z.json")
    before = {p.name: p.read_bytes() for p in analysis.iterdir()}

    plan = T.plan_report_sweep(analysis, keep=0, cited={})

    assert len(plan.sweep) == 3
    assert {p.name: p.read_bytes() for p in analysis.iterdir()} == before


def test_plan_report_sweep_rejects_a_negative_keep(tmp_path):
    with pytest.raises(ValueError, match="keep"):
        T.plan_report_sweep(tmp_path, keep=-1, cited={})


def test_execute_sweep_removes_planned_report_files_only(tmp_path):
    analysis = tmp_path / "analysis"
    for i in range(3):
        _report(analysis, f"2026010{i}T000000Z.json")

    plan = T.plan_report_sweep(analysis, keep=1, cited={})
    result = T.execute_sweep(plan)

    assert sorted(p.name for p in analysis.iterdir()) == ["20260102T000000Z.json"]
    assert sorted(p.name for p in result.removed) == [
        "20260100T000000Z.json", "20260101T000000Z.json",
    ]
    assert result.freed_bytes == plan.reclaimable_bytes > 0
    assert result.failures == ()


def test_baseline_refs_of_tolerates_every_shape():
    assert T.baseline_refs_of({}) == ()
    assert T.baseline_refs_of({"compare_to": None}) == ()
    assert T.baseline_refs_of({"compare_to": {"baseline": {"ref": None}}}) == ()
    assert T.baseline_refs_of([]) == ()
    assert T.baseline_refs_of(
        {"compare_to": {"baseline": {"ref": "analysis/x.json"}}}
    ) == ("analysis/x.json",)


@pytest.mark.parametrize("ref", [
    "analysis/20260101T000000Z.json",
    "~/songs/demo/analysis/20260101T000000Z.json",
    "/abs/songs/demo/analysis/20260101T000000Z.json",
])
def test_ref_basename_reads_every_portable_path_form(ref):
    assert T.ref_basename(ref) == "20260101T000000Z.json"


# --- the song-level plan: decisions cite, measurements reach ----------------


def _song(tmp_path: Path) -> Path:
    song = tmp_path / "demo"
    (song / "decisions").mkdir(parents=True)
    return song


def test_song_plan_protects_a_run_a_decision_cites(tmp_path):
    song = _song(tmp_path)
    _report(song / "analysis", "20260101T000000Z.json")
    _report(song / "analysis", "20260102T000000Z.json")
    (song / "decisions" / "01-x.md").write_text(
        "the numbers in `analysis/20260101T000000Z.json` say so", encoding="utf-8",
    )

    plan = T.plan_song_report_sweep(song, keep=0)

    run = _disposition(plan, "20260101T000000Z.json")
    assert (run.disposition, run.reason.split(";")[0]) == (
        T.CITED, "cited by decisions/01-x.md",
    )
    assert _names(plan.sweep) == ["20260102T000000Z.json"]


def test_song_plan_protects_the_baseline_of_a_measurement(tmp_path):
    """A cited run is permanent, so the baseline it names stays reachable even
    when nothing left in analysis/ names it — the shape R7 produced in the
    shipped example (the after report promoted, the before report left)."""
    song = _song(tmp_path)
    _report(song / "analysis", "20260101T000000Z.json", db_seq=1)
    _report(song / "analysis", "20260102T000000Z.json", db_seq=1)
    _report(song / "measurements", "20260103T000000Z.json",
            baseline="20260101T000000Z.json")

    plan = T.plan_song_report_sweep(song, keep=0)

    run = _disposition(plan, "20260101T000000Z.json")
    assert run.disposition == T.REACHABLE
    assert run.reason == "compare_to baseline of measurements/20260103T000000Z.json"
    assert _names(plan.sweep) == ["20260102T000000Z.json"]


def test_song_plan_refuses_an_unreadable_measurement(tmp_path):
    song = _song(tmp_path)
    _report(song / "analysis", "20260101T000000Z.json")
    _report(song / "measurements", "m.json", body="{broken")

    with pytest.raises(T.SweepRefused, match="m.json"):
        T.plan_song_report_sweep(song, keep=0)


def test_song_plan_never_targets_measurements(tmp_path):
    song = _song(tmp_path)
    _report(song / "measurements", "2026-01-01-uncited.json")

    plan = T.plan_song_report_sweep(song, keep=0)

    assert plan.sweep == () and plan.kept == ()


# --- accountability: every tracked evidence file is cited or reachable ------


def test_an_uncited_measurement_is_unaccounted(tmp_path):
    song = _song(tmp_path)
    (song / "measurements").mkdir()
    (song / "measurements" / "lens.txt").write_text("x", encoding="utf-8")

    loose = T.unaccounted_evidence(song)

    assert [u.path.name for u in loose] == ["lens.txt"]


def test_a_measurement_cited_by_a_decision_is_accounted(tmp_path):
    song = _song(tmp_path)
    (song / "measurements").mkdir()
    (song / "measurements" / "lens.txt").write_text("x", encoding="utf-8")
    (song / "decisions" / "01.md").write_text("see measurements/lens.txt")

    assert T.unaccounted_evidence(song) == []


def test_an_extra_citing_root_accounts_only_for_what_it_cites(tmp_path):
    """Widening the citing surface is not a blanket pass: an uncited
    measurement still fails with the extra root present."""
    song = _song(tmp_path)
    (song / "measurements").mkdir()
    (song / "measurements" / "quoted.json").write_text("{}", encoding="utf-8")
    (song / "measurements" / "orphan.json").write_text("{}", encoding="utf-8")
    tour = tmp_path / "tour.md"
    tour.write_text("figures from measurements/quoted.json", encoding="utf-8")

    assert [u.path.name for u in T.unaccounted_evidence(song)] == [
        "orphan.json", "quoted.json",
    ]
    loose = T.unaccounted_evidence(song, citing_roots=[tour])
    assert [u.path.name for u in loose] == ["orphan.json"]


def test_an_analysis_run_is_accounted_by_being_a_tracked_runs_baseline(tmp_path):
    song = _song(tmp_path)
    _report(song / "analysis", "20260101T000000Z.json")
    _report(song / "measurements", "20260102T000000Z.json",
            baseline="20260101T000000Z.json")
    (song / "decisions" / "01.md").write_text("measurements/20260102T000000Z.json")

    assert T.unaccounted_evidence(song) == []


def test_an_uncited_unreferenced_analysis_run_is_unaccounted(tmp_path):
    """Being inside the keep window keeps a run on disk, but does not account
    for it in a tracked tree — the rule is stricter than the keep-set."""
    song = _song(tmp_path)
    _report(song / "analysis", "20260101T000000Z.json", db_seq=3)
    (song / "analysis" / "status.json").write_text("{}")

    loose = T.unaccounted_evidence(song)

    assert [u.path.name for u in loose] == ["20260101T000000Z.json"]
