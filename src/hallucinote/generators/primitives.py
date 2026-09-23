"""Low-level musical building blocks shared across drum / bass / harmony generators."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from fractions import Fraction

# Per-part microtiming feel (W17-E). `feel` maps within-bar beat positions to
# shifts in beats. {0.0: -0.01, 2.0: -0.015} = downbeat 10 ticks early, beat 3
# 15 ticks early. Generators apply the lookup at each note's within-bar
# position via `apply_feel`. None preserves the canonical pattern timing.
#
# Per-part, per-helper-call. Granularity is the call, not the song or
# section — so verse drums and chorus drums can have different feels (two
# calls, two feel dicts), and so can two parts in the same clip (kick +
# guitar with opposite microtiming intents). No song-level or section-level
# shared groove instance (see docs/song-authoring-conventions.md "Per-part
# feel"). For string feels ("push hard", "drag eighths", "swing-8ths heavy")
# the LLM resolves the string to a structured dict at compose time; the
# generator API is dict-only.
#
# The feel dict is the WHAT (the offsets). The WHY — the groove intent it
# implements ("intro pushes for urgency", "guitar drags against tight drums")
# — is durable intent and belongs in the markdown corpus as an annotation
# (tags: feel/groove/push/drag/swing; relational groove → section scope), NOT
# ephemeral in the compose prompt. See `.prawduct/artifacts/song-conventions.md`
# "Controlled tags vocabulary" + `intent-architecture.md` (Microtiming).
Feel = Mapping[float, float] | None


def apply_feel(within_bar_position: float, feel: Feel) -> float:
    """Return the within-bar position with the feel shift applied, or unchanged when feel is None.

    The generator API is dict-only — strings live in the LLM prompt and
    resolve to a dict at compose time before reaching the call site.
    A non-mapping ``feel`` raises ``TypeError`` immediately so authors
    don't get a stack trace ten frames deep when a string slips through.

    Negative results are mathematically valid here — a `feel={0.0: -0.02}`
    shifting bar-1's downbeat by -0.02 returns -0.02. The function is a
    pure within-bar math primitive that doesn't know about absolute
    timeline starts. The mutator boundary (`_normalize_note` in
    `db/mutations/`) refuses notes whose ABSOLUTE `start_beats` ends
    up negative — that's the layer where reality (Live's MIDI clip has
    no negative-beat region) intrudes. Authors who want to shift bar-1's
    downbeat earlier need to either drop that shift on bar 1 or author
    a pickup/anacrusis pattern explicitly.
    """
    if feel is None:
        return within_bar_position
    if not isinstance(feel, Mapping):
        raise TypeError(
            f"apply_feel: feel must be a Mapping[float, float] or None, "
            f"got {type(feel).__name__}. Freeform feel intent "
            f"(\"push hard\", \"drag eighths\") lives in the LLM prompt; "
            "the model resolves it to a dict literal at compose time "
            "before reaching the generator call. See "
            "docs/song-authoring-conventions.md \"Per-part feel\"."
        )
    return within_bar_position + feel.get(within_bar_position, 0.0)

# Standard GM-ish drum pitches (MIDI). Match the kit used in falling-walking;
# override at the kit level when other songs use different mappings.
KICK = 36
SNARE = 38
HAT_CLOSED = 42
HAT_OPEN = 46
TOM_LO = 47
TOM_HI = 50
RIDE_BELL = 53
CRASH_1 = 49
CRASH_2 = 57
SPLASH = 55
CHINA = 52

# Tresillo (3-3-2) hit offsets within a 4-beat bar, with characteristic
# velocity emphasis on the dotted-eighth pattern.
TRESILLO_HITS: tuple[tuple[float, int], ...] = (
    (0.0, 102),
    (0.75, 90),
    (1.5, 88),
    (2.0, 95),
    (2.75, 85),
    (3.5, 88),
)

# Trip-hop swing: snare laid back this many beats. Empirical from falling-walking.
LAZY_SNARE = 0.04

# Speed-metal gallop cell within a 4-beat bar: a driving 16th-note pattern with
# the classic gaps at the "e" of 1 and 3 (1.25 / 3.5-ish) that give the gallop
# its forward lurch rather than a flat 16th wall. Shared by the metal kick
# (`drums.metal_gallop`) and the palm-muted guitar (`harmony.palm_mute_power_chords`)
# so the two lock rhythmically — the coordination is the genre. From sun-zone-done.
METAL_GALLOP_OFFSETS: tuple[float, ...] = (
    0.0, 0.25, 0.5, 0.75, 1.5, 1.75, 2.5, 2.75, 3.0, 3.25, 3.75,
)

# Reggae "lazy" drag: the snare/skank/bubble sit this many beats behind the
# click. The one-drop's signature unhurried feel. From sun-zone-done.
REGGAE_LAZY = 0.04


def chord_tones(root_pitch: int, intervals: Sequence[int]) -> list[int]:
    """Build a chord from root + interval list (semitones).

    >>> chord_tones(38, [0, 3, 7])  # Dm
    [38, 41, 45]
    """
    return [root_pitch + i for i in intervals]


def polyrhythm(n: int, against: int, span: Fraction | int | None = None) -> list[Fraction]:
    """Return the ``n`` onset positions (in beats) of an ``n``-against-``against``
    cross-rhythm, as **exact** :class:`fractions.Fraction` values.

    An ``n:against`` cross-rhythm plays ``n`` evenly-spaced onsets across the
    span that ``against`` reference pulses occupy (see ``docs/polyrhythms.md`` §1
    — "one part subdivides the beat against the meter": 3:2, 4:3, 5:4 …). With
    the default ``span`` of one beat per reference pulse, the span is ``against``
    beats and onset ``i`` lands at ``i * Fraction(against, n)``.

    The math stays in exact rational arithmetic so composed ratios land on exact
    beat fractions without IEEE-754 sub-LSB drift. The canonical drift case from
    the backlog (GEN-5K2D) — composing a 7:5 against a 3:2 as
    ``(7.0 / 5) * 3 / 2.0`` yields ``2.0999999999999996`` — becomes the exact
    ``Fraction(21, 10)`` here. The mutator boundary (``_normalize_note`` in
    ``db/mutations/notes.py``) calls ``float(start_beats)``, so a ``Fraction``
    materializes to a float only at the edge — drift, if any, is introduced
    once, at the boundary, not silently accumulated through authoring.

    ``span`` overrides the default reference span (``against`` beats) — e.g.
    ``span=2`` packs the ``n`` onsets into 2 beats instead of ``against`` beats.

    >>> polyrhythm(3, 2)            # 3-against-2: three onsets across 2 beats
    [Fraction(0, 1), Fraction(2, 3), Fraction(4, 3)]
    >>> [float(b) for b in polyrhythm(5, 4)]   # 5:4 lands on exact 4/5 fractions
    [0.0, 0.8, 1.6, 2.4, 3.2]
    """
    if n <= 0:
        raise ValueError(f"polyrhythm: n must be a positive int, got {n!r}.")
    if against <= 0:
        raise ValueError(f"polyrhythm: against must be a positive int, got {against!r}.")
    total = Fraction(against) if span is None else Fraction(span)
    step = total / n
    return [step * i for i in range(n)]
