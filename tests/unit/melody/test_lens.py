"""melody.lens — the build-time symbolic melody lens.

Covers the contract (dataclasses + to_dict + ok/blocking), the monophonic
reduction (a block-chord onset collapses to its top voice), the genre-SAFE
active/static/insufficient classification, the findings (static-line fires with
enough notes; unresolved-NCT fires only on abundant + unresolved dissonance), and
the arrangement -> section_melody_inputs -> analyze_melody bridge.

The crown jewel is the both-sides acceptance test: sun-zone-done's two real
hand-authored hooks — a stepwise/third-based E-Dorian reggae line and an angular,
upper-register E-Phrygian metal line with the ♭2 — BOTH read as valid ``active``
lines with NO findings. One lens, two very different profiles, neither graded
against the other's ideal — the proof that the lens does not impose a universal
"good melody" verdict (melody-model.md §1, §9).
"""
from __future__ import annotations

import pytest

from hallucinote.arrangement import Arrangement
from hallucinote.melody import (
    MelodicLine,
    MelodicProfile,
    MelodyFinding,
    MelodyReport,
    SectionMelody,
    analyze_arrangement,
    analyze_melody,
)
from hallucinote.melody.lens import (
    _MIN_MELODIC_NOTES,
    _STATIC_AMBITUS_MAX,
    _STATIC_FINDING_MIN_NOTES,
    _melodic_sequence,
)
from hallucinote.meter import BarGrid
from hallucinote.theory.model import Progression


def _n(pitch: int, start: float, dur: float = 0.5, vel: int = 80) -> dict:
    return {"pitch": pitch, "start_beats": start, "duration_beats": dur, "velocity": vel}


# The real sun-zone-done hooks (pitch, onset) — the forcing function (§9).
def _reggae_chillin() -> list[dict]:
    cells = [(64, 0.0), (62, 1.0), (59, 1.5), (59, 2.0), (55, 2.5), (52, 3.0),
             (59, 8.0), (69, 8.5), (55, 9.0), (52, 10.0), (55, 10.5), (59, 11.0),
             (62, 11.5), (64, 12.0)]
    return [_n(p, t) for p, t in cells]


def _metal_no_time() -> list[dict]:
    cells = [(76, 0.0), (74, 1.0), (72, 2.0), (76, 3.0), (64, 4.0), (65, 4.5),
             (67, 5.0), (71, 6.0), (76, 7.0)]
    return [_n(p, t) for p, t in cells]


def _analyze_one(layers, *, progression=None, beats_per_bar=4.0) -> MelodicLine:
    sec = SectionMelody(name="s", length_beats=16.0, layers=layers,
                        progression=progression,
                        bars=BarGrid.uniform(beats_per_bar, 16.0))
    return analyze_melody([sec], song_slug="t").sections[0].lines[0]


# ---------------------------------------------------------------------------
# Contract
# ---------------------------------------------------------------------------


def test_finding_rejects_bad_severity():
    with pytest.raises(ValueError):
        MelodyFinding(kind="x", severity="bogus", section="s", detail="d")


def test_report_ok_and_to_dict_roundtrip():
    rep = analyze_melody(
        [SectionMelody(name="v", length_beats=8.0, layers={"lead": [_n(60, 0), _n(64, 1), _n(67, 2), _n(72, 3)]})],
        song_slug="song",
    )
    assert isinstance(rep, MelodyReport)
    assert rep.ok is True and rep.blocking == ()
    d = rep.to_dict()
    assert d["song_slug"] == "song"
    assert d["sections"][0]["lines"][0]["track_name"] == "lead"
    # harmony key is present and None when no progression was declared
    assert d["sections"][0]["lines"][0]["harmony"] is None


# ---------------------------------------------------------------------------
# Monophonic reduction
# ---------------------------------------------------------------------------


def test_block_chord_onset_collapses_to_top_voice():
    # three simultaneous notes at t=0 -> the highest (the melody note) is kept
    notes = [_n(60, 0.0), _n(64, 0.0), _n(67, 0.0), _n(62, 1.0)]
    assert _melodic_sequence(notes) == [(0.0, 67), (1.0, 62)]


def test_spread_notes_stay_distinct():
    notes = [_n(60, 0.0), _n(64, 0.5), _n(67, 1.0)]
    assert _melodic_sequence(notes) == [(0.0, 60), (0.5, 64), (1.0, 67)]


# ---------------------------------------------------------------------------
# Classification (genre-safe: active / static / insufficient-data)
# ---------------------------------------------------------------------------


def test_insufficient_data_below_min_notes():
    line = _analyze_one({"lead": [_n(60, 0), _n(64, 1), _n(67, 2)]})  # 3 < 4
    assert _MIN_MELODIC_NOTES == 4
    assert line.classification == "insufficient-data"


def test_static_line_tiny_ambitus():
    line = _analyze_one({"lead": [_n(60, i * 1.0) if i % 2 == 0 else _n(61, i * 1.0)
                                  for i in range(8)]})
    assert _STATIC_AMBITUS_MAX == 2
    assert line.ambitus == 1
    assert line.classification == "static"


def test_active_line_with_real_range():
    line = _analyze_one({"lead": [_n(60, 0), _n(64, 1), _n(67, 2), _n(72, 3)]})
    assert line.classification == "active"


# ---------------------------------------------------------------------------
# Findings
# ---------------------------------------------------------------------------


def test_static_finding_fires_with_enough_notes():
    notes = [_n(60, i * 1.0) if i % 2 == 0 else _n(61, i * 1.0) for i in range(_STATIC_FINDING_MIN_NOTES)]
    rep = analyze_melody([SectionMelody(name="drone", length_beats=8.0, layers={"lead": notes})], song_slug="t")
    kinds = [f.kind for f in rep.findings]
    assert "static-line" in kinds
    assert next(f for f in rep.findings if f.kind == "static-line").metric == 1.0


def test_static_finding_silent_below_note_gate():
    # static, but only 4 notes — too few to nag
    notes = [_n(60, 0), _n(61, 1), _n(60, 2), _n(61, 3)]
    rep = analyze_melody([SectionMelody(name="drone", length_beats=4.0, layers={"lead": notes})], song_slug="t")
    assert rep.findings == ()


def test_unresolved_nct_finding_fires_on_stranded_dissonance():
    # six E-Dorian scale tones, NONE a chord tone of Em, none resolving to one
    prog = Progression.of("E", "Dorian", ["Em"], beats_per_chord=8.0)
    notes = [_n(62, 0), _n(66, 1), _n(69, 2), _n(73, 3), _n(62, 4), _n(66, 5)]
    rep = analyze_melody(
        [SectionMelody(name="v", length_beats=8.0, layers={"lead": notes}, progression=prog)],
        song_slug="t",
    )
    assert "unresolved-nct" in [f.kind for f in rep.findings]


# ---------------------------------------------------------------------------
# Crown jewel — the both-sides acceptance test on the real hooks
# ---------------------------------------------------------------------------


def test_reggae_and_metal_hooks_both_read_active_and_unflagged():
    reggae = analyze_melody(
        [SectionMelody(name="verse", length_beats=16.0, layers={"lead": _reggae_chillin()},
                       progression=Progression.of("E", "Dorian", ["Em7"], beats_per_chord=16.0))],
        song_slug="sun-zone-done",
    )
    metal = analyze_melody(
        [SectionMelody(name="chorus", length_beats=8.0, layers={"lead": _metal_no_time()},
                       progression=Progression.of("E", "Phrygian", ["Em"], beats_per_chord=8.0))],
        song_slug="sun-zone-done",
    )
    rl, ml = reggae.sections[0].lines[0], metal.sections[0].lines[0]

    # Both are valid, very different lines — both read active, neither flagged.
    assert rl.classification == "active" and ml.classification == "active"
    assert reggae.findings == () and metal.findings == ()

    # The reggae line is third-based (low step fraction) yet NOT nagged — the proof
    # that a leap-driven idiom is not judged "wrong" (no universal verdict).
    assert rl.step_fraction < 0.5
    # Its chord tones land on the strong beats (the tonal-metric coupling, §3.A1).
    assert rl.harmony.chord_tone_on_strong_beat == 1.0
    # The metal line's ♭2 color stays a minority and is not flagged.
    assert ml.harmony.non_chord_tone_fraction < 0.4


# ---------------------------------------------------------------------------
# The bridge — arrangement -> section_melody_inputs -> analyze_melody
# ---------------------------------------------------------------------------


def test_arrangement_bridge_feeds_the_lens_end_to_end():
    prog = Progression.of("E", "Dorian", ["Em7"], beats_per_chord=16.0)
    arr = Arrangement()
    arr.section("verse", function="verse", bars=4,
                layers={"lead": _reggae_chillin(), "drums": [_n(36, i * 1.0) for i in range(8)]},
                progression=prog)

    inputs = arr.section_melody_inputs(melody_layers=["lead"])
    assert [s.name for s in inputs] == ["verse"]
    assert inputs[0].length_beats == 16.0           # 4 bars * 4 beats
    assert inputs[0].bars == BarGrid.uniform(4.0, 16.0)
    assert inputs[0].progression is prog            # melody's pitch reads harmony

    rep = analyze_melody(inputs, song_slug="bridge-song")
    line = rep.sections[0].lines[0]
    assert line.track_name == "lead"                # drums excluded by melody_layers
    assert line.classification == "active"
    assert line.harmony is not None                 # harmony-fit ran (progression present)
    assert rep.ok is True


def test_analyze_arrangement_runs_lens_over_in_memory_arrangement():
    """The build-time entry point a song's melody_report() calls: it wraps
    section_melody_inputs -> analyze_melody, carries the in-memory progression
    (so harmony-fit runs — the DB can't), excludes non-melodic layers, and
    propagates the slug."""
    prog = Progression.of("E", "Dorian", ["Em7"], beats_per_chord=16.0)
    arr = Arrangement()
    arr.section("verse", function="verse", bars=4,
                layers={"lead": _reggae_chillin(), "drums": [_n(36, i * 1.0) for i in range(8)]},
                progression=prog)
    arr.section("chorus", function="chorus", bars=2,
                layers={"lead": _metal_no_time(), "drums": [_n(36, i * 1.0) for i in range(8)]})

    rep = analyze_arrangement(arr, song_slug="szd", melody_layers=("lead",))
    assert rep.song_slug == "szd"
    assert [s.section for s in rep.sections] == ["verse", "chorus"]
    # one line per section — drums excluded by melody_layers
    assert all(len(s.lines) == 1 and s.lines[0].track_name == "lead"
               for s in rep.sections)
    assert rep.sections[0].lines[0].harmony is not None   # in-memory progression read
    assert rep.sections[1].lines[0].harmony is None       # chorus declared none
    assert all(line.classification == "active" for s in rep.sections for line in s.lines)


def test_analyze_arrangement_reads_all_layers_when_unspecified():
    """melody_layers=None reads every layer (the adapter's default)."""
    arr = Arrangement()
    arr.section("verse", function="verse", bars=4,
                layers={"lead": _reggae_chillin(), "drums": [_n(36, i * 1.0) for i in range(8)]})
    rep = analyze_arrangement(arr, song_slug="szd")
    assert {line.track_name for s in rep.sections for line in s.lines} == {"lead", "drums"}


# ---------------------------------------------------------------------------
# Phrase-altitude grading — contour_intent / apex_position on phrase-looping lines
# ---------------------------------------------------------------------------
#
# A line that repeats a shaped phrase reads ``level`` as a whole, so the declared
# shape is graded against its LBDM phrases: a declaration matches when a STRICT
# majority of the phrases realize it, and the phrases that do not are named in the
# finding. Each fixture separates its phrases with a rest so LBDM finds exactly
# the boundaries the fixture means; every test asserts that segmentation first,
# so a change to LBDM fails here as a fixture problem rather than a grading one.

_ARCH = [60, 64, 67, 64, 60]
_DESCENT = [67, 65, 64, 62, 60]
_FLAT = [61, 60, 61, 60, 61]          # crests on its first note
_MID_FLAT = [63, 64, 63, 64, 63]      # level, pitched so the whole line stays level
_EARLY_ARCH = [60, 67, 64, 62, 60]    # crests a quarter of the way in
_RISE = [60, 62, 64, 65, 67]          # crests on its last note


def _phrases(*cells: list[int], period: float = 4.0) -> list[dict]:
    """Each cell becomes one phrase: eighth notes, then a rest before the next."""
    return [
        _n(p, c * period + i * 0.5)
        for c, cell in enumerate(cells)
        for i, p in enumerate(cell)
    ]


def _grade(notes: list[dict], **declared):
    sec = SectionMelody(
        name="hook", length_beats=32.0, layers={"lead": notes},
        profiles={"lead": MelodicProfile(name="declared", **declared)},
    )
    return analyze_melody([sec], song_slug="t").sections[0]


def _of(section, kind: str) -> list[MelodyFinding]:
    return [f for f in section.findings if f.kind == kind]


def _shapes(section) -> list[str]:
    return [shape for shape, _pitch, _pos in section.lines[0].phrase_contours]


def test_phrase_looping_arch_declared_arch_grades_clean():
    """The regression this exists for: every phrase arches, the whole line reads
    level and crests early, and the declaration is realized."""
    sec = _grade(_phrases(*[_ARCH] * 4), contour_intent="arch", apex_position=0.5)
    line = sec.lines[0]
    assert line.contour_shape == "level"
    assert line.apex_position is not None and line.apex_position < 0.2
    assert _shapes(sec) == ["arch"] * 4
    assert line.shaped_reading == "shaped"
    assert _of(sec, "aimless-line") == []
    assert _of(sec, "apex-position-mismatch") == []
    assert _of(sec, "contour-intent-mismatch") == []


def test_two_loops_of_an_arch_grade_per_phrase_though_the_line_reads_valley():
    """The loop count that hid the defect: two arches in a row read as a valley
    at the whole-line altitude, not ``level``, so any gate keyed on a level
    reading grades them whole and brings back both false findings."""
    sec = _grade(_phrases(_ARCH, _ARCH), contour_intent="arch", apex_position=0.5)
    assert sec.lines[0].contour_shape != "arch"
    assert _shapes(sec) == ["arch", "arch"]
    assert _of(sec, "contour-intent-mismatch") == []
    assert _of(sec, "apex-position-mismatch") == []
    assert _of(sec, "aimless-line") == []


def test_three_loops_of_an_arch_grade_per_phrase():
    sec = _grade(_phrases(*[_ARCH] * 3), contour_intent="arch", apex_position=0.5)
    assert _shapes(sec) == ["arch"] * 3
    assert _of(sec, "contour-intent-mismatch") == []
    assert _of(sec, "apex-position-mismatch") == []


def test_phrases_that_do_not_arch_still_emit_both_findings():
    """The guard against fixing false positives by going blind: flat phrases
    against a declared arch still ask both questions, at phrase altitude."""
    sec = _grade(_phrases(*[_FLAT] * 4), contour_intent="arch", apex_position=0.5)
    assert _shapes(sec) == ["level"] * 4
    assert sec.lines[0].shaped_reading == "aimless"

    (aimless,) = _of(sec, "aimless-line")
    assert "has a net shape in 0 of 4 phrases" in aimless.detail
    assert "phrase 1 reads level" in aimless.detail
    assert aimless.detail.endswith("?")

    (apex_f,) = _of(sec, "apex-position-mismatch")
    assert apex_f.metric == 0.0
    assert "median 0%" in apex_f.detail
    assert "phrase 4 crests at 0%" in apex_f.detail
    assert apex_f.detail.endswith("?")


def test_phrases_with_a_different_shape_ask_the_reshape_question():
    """Shaped phrases that are not the declared shape are a re-shape question —
    not the no-net-shape question the whole-line reading used to ask."""
    sec = _grade(_phrases(*[_DESCENT] * 4), contour_intent="arch")
    assert _shapes(sec) == ["descending"] * 4
    assert sec.lines[0].shaped_reading == "shaped"
    assert _of(sec, "aimless-line") == []
    (mismatch,) = _of(sec, "contour-intent-mismatch")
    assert "0 of 4 phrases read arch" in mismatch.detail
    assert "phrase 2 reads descending" in mismatch.detail
    assert mismatch.detail.endswith("?")


def test_majority_matches_and_the_minority_is_not_a_failure():
    sec = _grade(_phrases(_ARCH, _ARCH, _ARCH, _DESCENT), contour_intent="arch")
    assert _shapes(sec) == ["arch", "arch", "arch", "descending"]
    assert sec.findings == ()


def test_exactly_half_the_phrases_is_not_a_majority():
    """Majority is strict: two of four realizing the shape does not match."""
    shaped = _grade(_phrases(_ARCH, _ARCH, _DESCENT, _DESCENT), contour_intent="arch")
    assert _shapes(shaped) == ["arch", "arch", "descending", "descending"]
    (mismatch,) = _of(shaped, "contour-intent-mismatch")
    assert "2 of 4 phrases read arch" in mismatch.detail
    assert "phrase 3 reads descending, phrase 4 reads descending" in mismatch.detail

    # the same rule for the net-shape aim: two shaped phrases of four is aimless
    half_flat = _grade(
        _phrases(_ARCH, _ARCH, _MID_FLAT, _MID_FLAT), contour_intent="arch",
    )
    assert half_flat.lines[0].contour_shape == "level"
    assert _shapes(half_flat) == ["arch", "arch", "level", "level"]
    assert half_flat.lines[0].shaped_reading == "aimless"
    (aimless,) = _of(half_flat, "aimless-line")
    assert "has a net shape in 2 of 4 phrases" in aimless.detail


def test_phrases_too_short_to_read_a_shape_are_left_out_of_the_count():
    """A two-note fragment reads insufficient-data: it neither realizes nor
    contradicts a shape, so it cannot outvote the phrases that can be read."""
    sec = _grade(
        _phrases(_ARCH, _ARCH, [60, 64], [60, 64], [60, 64]),
        contour_intent="arch", apex_position=0.5,
    )
    assert _shapes(sec) == ["arch", "arch"] + ["insufficient-data"] * 3
    assert sec.findings == ()


def test_apex_median_ignores_one_displaced_peak():
    """Three phrases, one cresting at its end. The median stays where the line
    generally crests; a mean (0.5) would be outside tolerance of 0.25."""
    notes = _phrases(_EARLY_ARCH, _EARLY_ARCH, _RISE)
    sec = _grade(notes, apex_position=0.25)
    assert sec.lines[0].contour_shape == "level"
    assert [pos for _s, _p, pos in sec.lines[0].phrase_contours] == [0.25, 0.25, 1.0]
    assert _of(sec, "apex-position-mismatch") == []

    # ...and the graded number IS the phrase median, not the whole-line apex
    late = _grade(notes, apex_position=1.0)
    (apex_f,) = _of(late, "apex-position-mismatch")
    assert apex_f.metric == 0.25
    assert "phrase 1 crests at 25%, phrase 2 crests at 25%" in apex_f.detail
    assert "phrase 3" not in apex_f.detail   # within tolerance of the declaration


def test_single_phrase_line_grades_exactly_as_the_whole_line():
    """The fallback lock: a line that does not segment keeps the whole-line
    findings byte for byte."""
    stepwise = [_n(p, i * 0.5) for i, p in enumerate([60, 62, 64, 62, 60, 62, 64, 62, 60, 62])]
    sec = _grade(stepwise, contour_intent="arch", apex_position=0.9)
    assert sec.lines[0].phrase_contours == ()
    assert [(f.kind, f.detail, f.metric) for f in sec.findings] == [
        (
            "aimless-line",
            "lead: you declared a shaped line (contour_intent='arch', "
            "repetition_appetite=None), but it reads level with no net shape — "
            "intended, or has the line wandered off the shape it set out to make?",
            None,
        ),
        (
            "apex-position-mismatch",
            "lead: you intended the climax at 90% of the line, but it crests at "
            "22% — intended lift placement, or has the peak drifted?",
            pytest.approx(2 / 9),
        ),
    ]


def test_line_with_a_net_shape_is_graded_whole_even_when_it_segments():
    """LBDM also splits an unbroken line at its turning points — a single 12-note
    arch reads as rising and falling fragments. The whole line has a net shape, so
    it is graded as that shape, never against its fragments."""
    arch = [_n(p, i * 0.5) for i, p in enumerate([60, 62, 64, 65, 67, 69, 71, 69, 67, 64, 62, 60])]
    matched = _grade(arch, contour_intent="arch", apex_position=0.5)
    assert matched.lines[0].contour_shape == "arch"
    assert len(matched.lines[0].phrase_contours) > 1
    assert "arch" not in _shapes(matched)
    assert matched.findings == ()

    reshape = _grade(arch, contour_intent="descending")
    (mismatch,) = _of(reshape, "contour-intent-mismatch")
    assert "but the line reads arch" in mismatch.detail


def test_declared_level_contour_on_a_level_line_is_not_aimless():
    """``level`` is a declarable shape: a line with no net shape realizes it."""
    stepwise = [_n(p, i * 0.5) for i, p in enumerate([60, 62, 64, 62, 60, 62, 64, 62, 60, 62])]
    whole = _grade(stepwise, contour_intent="level")
    assert whole.lines[0].contour_shape == "level"
    assert whole.lines[0].shaped_reading == "shaped"
    assert whole.findings == ()

    flat_phrases = _grade(_phrases(*[_MID_FLAT] * 4), contour_intent="level")
    assert _shapes(flat_phrases) == ["level"] * 4
    assert flat_phrases.lines[0].shaped_reading == "shaped"
    assert _of(flat_phrases, "aimless-line") == []

    # arching phrases against a declared level ask the re-shape question
    arching = _grade(_phrases(*[_ARCH] * 4), contour_intent="level")
    assert _of(arching, "aimless-line") == []
    (mismatch,) = _of(arching, "contour-intent-mismatch")
    assert "0 of 4 phrases read level" in mismatch.detail
