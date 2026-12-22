"""Scene planner: scene provisioning (SYN-4P2D) and per-scene tempo / meter.

The ``scenes`` phase runs before ``clips`` and emits one idempotent
``ableton_scene(action='ensure_count')`` call so the Live set has at least as
many scenes as the song's session clips need. Session clip slots ARE scene rows:
a track has exactly as many clip slots as the set has scenes, so creating a clip
in slot N requires the set to have at least N scenes. Without this phase, the
first push of a song with more sections than the default 8-scene set hits a raw
per-clip ``IndexError`` at clip-create — one per affected track.

Deficit math (``needed = N - current``) runs Live-side in the handler — the only
side that can see the current scene count. This planner only computes the
*required* count (``max slot`` over the song's session clips); the handler reads
``len(song.scenes)`` and appends the difference.

After ``ensure_count`` — so they can never address a scene that does not exist
yet — the phase writes each section scene's tempo and meter. Live has no
arrangement tempo or meter automation target, so the global value set by the
``tempo_map`` / ``time_signature_map`` phases is all the arrangement, the render
and the mix report ever play. A scene's own tempo and meter DO take effect, but
only when that scene is launched in session view. So this is an auditioning
aid: while the composer fires section scenes, Live's clock and metronome follow
the song's section tempo and meter changes. Live keeps a launched scene's values
as the set's global ones afterwards, so a render needs a push first, and the
score-globals pull does not store them as bar 1's (``sync/pull/mix.py``).
"""
from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from hallucinote.db import queries as Q

from ._core import PushPlan, ToolCall

# Live's "no scene tempo" sentinel: a scene at -1 falls through to the song
# tempo when launched.
_CLEAR_SCENE_TEMPO = -1.0

# What the scene handlers accept (``handlers/scene.py``). The DB allows any
# positive tempo and denominator, and a refused call halts the phase — which
# would leave the clips phase unrun — so a value Live cannot take is alerted
# and not sent.
_SCENE_BPM_RANGE = (20.0, 999.0)
_SCENE_DENOMINATORS = frozenset({1, 2, 4, 8, 16, 32})
_SCENE_NUMERATOR_RANGE = (1, 99)

_BOUND_ALERT = (
    "scene tempo / meter: the section changes in this song are written to the "
    "section SCENES, and a scene's tempo and meter take effect only when that "
    "scene is launched in session view. The arrangement and the render play "
    "one tempo and meter throughout: bar 1's, as this push leaves them. "
    "Launching a section scene changes them for the whole set and Live keeps "
    "them, so after auditioning, push again before a render — the push puts "
    "bar 1's tempo and meter back."
)


@dataclass(frozen=True)
class _SectionScene:
    """A section and the 1-based scene (clip slot) its session clips occupy."""
    name: str
    start_bar: float
    end_bar: float
    slot: int | None  # None: the section has no session clips


def plan_push_scenes(
    conn: sqlite3.Connection,
    *,
    song_id: str,
    session_id: str,
) -> PushPlan:
    """Plan scene provisioning, then each section scene's tempo and meter.

    **Provisioning.** Emits a single ``ableton_scene(action='ensure_count',
    count=max_slot)`` call where ``max_slot`` is the highest 1-based clip slot
    over every session clip in the song. Deriving from the clip rows (not
    re-deriving from sections) keeps ``scenes`` and ``clips`` reading the same
    source — they cannot disagree about how many scenes the song needs (the
    clips planner places each clip at ``clip["slot"]``).

    Empty path (``max_slot <= 0``): no session clips means nothing to provision.
    Emits NO ``ToolCall`` but DOES ``plan.warn(...)`` — matching the documented
    per-phase warn-not-bare-empty convention (see ``plan_push_song`` and the
    sibling ``plan_push_clips``) so the skill's progress reporting can
    distinguish "ran cleanly with nothing to do" from "phase skipped". A warn
    adds no call, so the executor still reports the phase SKIPPED.

    **Scene tempo and meter.** A section's scene is the ``slot`` its session
    clips sit in (``clips.section_role == sections.name``) — read from the
    clips, not assumed from the section's ordinal, so hand-placed clips resolve
    to where they actually are. See :func:`_plan_scene_tempo` and
    :func:`_plan_scene_signature`.

    Keys ``scene:ensure``, ``scene_tempo:<slot>`` and ``scene_signature:<slot>``
    are ack-only: scenes are a Live-set structural property, not a Hallucinote
    entity, so there is no per-scene DB row to link.
    """
    plan = PushPlan()
    clips = Q.get_clips_for_song(conn, song_id)
    max_slot = max((r["slot"] for r in clips), default=0)
    if max_slot <= 0:
        plan.warn("no session clips; no scenes to provision")
    else:
        plan.add(ToolCall(
            tool="ableton_scene",
            args={"action": "ensure_count", "count": max_slot},
            key="scene:ensure",
            purpose=f"ensure >= {max_slot} scenes exist before creating section clips",
        ))

    tempo_rows = Q.get_tempo_map(conn, song_id)
    meter_rows = Q.get_time_signature_map(conn, song_id)
    sections, ambiguities = _section_scenes(conn, song_id=song_id, clips=clips)
    if _changes_off_bar_one(tempo_rows) or _changes_off_bar_one(meter_rows):
        # Only worth the operator's attention when there is a change to carry.
        for msg in ambiguities:
            plan.alert(msg)
    tempo_overrides = _plan_scene_tempo(plan, sections=sections, rows=tempo_rows)
    meter_overrides = _plan_scene_signature(plan, sections=sections, rows=meter_rows)
    if tempo_overrides or meter_overrides:
        plan.alert(_BOUND_ALERT)
    return plan


def _section_scenes(
    conn: sqlite3.Connection,
    *,
    song_id: str,
    clips: list[sqlite3.Row],
) -> tuple[list[_SectionScene], list[str]]:
    """Every section in bar order, with the scene its session clips occupy,
    plus one message per ambiguity.

    A section whose clips sit in more than one slot, or a slot that more than
    one section's clips claim, has no single scene to carry its tempo, so it is
    treated as having none and the ambiguity is reported rather than resolved
    by guessing.
    """
    slots_by_section: dict[str, set[int]] = {}
    for c in clips:
        role = c["section_role"]
        if role:
            slots_by_section.setdefault(role, set()).add(int(c["slot"]))

    rows = Q.get_sections_for_song(conn, song_id)
    sections_by_slot: dict[int, list[str]] = {}
    for s in rows:
        slots = slots_by_section.get(s["name"], set())
        if len(slots) == 1:
            sections_by_slot.setdefault(next(iter(slots)), []).append(s["name"])

    out: list[_SectionScene] = []
    ambiguities: list[str] = []
    for s in rows:
        slots = slots_by_section.get(s["name"], set())
        slot: int | None = None
        if len(slots) > 1:
            ambiguities.append(
                f"scene tempo / meter: section {s['name']!r}'s session clips sit "
                f"in scenes {', '.join(str(n) for n in sorted(slots))}, so it has "
                f"no single scene to carry a tempo or meter; its scenes are left "
                f"as they are"
            )
        elif len(slots) == 1:
            only = next(iter(slots))
            claimants = sections_by_slot.get(only, [])
            if len(claimants) > 1:
                if claimants[0] == s["name"]:
                    ambiguities.append(
                        f"scene tempo / meter: scene {only} holds the session "
                        f"clips of sections {', '.join(repr(n) for n in claimants)}, "
                        f"so it cannot carry one section's tempo or meter; it is "
                        f"left as it is"
                    )
            else:
                slot = only
        out.append(_SectionScene(
            name=s["name"],
            start_bar=float(s["start_bar"]),
            end_bar=float(s["end_bar"]),
            slot=slot,
        ))
    return out, ambiguities


def _plan_scene_tempo(
    plan: PushPlan,
    *,
    sections: list[_SectionScene],
    rows: list[sqlite3.Row],
) -> bool:
    """Emit one ``set_tempo`` per section scene; return whether any scene got
    an override (as opposed to a clear).

    When the song's tempo in force at some section's start differs from the
    bar-1 tempo, EVERY section scene is given the tempo in force at its own
    start — the unchanged sections too. A scene without a tempo leaves the song
    at whatever the last-launched scene set, so relaunching the opening section
    after the chorus would keep the chorus tempo; giving each scene its own
    value is what lets the composer audition sections in any order.

    Otherwise every section scene is cleared with ``bpm=-1``: the global tempo
    already covers the whole song, and a scene tempo from an earlier push that
    the DB no longer authors must not linger. Both are plain writes of the
    DB's answer, so a re-push is a no-op in effect.
    """
    changes = _changes_off_bar_one(rows)
    _alert_uncarried(plan, "tempo", changes, sections, _fmt_tempo)
    ramps = [r for r in rows if r["ramp"] == "linear"]
    scenes = [s for s in sections if s.slot is not None]
    if not scenes:
        return False

    bar_1 = _row_at_bar_one(rows)
    global_bpm = float(bar_1["tempo_bpm"]) if bar_1 is not None else None
    in_force = {s.slot: _in_force(rows, s.start_bar) for s in scenes}
    override = any(
        r is not None and float(r["tempo_bpm"]) != global_bpm
        for r in in_force.values()
    )
    for s in scenes:
        row = in_force[s.slot]
        bpm = (
            float(row["tempo_bpm"])
            if override and row is not None else _CLEAR_SCENE_TEMPO
        )
        lo, hi = _SCENE_BPM_RANGE
        if bpm != _CLEAR_SCENE_TEMPO and not lo <= bpm <= hi:
            plan.alert(
                f"scene tempo: section {s.name!r} would audition at {bpm:g} bpm, "
                f"outside the {lo:g}-{hi:g} bpm a Live scene accepts; its scene "
                f"tempo is cleared instead"
            )
            bpm = _CLEAR_SCENE_TEMPO
        purpose = (
            f"section {s.name!r} auditions at {bpm:g} bpm when its scene is launched"
            if bpm != _CLEAR_SCENE_TEMPO
            else f"clear scene tempo for section {s.name!r} (song tempo governs)"
        )
        plan.add(ToolCall(
            tool="ableton_scene",
            args={"action": "set_tempo", "scene_index": s.slot, "bpm": bpm},
            key=f"scene_tempo:{s.slot}",
            purpose=purpose,
        ))
    if override and ramps:
        bars = ", ".join(f"bar {float(r['start_bar']):g}" for r in ramps)
        plan.alert(
            f"scene tempo: the tempo_map glides ('linear') from {bars}, and a "
            f"scene tempo is a step — each section scene carries the tempo "
            f"written at the last tempo point at or before its start, without "
            f"the glide"
        )
    return override


def _plan_scene_signature(
    plan: PushPlan,
    *,
    sections: list[_SectionScene],
    rows: list[sqlite3.Row],
) -> bool:
    """Emit one ``set_signature`` per section scene; return whether any scene
    got a meter other than the bar-1 meter.

    Same shape as :func:`_plan_scene_tempo`, with one difference: Live's scene
    meter has no clear the MCP ``set_signature`` action can send, so when the
    song's meter never changes at a section start each scene is given the bar-1
    meter instead. Launching it then leaves the meter where it is — the effect
    a clear would have — and a meter change a previous push wrote that the DB
    no longer authors is still overwritten.
    """
    changes = _changes_off_bar_one(rows)
    _alert_uncarried(plan, "meter", changes, sections, _fmt_meter)
    scenes = [s for s in sections if s.slot is not None]
    if not scenes:
        return False

    bar_1 = _row_at_bar_one(rows)
    global_meter = _meter(bar_1) if bar_1 is not None else None
    in_force = {s.slot: _in_force(rows, s.start_bar) for s in scenes}
    override = any(
        r is not None and _meter(r) != global_meter for r in in_force.values()
    )
    for s in scenes:
        row = in_force[s.slot] if override else bar_1
        if row is None:
            # No meter is authored for this section's start (the map has no
            # bar-1 row), so there is nothing true to write.
            continue
        num, den = _meter(row)
        lo, hi = _SCENE_NUMERATOR_RANGE
        if den not in _SCENE_DENOMINATORS or not lo <= num <= hi:
            plan.alert(
                f"scene meter: section {s.name!r} is in {num}/{den}, which a "
                f"Live scene cannot carry (numerator {lo}-{hi}, denominator a "
                f"power of two up to 32); its scene meter is left as it is"
            )
            continue
        plan.add(ToolCall(
            tool="ableton_scene",
            args={
                "action": "set_signature", "scene_index": s.slot,
                "numerator": num, "denominator": den,
            },
            key=f"scene_signature:{s.slot}",
            purpose=f"section {s.name!r} auditions in {num}/{den} when its scene is launched",
        ))
    return override


def _changes_off_bar_one(rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
    return [r for r in rows if float(r["start_bar"]) != 1.0]


def _row_at_bar_one(rows: list[sqlite3.Row]) -> sqlite3.Row | None:
    return next((r for r in rows if float(r["start_bar"]) == 1.0), None)


def _in_force(rows: list[sqlite3.Row], bar: float) -> sqlite3.Row | None:
    """The map row in force at ``bar``: the last one starting at or before it."""
    at_or_before = [r for r in rows if float(r["start_bar"]) <= bar + 1e-9]
    return max(at_or_before, key=lambda r: float(r["start_bar"]), default=None)


def _meter(row: sqlite3.Row) -> tuple[int, int]:
    return int(row["numerator"]), int(row["denominator"])


def _fmt_tempo(row: sqlite3.Row) -> str:
    return f"{float(row['tempo_bpm']):g} bpm"


def _fmt_meter(row: sqlite3.Row) -> str:
    num, den = _meter(row)
    return f"{num}/{den}"


def _alert_uncarried(
    plan: PushPlan,
    what: str,
    changes: list[sqlite3.Row],
    sections: list[_SectionScene],
    fmt: Callable[[sqlite3.Row], str],
) -> None:
    """One alert per non-bar-1 change no scene can carry, naming its bar.

    A scene's tempo or meter takes effect only where the scene is launched, so
    a change inside a section cannot happen where it is written. It is never
    moved to the nearest section start: that would audition a value at a bar
    the song does not put it at. A change whose section has no scene of its own
    has nowhere to go at all.
    """
    for r in changes:
        bar = float(r["start_bar"])
        value = fmt(r)
        home = next(
            (s for s in sections if s.start_bar <= bar + 1e-9 < s.end_bar), None,
        )
        if home is None:
            plan.alert(
                f"scene {what}: the change to {value} at bar {bar:g} is in no "
                f"section, so no scene carries it"
            )
        elif abs(home.start_bar - bar) > 1e-9:
            plan.alert(
                f"scene {what}: the change to {value} at bar {bar:g} falls inside "
                f"section {home.name!r} (from bar {home.start_bar:g}), not on its "
                f"start. A scene {what} can only change where a scene is "
                f"launched, so it is not carried there; later section scenes "
                f"still carry the {what} in force at their own start"
            )
        elif home.slot is None:
            plan.alert(
                f"scene {what}: the change to {value} at bar {bar:g} starts "
                f"section {home.name!r}, which has no scene of its own (no "
                f"session clips, or an ambiguous slot), so no scene carries it"
            )
