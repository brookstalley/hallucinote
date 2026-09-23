"""hallucinote.constraint — the framework runs a rule the song declares.

The package is a mechanism with no rules of its own. These tests pin the contract a
song's own constraint test relies on: a predicate's answer is reported as given, a
finding can ask but never block, an ``info`` remark never counts as a violation, the
bar reads place a note in the bar it is actually in (including across a meter change),
every note carries the track it came from, and the context stays one section wide.
"""
from __future__ import annotations

import ast
import dataclasses
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import hallucinote.constraint as constraint_pkg
from hallucinote.constraint import (
    Constraint,
    ConstraintCtx,
    ConstraintFinding,
    ConstraintReport,
    SectionConstraint,
    analyze_constraints,
)
from hallucinote.meter import BarGrid, MeterMap, MeterPoint

PACKAGE_DIR = Path(constraint_pkg.__file__).parent


def _note(pitch, start, dur=1.0, track="Lead", vel=90):
    return {
        "pitch": pitch,
        "start_beats": start,
        "duration_beats": dur,
        "velocity": vel,
        "track": track,
    }


def _ctx(section="verse", start_bar=9.0, end_bar=13.0, beats_per_bar=4.0,
         key_pc=4, mode="Harmonic Minor"):
    return ConstraintCtx.uniform(
        section=section, start_bar=start_bar, end_bar=end_bar,
        beats_per_bar=beats_per_bar, key_pc=key_pc, mode=mode,
    )


def _finding(section, severity="warning", kind="rule-broken"):
    return ConstraintFinding(
        kind=kind, severity=severity, section=section,
        detail="the rule broke here — intended?",
    )


def _always(severity):
    def predicate(notes, ctx):
        return _finding(ctx.section, severity=severity)
    return predicate


def _never(notes, ctx):
    return None


# ---------------------------------------------------------------------------
# Running predicates
# ---------------------------------------------------------------------------


def test_a_predicate_returning_none_yields_no_findings():
    inputs = [SectionConstraint(ctx=_ctx(), notes=(_note(64, 0.0),))]
    report = analyze_constraints(inputs, [Constraint("quiet", "never fires", _never)])
    assert report.findings == ()
    assert report.violations == ()


def test_a_warning_finding_is_a_violation():
    inputs = [SectionConstraint(ctx=_ctx(), notes=())]
    report = analyze_constraints(inputs, [Constraint("r", "i", _always("warning"))])
    assert len(report.violations) == 1
    assert report.violations[0].severity == "warning"


def test_an_info_finding_is_reported_but_is_never_a_violation():
    inputs = [SectionConstraint(ctx=_ctx(), notes=())]
    report = analyze_constraints(inputs, [Constraint("r", "i", _always("info"))])
    assert len(report.findings) == 1
    assert report.violations == ()


def test_a_finding_cannot_be_blocking():
    with pytest.raises(ValueError, match="blocking"):
        ConstraintFinding(kind="k", severity="blocking", section="s", detail="d")


def test_a_finding_rejects_any_severity_outside_info_and_warning():
    with pytest.raises(ValueError):
        ConstraintFinding(kind="k", severity="error", section="s", detail="d")


def test_two_constraints_over_one_section_give_at_most_one_finding_each():
    inputs = [SectionConstraint(ctx=_ctx(), notes=(_note(64, 0.0), _note(64, 4.0)))]
    report = analyze_constraints(
        inputs,
        [
            Constraint("a", "i", _always("warning")),
            Constraint("b", "i", _always("info")),
        ],
    )
    assert [f.severity for f in report.findings] == ["warning", "info"]


def test_every_constraint_runs_over_every_section_in_order():
    inputs = [
        SectionConstraint(ctx=_ctx(section="verse", start_bar=1.0, end_bar=5.0), notes=()),
        SectionConstraint(ctx=_ctx(section="chorus", start_bar=5.0, end_bar=9.0), notes=()),
    ]
    report = analyze_constraints(
        inputs,
        [Constraint("a", "i", _always("warning")), Constraint("b", "i", _always("info"))],
    )
    assert [f.section for f in report.findings] == ["verse", "verse", "chorus", "chorus"]


def test_a_predicate_returning_anything_but_a_finding_or_none_raises():
    def returns_a_list(notes, ctx):
        return [_finding(ctx.section), _finding(ctx.section)]

    inputs = [SectionConstraint(ctx=_ctx(), notes=())]
    with pytest.raises(TypeError, match="returns-a-list"):
        analyze_constraints(inputs, [Constraint("returns-a-list", "i", returns_a_list)])


def test_inputs_are_reusable_across_constraint_sets():
    inputs = [SectionConstraint(ctx=_ctx(), notes=(_note(64, 0.0),))]
    first = analyze_constraints(inputs, [Constraint("a", "i", _always("warning"))])
    second = analyze_constraints(inputs, [Constraint("b", "i", _never)])
    third = analyze_constraints(inputs, [Constraint("a", "i", _always("warning"))])
    assert len(first.violations) == 1
    assert second.findings == ()
    assert third == first


def test_a_constraint_set_given_as_a_one_shot_iterable_still_runs_on_every_section():
    inputs = [
        SectionConstraint(ctx=_ctx(section="a", start_bar=1.0, end_bar=5.0), notes=()),
        SectionConstraint(ctx=_ctx(section="b", start_bar=5.0, end_bar=9.0), notes=()),
    ]
    once = (c for c in [Constraint("r", "i", _always("warning"))])
    report = analyze_constraints(inputs, once)
    assert [f.section for f in report.findings] == ["a", "b"]


def test_the_predicate_sees_the_section_notes_and_ctx():
    seen = []

    def spy(notes, ctx):
        seen.append((notes, ctx))
        return None

    ctx = _ctx()
    notes = (_note(64, 0.0), _note(40, 1.0, track="Bass"))
    analyze_constraints([SectionConstraint(ctx=ctx, notes=notes)], [Constraint("s", "i", spy)])
    assert seen == [(notes, ctx)]


def test_report_to_dict_carries_every_finding():
    report = ConstraintReport(findings=(_finding("verse"),))
    assert report.to_dict() == {
        "findings": [{
            "kind": "rule-broken", "severity": "warning", "section": "verse",
            "detail": "the rule broke here — intended?", "metric": None, "track": None,
        }]
    }


# ---------------------------------------------------------------------------
# Bar reads — 4/4, 3/4, and a section that crosses a meter change
# ---------------------------------------------------------------------------


def test_bar_of_is_absolute_and_one_based_in_four_four():
    ctx = _ctx(start_bar=9.0, end_bar=13.0)
    assert ctx.bar_of(_note(64, 0.0)) == 9
    assert ctx.bar_of(_note(64, 3.99)) == 9
    assert ctx.bar_of(_note(64, 4.0)) == 10
    assert ctx.bar_of(_note(64, 15.5)) == 12


def test_beat_in_bar_in_four_four():
    ctx = _ctx()
    assert ctx.beat_in_bar(_note(64, 0.0)) == 0.0
    assert ctx.beat_in_bar(_note(64, 6.5)) == pytest.approx(2.5)


def test_strong_beats_in_four_four_are_beats_one_and_three():
    ctx = _ctx()
    strong = [b for b in (0.0, 1.0, 2.0, 3.0, 0.5) if ctx.is_strong_beat(_note(64, 4.0 + b))]
    assert strong == [0.0, 2.0]


def test_bar_reads_in_three_four():
    ctx = _ctx(start_bar=1.0, end_bar=5.0, beats_per_bar=3.0)
    assert ctx.bar_of(_note(64, 3.0)) == 2
    assert ctx.bar_of(_note(64, 11.0)) == 4
    assert ctx.beat_in_bar(_note(64, 4.5)) == pytest.approx(1.5)
    assert ctx.beats_per_bar_of(_note(64, 4.5)) == 3.0


def test_strong_beats_in_three_four_are_the_downbeat_and_the_half_bar_point():
    """Beat 1 and the half-bar point (1.5 beats in), and NOT beat 3 — the 3/4 case
    the song-local probe never exercised."""
    ctx = _ctx(start_bar=1.0, end_bar=5.0, beats_per_bar=3.0)
    bar2 = 3.0
    offsets = (0.0, 1.0, 1.5, 2.0, 2.5)
    strong = [b for b in offsets if ctx.is_strong_beat(_note(64, bar2 + b))]
    assert strong == [0.0, 1.5]


def _mixed_ctx():
    """Bars 5-8: two bars of 4/4, one of 7/4, one of 4/4 — read from a meter map."""
    meter = (
        MeterMap.parse("4/4")
        .with_point(MeterPoint(7.0, 7, 4))
        .with_point(MeterPoint(8.0, 4, 4))
    )
    return ConstraintCtx(
        section="hang", start_bar=5.0, end_bar=9.0,
        bars=meter.grid_for(5.0, 9.0), key_pc=None, mode=None,
    )


def test_a_section_crossing_a_meter_change_places_notes_in_their_own_bar():
    ctx = _mixed_ctx()
    assert ctx.bars.bar_lengths == pytest.approx((4.0, 4.0, 7.0, 4.0))
    # Beat 8 opens the 7/4 bar (bar 7); beat 14 is 6 beats into it, still bar 7.
    assert ctx.bar_of(_note(64, 8.0)) == 7
    assert ctx.bar_of(_note(64, 14.0)) == 7
    assert ctx.beat_in_bar(_note(64, 14.0)) == pytest.approx(6.0)
    # Beat 15 opens bar 8 (a scalar ruler would have put it 3 beats into bar 8).
    assert ctx.bar_of(_note(64, 15.0)) == 8
    assert ctx.beat_in_bar(_note(64, 15.0)) == 0.0
    assert ctx.beats_per_bar_of(_note(64, 10.0)) == 7.0


def test_the_seven_four_bar_s_strong_beats_are_its_downbeat_and_its_midpoint():
    ctx = _mixed_ctx()
    assert ctx.is_strong_beat(_note(64, 8.0))
    assert ctx.is_strong_beat(_note(64, 8.0 + 3.5))
    assert not ctx.is_strong_beat(_note(64, 8.0 + 2.0))  # beat 3 of a 7/4 bar


def test_notes_outside_the_section_continue_the_bar_line():
    """A layer may carry a pickup before the first downbeat or a note overhanging
    the end; both read against a continuing bar line rather than clamping."""
    ctx = _ctx(start_bar=9.0, end_bar=11.0)  # bars 9-10, 8 beats
    assert ctx.bar_of(_note(64, 8.0)) == 11
    assert ctx.bar_of(_note(64, 13.0)) == 12
    assert ctx.beat_in_bar(_note(64, 13.0)) == pytest.approx(1.0)
    assert ctx.bar_of(_note(64, -1.0)) == 8
    assert ctx.beat_in_bar(_note(64, -1.0)) == pytest.approx(3.0)
    assert ctx.is_strong_beat(_note(64, -2.0))


def test_a_ctx_rejects_a_grid_that_does_not_match_its_span():
    with pytest.raises(ValueError, match="bar grid"):
        ConstraintCtx(
            section="s", start_bar=1.0, end_bar=5.0,
            bars=BarGrid.uniform(4.0, 8.0), key_pc=None, mode=None,
        )


def test_a_ctx_rejects_a_key_that_is_not_a_pitch_class():
    with pytest.raises(ValueError, match="pitch class"):
        _ctx(key_pc=12)


def test_a_key_less_ctx_is_valid():
    ctx = _ctx(key_pc=None, mode=None)
    assert ctx.key_pc is None
    assert ctx.mode is None


# ---------------------------------------------------------------------------
# Track tags
# ---------------------------------------------------------------------------


def test_a_note_without_a_track_tag_is_refused():
    untagged = {"pitch": 64, "start_beats": 0.0, "duration_beats": 1.0, "velocity": 90}
    with pytest.raises(ValueError, match="track"):
        SectionConstraint(ctx=_ctx(), notes=(untagged,))


def test_a_note_with_an_empty_track_tag_is_refused():
    with pytest.raises(ValueError, match="track"):
        SectionConstraint(ctx=_ctx(), notes=(_note(64, 0.0, track=""),))


def test_notes_are_stored_as_a_tuple():
    si = SectionConstraint(ctx=_ctx(), notes=[_note(64, 0.0)])
    assert isinstance(si.notes, tuple)


# ---------------------------------------------------------------------------
# Shape and scope — the boundary is part of the contract
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cls",
    [Constraint, ConstraintCtx, ConstraintFinding, ConstraintReport, SectionConstraint],
)
def test_every_carrier_is_a_frozen_dataclass(cls):
    assert dataclasses.is_dataclass(cls)
    assert cls.__dataclass_params__.frozen


def test_the_finding_has_the_six_sibling_fields():
    assert [f.name for f in dataclasses.fields(ConstraintFinding)] == [
        "kind", "severity", "section", "detail", "metric", "track",
    ]


def test_the_ctx_is_one_section_wide():
    """No harmonic timeline, no view of other sections, no scalar ruler. A rule
    that compares sections arrives as a sibling type, not as fields on this one."""
    names = {f.name for f in dataclasses.fields(ConstraintCtx)}
    assert names == {"section", "start_bar", "end_bar", "bars", "key_pc", "mode"}
    assert "progression" not in names
    assert "beats_per_bar" not in names


def test_no_whole_song_runner_ships():
    assert not hasattr(constraint_pkg, "analyze_song_constraints")
    source = "\n".join(p.read_text() for p in PACKAGE_DIR.glob("*.py"))
    assert "analyze_song_constraints" not in source
    assert "SongConstraint" not in source


def test_the_package_exports_the_six_names():
    for name in ("Constraint", "ConstraintCtx", "ConstraintFinding",
                 "ConstraintReport", "SectionConstraint", "analyze_constraints"):
        assert name in constraint_pkg.__all__
        assert hasattr(constraint_pkg, name)


_BANNED = re.compile(r"rootless|no.fifth|voicing|inversion", re.IGNORECASE)


def _banned_hits(directory: Path) -> list[str]:
    return [
        f"{p.name}:{i}: {line.strip()}"
        for p in sorted(directory.glob("*.py"))
        for i, line in enumerate(p.read_text().splitlines(), 1)
        if _BANNED.search(line)
    ]


def test_the_package_names_no_rule():
    """The mechanism never knows what a rule is. A named rule in the package is the
    start of a whitelist."""
    assert _banned_hits(PACKAGE_DIR) == []


@pytest.mark.parametrize(
    "planted", ["def rootless(notes, ctx):", "NO_FIFTHS = 1", "class Voicing:", "# inversion"],
)
def test_the_banned_name_scan_catches_a_planted_rule(tmp_path, planted):
    """The scan above must be able to fail."""
    (tmp_path / "lens.py").write_text(f"x = 1\n{planted}\n")
    assert len(_banned_hits(tmp_path)) == 1


_ALLOWED_IMPORTS = {
    "__future__", "collections.abc", "dataclasses", "math", "typing",
    "hallucinote.meter", "hallucinote.constraint.lens",
}


def test_the_package_is_pure_stdlib_plus_the_bar_ruler():
    """Render-free and DB-free like theory.lint: no numpy, no audio, no DB."""
    imported = set()
    for path in PACKAGE_DIR.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module or "")
    assert imported <= _ALLOWED_IMPORTS, imported - _ALLOWED_IMPORTS


_RUNTIME_PROBE = """
import json, sys
baseline = set(sys.modules)
import hallucinote.constraint
pulled = sorted(set(sys.modules) - baseline)
print(json.dumps(pulled))
"""

_FORBIDDEN_AT_RUNTIME = (
    "numpy", "scipy", "librosa", "soundfile",
    "hallucinote.db", "hallucinote.audio", "hallucinote.sync", "hallucinote_mcp",
)


def test_importing_the_package_pulls_in_no_audio_numeric_or_state_code():
    """The import GRAPH, not just this package's own import lines: a transitive
    pull (through the ruler, or through the ``hallucinote`` package init) counts."""
    repo = Path(__file__).resolve().parents[3]
    out = subprocess.run(
        [sys.executable, "-c", _RUNTIME_PROBE],
        capture_output=True, text=True, cwd=str(repo),
        env={**os.environ, "PYTHONPATH": "src"},
    )
    assert out.returncode == 0, out.stderr
    pulled = json.loads(out.stdout)
    leaks = [m for m in pulled if m.startswith(_FORBIDDEN_AT_RUNTIME)]
    assert leaks == []
    assert "hallucinote.constraint.lens" in pulled
