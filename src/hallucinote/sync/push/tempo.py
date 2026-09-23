"""Score-half planners: tempo map + time-signature map."""
from __future__ import annotations

import sqlite3

from hallucinote.db import queries as Q

from ._core import PushPlan, ToolCall


def plan_push_tempo_map(
    conn: sqlite3.Connection,
    *,
    song_id: str,
) -> PushPlan:
    """Emit `ableton_session(set_tempo)` for the bar-1 row; alert on the rest.

    Live exposes `Song.tempo` as a single global value (settable via
    `ableton_session(action='set_tempo')`). Per-bar tempo automation is a
    real MCP gap — `ableton_automation` has no `song_tempo` target_kind
    (see hallucinote_mcp/.../guides/gaps.md "Arrangement-level tempo /
    signature automation"). Any tempo_map row at start_bar != 1.0 is
    therefore skipped here with an alert. The scenes phase carries the ones
    that start a section as scene tempi (heard on scene launch only); this
    planner stays bar-1-only because it runs before any scene exists.
    """
    plan = PushPlan()
    rows = Q.get_tempo_map(conn, song_id)
    if not rows:
        plan.warn("no tempo_map rows for this song; nothing to push")
        return plan
    bar_1 = next((r for r in rows if float(r["start_bar"]) == 1.0), None)
    if bar_1 is not None:
        plan.add(ToolCall(
            tool="ableton_session",
            args={"action": "set_tempo", "bpm": bar_1["tempo_bpm"]},
            key=f"tempo_point:{bar_1['id']}",
            purpose=f"set global tempo to {bar_1['tempo_bpm']:g} bpm",
        ))
    else:
        plan.warn(
            "tempo_map has no row at start_bar=1.0 — global tempo not set "
            "(Live's set_tempo only addresses the bar-1 value)"
        )
    non_bar_1 = [r for r in rows if float(r["start_bar"]) != 1.0]
    if non_bar_1:
        # alert, not warn: the operator authored these rows and they are not
        # being pushed. `notes` is diagnostic-only and the executor drops it —
        # reporting a skip there is the silent drop `alerts` exists to prevent.
        plan.alert(
            f"per-bar tempo automation is an MCP gap on Live 12.4 — "
            f"ableton_automation has no 'song_tempo' target_kind "
            f"(see hallucinote_mcp/.../guides/gaps.md); "
            f"{len(non_bar_1)} non-bar-1 tempo_map rows skipped here. A change "
            f"that starts a section is written to that section's scene by the "
            f"scenes phase, so it is heard when the scene is launched in "
            f"session view; the arrangement and the render still play the "
            f"bar-1 tempo"
        )
    return plan


def plan_push_time_signature_map(
    conn: sqlite3.Connection,
    *,
    song_id: str,
) -> PushPlan:
    """Emit `ableton_session(set_signature)` for the bar-1 row; alert on the rest.

    Symmetric with `plan_push_tempo_map`. Live's `Song.signature_numerator` /
    `signature_denominator` are the global meter (settable via
    `ableton_session(action='set_signature')`). Per-bar meter automation
    is a real MCP gap — `ableton_automation` has no `song_signature`
    target_kind (see hallucinote_mcp/.../guides/gaps.md).

    This is the ONE place that limit is enforced. The DB records the song's
    true meter map — a within-song meter change is a property of the authored
    work, and refusing to store it would make the model lie about what the
    song is. Live is a lossy projection of that model, so the loss is reported
    here, where the projection happens, rather than pre-empted at the mutator.
    """
    plan = PushPlan()
    rows = Q.get_time_signature_map(conn, song_id)
    if not rows:
        plan.warn("no time_signature_map rows for this song; nothing to push")
        return plan
    bar_1 = next((r for r in rows if float(r["start_bar"]) == 1.0), None)
    if bar_1 is not None:
        plan.add(ToolCall(
            tool="ableton_session",
            args={
                "action": "set_signature",
                "numerator": bar_1["numerator"],
                "denominator": bar_1["denominator"],
            },
            key=f"time_signature_point:{bar_1['id']}",
            purpose=(
                f"set global meter to "
                f"{bar_1['numerator']}/{bar_1['denominator']}"
            ),
        ))
    else:
        plan.warn(
            "time_signature_map has no row at start_bar=1.0 — global meter "
            "not set (Live's set_signature only addresses the bar-1 value)"
        )
    non_bar_1 = [r for r in rows if float(r["start_bar"]) != 1.0]
    if non_bar_1:
        meter_1 = (
            f"{bar_1['numerator']}/{bar_1['denominator']}"
            if bar_1 is not None else "whatever it already shows"
        )
        # alert, not warn: this is the one place the meter reach limit is
        # stated, and `notes` is diagnostic-only — the executor drains
        # `alerts` and drops `notes`, so a skip reported as a note is the
        # silent drop `alerts` exists to prevent. The "no row at start_bar=1.0"
        # warn above stays a note deliberately: it reports an authoring gap
        # rather than a skipped write, and a map that lacks a bar-1 row always
        # has non-bar-1 rows, so this alert already fires alongside it.
        plan.alert(
            f"per-bar meter automation is an MCP gap on Live 12.4 — "
            f"ableton_automation has no 'song_signature' target_kind "
            f"(see hallucinote_mcp/.../guides/gaps.md); "
            f"{len(non_bar_1)} non-bar-1 time_signature_map rows skipped here "
            f"(a change that starts a section is written to that section's "
            f"scene by the scenes phase, heard only when the scene is launched "
            f"in session view). WHAT IS PUSHED IS UNAFFECTED: every position this engine "
            f"authors is resolved through the meter map into absolute beats, "
            f"which is the unit Live anchors arrangement content in, so the "
            f"score's placements do not depend on Live's ruler. What is lost "
            f"IS that ruler — Live will number bars as {meter_1} throughout, "
            f"and its metronome will follow that. You can add these by hand in "
            f"Live to make the ruler match: {_hand_add_list(non_bar_1)}. "
            f"UNVERIFIED, so do it on a copy first: whether inserting a meter "
            f"change leaves content already placed in the set where it is has "
            f"not been checked against a real set. Check it in two seconds — "
            f"note a downstream clip's position_beats, add the change, read it "
            f"again; the number must not move."
        )
    return plan


def _hand_add_list(rows: list[sqlite3.Row]) -> str:
    """The non-bar-1 meter points as an operator's to-do list, in bar order.

    Capped: a song with a meter change every few bars would otherwise turn one
    alert into a wall, and the count is already stated in the clause above.
    """
    points = sorted(
        (float(r["start_bar"]), int(r["numerator"]), int(r["denominator"]))
        for r in rows
    )
    shown = [f"bar {bar:g} -> {num}/{den}" for bar, num, den in points[:8]]
    if len(points) <= 8:
        return ", ".join(shown)
    return ", ".join(shown) + f", and {len(points) - 8} more"
