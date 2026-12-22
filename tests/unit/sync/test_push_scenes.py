"""Tests for the scenes phase: provisioning plus per-scene tempo and meter.

A section's tempo or meter change is written to the scene its session clips
occupy, after `ensure_count`, so it is heard when the scene is launched in
session view. The arrangement and the render are unaffected, and the bar-1-only
tempo / meter planners must not grow a scene call (they run before any scene
exists).
"""
from __future__ import annotations

import pytest

from hallucinote.db import init_db, mutations as M
from hallucinote.sync import push
from hallucinote.sync.push.plan import _ACK_ONLY_KINDS


@pytest.fixture
def conn(tmp_path):
    c = init_db(tmp_path / "scenes.db")
    yield c
    c.close()


@pytest.fixture
def song(conn):
    return M.create_song(conn, name="t", key="Dm")


@pytest.fixture
def session(conn, song):
    return M.create_ableton_session(conn, song_id=song, name="draft")


def _build(conn, song, sections, *, slots=None, tempo=(), meter=()):
    """Sections as ``(name, start_bar, end_bar)``; each gets one session clip on
    one track at ``slots[name]`` (default: its ordinal + 1, as
    ``arrangement.materialize`` places them). A slot of ``None`` gives the
    section no session clip."""
    # The meter is authored first, as a build.py does: sections placed before
    # a meter change would resolve against a map they were not authored with.
    for start, num, den in meter:
        M.add_time_signature_point(conn, song_id=song, start_bar=start,
                                   numerator=num, denominator=den)
    for start, bpm, *ramp in tempo:
        M.add_tempo_point(conn, song_id=song, start_bar=start, tempo_bpm=bpm,
                          ramp=ramp[0] if ramp else "hold")
    tid = M.create_track(conn, song_id=song, track_index=1, name="Lead", kind="midi")
    for idx, (name, start, end) in enumerate(sections):
        M.create_section(conn, song_id=song, name=name, start_bar=start, end_bar=end)
        slot = (slots or {}).get(name, idx + 1)
        if slot is not None:
            M.create_clip(conn, track_id=tid, slot=slot, length_beats=4.0,
                          name=name, section_role=name)
    return tid


TWO = [("verse", 1, 9), ("chorus", 9, 17)]
THREE = [("verse", 1, 9), ("chorus", 9, 17), ("outro", 17, 25)]


def _plan(conn, song, session):
    return push.plan_push_scenes(conn, song_id=song, session_id=session)


def _calls(plan, action):
    return [c for c in plan.calls if c.args["action"] == action]


def _tempi(plan):
    return {c.args["scene_index"]: c.args["bpm"] for c in _calls(plan, "set_tempo")}


def _meters(plan):
    return {
        c.args["scene_index"]: (c.args["numerator"], c.args["denominator"])
        for c in _calls(plan, "set_signature")
    }


def _bound(plan):
    return [a for a in plan.alerts if "launched in session view" in a
            and "push again before a render" in a and "scene tempo / meter" in a]


# ---------- R1 / R2 / R6: a change on a section start reaches that scene ----------


def test_section_tempo_change_writes_its_scene_after_ensure_count(conn, song, session):
    _build(conn, song, TWO, tempo=[(1.0, 90.0), (9.0, 124.0)])
    plan = _plan(conn, song, session)

    actions = [c.args["action"] for c in plan.calls]
    assert actions[0] == "ensure_count", "scene writes must follow provisioning"
    assert all(c.tool == "ableton_scene" for c in plan.calls)
    tempo_calls = _calls(plan, "set_tempo")
    assert tempo_calls and plan.calls.index(tempo_calls[0]) > 0
    assert _tempi(plan)[2] == 124.0


def test_every_section_scene_carries_its_own_tempo_once_any_changes(
    conn, song, session,
):
    """A scene with no tempo leaves Live at whatever the last-launched scene
    set, so relaunching the verse after the chorus would stay at the chorus
    tempo. Once the song changes tempo at a section, every section scene is
    given the tempo in force at its start — the verse's is the bar-1 tempo."""
    _build(conn, song, THREE, tempo=[(1.0, 90.0), (9.0, 124.0)])
    plan = _plan(conn, song, session)
    assert _tempi(plan) == {1: 90.0, 2: 124.0, 3: 124.0}


def test_scene_index_comes_from_the_clips_slot_not_the_section_ordinal(
    conn, song, session,
):
    _build(conn, song, TWO, slots={"verse": 4, "chorus": 7},
           tempo=[(1.0, 90.0), (9.0, 124.0)])
    plan = _plan(conn, song, session)
    assert _tempi(plan) == {4: 90.0, 7: 124.0}


def test_section_meter_change_writes_its_scene(conn, song, session):
    _build(conn, song, TWO, tempo=[(1.0, 120.0)], meter=[(1.0, 4, 4), (9.0, 7, 8)])
    plan = _plan(conn, song, session)
    assert _meters(plan) == {1: (4, 4), 2: (7, 8)}
    first_meter = plan.calls.index(_calls(plan, "set_signature")[0])
    assert first_meter > 0


def test_scene_keys_are_ack_only_and_unique(conn, song, session):
    _build(conn, song, TWO, tempo=[(1.0, 90.0), (9.0, 124.0)],
           meter=[(1.0, 4, 4), (9.0, 7, 8)])
    plan = _plan(conn, song, session)
    keys = [c.key for c in plan.calls]
    assert len(keys) == len(set(keys))
    assert {k.partition(":")[0] for k in keys} <= _ACK_ONLY_KINDS
    # And the apply layer accepts them without raising.
    results = [{"key": c.key, "ok": True, "tool": c.tool, "result": {}}
               for c in plan.calls]
    assert push.apply_push_results(conn, results, session_id=session) == []


# ---------- R5: the bound is stated whenever an override is written ----------


def test_bound_alert_accompanies_any_scene_override(conn, song, session):
    _build(conn, song, TWO, tempo=[(1.0, 90.0), (9.0, 124.0)])
    plan = _plan(conn, song, session)
    assert len(_bound(plan)) == 1


def test_bound_alert_accompanies_a_meter_only_override(conn, song, session):
    _build(conn, song, TWO, tempo=[(1.0, 120.0)], meter=[(1.0, 4, 4), (9.0, 3, 4)])
    plan = _plan(conn, song, session)
    assert len(_bound(plan)) == 1


# ---------- R7: no authored change -> scene tempi cleared, no alerts ----------


def test_constant_tempo_clears_every_section_scene(conn, song, session):
    """A scene tempo left by an earlier push that the DB no longer authors
    must not linger: bpm=-1 is Live's 'no scene tempo'."""
    _build(conn, song, THREE, tempo=[(1.0, 120.0)], meter=[(1.0, 4, 4)])
    plan = _plan(conn, song, session)
    assert _tempi(plan) == {1: -1.0, 2: -1.0, 3: -1.0}
    # No meter clear exists on the MCP action, so the bar-1 meter is written:
    # launching the scene then leaves the meter where it is.
    assert _meters(plan) == {1: (4, 4), 2: (4, 4), 3: (4, 4)}
    assert plan.alerts == []


def test_replanning_is_identical(conn, song, session):
    _build(conn, song, THREE, tempo=[(1.0, 90.0), (9.0, 124.0)],
           meter=[(1.0, 4, 4), (17.0, 6, 8)])
    first = _plan(conn, song, session)
    second = _plan(conn, song, session)
    assert [(c.key, c.args) for c in first.calls] == [
        (c.key, c.args) for c in second.calls
    ]


# ---------- R3: a mid-section change is never moved to a section start ----------


def test_mid_section_change_is_not_carried_and_names_its_bar(conn, song, session):
    _build(conn, song, TWO, tempo=[(1.0, 90.0), (12.0, 140.0)])
    plan = _plan(conn, song, session)
    # Nothing carries 140: the chorus scene is not snapped to it.
    assert 140.0 not in _tempi(plan).values()
    assert _tempi(plan) == {1: -1.0, 2: -1.0}
    hits = [a for a in plan.alerts if "bar 12" in a]
    assert len(hits) == 1
    assert "'chorus'" in hits[0] and "inside" in hits[0]
    assert _bound(plan) == []


def test_mid_section_change_still_reaches_later_sections(conn, song, session):
    """The tempo IN FORCE at a later section's start is the DB's truth for
    that bar, not a rounding of the mid-section row."""
    _build(conn, song, THREE, tempo=[(1.0, 90.0), (12.0, 140.0)])
    plan = _plan(conn, song, session)
    assert _tempi(plan) == {1: 90.0, 2: 90.0, 3: 140.0}
    assert len([a for a in plan.alerts if "bar 12" in a]) == 1


def test_mid_section_meter_change_alerts(conn, song, session):
    _build(conn, song, TWO, meter=[(1.0, 4, 4), (10.0, 5, 4)])
    plan = _plan(conn, song, session)
    assert (5, 4) not in _meters(plan).values()
    assert any("bar 10" in a and "meter" in a for a in plan.alerts)


# ---------- R4: a change with no scene to carry it alerts ----------


def test_change_on_a_section_with_no_session_clips_alerts(conn, song, session):
    _build(conn, song, TWO, slots={"chorus": None},
           tempo=[(1.0, 90.0), (9.0, 124.0)])
    plan = _plan(conn, song, session)
    assert 124.0 not in _tempi(plan).values()
    hits = [a for a in plan.alerts if "bar 9" in a]
    assert len(hits) == 1 and "no scene" in hits[0]


def test_arrangement_only_song_alerts_and_emits_no_scene_calls(conn, song, session):
    M.create_section(conn, song_id=song, name="verse", start_bar=1, end_bar=9)
    M.create_section(conn, song_id=song, name="chorus", start_bar=9, end_bar=17)
    M.add_tempo_point(conn, song_id=song, start_bar=1.0, tempo_bpm=90.0)
    M.add_tempo_point(conn, song_id=song, start_bar=9.0, tempo_bpm=124.0)
    plan = _plan(conn, song, session)
    assert plan.calls == []
    assert any("no session clips" in n for n in plan.notes)
    assert any("bar 9" in a and "no scene" in a for a in plan.alerts)


def test_change_outside_every_section_alerts(conn, song, session):
    _build(conn, song, TWO, tempo=[(1.0, 90.0), (40.0, 124.0)])
    plan = _plan(conn, song, session)
    assert any("bar 40" in a and "in no section" in a for a in plan.alerts)


def test_section_spread_over_two_scenes_is_left_alone_and_alerted(
    conn, song, session,
):
    tid = _build(conn, song, TWO, tempo=[(1.0, 90.0), (9.0, 124.0)])
    M.create_clip(conn, track_id=tid, slot=5, length_beats=4.0,
                  name="chorus-b", section_role="chorus")
    plan = _plan(conn, song, session)
    assert set(_tempi(plan)) == {1}
    assert any("'chorus'" in a and "no single scene" in a for a in plan.alerts)


def test_ambiguity_is_quiet_when_nothing_changes(conn, song, session):
    tid = _build(conn, song, TWO, tempo=[(1.0, 120.0)])
    M.create_clip(conn, track_id=tid, slot=5, length_beats=4.0,
                  name="chorus-b", section_role="chorus")
    plan = _plan(conn, song, session)
    assert plan.alerts == []


def test_linear_ramp_is_carried_as_a_step_and_says_so(conn, song, session):
    _build(conn, song, THREE, tempo=[(1.0, 90.0), (9.0, 124.0, "linear"),
                                     (17.0, 140.0)])
    plan = _plan(conn, song, session)
    assert _tempi(plan) == {1: 90.0, 2: 124.0, 3: 140.0}
    assert any("glides" in a and "bar 9" in a for a in plan.alerts)


# ---------- the bar-1 planners stay bar-1-only (the phase-1 contract) ----------


def test_tempo_planner_still_emits_one_call_and_points_at_scenes(conn, song):
    M.add_tempo_point(conn, song_id=song, start_bar=1.0, tempo_bpm=90.0)
    M.add_tempo_point(conn, song_id=song, start_bar=9.0, tempo_bpm=124.0)
    plan = push.plan_push_tempo_map(conn, song_id=song)
    assert len(plan.calls) == 1
    assert plan.calls[0].tool == "ableton_session"
    assert any("scenes phase" in a for a in plan.alerts)


def test_signature_planner_still_emits_one_call_and_points_at_scenes(conn, song):
    M.add_time_signature_point(conn, song_id=song, start_bar=1.0,
                               numerator=4, denominator=4)
    M.add_time_signature_point(conn, song_id=song, start_bar=9.0,
                               numerator=7, denominator=8)
    plan = push.plan_push_time_signature_map(conn, song_id=song)
    assert len(plan.calls) == 1
    assert plan.calls[0].tool == "ableton_session"
    assert any("scenes phase" in a for a in plan.alerts)


def test_scene_calls_live_only_in_the_scenes_phase(conn, song, session):
    _build(conn, song, TWO, tempo=[(1.0, 90.0), (9.0, 124.0)],
           meter=[(1.0, 4, 4), (9.0, 7, 8)])
    """Phase 1 runs before any scene exists; a scene call there would address
    a scene `ensure_count` has not created yet."""
    phases = {
        p.name: p for p in push.plan_push_song(conn, song_id=song, session_id=session)
    }
    for name in ("tempo_map", "time_signature_map"):
        assert not any(c.tool == "ableton_scene" for c in phases[name].plan_fn().calls)
    assert any(
        c.args["action"] == "set_tempo" for c in phases["scenes"].plan_fn().calls
    )


# ---------- values Live's scene handlers refuse are never sent ----------


def test_tempo_outside_live_scene_range_is_cleared_and_alerted(conn, song, session):
    """A refused call halts the phase, which would leave clips unpushed."""
    _build(conn, song, TWO, tempo=[(1.0, 90.0), (9.0, 12.0)])
    plan = _plan(conn, song, session)
    assert _tempi(plan) == {1: 90.0, 2: -1.0}
    assert any("'chorus'" in a and "12 bpm" in a for a in plan.alerts)


def test_meter_live_cannot_carry_is_skipped_and_alerted(conn, song, session):
    _build(conn, song, TWO, meter=[(1.0, 4, 4), (9.0, 5, 6)])
    plan = _plan(conn, song, session)
    assert _meters(plan) == {1: (4, 4)}
    assert any("'chorus'" in a and "5/6" in a for a in plan.alerts)
