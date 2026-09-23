"""The shipped evidence tree has a budget and accounts for every file in it.

`examples/*/` ships real mix-review evidence — `analysis/` runs, the
`measurements/` a decision cites, and the `captured_session.json` snapshot — in
a public repo whose history is permanent. That is the same one-way door the
media budget in `test_tour_freshness.py` holds, so the evidence tree gets the
same kind of lock. There are two halves:

- **Budget.** The tree stays under a byte cap, raised only by an owner decision.
- **Accountability.** Every file in it is there for a reason the retention rule
  names (`docs/song-authoring-conventions.md` → *Filesystem layout*): each
  `measurements/` file is cited, and each `analysis/` file is cited or is a
  tracked run's `compare_to` baseline. An uncited file fails here, which forces
  the citation to be written or the file to go.

Same constraint as the tour test: committed files are read by path, with no
mtimes and no `git log`. CI checks PRs out detached, and an ambient-state
assertion is green on `push:` and red on `pull_request:`. The flip side is that
a run you analyzed locally into an example's tracked `analysis/` fails this
test until it is cited or removed, which is the point.
"""
from __future__ import annotations

from pathlib import Path

from hallucinote.takes import (
    ANALYSIS_DIRNAME,
    MEASUREMENTS_DIRNAME,
    unaccounted_evidence,
)

_REPO = Path(__file__).resolve().parents[2]
_EXAMPLES = _REPO / "examples"
_TOUR = _REPO / "docs" / "tour.md"

# The tracked evidence byte cap. Sized at roughly 4x the ~1.05 MB the one
# example song carried when the cap was set, with no second example song to
# calibrate against. Confidence is low. A second tracked example song, or a
# session that legitimately needs more, is what would change it. Do not raise it
# without an owner decision (public repo, permanent history).
_EVIDENCE_BUDGET_BYTES = 4 * 1024 * 1024

# Citing surfaces beyond a song's own decisions/*.md, per example song. The
# tour is the published document that quotes the example's figures, which is
# the job a citation does; the melody-lens measurement it quotes in beat 5 is
# cited by no decision. PENDING OWNER VETO: this widens the citing surface for
# the shipped example only. The check itself carries no song-specific branch,
# and a songs-workspace song gets decisions-only by default.
_EXTRA_CITING_ROOTS: dict[str, tuple[Path, ...]] = {
    "punk-fate": (_TOUR,),
}


def _example_songs() -> list[Path]:
    return sorted(
        p for p in _EXAMPLES.iterdir()
        if p.is_dir()
        and ((p / ANALYSIS_DIRNAME).is_dir() or (p / MEASUREMENTS_DIRNAME).is_dir())
    )


def _evidence_bytes(song: Path) -> int:
    total = 0
    for name in (ANALYSIS_DIRNAME, MEASUREMENTS_DIRNAME):
        directory = song / name
        if directory.is_dir():
            total += sum(p.stat().st_size for p in directory.rglob("*") if p.is_file())
    snapshot = song / "captured_session.json"
    if snapshot.is_file():
        total += snapshot.stat().st_size
    return total


def test_there_is_an_example_song_to_check():
    """Both checks below loop over example songs; with none, they would pass
    vacuously."""
    assert [p.name for p in _example_songs()], (
        f"no example song with an evidence tree under {_EXAMPLES}"
    )


def test_every_extra_citing_root_names_a_real_song_and_document():
    """A stale entry here would widen nothing, which is quiet. Fail it instead."""
    songs = {p.name for p in _example_songs()}
    for slug, roots in _EXTRA_CITING_ROOTS.items():
        assert slug in songs, f"_EXTRA_CITING_ROOTS names no example song {slug!r}"
        for root in roots:
            assert root.is_file(), f"citing root {root} does not exist"


def test_tracked_evidence_stays_under_the_byte_budget():
    total = sum(_evidence_bytes(song) for song in _example_songs())
    assert total <= _EVIDENCE_BUDGET_BYTES, (
        f"examples/ carries {total / 1024 / 1024:.2f} MB of evidence "
        f"(analysis/, measurements/, captured_session.json); the budget is "
        f"{_EVIDENCE_BUDGET_BYTES / 1024 / 1024:.0f} MB. Prune working runs "
        "(`hallucinote evidence prune`). Do not raise the budget without an "
        "owner decision: the repo is public and its history is permanent."
    )


def test_every_tracked_evidence_file_is_accounted_for():
    offenders = []
    for song in _example_songs():
        roots = _EXTRA_CITING_ROOTS.get(song.name, ())
        for item in unaccounted_evidence(song, citing_roots=roots):
            offenders.append(f"  {item.path.relative_to(_REPO)} — {item.why}")
    assert not offenders, (
        "evidence files the retention rule cannot account for:\n"
        + "\n".join(offenders)
        + "\n\nCite each from the decision that acted on it (a measurements/ "
        "file), or make it a cited or baseline run (an analysis/ file), or "
        "remove it. The rule is docs/song-authoring-conventions.md → "
        "Filesystem layout."
    )
