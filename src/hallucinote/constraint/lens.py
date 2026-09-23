"""hallucinote.constraint.lens — verify a composer-declared rule against composed notes.

The framework knows how to RUN a rule; it never knows what a rule IS. A song declares
its rules as :class:`Constraint` values in its own ``build.py`` — each one a name, a
line of intent prose, and a predicate the song writes — and this module runs every
predicate over every section and collects what they return. That is the whole
mechanism: there is no rule catalogue here, and there must never be one, because a
catalogue is a whitelist that caps what a composer can declare at what someone
thought to enumerate. A rule shared by several songs belongs in a songs-repo helper.

Pure and render-free, like its siblings ``theory.lint`` / ``melody.lens`` /
``performance.lens``: it reads NoteDicts, imports nothing but the stdlib and the
song's bar ruler (``hallucinote.meter``, itself a leaf), and never touches audio or
the DB.

**A finding asks; it never blocks.** ``ConstraintFinding.severity`` is ``"info"`` or
``"warning"`` and cannot be ``"blocking"`` — that value is reserved for technical
errors (``.prawduct/artifacts/gate-verdict-policy.md``), and breaking your own rule
can be the art. A song that wants a rule enforced says so in its own test::

    report = analyze_constraints(arr.section_constraint_inputs(), CONSTRAINTS)
    assert report.violations == ()

**The context is one section, and only one.** :class:`ConstraintCtx` carries a
section's span, its bar grid and its declared key/mode, and nothing about any other
section. A rule that compares sections is not expressible here by design: it will
arrive as a sibling type with its own context and runner, never as fields grown onto
this one, so adding it cannot change what an existing section rule sees.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from hallucinote.meter import STRONG_BEAT_TOLERANCE, BarGrid

NoteDict = dict[str, Any]

# A beat this far below zero is float noise on the first downbeat, not a pickup.
_BEFORE_SECTION_EPS = 1e-9

Severity = Literal["info", "warning"]
_VALID_SEVERITIES = ("info", "warning")


@dataclass(frozen=True)
class ConstraintFinding:
    """What a predicate returns when its rule is broken or worth a remark.

    The same six fields as every sibling lens's finding. ``detail`` is phrased as a
    question ("… — intended?"), never a verdict. ``severity`` is validated here,
    because a ``Literal`` is not enforced at runtime and a finding that could claim
    ``"blocking"`` would let a composer's rule veto their own build.
    """

    kind: str
    severity: Severity
    section: str
    detail: str
    metric: float | None = None
    track: str | None = None

    def __post_init__(self) -> None:
        if self.severity not in _VALID_SEVERITIES:
            raise ValueError(
                f"severity={self.severity!r} must be one of {_VALID_SEVERITIES}: a "
                f"constraint finding asks, and 'blocking' is reserved for technical "
                f"errors"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "severity": self.severity,
            "section": self.section,
            "detail": self.detail,
            "metric": self.metric,
            "track": self.track,
        }


@dataclass(frozen=True)
class ConstraintCtx:
    """Everything a predicate may know about the section it is judging.

    Note ``start_beats`` are SECTION-RELATIVE (beat 0 is the section's first
    downbeat); every method here reads them that way.

    ``bars`` is the section's own bar grid, so a section that crosses a meter change
    places each note against the bar it is actually in. There is deliberately no
    ``beats_per_bar`` scalar: ``beat % beats_per_bar`` is wrong for every bar after a
    change. :meth:`uniform` builds the single-meter case.

    ``key_pc`` and ``mode`` are ``None`` for a section that declared no key; a
    predicate that needs a key decides what a key-less section means to it.
    """

    section: str
    start_bar: float
    end_bar: float
    bars: BarGrid
    key_pc: int | None = None
    mode: str | None = None

    def __post_init__(self) -> None:
        if self.end_bar <= self.start_bar:
            raise ValueError(
                f"section {self.section!r}: end_bar must be > start_bar, got "
                f"{self.start_bar} -> {self.end_bar}"
            )
        expected = math.ceil(self.end_bar - self.start_bar - 1e-9)
        if len(self.bars.bar_starts) != expected:
            raise ValueError(
                f"section {self.section!r}: bar grid has "
                f"{len(self.bars.bar_starts)} bars but the span "
                f"{self.start_bar}-{self.end_bar} has {expected}"
            )
        if self.key_pc is not None and not 0 <= self.key_pc <= 11:
            raise ValueError(
                f"section {self.section!r}: key_pc must be a pitch class 0..11 or "
                f"None, got {self.key_pc!r}"
            )

    @classmethod
    def uniform(
        cls,
        *,
        section: str,
        start_bar: float,
        end_bar: float,
        beats_per_bar: float = 4.0,
        key_pc: int | None = None,
        mode: str | None = None,
    ) -> ConstraintCtx:
        """A section in one meter throughout — ``beats_per_bar`` beats per bar."""
        return cls(
            section=section,
            start_bar=start_bar,
            end_bar=end_bar,
            bars=BarGrid.uniform(beats_per_bar, (end_bar - start_bar) * beats_per_bar),
            key_pc=key_pc,
            mode=mode,
        )

    def _locate(self, beat: float) -> tuple[int, float, float]:
        """``(bar index within the section, offset into that bar, that bar's length)``.

        Notes are not trimmed to their section, so a beat outside the grid is
        ordinary: before the first downbeat (a pickup) the first bar's length
        repeats backwards, and past the last bar the last bar's length repeats
        forwards — the same continuation ``BarGrid.offset_in_bar`` uses.
        """
        grid = self.bars
        if beat < -_BEFORE_SECTION_EPS:
            length = grid.bar_lengths[0]
            index = math.floor(beat / length)
            return index, beat - index * length, length
        index = grid.bar_index_at(beat)
        offset = beat - grid.bar_starts[index]
        length = grid.bar_lengths[index]
        if index == len(grid.bar_starts) - 1 and offset >= length:
            extra = math.floor(offset / length)
            index += extra
            offset -= extra * length
        return index, offset, length

    def bar_of(self, note: NoteDict) -> int:
        """The absolute, 1-based bar the note starts in."""
        index, _, _ = self._locate(float(note["start_beats"]))
        return int(self.start_bar) + index

    def beat_in_bar(self, note: NoteDict) -> float:
        """How far into its bar the note starts: 0.0 is beat 1, 1.0 is beat 2, …"""
        _, offset, _ = self._locate(float(note["start_beats"]))
        return offset

    def beats_per_bar_of(self, note: NoteDict) -> float:
        """The length, in beats, of the bar the note starts in."""
        _, _, length = self._locate(float(note["start_beats"]))
        return length

    def is_strong_beat(self, note: NoteDict) -> bool:
        """Does the note start on its bar's downbeat or its midpoint?

        Beats 1 and 3 of a 4/4 bar; beat 1 and the half-bar point (1.5) of a 3/4
        bar; the half-bar point of whichever bar the note is in, so a 7/4 bar's
        midpoint is 3.5. The tolerance is float noise, not a musical window — the
        same one the melody lens grades with.
        """
        _, offset, length = self._locate(float(note["start_beats"]))
        return any(
            abs(offset - point) <= STRONG_BEAT_TOLERANCE
            for point in (0.0, length / 2.0, length)
        )


ConstraintPredicate = Callable[
    [Sequence[NoteDict], ConstraintCtx], ConstraintFinding | None
]


@dataclass(frozen=True)
class Constraint:
    """A composer-declared rule for one song.

    ``name`` is a label, not a type the framework recognises; ``intent`` is one line
    of prose saying the rule and why; ``decision_ref`` points at the song's decision
    record that owns the rationale. The framework calls ``predicate`` and reports
    whatever it returns — it never inspects what the rule means.
    """

    name: str
    intent: str
    predicate: ConstraintPredicate
    decision_ref: str | None = None


@dataclass(frozen=True)
class SectionConstraint:
    """One section's evaluation input: its context plus its combined note surface.

    ``notes`` holds every layer's notes together, each tagged with the ``track`` it
    came from, so a predicate can scope itself to one line (a rule about the lead)
    or exclude one (a register rule that must ignore a drum rack's note numbers).
    The tag is checked here: a note without it would silently widen a track-scoped
    rule to the whole section.
    """

    ctx: ConstraintCtx
    notes: tuple[NoteDict, ...]

    def __post_init__(self) -> None:
        notes = tuple(self.notes)
        object.__setattr__(self, "notes", notes)
        for note in notes:
            track = note.get("track")
            if not isinstance(track, str) or not track:
                raise ValueError(
                    f"section {self.ctx.section!r}: every note must carry a "
                    f"non-empty 'track' naming its layer; got {note!r}"
                )


@dataclass(frozen=True)
class ConstraintReport:
    """Everything the predicates returned, in section order then constraint order."""

    findings: tuple[ConstraintFinding, ...] = ()

    @property
    def violations(self) -> tuple[ConstraintFinding, ...]:
        """The ``warning`` findings — a declared rule broken. ``info`` findings are
        coaching and never appear here, so a song asserting ``violations == ()`` is
        not gated by its own remarks."""
        return tuple(f for f in self.findings if f.severity == "warning")

    def to_dict(self) -> dict[str, Any]:
        return {"findings": [f.to_dict() for f in self.findings]}


def analyze_constraints(
    section_inputs: Sequence[SectionConstraint],
    constraints: Sequence[Constraint],
) -> ConstraintReport:
    """Run every constraint's predicate over every section.

    At most one finding per (constraint, section): a predicate returns one
    :class:`ConstraintFinding` or ``None``, and anything else raises ``TypeError``
    rather than being reported or dropped. The inputs are plain data, so one set of
    section inputs can be run against any number of constraint sets.
    """
    constraints = tuple(constraints)
    findings: list[ConstraintFinding] = []
    for si in section_inputs:
        for constraint in constraints:
            result = constraint.predicate(si.notes, si.ctx)
            if result is None:
                continue
            if not isinstance(result, ConstraintFinding):
                raise TypeError(
                    f"constraint {constraint.name!r} returned "
                    f"{type(result).__name__} for section {si.ctx.section!r}; a "
                    f"predicate returns one ConstraintFinding or None"
                )
            findings.append(result)
    return ConstraintReport(findings=tuple(findings))
