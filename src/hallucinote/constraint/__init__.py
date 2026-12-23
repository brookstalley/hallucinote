"""hallucinote.constraint — the framework verifies a rule it never knows.

A song declares its own rules (a :class:`Constraint` is a name, a line of intent and a
predicate the song writes); this package runs them over the song's sections and reports
what they return. The fourth sibling of the declared-intent lenses — ``theory.lint``
(harmony), ``melody.lens`` (line), ``performance.lens`` (feel) — with an open schema
where those have a fixed one. It ships the mechanism only: no rule lives here.

Feed it from ``Arrangement.section_constraint_inputs()``. See
``.prawduct/artifacts/declared-constraint-substrate.md``.
"""
from __future__ import annotations

from hallucinote.constraint.lens import (
    Constraint,
    ConstraintCtx,
    ConstraintFinding,
    ConstraintPredicate,
    ConstraintReport,
    SectionConstraint,
    Severity,
    analyze_constraints,
)

__all__ = [
    "Constraint",
    "ConstraintCtx",
    "ConstraintFinding",
    "ConstraintPredicate",
    "ConstraintReport",
    "SectionConstraint",
    "Severity",
    "analyze_constraints",
]
