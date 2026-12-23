"""`hallucinote evidence` — the operator surface over report retention.

Prune deletes evidence, so these tests pin the safety properties as hard as the
behavior: it is a dry run until --apply, it refuses an ambiguous target, it
refuses rather than deletes when it cannot see every reference, and a cited,
reachable or pinned run survives.
"""
from __future__ import annotations

import json

import pytest

from hallucinote.tools import evidence_cli


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """A legacy-layout workspace (songs/<slug>/) rooted at cwd."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HALLUCINOTE_SONGS_ROOT", raising=False)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    return tmp_path


def _song(workspace, slug="demo"):
    song = workspace / "songs" / slug
    (song / "analysis").mkdir(parents=True, exist_ok=True)
    (song / "decisions").mkdir(exist_ok=True)
    return song


def _run(song, name, *, db_seq=None, baseline=None, where="analysis"):
    payload: dict = {"schema_version": "1", "song_slug": song.name, "db_seq": db_seq}
    if baseline:
        payload["compare_to"] = {"baseline": {"ref": f"analysis/{baseline}"}}
    path = song / where / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _four_working_runs(song):
    for i in range(4):
        _run(song, f"2026010{i}T000000Z.json")


# --- list ------------------------------------------------------------------


def test_list_shows_each_runs_disposition_and_reason(workspace, capsys):
    song = _song(workspace)
    _run(song, "20260100T000000Z.json")
    _run(song, "20260101T000000Z.json", db_seq=4, baseline="20260100T000000Z.json")
    _run(song, "2026-01-02-cited.json", where="measurements")
    (song / "decisions" / "01-x.md").write_text("see measurements/2026-01-02-cited.json")

    assert evidence_cli.main(["list", "--song", "demo"]) == 0

    out = capsys.readouterr().out
    assert "analysis/ — 2 run(s)" in out
    assert "compare_to baseline of 20260101T000000Z.json" in out
    assert "within the keep window" in out
    assert "cited by decisions/01-x.md" in out


def test_list_flags_an_unaccounted_file(workspace, capsys):
    song = _song(workspace)
    _run(song, "2026-01-02-orphan.json", where="measurements")

    assert evidence_cli.main(["list", "--song", "demo"]) == 0

    out = capsys.readouterr().out
    assert "UNCITED" in out
    assert "measurements/2026-01-02-orphan.json — no citing document names it" in out


def test_list_cite_root_widens_the_citing_surface(workspace, capsys):
    song = _song(workspace)
    _run(song, "2026-01-02-quoted.json", where="measurements")
    tour = workspace / "tour.md"
    tour.write_text("quoted from measurements/2026-01-02-quoted.json")

    evidence_cli.main(["list", "--song", "demo", "--cite-root", str(tour)])

    out = capsys.readouterr().out
    assert "UNCITED" not in out and "unaccounted" not in out


def test_list_reports_a_refusal_instead_of_crashing(workspace, capsys):
    song = _song(workspace)
    (song / "analysis" / "20260101T000000Z.json").write_text("{nope")

    assert evidence_cli.main(["list", "--song", "demo"]) == 0

    assert "cannot classify" in capsys.readouterr().out


def test_list_refuses_an_unknown_song(workspace, capsys):
    assert evidence_cli.main(["list", "--song", "nope"]) == 2
    assert "no song directory" in capsys.readouterr().err


# --- prune -----------------------------------------------------------------


def test_prune_requires_an_explicit_target(workspace, capsys):
    _four_working_runs(_song(workspace))

    assert evidence_cli.main(["prune"]) == 2
    assert "--song SLUG or --all" in capsys.readouterr().err


def test_prune_is_a_dry_run_by_default(workspace, capsys):
    song = _song(workspace)
    _four_working_runs(song)

    assert evidence_cli.main(["prune", "--song", "demo", "--keep", "0"]) == 0

    assert len(list((song / "analysis").iterdir())) == 4
    out = capsys.readouterr().out
    assert "4 working run(s) to remove" in out
    assert "dry run — nothing was removed" in out


def test_explicit_dry_run_removes_nothing(workspace):
    song = _song(workspace)
    _four_working_runs(song)

    evidence_cli.main(["prune", "--song", "demo", "--keep", "0", "--dry-run"])

    assert len(list((song / "analysis").iterdir())) == 4


def test_dry_run_and_apply_contradict(workspace, capsys):
    _song(workspace)
    assert evidence_cli.main(["prune", "--song", "demo", "--dry-run", "--apply"]) == 2
    assert "contradict" in capsys.readouterr().err


def test_prune_apply_removes_only_working_runs_outside_the_window(workspace, capsys):
    song = _song(workspace)
    _run(song, "20260100T000000Z.json")                       # baseline of 03
    _run(song, "20260101T000000Z.json")                       # working, swept
    _run(song, "20260102T000000Z.json")                       # pinned
    (song / "analysis" / "20260102T000000Z.json.pinned").write_text("")
    _run(song, "20260103T000000Z.json", baseline="20260100T000000Z.json")  # window

    assert evidence_cli.main(["prune", "--song", "demo", "--keep", "1", "--apply"]) == 0

    left = sorted(p.name for p in (song / "analysis").glob("*.json"))
    assert left == [
        "20260100T000000Z.json", "20260102T000000Z.json", "20260103T000000Z.json",
    ]
    assert "removed 1 run(s)" in capsys.readouterr().out


def test_prune_bounds_runs_that_each_carry_their_own_db_seq(workspace, capsys):
    """The normal mix-review loop: each run follows a build, so each has its
    own db_seq. `--keep 2` must leave two, not report "nothing to prune" while
    analysis/ grows a run a session."""
    song = _song(workspace)
    for seq in range(1, 5):
        _run(song, f"2026010{seq}T000000Z.json", db_seq=seq)

    assert evidence_cli.main(["prune", "--song", "demo", "--keep", "2", "--apply"]) == 0

    left = sorted(p.name for p in (song / "analysis").glob("*.json"))
    assert left == ["20260103T000000Z.json", "20260104T000000Z.json"]
    out = capsys.readouterr().out
    assert "nothing to prune" not in out
    assert "removed 2 run(s)" in out


def test_prune_never_touches_measurements(workspace):
    song = _song(workspace)
    _run(song, "2026-01-01-uncited.json", where="measurements")

    evidence_cli.main(["prune", "--song", "demo", "--keep", "0", "--apply"])

    assert (song / "measurements" / "2026-01-01-uncited.json").exists()


def test_prune_refuses_and_removes_nothing_when_a_report_is_unreadable(
    workspace, capsys,
):
    song = _song(workspace)
    _four_working_runs(song)
    (song / "analysis" / "20260109T000000Z.json").write_text("{broken")

    assert evidence_cli.main(["prune", "--song", "demo", "--keep", "0", "--apply"]) == 1

    assert len(list((song / "analysis").iterdir())) == 5
    assert "REFUSED" in capsys.readouterr().err


def test_prune_refuses_during_an_analysis_unless_forced(workspace):
    song = _song(workspace)
    _four_working_runs(song)
    (song / "analysis" / "status.json").write_text(json.dumps({"state": "running"}))

    assert evidence_cli.main(["prune", "--song", "demo", "--keep", "0", "--apply"]) == 1
    assert len(list((song / "analysis").glob("2026*.json"))) == 4

    assert evidence_cli.main(
        ["prune", "--song", "demo", "--keep", "0", "--apply", "--force"]
    ) == 0
    assert list((song / "analysis").glob("2026*.json")) == []


def test_prune_all_walks_every_song(workspace):
    for slug in ("one", "two"):
        _four_working_runs(_song(workspace, slug))

    assert evidence_cli.main(["prune", "--all", "--keep", "1", "--apply"]) == 0

    for slug in ("one", "two"):
        assert len(list((workspace / "songs" / slug / "analysis").iterdir())) == 1


def test_all_enumerates_songs_with_either_evidence_directory(workspace):
    """A song whose only evidence is measurements/ is still an evidence song;
    one with only captures/ is not."""
    _song(workspace, "analysed")
    (workspace / "songs" / "measured" / "measurements").mkdir(parents=True)
    (workspace / "songs" / "rendered" / "captures").mkdir(parents=True)

    assert evidence_cli.discover_song_slugs() == ["analysed", "measured"]


def test_all_follows_the_songs_root_env_var(workspace, monkeypatch):
    """`--all` must enumerate the root `resolve_song_dir` resolves per-slug,
    which honours $HALLUCINOTE_SONGS_ROOT before any marker."""
    elsewhere = workspace / "elsewhere"
    (elsewhere / "gamma" / "analysis").mkdir(parents=True)
    _song(workspace, "decoy")
    monkeypatch.setenv("HALLUCINOTE_SONGS_ROOT", str(elsewhere))

    assert evidence_cli.discover_song_slugs() == ["gamma"]


def test_prune_refuses_an_unknown_song(workspace, capsys):
    assert evidence_cli.main(["prune", "--song", "nope"]) == 2
    assert "no song directory" in capsys.readouterr().err


@pytest.mark.parametrize("bad", ["../escape", "/etc", "Upper"])
def test_prune_refuses_a_slug_that_is_not_path_safe(workspace, capsys, bad):
    assert evidence_cli.main(["prune", "--song", bad, "--apply"]) == 2
    assert "invalid slug" in capsys.readouterr().err


def test_prune_rejects_a_negative_keep(workspace, capsys):
    _song(workspace)
    assert evidence_cli.main(["prune", "--song", "demo", "--keep", "-1"]) == 2
    assert "--keep must be >= 0" in capsys.readouterr().err


# --- pin -------------------------------------------------------------------


def test_pin_then_unpin_round_trips(workspace, capsys):
    song = _song(workspace)
    run = _run(song, "20260101T000000Z.json")

    assert evidence_cli.main(["pin", str(run)]) == 0
    assert (song / "analysis" / "20260101T000000Z.json.pinned").exists()
    evidence_cli.main(["prune", "--song", "demo", "--keep", "0", "--apply"])
    assert run.exists()

    assert evidence_cli.main(["unpin", str(run)]) == 0
    assert not (song / "analysis" / "20260101T000000Z.json.pinned").exists()


def test_pin_refuses_what_is_not_a_report(workspace, capsys):
    song = _song(workspace)
    assert evidence_cli.main(["pin", str(song / "analysis")]) == 2
    assert "not a report file" in capsys.readouterr().err


def test_evidence_is_registered_on_the_hallucinote_cli():
    from hallucinote import cli

    assert cli._SUBCOMMANDS["evidence"] == ("hallucinote.tools.evidence_cli", "main")
    assert "evidence" in cli._SUMMARY
