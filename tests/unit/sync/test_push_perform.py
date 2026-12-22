"""Performed-automation push phase (ENV-7G4K; ENV-9P4T single-pass batch).

The phase emits ONE ``ableton_automation(action='perform_batch')`` call
carrying every perform-routed arc whose fingerprint changed since the last
successful perform (one transport pass, per-parameter windowing); unchanged
arcs are fingerprint-gated out AND reported; the call's purpose names the
UNION-span wall-clock (one pass, not the per-arc sum); a loud ``alert()``
enumerates every span the pass will overwrite (Visible Costs); the apply
layer records each arc's performed-state INDEPENDENTLY, only on a verified
write (``automation_state == 1``).
"""
from __future__ import annotations

import pytest

from hallucinote.db import events as E, init_db, mutations as M, queries as Q
from hallucinote.sync import push
from hallucinote.sync.envelope_curve import sample_authored_curve
from hallucinote.sync.push._core import build_node_addr
from hallucinote.sync.push.perform import (
    VERIFY_DIVERGED,
    VERIFY_UNVERIFIABLE,
    VERIFY_VERIFIED,
    PerformVerifyRefused,
    verify_perform_arcs,
)


@pytest.fixture
def conn(tmp_path):
    c = init_db(tmp_path / "perform.db")
    yield c
    c.close()


@pytest.fixture
def song(conn):
    return M.create_song(conn, name="t", key="Dm")


@pytest.fixture
def session(conn, song):
    return M.create_ableton_session(conn, song_id=song, name="draft")


@pytest.fixture
def master(conn, song):
    return M.create_track(conn, song_id=song, track_index=0, name="Master",
                          kind="master")


@pytest.fixture
def linked_group(conn, song, session):
    gid = M.create_track(conn, song_id=song, track_index=2, name="Bus",
                         kind="group")
    M.link_db_to_ableton(
        conn, session_id=session, db_kind="track", db_id=gid, ableton_index=3,
    )
    return gid


@pytest.fixture
def linked_return(conn, song, session):
    rid = M.create_return(conn, song_id=song, name="A-Reverb", position=1)
    M.link_db_to_ableton(
        conn, session_id=session, db_kind="return", db_id=rid, ableton_index=1,
    )
    return rid


@pytest.fixture
def master_arc(conn, song, master):
    """A master mixer_volume envelope with a 16-beat two-point ramp."""
    eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume",
        target_track_id=master,
    )
    M.replace_breakpoints(
        conn, envelope_id=eid,
        breakpoints=[
            {"time_beats": 0.0, "value": 0.85},
            {"time_beats": 16.0, "value": 0.4, "curve_kind": "slow"},
        ],
    )
    return eid


def _plan(conn, song, session):
    return push.plan_push_performed_automation(
        conn, song_id=song, session_id=session,
    )


def _batch_arcs(plan):
    """The single batched call's `arcs` list (raises if not exactly one)."""
    assert len(plan.calls) == 1, [c.key for c in plan.calls]
    call = plan.calls[0]
    assert call.tool == "ableton_automation"
    assert call.args["action"] == "perform_batch"
    return call, call.args["arcs"]


def _arc_result(eid, automation_state=1):
    arc = {"arc_id": eid}
    if automation_state is not _OMIT:
        arc["automation_state"] = automation_state
    return arc


_OMIT = object()


def _batch_result(*eids_or_arcs, automation_state=1, song="x"):
    """A batched perform result keyed `perform_batch:<song>` whose
    `result.arcs` carries one entry per arc. Pass envelope ids (default
    state 1) or pre-built arc dicts."""
    arcs = [
        a if isinstance(a, dict) else _arc_result(a, automation_state)
        for a in eids_or_arcs
    ]
    return {
        "key": f"perform_batch:{song}",
        "ok": True,
        "tool": "ableton_automation",
        "result": {"arcs": arcs},
    }


# ---------------------------------------------------------------------------
# Phase emission + fingerprint gate
# ---------------------------------------------------------------------------


def test_phase_emits_batched_call_for_master_arc(conn, song, session, master_arc):
    plan = _plan(conn, song, session)
    call, arcs = _batch_arcs(plan)
    assert call.key == f"perform_batch:{song}"
    assert len(arcs) == 1
    arc = arcs[0]
    assert arc["arc_id"] == master_arc
    assert arc["target_kind"] == "mixer_volume"
    assert arc["master"] is True
    # Wire breakpoints carry the curve rename (curve_kind -> curve).
    assert arc["breakpoints"][1]["curve"] == "slow"


def test_phase_skips_and_reports_unchanged_arc(conn, song, session, master_arc):
    """Second push after a successful perform: the arc is skipped AND
    named in the notes — never a silent skip (Visible Costs)."""
    push.apply_push_results(
        conn, [_batch_result(master_arc)], session_id=session,
    )
    plan = _plan(conn, song, session)
    assert plan.calls == []
    assert any("skipped (unchanged)" in n for n in plan.notes), plan.notes


def test_phase_reperforms_when_breakpoints_change(conn, song, session, master_arc):
    push.apply_push_results(
        conn, [_batch_result(master_arc)], session_id=session,
    )
    M.replace_breakpoints(
        conn, envelope_id=master_arc,
        breakpoints=[
            {"time_beats": 0.0, "value": 0.85},
            {"time_beats": 16.0, "value": 0.2},  # deeper duck
        ],
    )
    _, arcs = _batch_arcs(_plan(conn, song, session))
    assert [a["arc_id"] for a in arcs] == [master_arc]


def test_phase_routes_group_and_return_arcs_into_one_batch(
    conn, song, session, linked_group, linked_return,
):
    g_eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume",
        target_track_id=linked_group,
    )
    r_eid = M.create_envelope(
        conn, song_id=song, target_kind="return_mixer_pan",
        target_send_return_id=linked_return,
    )
    for eid in (g_eid, r_eid):
        M.replace_breakpoints(
            conn, envelope_id=eid,
            breakpoints=[
                {"time_beats": 0.0, "value": 0.5},
                {"time_beats": 8.0, "value": 0.8},
            ],
        )
    _, arcs = _batch_arcs(_plan(conn, song, session))
    by_arc = {a["arc_id"]: a for a in arcs}
    assert by_arc[g_eid]["track_index"] == 3
    ret = by_arc[r_eid]
    # return_mixer_pan maps to the wire vocabulary: mixer_pan + return_index.
    assert ret["target_kind"] == "mixer_pan"
    assert ret["return_index"] == 1


def test_phase_ignores_session_clip_routed_envelope(
    conn, song, session, master_arc,
):
    """Only perform-routed arcs reach this phase. A midi mixer envelope
    COVERED by a session clip routes 'session_clip' (ENV-9P4T
    infer-from-span) and belongs to the envelopes phase — it does NOT
    double-emit here. The midi track is LINKED and has a covering placement,
    so the exclusion is genuine routing, not an unlinked-arc drop. (An
    UNCOVERED plain-track envelope DOES perform — see
    test_phase_performs_uncovered_plain_track_arc.)"""
    midi = M.create_track(conn, song_id=song, track_index=1, name="Drums")
    M.link_db_to_ableton(
        conn, session_id=session, db_kind="track", db_id=midi, ableton_index=5,
    )
    clip = M.create_clip(conn, track_id=midi, slot=1, length_beats=8.0,
                         name="loop")
    M.add_arrangement_clip(
        conn, song_id=song, track_id=midi, clip_id=clip,
        start_bar=1.0, end_bar=3.0,  # covers beats [0, 8]
    )
    eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume", target_track_id=midi,
    )
    M.replace_breakpoints(
        conn, envelope_id=eid,
        breakpoints=[{"time_beats": 0.0, "value": 0.1},
                     {"time_beats": 4.0, "value": 0.9}],  # within [0, 8]
    )
    _, arcs = _batch_arcs(_plan(conn, song, session))
    assert [a["arc_id"] for a in arcs] == [master_arc]


def test_phase_performs_uncovered_plain_track_arc(
    conn, song, session, master_arc,
):
    """ENV-9P4T: a plain LINKED midi track whose mixer envelope no session
    clip covers is a continuous ride — it joins the batched perform pass
    alongside the master arc, addressed by its own track_index."""
    midi = M.create_track(conn, song_id=song, track_index=1, name="Drums")
    M.link_db_to_ableton(
        conn, session_id=session, db_kind="track", db_id=midi, ableton_index=5,
    )
    eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume", target_track_id=midi,
    )
    M.replace_breakpoints(
        conn, envelope_id=eid,
        breakpoints=[{"time_beats": 0.0, "value": 0.1},
                     {"time_beats": 4.0, "value": 0.9}],
    )
    _, arcs = _batch_arcs(_plan(conn, song, session))
    by_id = {a["arc_id"]: a for a in arcs}
    assert set(by_id) == {master_arc, eid}
    assert by_id[eid]["track_index"] == 5
    assert by_id[eid]["target_kind"] == "mixer_volume"
    assert "master" not in by_id[eid]


def test_phase_warns_pending_when_group_unlinked(conn, song, session):
    gid = M.create_track(conn, song_id=song, track_index=2, name="Bus",
                         kind="group")
    eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume", target_track_id=gid,
    )
    M.replace_breakpoints(
        conn, envelope_id=eid,
        breakpoints=[{"time_beats": 0.0, "value": 0.5},
                     {"time_beats": 8.0, "value": 0.8}],
    )
    plan = _plan(conn, song, session)
    assert plan.calls == []
    assert any("not linked" in n and "pending" in n for n in plan.notes), \
        plan.notes


def test_phase_skips_empty_span_with_teaching(conn, song, session, master):
    eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume", target_track_id=master,
    )
    M.replace_breakpoints(
        conn, envelope_id=eid,
        breakpoints=[{"time_beats": 4.0, "value": 0.5}],
    )
    plan = _plan(conn, song, session)
    assert plan.calls == []
    assert any("static value" in n for n in plan.notes), plan.notes


def _two_point_ramp(conn, eid, end_beats=8.0):
    M.replace_breakpoints(
        conn, envelope_id=eid,
        breakpoints=[{"time_beats": 0.0, "value": 0.5},
                     {"time_beats": end_beats, "value": 0.8}],
    )


def test_phase_addresses_master_chain_device_sweep(
    conn, song, session, master,
):
    """The canonical perform use (design.md decision 3): a device on the
    master's chain → master=True + device_index + parameter_name."""
    chain = M.create_device_chain(conn, parent_track_id=master, position=0)
    device = M.create_device(
        conn, chain_id=chain, position=1, kind="AutoFilter",
        display_name="Auto Filter",
    )
    M.link_db_to_ableton(
        conn, session_id=session, db_kind="device", db_id=device,
        ableton_index=2,
    )
    eid = M.create_envelope(
        conn, song_id=song, target_kind="device_parameter",
        target_device_id=device, parameter_path="Frequency",
    )
    _two_point_ramp(conn, eid)
    _, arcs = _batch_arcs(_plan(conn, song, session))
    arc = arcs[0]
    assert arc["target_kind"] == "device_parameter"
    assert arc["node"] == build_node_addr({"master": True}, device_index=2)
    assert "track_index" not in arc and "return_index" not in arc
    assert arc["parameter_name"] == "Frequency"


def test_phase_addresses_return_device_sweep(
    conn, song, session, linked_return,
):
    chain = M.create_device_chain(conn, parent_return_id=linked_return)
    device = M.create_device(
        conn, chain_id=chain, position=1, kind="Reverb", display_name="Reverb",
    )
    M.link_db_to_ableton(
        conn, session_id=session, db_kind="device", db_id=device,
        ableton_index=1,
    )
    eid = M.create_envelope(
        conn, song_id=song, target_kind="device_parameter",
        target_device_id=device, parameter_path="Decay Time",
    )
    _two_point_ramp(conn, eid)
    _, arcs = _batch_arcs(_plan(conn, song, session))
    arc = arcs[0]
    assert arc["node"] == build_node_addr({"return_index": 1}, device_index=1)
    assert arc["parameter_name"] == "Decay Time"
    assert "master" not in arc and "track_index" not in arc


def test_phase_addresses_nested_device_via_device_path(conn, song, session):
    """DEEP-RACK-ADDR: a device_parameter envelope on a device NESTED inside a
    rack routes to perform and addresses by the TOP-LEVEL rack's link +
    device_path. The nested device is never linked itself — push reads its
    positional path from the DB."""
    track = M.create_track(conn, song_id=song, track_index=1, name="Gtr")
    M.link_db_to_ableton(
        conn, session_id=session, db_kind="track", db_id=track, ableton_index=4,
    )
    top_chain = M.create_device_chain(conn, parent_track_id=track)
    rack = M.create_device(
        conn, chain_id=top_chain, position=1, kind="Instrument Rack",
        display_name="Outer Rack",
    )
    M.link_db_to_ableton(
        conn, session_id=session, db_kind="device", db_id=rack, ableton_index=2,
    )
    nested_chain = M.create_device_chain(
        conn, parent_rack_device_id=rack, position=1,
    )
    nested = M.create_device(
        conn, chain_id=nested_chain, position=1, kind="Operator",
        display_name="Deep Synth",
    )
    eid = M.create_envelope(
        conn, song_id=song, target_kind="device_parameter",
        target_device_id=nested, parameter_path="Volume",
    )
    _two_point_ramp(conn, eid)
    _, arcs = _batch_arcs(_plan(conn, song, session))
    arc = arcs[0]
    assert arc["target_kind"] == "device_parameter"
    # The TOP-LEVEL rack's Live index (track 4 / device 2), not the (unlinked)
    # nested device — addressed via the node's path.
    assert arc["node"] == build_node_addr(
        {"track_index": 4}, device_index=2,
        device_path=[{"chain_index": 1, "device_position": 1}],
    )
    assert arc["parameter_name"] == "Volume"


def test_phase_addresses_group_send_ride(
    conn, song, session, linked_group, linked_return,
):
    eid = M.create_envelope(
        conn, song_id=song, target_kind="send_level",
        target_track_id=linked_group, target_send_return_id=linked_return,
    )
    _two_point_ramp(conn, eid)
    _, arcs = _batch_arcs(_plan(conn, song, session))
    arc = arcs[0]
    assert arc["target_kind"] == "send_level"
    assert arc["track_index"] == 3
    assert arc["return_index"] == 1


def test_phase_warns_pending_when_master_device_unlinked(
    conn, song, session, master,
):
    """The perform (automation) phase writes only to LINKED devices — an
    unlinked master device defers the arc with the probe-and-link teaching,
    never silently. (DEV-6M2K loads master devices in the earlier devices
    phase, so this is now a transient pre-link state, not the old
    placed-by-hand contract — the deferral behavior is unchanged.)"""
    chain = M.create_device_chain(conn, parent_track_id=master, position=0)
    device = M.create_device(
        conn, chain_id=chain, position=1, kind="AutoFilter",
        display_name="Auto Filter",
    )
    eid = M.create_envelope(
        conn, song_id=song, target_kind="device_parameter",
        target_device_id=device, parameter_path="Frequency",
    )
    _two_point_ramp(conn, eid)
    plan = _plan(conn, song, session)
    assert plan.calls == []
    assert any("not linked" in n and "probe-and-link" in n
               for n in plan.notes), plan.notes


def test_phase_warns_pending_when_send_return_unlinked(
    conn, song, session, linked_group,
):
    rid = M.create_return(conn, song_id=song, name="B-Delay", position=2)
    eid = M.create_envelope(
        conn, song_id=song, target_kind="send_level",
        target_track_id=linked_group, target_send_return_id=rid,
    )
    _two_point_ramp(conn, eid)
    plan = _plan(conn, song, session)
    assert plan.calls == []
    assert any("return" in n and "not linked" in n for n in plan.notes), \
        plan.notes


# ---------------------------------------------------------------------------
# Visible Costs: union-span wall-clock + overwrite alert
# ---------------------------------------------------------------------------


def test_wall_clock_estimate_in_purpose_and_overwrite_alert(
    conn, song, session, master_arc,
):
    """16 beats at the default 120 BPM = 8.0s; the call's purpose names the
    union-span cost and the operator-facing alert names it too."""
    plan = _plan(conn, song, session)
    assert "~8.0s" in plan.calls[0].purpose
    alerts = [a for a in plan.alerts if "WILL RECORD/OVERWRITE" in a]
    assert alerts and "~8.0s" in alerts[0], plan.alerts


def test_overwrite_alert_enumerates_every_span(
    conn, song, session, linked_group, linked_return,
):
    """The Visible-Cost overwrite warning names each arc's span, so the
    operator sees exactly what the single pass will record/overwrite."""
    g_eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume",
        target_track_id=linked_group,
    )
    M.replace_breakpoints(
        conn, envelope_id=g_eid,
        breakpoints=[{"time_beats": 0.0, "value": 0.5},
                     {"time_beats": 12.0, "value": 0.8}],
    )
    r_eid = M.create_envelope(
        conn, song_id=song, target_kind="return_mixer_volume",
        target_send_return_id=linked_return,
    )
    M.replace_breakpoints(
        conn, envelope_id=r_eid,
        breakpoints=[{"time_beats": 4.0, "value": 0.2},
                     {"time_beats": 20.0, "value": 0.9}],
    )
    plan = _plan(conn, song, session)
    alert = next(a for a in plan.alerts if "WILL RECORD/OVERWRITE" in a)
    assert "[0-12]" in alert
    assert "[4-20]" in alert
    assert "2 arc(s)" in alert


def test_union_span_cost_is_not_the_per_arc_sum(
    conn, song, session, linked_group, linked_return,
):
    """Two overlapping arcs — A beats [0,16], B beats [8,24] — record in ONE
    pass over the UNION [0,24] = 12.0s, NOT the per-arc sum (8+8=16s)."""
    a_eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume",
        target_track_id=linked_group,
    )
    M.replace_breakpoints(
        conn, envelope_id=a_eid,
        breakpoints=[{"time_beats": 0.0, "value": 0.5},
                     {"time_beats": 16.0, "value": 0.8}],
    )
    b_eid = M.create_envelope(
        conn, song_id=song, target_kind="return_mixer_volume",
        target_send_return_id=linked_return,
    )
    M.replace_breakpoints(
        conn, envelope_id=b_eid,
        breakpoints=[{"time_beats": 8.0, "value": 0.2},
                     {"time_beats": 24.0, "value": 0.9}],
    )
    plan = _plan(conn, song, session)
    assert "~12.0s" in plan.calls[0].purpose
    assert "~16.0s" not in plan.calls[0].purpose


def test_wall_clock_estimate_honors_tempo_map(conn, song, session, master_arc):
    """Tempo map: 60 BPM from bar 1, 120 BPM from bar 3 (= beat 8 in 4/4).
    The 16-beat union span costs 8 beats @60 (8s) + 8 beats @120 (4s) = 12s."""
    M.add_tempo_point(conn, song_id=song, start_bar=1.0, tempo_bpm=60.0)
    M.add_tempo_point(conn, song_id=song, start_bar=3.0, tempo_bpm=120.0)
    plan = _plan(conn, song, session)
    assert "~12.0s" in plan.calls[0].purpose


def test_unchanged_arc_excluded_from_batch_gating_composes(
    conn, song, session, master, linked_group,
):
    """Fingerprint-gating composes with batching: after A is performed,
    editing B leaves ONLY B in the next batch — A (unchanged) is not
    re-recorded, so a hand edit to A's lane survives."""
    a_eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume", target_track_id=master,
    )
    _two_point_ramp(conn, a_eid)
    b_eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume",
        target_track_id=linked_group,
    )
    _two_point_ramp(conn, b_eid)
    # First pass records both.
    _, arcs0 = _batch_arcs(_plan(conn, song, session))
    assert {a["arc_id"] for a in arcs0} == {a_eid, b_eid}
    push.apply_push_results(
        conn, [_batch_result(a_eid, b_eid)], session_id=session,
    )
    assert _plan(conn, song, session).calls == []  # both unchanged
    # Edit only B.
    M.replace_breakpoints(
        conn, envelope_id=b_eid,
        breakpoints=[{"time_beats": 0.0, "value": 0.5},
                     {"time_beats": 8.0, "value": 0.3}],
    )
    _, arcs1 = _batch_arcs(_plan(conn, song, session))
    assert [a["arc_id"] for a in arcs1] == [b_eid]


# ---------------------------------------------------------------------------
# Apply layer: per-arc performed-state recording
# ---------------------------------------------------------------------------


def test_apply_records_state_and_event_on_verified_write(
    conn, song, session, master_arc,
):
    warnings = push.apply_push_results(
        conn, [_batch_result(master_arc)], session_id=session,
    )
    assert warnings == []
    row = Q.get_performed_automation(conn, master_arc, session)
    assert row is not None
    assert row["fingerprint"]
    events = conn.execute(
        "SELECT kind FROM events WHERE kind = ?", (E.AUTOMATION_PERFORMED,),
    ).fetchall()
    assert len(events) == 1


@pytest.mark.parametrize("automation_state", [0, 2, _OMIT])
def test_apply_leaves_fingerprint_unwritten_on_unverified_write(
    conn, song, session, master_arc, automation_state,
):
    """automation_state != 1 (none recorded / overridden / missing) →
    no performed-state row, so the next plan retries the arc — and the
    apply layer RETURNS a warning naming the arc (never a silent skip)."""
    result = _batch_result(master_arc, automation_state=automation_state)
    warnings = push.apply_push_results(conn, [result], session_id=session)
    assert len(warnings) == 1
    assert master_arc in warnings[0]
    assert "automation_state" in warnings[0]
    assert Q.get_performed_automation(conn, master_arc, session) is None
    _, arcs = _batch_arcs(_plan(conn, song, session))
    assert [a["arc_id"] for a in arcs] == [master_arc]


def test_apply_gates_each_arc_in_a_batch_independently(
    conn, song, session, master, linked_group,
):
    """One pass, two arcs: A verifies (state 1), B does not (state 2). A's
    fingerprint is recorded (next push skips it); B's is not (next push
    retries ONLY B). One unverified arc never blocks the verified one."""
    a_eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume", target_track_id=master,
    )
    _two_point_ramp(conn, a_eid)
    b_eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume",
        target_track_id=linked_group,
    )
    _two_point_ramp(conn, b_eid)
    warnings = push.apply_push_results(
        conn,
        [_batch_result(_arc_result(a_eid, 1), _arc_result(b_eid, 2))],
        session_id=session,
    )
    assert len(warnings) == 1 and b_eid in warnings[0]
    assert Q.get_performed_automation(conn, a_eid, session) is not None
    assert Q.get_performed_automation(conn, b_eid, session) is None
    _, arcs = _batch_arcs(_plan(conn, song, session))
    assert [a["arc_id"] for a in arcs] == [b_eid]


def test_apply_skips_failed_result(conn, song, session, master_arc):
    warnings = push.apply_push_results(
        conn,
        [{"key": f"perform_batch:{song}", "ok": False,
          "tool": "ableton_automation", "error": "boom"}],
        session_id=session,
    )
    assert warnings == []  # ok=False is the agent layer's to report
    assert Q.get_performed_automation(conn, master_arc, session) is None


def test_fingerprint_gate_is_session_scoped(conn, song, session, master_arc):
    """A second Live set must NOT inherit set A's performed state: after a
    verified perform into session A, planning against a fresh session B
    re-emits the arc instead of false-skipping it as unchanged."""
    push.apply_push_results(
        conn, [_batch_result(master_arc)], session_id=session,
    )
    assert not _plan(conn, song, session).calls  # set A: skip-unchanged
    session_b = M.create_ableton_session(conn, song_id=song, name="set-b")
    _, arcs_b = _batch_arcs(_plan(conn, song, session_b))
    assert [a["arc_id"] for a in arcs_b] == [master_arc]


def test_full_cycle_perform_then_skip_then_change_then_perform(
    conn, song, session, master_arc,
):
    """Multi-hop: perform → no-op push → edit → re-perform → no-op again.
    Exercises the fingerprint gate across consecutive push cycles, not
    just the immediate post-state."""
    _, arcs1 = _batch_arcs(_plan(conn, song, session))
    assert [a["arc_id"] for a in arcs1] == [master_arc]
    push.apply_push_results(
        conn, [_batch_result(master_arc)], session_id=session,
    )

    assert _plan(conn, song, session).calls == []

    M.replace_breakpoints(
        conn, envelope_id=master_arc,
        breakpoints=[{"time_beats": 0.0, "value": 0.9},
                     {"time_beats": 16.0, "value": 0.3}],
    )
    _, arcs3 = _batch_arcs(_plan(conn, song, session))
    assert [a["arc_id"] for a in arcs3] == [master_arc]
    push.apply_push_results(
        conn, [_batch_result(master_arc)], session_id=session,
    )

    assert _plan(conn, song, session).calls == []
    # Two distinct performs recorded, state updated in place.
    events = conn.execute(
        "SELECT kind FROM events WHERE kind = ?", (E.AUTOMATION_PERFORMED,),
    ).fetchall()
    assert len(events) == 2


def test_apply_perform_batch_missing_arc_id_raises(conn, song, session):
    """A batched result arc with no arc_id can't be correlated to a DB
    envelope — apply raises rather than silently dropping the record."""
    bad = {
        "key": f"perform_batch:{song}", "ok": True,
        "tool": "ableton_automation",
        "result": {"arcs": [{"automation_state": 1}]},  # no arc_id
    }
    with pytest.raises(ValueError, match="arc_id"):
        push.apply_push_results(conn, [bad], session_id=session)


def test_apply_perform_batch_empty_arcs_is_noop(conn, song, session, master_arc):
    """A batched result with an empty arcs list records nothing and warns
    nothing — a benign no-op (no arc to gate)."""
    warnings = push.apply_push_results(
        conn,
        [{"key": f"perform_batch:{song}", "ok": True,
          "tool": "ableton_automation", "result": {"arcs": []}}],
        session_id=session,
    )
    assert warnings == []
    assert Q.get_performed_automation(conn, master_arc, session) is None


def test_apply_zero_write_arc_leaves_fingerprint_unwritten(
    conn, song, session, master_arc,
):
    """automation_state==1 but updates_written==0 means the playhead crossed
    the arc's span between ticks — the '1' reflects a stale lane, not this
    arc. The fingerprint must stay unwritten so the next push re-performs."""
    arc = {"arc_id": master_arc, "automation_state": 1, "updates_written": 0}
    warnings = push.apply_push_results(
        conn,
        [{"key": f"perform_batch:{song}", "ok": True,
          "tool": "ableton_automation", "result": {"arcs": [arc]}}],
        session_id=session,
    )
    assert len(warnings) == 1
    assert master_arc in warnings[0]
    assert "updates_written=0" in warnings[0]
    assert Q.get_performed_automation(conn, master_arc, session) is None
    # And it re-emits on the next plan.
    _, arcs = _batch_arcs(_plan(conn, song, session))
    assert [a["arc_id"] for a in arcs] == [master_arc]


def test_apply_surfaces_restore_failures(conn, song, session, master_arc):
    """A restore failure (set possibly left armed) must reach the operator
    as a warning, not vanish — even when the arc itself verified."""
    result = {
        "arcs": [{"arc_id": master_arc, "automation_state": 1,
                  "updates_written": 5}],
        "restore_failures": ["record_mode: Live unreachable"],
    }
    warnings = push.apply_push_results(
        conn,
        [{"key": f"perform_batch:{song}", "ok": True,
          "tool": "ableton_automation", "result": result}],
        session_id=session,
    )
    assert any("restore step FAILED" in w and "record_mode" in w
               for w in warnings), warnings
    # The arc still recorded (the failure is a separate, additive warning).
    assert Q.get_performed_automation(conn, master_arc, session) is not None


def test_phase_degenerate_arc_does_not_poison_batch(
    conn, song, session, master, linked_group,
):
    """A degenerate (single-point) arc is filtered by the planner and never
    reaches the handler — so it can't make the whole batch span-empty-fatal.
    Valid arcs alongside it still record."""
    valid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume",
        target_track_id=linked_group,
    )
    _two_point_ramp(conn, valid)
    degenerate = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume", target_track_id=master,
    )
    M.replace_breakpoints(
        conn, envelope_id=degenerate,
        breakpoints=[{"time_beats": 4.0, "value": 0.5}],  # single point
    )
    _, arcs = _batch_arcs(_plan(conn, song, session))
    assert [a["arc_id"] for a in arcs] == [valid]
    assert any("static value" in n for n in _plan(conn, song, session).notes)


def test_phase_defers_duplicate_target_with_alert(conn, song, session):
    """Two DISTINCT envelopes whose WIRE addressing coincides (here: two group
    tracks linked to the same Ableton index — link drift create_envelope can't
    prevent, since it dedups on DB target, not wire target) can't both ride one
    transport pass. The planner queues the first and loudly defers the rest, so
    the handler never sees a whole-batch collision."""
    g1 = M.create_track(conn, song_id=song, track_index=2, name="Bus1",
                        kind="group")
    g2 = M.create_track(conn, song_id=song, track_index=3, name="Bus2",
                        kind="group")
    # Both linked to Ableton index 3 (the collision).
    M.link_db_to_ableton(conn, session_id=session, db_kind="track", db_id=g1,
                         ableton_index=3)
    M.link_db_to_ableton(conn, session_id=session, db_kind="track", db_id=g2,
                         ableton_index=3)
    e1 = M.create_envelope(conn, song_id=song, target_kind="mixer_volume",
                          target_track_id=g1)
    _two_point_ramp(conn, e1)
    e2 = M.create_envelope(conn, song_id=song, target_kind="mixer_volume",
                          target_track_id=g2)
    _two_point_ramp(conn, e2)
    assert e1 != e2  # distinct envelopes, same wire address
    plan = _plan(conn, song, session)
    _, arcs = _batch_arcs(plan)
    assert len(arcs) == 1  # only the first-queued arc rides the pass
    assert any("same parameter" in al for al in plan.alerts), plan.alerts


def test_phase_alerts_when_changed_arc_collides_with_skipped_lane(
    conn, song, session,
):
    """ENV-8K2R #3: a CHANGED arc colliding on one wire target with an already
    recorded (skipped-unchanged) arc must be SURFACED — not silently recorded
    over the skipped arc's lane, which corrupted its stored fingerprint with no
    warning. The skipped arc now seeds the duplicate-target preflight too, so the
    collision alerts regardless of which arc the planner visits first."""
    g1 = M.create_track(conn, song_id=song, track_index=2, name="Bus1",
                        kind="group")
    g2 = M.create_track(conn, song_id=song, track_index=3, name="Bus2",
                        kind="group")
    # Link drift: both group tracks point at one Ableton index → one wire param.
    M.link_db_to_ableton(conn, session_id=session, db_kind="track", db_id=g1,
                         ableton_index=3)
    M.link_db_to_ableton(conn, session_id=session, db_kind="track", db_id=g2,
                         ableton_index=3)
    e1 = M.create_envelope(conn, song_id=song, target_kind="mixer_volume",
                          target_track_id=g1)
    _two_point_ramp(conn, e1)
    # Perform e1 → its fingerprint is recorded → next plan it is skipped-unchanged.
    push.apply_push_results(
        conn, [_batch_result(e1, song=song)], session_id=session,
    )
    # e2 on the SAME wire target, changed (never performed).
    e2 = M.create_envelope(conn, song_id=song, target_kind="mixer_volume",
                          target_track_id=g2)
    _two_point_ramp(conn, e2)

    plan = _plan(conn, song, session)
    # The collision is surfaced. Before the fix this was SILENT: the skipped e1
    # never claimed the target, so e2 queued + recorded over e1's lane.
    assert any("same parameter" in al for al in plan.alerts), plan.alerts


def test_phase_keeps_skipped_lane_when_changed_arc_visited_first(
    conn, song, session,
):
    """ENV-8K2R #3 (visit-order independence): even when the CHANGED arc is
    EARLIER in the envelope order, the already-recorded (skipped-unchanged) lane
    is kept and the changed arc is the one deferred. The two-pass claims recorded
    lanes before queuing any changed arc, so a correct lane is never clobbered —
    the gap the single-pass version had (the changed arc could win on order)."""
    g1 = M.create_track(conn, song_id=song, track_index=2, name="Bus1",
                        kind="group")
    g2 = M.create_track(conn, song_id=song, track_index=3, name="Bus2",
                        kind="group")
    M.link_db_to_ableton(conn, session_id=session, db_kind="track", db_id=g1,
                         ableton_index=3)
    M.link_db_to_ableton(conn, session_id=session, db_kind="track", db_id=g2,
                         ableton_index=3)
    # e_changed created FIRST (earlier in envelope order).
    e_changed = M.create_envelope(conn, song_id=song, target_kind="mixer_volume",
                                  target_track_id=g1)
    _two_point_ramp(conn, e_changed)
    # e_kept created second, then PERFORMED so it reads skipped-unchanged.
    e_kept = M.create_envelope(conn, song_id=song, target_kind="mixer_volume",
                               target_track_id=g2)
    _two_point_ramp(conn, e_kept)
    push.apply_push_results(
        conn, [_batch_result(e_kept, song=song)], session_id=session,
    )

    plan = _plan(conn, song, session)
    queued_ids = [
        a["arc_id"] for c in plan.calls for a in c.args.get("arcs", [])
    ]
    assert e_changed not in queued_ids, queued_ids  # deferred, lane preserved
    assert any("same parameter" in al for al in plan.alerts), plan.alerts


def test_apply_warns_on_arc_count_mismatch(conn, song, session, master_arc):
    """ENV-8K2R #4: the apply layer cross-checks the handler's reported
    arc_count against the per-arc entries actually returned. A truncated/empty
    arcs list would record nothing and re-perform forever — it must surface."""
    result = {
        "key": f"perform_batch:{song}",
        "ok": True,
        "tool": "ableton_automation",
        "result": {
            # Handler claims 2 prepared but only 1 came back (truncated payload).
            "arcs": [{"arc_id": master_arc, "automation_state": 1}],
            "arc_count": 2,
        },
    }
    warnings = push.apply_push_results(conn, [result], session_id=session)
    assert any(
        "arc_count=2" in w and "carried 1" in w for w in warnings
    ), warnings


def test_apply_no_count_warning_when_arc_counts_agree(
    conn, song, session, master_arc,
):
    """The cross-check is silent on the happy path (returned == reported)."""
    result = {
        "key": f"perform_batch:{song}",
        "ok": True,
        "tool": "ableton_automation",
        "result": {
            "arcs": [{"arc_id": master_arc, "automation_state": 1}],
            "arc_count": 1,
        },
    }
    warnings = push.apply_push_results(conn, [result], session_id=session)
    assert not any("counts disagree" in w for w in warnings), warnings


def test_perform_batch_call_carries_finite_read_ceiling(
    conn, song, session, master_arc,
):
    """ENV-8K2R #5: the planner caps the otherwise-unbounded perform_batch read
    at a union-span-derived ceiling, so a worker that dies mid-pass can't block
    push_cli forever. The ceiling must clear the realtime playback estimate (so a
    legitimate pass is never falsely timed out) yet stay finite."""
    from hallucinote.sync.push.perform import (
        _PERFORM_READ_CEILING_BUFFER_S,
        _PERFORM_READ_CEILING_FACTOR,
    )

    call, _ = _batch_arcs(_plan(conn, song, session))
    assert call.read_timeout is not None  # finite — bounds a dead worker
    # 16-beat span @120 BPM = 8s realtime; ceiling = 8*factor + buffer.
    expected = 8.0 * _PERFORM_READ_CEILING_FACTOR + _PERFORM_READ_CEILING_BUFFER_S
    assert call.read_timeout == pytest.approx(expected, abs=0.5)
    assert call.read_timeout > 8.0  # comfortably above realtime playback


def test_perform_slowdown_scales_cost_and_forwards_factor(
    conn, song, session, master_arc,
):
    """ENV-2T9K: a >1 slowdown is forwarded to the handler AND scales the
    operator cost estimates (purpose, alert, #5 read ceiling) — the pass plays
    factor× slower, so Visible Costs must reflect it."""
    from hallucinote.sync.push.perform import (
        _PERFORM_READ_CEILING_BUFFER_S,
        _PERFORM_READ_CEILING_FACTOR,
    )

    plan = push.plan_push_performed_automation(
        conn, song_id=song, session_id=session, slowdown_factor=4.0,
    )
    call, _ = _batch_arcs(plan)
    assert call.args["slowdown_factor"] == 4.0
    # 16-beat span @120 BPM = 8s realtime → 32s at 4× slowdown.
    assert "~32.0s" in call.purpose
    assert any(
        "~32.0s" in a and "slowdown for fidelity" in a for a in plan.alerts
    ), plan.alerts
    # The #5 read ceiling scales with the slowed wall-clock, not the realtime one.
    assert call.read_timeout == pytest.approx(
        32.0 * _PERFORM_READ_CEILING_FACTOR + _PERFORM_READ_CEILING_BUFFER_S,
        abs=0.5,
    )


def test_perform_default_factor_omits_slowdown_from_wire_args(
    conn, song, session, master_arc,
):
    """Default (off) keeps the wire args clean — no slowdown_factor=1.0."""
    call, _ = _batch_arcs(_plan(conn, song, session))
    assert "slowdown_factor" not in call.args


def test_plan_perform_rejects_slowdown_below_one(conn, song, session, master_arc):
    with pytest.raises(ValueError, match="slowdown_factor"):
        push.plan_push_performed_automation(
            conn, song_id=song, session_id=session, slowdown_factor=0.5,
        )


def test_collision_key_parity_planner_vs_handler():
    """The planner's duplicate-target key and the handler's collision-guard key
    must be field-for-field identical across the package boundary — if they
    drift, the planner silently stops deduping and one collision halts the whole
    phase. Pin both (this fails if either tuple's fields/order/normalization
    changes)."""
    from hallucinote.sync.push.perform import perform_target_key
    from hallucinote_mcp.handlers.automation import _PreparedArc

    def _handler_key(**addr):
        return _PreparedArc(
            arc_id="x", cleaned=[], span_start=0.0, span_end=1.0,
            target_kind=addr.get("target_kind"),
            master=bool(addr.get("master", False)),
            track_index=addr.get("track_index"),
            return_index=addr.get("return_index"),
            device_index=addr.get("device_index"),
            parameter_name=addr.get("parameter_name"),
            device_path=addr.get("device_path"),
        ).addressing_key()

    # Master device-parameter arc.
    a1 = {"target_kind": "device_parameter", "master": True,
          "device_index": 2, "parameter_name": "Frequency"}
    assert perform_target_key(a1) == _handler_key(**a1)
    # Non-master track arc — `master` absent on the planner side must normalize
    # to the handler's explicit False (the bug the bool() normalization fixed).
    a2 = {"target_kind": "mixer_volume", "track_index": 3}
    assert perform_target_key(a2) == _handler_key(**a2)
    # Send arc (track + return).
    a3 = {"target_kind": "send_level", "track_index": 3, "return_index": 1}
    assert perform_target_key(a3) == _handler_key(**a3)
    # DEEP-RACK-ADDR: a NESTED device-parameter arc — device_path is part of the
    # identity on both sides, in the same hashable normalization.
    a4 = {"target_kind": "device_parameter", "track_index": 3,
          "device_index": 2, "parameter_name": "Volume",
          "device_path": [{"chain_index": 1, "device_position": 2}]}
    assert perform_target_key(a4) == _handler_key(**a4)
    # Two arcs sharing device_index but differing by device_path must NOT
    # collide (the whole point of putting device_path in the key).
    a5 = {**a4, "device_path": [{"chain_index": 2, "device_position": 1}]}
    assert perform_target_key(a4) != perform_target_key(a5)


# ---------------------------------------------------------------------------
# Per-arc outcomes reach the push report (#471 ask 3)
# ---------------------------------------------------------------------------


def test_apply_honours_the_handlers_own_verdict(conn, song, session, master_arc):
    """The handler computes the verdict where the pass actually happened, so
    the apply layer takes it rather than re-deriving one. An arc it calls
    unverified records nothing, even though the two legacy fields — a lane that
    exists, values that were written — would both have said yes."""
    arc = {
        "arc_id": master_arc,
        "automation_state": 1,
        "updates_written": 12,
        "outcome": "unverified",
        "outcome_reason": "the transport rolled from beat 351.",
    }
    warnings = push.apply_push_results(
        conn, [_batch_result(arc)], session_id=session,
    )

    assert len(warnings) == 1
    assert "unverified" in warnings[0]
    assert "beat 351" in warnings[0]
    assert Q.get_performed_automation(conn, master_arc, session) is None


def test_apply_still_gates_on_the_fields_when_outcome_is_absent(
    conn, song, session, master_arc,
):
    """A server predating the outcome field must not read as an absent
    objection — the two field checks stay the floor."""
    arc = {"arc_id": master_arc, "automation_state": 1, "updates_written": 0}
    warnings = push.apply_push_results(
        conn, [_batch_result(arc)], session_id=session,
    )

    assert len(warnings) == 1
    assert "updates_written=0" in warnings[0]
    assert Q.get_performed_automation(conn, master_arc, session) is None


def test_apply_reports_what_happened_to_every_arc_not_only_the_failures(
    conn, song, session, master, linked_group,
):
    """A phase that spends minutes of realtime and reports "ok (1 call)" gives
    the author nothing to act on. Every arc gets a line, on the benign channel
    so a clean push still reads as clean."""
    a_eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume", target_track_id=master,
    )
    _two_point_ramp(conn, a_eid)
    b_eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume",
        target_track_id=linked_group,
    )
    _two_point_ramp(conn, b_eid)

    notes: list[str] = []
    warnings = push.apply_push_results(
        conn,
        [_batch_result(
            {"arc_id": a_eid, "automation_state": 1, "updates_written": 27,
             "outcome": "recorded", "span_beats": [96.0, 104.0]},
            {"arc_id": b_eid, "automation_state": 1, "updates_written": 0,
             "outcome": "unverified",
             "outcome_reason": "no value was written during the pass.",
             "span_beats": [96.0, 104.0]},
        )],
        session_id=session,
        notes_sink=notes.append,
    )

    assert len(notes) == 1
    line = notes[0]
    assert f"{a_eid} [96-104] recorded (27 value writes)" in line
    assert f"{b_eid} [96-104] UNVERIFIED (0 value writes)" in line
    # The failure is ALSO on the actionable channel; the roll-up does not
    # replace it.
    assert len(warnings) == 1
    assert b_eid in warnings[0]


def test_a_clean_perform_still_gets_a_roll_up_and_no_warning(
    conn, song, session, master_arc,
):
    notes: list[str] = []
    warnings = push.apply_push_results(
        conn,
        [_batch_result({"arc_id": master_arc, "automation_state": 1,
                        "updates_written": 27, "outcome": "recorded"})],
        session_id=session,
        notes_sink=notes.append,
    )

    assert warnings == []
    assert len(notes) == 1
    assert "recorded (27 value writes)" in notes[0]


def test_a_caller_with_no_benign_channel_still_applies_cleanly(
    conn, song, session, master_arc,
):
    """The roll-up is an extra, not a requirement — ``notes_sink`` is optional
    and its absence must not cost the arc its fingerprint."""
    warnings = push.apply_push_results(
        conn, [_batch_result(master_arc)], session_id=session,
    )

    assert warnings == []
    assert Q.get_performed_automation(conn, master_arc, session) is not None


def test_the_roll_up_states_the_handlers_verdict_not_a_proxy_for_it():
    """An envelope deleted mid-cycle also produces a warning. Reading the
    verdict off "did a warning come back" prints UNVERIFIED for an arc the
    handler recorded correctly, sending the reader after a recording fault
    that never happened."""
    from hallucinote.sync.push.plan import _describe_arc_outcome

    arc = {
        "arc_id": "e1", "span_beats": [96.0, 104.0],
        "updates_written": 27, "outcome": "recorded",
    }

    assert "recorded, NOT FINGERPRINTED" in _describe_arc_outcome(
        arc, fingerprinted=False
    )
    assert "UNVERIFIED" not in _describe_arc_outcome(arc, fingerprinted=False)
    assert _describe_arc_outcome(arc, fingerprinted=True).endswith(
        "recorded (27 value writes)"
    )


def test_the_roll_up_says_diverged_when_the_read_back_disagrees():
    """#478: a recorded arc whose --verify-perform read-back left the authored
    band is not "recorded, NOT FINGERPRINTED" on the summary line: it is the
    wrong ride, and the line must say so as plainly as the blocked reason."""
    from hallucinote.sync.push.plan import _describe_arc_outcome

    arc = {
        "arc_id": "e1", "span_beats": [96.0, 104.0],
        "updates_written": 27, "outcome": "recorded",
        "verification": {"verdict": "diverged", "detail": "off-curve at 100"},
    }
    line = _describe_arc_outcome(arc, fingerprinted=False)
    assert "DIVERGED" in line
    assert "NOT FINGERPRINTED" not in line
    arc["verification"]["verdict"] = "verified"
    assert "DIVERGED" not in _describe_arc_outcome(arc, fingerprinted=True)


def test_a_degraded_locate_reaches_the_push_report(
    conn, song, session, master_arc,
):
    """A pass that ran on `playhead_only` recorded against a start position
    nothing moved. It may well be right, and no per-arc verdict can say — so
    the author is told, rather than left to read Live's own log."""
    notes: list[str] = []
    result = _batch_result(
        {"arc_id": master_arc, "automation_state": 1, "updates_written": 27,
         "outcome": "recorded"},
    )
    result["result"]["start_position_moved"] = False
    result["result"]["locate_method"] = "playhead_only"
    result["result"]["locate_detail"] = "this Live exposes no cue-toggle API"

    warnings = push.apply_push_results(
        conn, [result], session_id=session, notes_sink=notes.append,
    )

    assert len(warnings) == 1
    assert "playhead_only" in warnings[0]
    assert "no cue-toggle API" in warnings[0]
    # The arc itself still recorded — this is a caveat, not a failure.
    assert Q.get_performed_automation(conn, master_arc, session) is not None


def test_a_healthy_locate_adds_no_caveat(conn, song, session, master_arc):
    notes: list[str] = []
    result = _batch_result(
        {"arc_id": master_arc, "automation_state": 1, "updates_written": 27,
         "outcome": "recorded"},
    )
    result["result"]["start_position_moved"] = True
    result["result"]["locate_method"] = "temporary_cue"

    warnings = push.apply_push_results(
        conn, [result], session_id=session, notes_sink=notes.append,
    )

    assert warnings == []
    assert len(notes) == 1


# ---------------------------------------------------------------------------
# Sub-tick fidelity (#475) — the perform route records on a fixed
# ~2.5 Hz grid, so an authored edge shorter than one tick cannot be represented.
# The ruling is WARN-not-refuse, raised at blocked() severity: every arc still
# records (refusing would reject songs that already carry sub-tick edges), but
# the phase must not report a clean ok over a ramp that did not materialize.
# ---------------------------------------------------------------------------


def _subtick_arc(conn, song, master, *, edge_beats, bpm=120.0):
    """A master mixer_volume arc: a long hold, then one value edge of
    ``edge_beats``, then a long hold. Only the edge is a candidate."""
    M.add_tempo_point(conn, song_id=song, start_bar=1.0, tempo_bpm=bpm)
    eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume",
        target_track_id=master,
    )
    M.replace_breakpoints(
        conn, envelope_id=eid,
        breakpoints=[
            {"time_beats": 0.0, "value": 0.85},
            {"time_beats": 8.0, "value": 0.85},
            {"time_beats": 8.0 + edge_beats, "value": 0.2},
            {"time_beats": 16.0, "value": 0.2},
        ],
    )
    return eid


def _subtick_reasons(plan):
    return [r for r in plan.blocked_reasons if "record tick" in r]


def test_subtick_edge_is_named_and_blocks_a_clean_ok(conn, song, session, master):
    """carpet's defect: a 120 ms duck edge at 60 BPM is under the 400 ms tick.
    0.12 beats at 60 BPM = 120 ms."""
    eid = _subtick_arc(conn, song, master, edge_beats=0.12, bpm=60.0)
    plan = _plan(conn, song, session)
    # The arc is still queued — nothing is refused.
    _, arcs = _batch_arcs(plan)
    assert [a["arc_id"] for a in arcs] == [eid]
    reasons = _subtick_reasons(plan)
    assert len(reasons) == 1, plan.blocked_reasons
    r = reasons[0]
    assert eid in r
    assert "beats 8-8.12" in r          # the segment, named
    assert "~120 ms" in r               # its authored duration
    assert "~400 ms" in r               # the tick it fell under
    assert "slowdown_factor" in r       # the dial that would carry it
    assert "3.33" in r                  # 400 / 120, the factor it needs
    # blocked() is strictly stronger than alert(): it also rides the alert
    # channel, so alert-shaped consumers keep seeing it.
    assert r in plan.alerts


def test_an_edge_longer_than_a_tick_is_silent(conn, song, session, master):
    """0.5 beats at 60 BPM = 500 ms > the 400 ms tick — nothing to say."""
    _subtick_arc(conn, song, master, edge_beats=0.5, bpm=60.0)
    plan = _plan(conn, song, session)
    _batch_arcs(plan)
    assert _subtick_reasons(plan) == []
    assert plan.blocked_reasons == []


def test_slowdown_factor_buys_the_edge_back(conn, song, session, master):
    """The whole point of the dial: at 4x slowdown the effective tick is 100 ms,
    so the same 120 ms edge now survives and the warning goes away."""
    _subtick_arc(conn, song, master, edge_beats=0.12, bpm=60.0)
    assert _subtick_reasons(_plan(conn, song, session)) != []
    slow = push.plan_push_performed_automation(
        conn, song_id=song, session_id=session, slowdown_factor=4.0,
    )
    assert _subtick_reasons(slow) == []
    assert slow.blocked_reasons == []


def test_the_effective_tick_named_in_the_warning_is_slowdown_adjusted(
    conn, song, session, master,
):
    """At 2x the tick is 200 ms; a 120 ms edge still falls under it, and the
    message must quote the EFFECTIVE tick, not the 400 ms one."""
    _subtick_arc(conn, song, master, edge_beats=0.12, bpm=60.0)
    plan = push.plan_push_performed_automation(
        conn, song_id=song, session_id=session, slowdown_factor=2.0,
    )
    r = _subtick_reasons(plan)[0]
    assert "~200 ms at 2x slowdown" in r
    # The remedy is still stated as an ABSOLUTE factor, not a further multiple.
    assert "3.33" in r


def test_a_flat_sub_tick_hold_is_not_an_edge(conn, song, session, master):
    """Two breakpoints at the same value lose nothing to sparse sampling —
    flagging them would make the check noise instead of a reading."""
    M.add_tempo_point(conn, song_id=song, start_bar=1.0, tempo_bpm=60.0)
    eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume", target_track_id=master,
    )
    M.replace_breakpoints(
        conn, envelope_id=eid,
        breakpoints=[
            {"time_beats": 0.0, "value": 0.85},
            {"time_beats": 0.1, "value": 0.85},   # 100 ms, but no value change
            {"time_beats": 16.0, "value": 0.2},
        ],
    )
    plan = _plan(conn, song, session)
    _batch_arcs(plan)
    assert plan.blocked_reasons == []


def test_a_deliberate_instantaneous_step_is_not_flagged(conn, song, session, master):
    """Two breakpoints at ONE time are an authored step, and the route
    reproduces a step as a step — a different (smaller) claim than a lost ramp."""
    M.add_tempo_point(conn, song_id=song, start_bar=1.0, tempo_bpm=60.0)
    eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume", target_track_id=master,
    )
    M.replace_breakpoints(
        conn, envelope_id=eid,
        breakpoints=[
            {"time_beats": 0.0, "value": 0.85},
            {"time_beats": 8.0, "value": 0.85},
            {"time_beats": 8.0, "value": 0.2},    # zero-length: a step
            {"time_beats": 16.0, "value": 0.2},
        ],
    )
    plan = _plan(conn, song, session)
    _batch_arcs(plan)
    assert plan.blocked_reasons == []


def test_an_unchanged_skipped_arc_raises_no_subtick_reason(
    conn, song, session, master,
):
    """Nothing is recorded for a fingerprint-gated arc, so there is no
    fidelity claim to make about it — a standing warning on a lane this pass
    never touches would be nagging."""
    eid = _subtick_arc(conn, song, master, edge_beats=0.12, bpm=60.0)
    assert _subtick_reasons(_plan(conn, song, session)) != []
    push.apply_push_results(
        conn, [_batch_result(eid, song=song)], session_id=session,
    )
    plan = _plan(conn, song, session)
    assert plan.calls == []
    assert plan.blocked_reasons == []


def test_many_sub_tick_edges_are_summarized_not_dumped(conn, song, session, master):
    """One reason per arc, naming the first few segments and counting the rest."""
    from hallucinote.sync.push.perform import _SUBTICK_NAMED_LIMIT

    M.add_tempo_point(conn, song_id=song, start_bar=1.0, tempo_bpm=60.0)
    eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume", target_track_id=master,
    )
    bps = []
    for i in range(10):
        bps.append({"time_beats": i * 1.0, "value": 0.8})
        bps.append({"time_beats": i * 1.0 + 0.1, "value": 0.2})
    M.replace_breakpoints(conn, envelope_id=eid, breakpoints=bps)
    plan = _plan(conn, song, session)
    reasons = _subtick_reasons(plan)
    assert len(reasons) == 1
    assert "10 edge(s) shorter than one record tick" in reasons[0]
    assert f"+{10 - _SUBTICK_NAMED_LIMIT} more" in reasons[0]


def test_the_tick_check_reads_the_tempo_map_not_a_fixed_bpm(
    conn, song, session, master,
):
    """0.4 beats is 400 ms at 60 BPM (survives) and 200 ms at 120 (does not) —
    the same authored span, two verdicts, decided by the tempo map."""
    _subtick_arc(conn, song, master, edge_beats=0.41, bpm=60.0)
    assert _subtick_reasons(_plan(conn, song, session)) == []

    conn2_song = M.create_song(conn, name="fast", key="Dm")
    sess2 = M.create_ableton_session(conn, song_id=conn2_song, name="draft")
    master2 = M.create_track(conn, song_id=conn2_song, track_index=0,
                             name="Master", kind="master")
    _subtick_arc(conn, conn2_song, master2, edge_beats=0.41, bpm=120.0)
    plan = push.plan_push_performed_automation(
        conn, song_id=conn2_song, session_id=sess2,
    )
    assert _subtick_reasons(plan) != []


# ---------------------------------------------------------------------------
# Read-back verification (#478, opt-in `--verify-perform`)
# ---------------------------------------------------------------------------

_ENTRY_BEAT = 42.0


class _FakeLive:
    """A stopped Live whose automated parameters take a lane's value wherever
    the playhead is put. ``lanes`` maps a read surface to ``beat -> value``;
    a surface with no lane reads ``static``. Every call is logged, so tests
    assert on what was DISPATCHED, not just on the verdict."""

    def __init__(self, *, lanes=None, static=0.5, latched=False,
                 playing=False, refuse_seek_at=(), die_on_seek=None):
        self.lanes = lanes or {}
        self.static = static
        self.latched = latched
        self.playing = playing
        self.refuse_seek_at = set(refuse_seek_at)
        self.die_on_seek = die_on_seek
        self.playhead = _ENTRY_BEAT
        self.calls: list[tuple[str, str, dict]] = []
        self.events: list[str] = []

    def _value(self, surface):
        lane = self.lanes.get(surface)
        return lane(self.playhead) if lane is not None else self.static

    def __call__(self, tool, action, params):
        self.calls.append((tool, action, dict(params)))
        self.events.append(f"{tool}.{action}")
        if action == "back_to_arrangement":
            raise AssertionError("the verifier must never try to clear the latch")
        if (tool, action) == ("ableton_session", "info"):
            return {
                "back_to_arranger": self.latched,
                "is_playing": self.playing,
                "current_song_time": self.playhead,
                "tempo": 120.0,
                "master": {"volume": self._value("master volume"),
                           "panning": 0.0},
            }
        if (tool, action) == ("ableton_session", "seek"):
            beat = float(params["beat"])
            seeks = sum(1 for c in self.calls if c[1] == "seek")
            if self.die_on_seek is not None and seeks == self.die_on_seek:
                raise ConnectionError("Live went away")
            if beat in self.refuse_seek_at:
                raise PerformVerifyRefused("beat is past the arrangement's extent")
            self.playhead = beat
            return {"song_time": beat, "settled_beats": beat}
        if (tool, action) == ("ableton_track", "get_property"):
            return {"value": self._value(
                f"track {params['track_index']} {params['property']}")}
        # The three reads below answer in the handlers' exact shapes
        # (handlers/track.py get_sends_handler, handlers/return_.py
        # info_handler, handlers/device.py get_parameters_handler): a fake
        # that invented its own would pass a verifier parsing the wrong keys.
        if (tool, action) == ("ableton_track", "get_sends"):
            ti = params["track_index"]
            return {"track_index": ti, "sends": [
                {"return_index": i, "return_name": f"R{i}",
                 "value": self._value(f"track {ti} send {i}")}
                for i in (1, 2)
            ]}
        if (tool, action) == ("ableton_return", "info"):
            ri = params["return_index"]
            return {"return_index": ri, "name": f"R{ri}",
                    "volume": self._value(f"return {ri} volume"),
                    "panning": self._value(f"return {ri} panning")}
        if (tool, action) == ("ableton_device", "get_parameters"):
            names = ["Device On"] + sorted(
                s.removeprefix("param ") for s in self.lanes
                if s.startswith("param ")
            )
            return {"parameters": [
                {"name": n, "value": self._value(f"param {n}"),
                 "value_display": ""}
                for n in names
            ]}
        raise AssertionError(f"unexpected call {tool}.{action} {params}")

    def seeks(self):
        return [c[2]["beat"] for c in self.calls if c[1] == "seek"]


def _recorded(eid, **extra):
    return {"arc_id": eid, "automation_state": 1, "updates_written": 27,
            "outcome": "recorded", **extra}


def _curve_lane(planned_arc):
    """A lane that holds exactly what was authored."""
    bps = planned_arc["breakpoints"]
    return lambda beat: sample_authored_curve(bps, beat)


def _verify(planned, arcs, live, **kw):
    batch = {"arcs": arcs, "record_tempo": 120.0, "arc_count": len(arcs)}
    report = verify_perform_arcs(
        planned_arcs=planned, batch_result=batch, call_fn=live, **kw,
    )
    return report, batch


def test_verify_a_ramp_that_reads_flat_diverges_and_is_not_fingerprinted(
    conn, song, session, master_arc,
):
    """The acceptance case: a lane stuck at the ramp's start value where a
    0.85 → 0.4 ride was authored is reported as a divergence, not as the
    handler's `recorded`, and the next push re-performs it."""
    _, planned = _batch_arcs(_plan(conn, song, session))
    live = _FakeLive(static=0.85)

    report, batch = _verify(planned, [_recorded(master_arc)], live)

    assert report.verdicts == {master_arc: VERIFY_DIVERGED}
    assert "reads flat at 0.85" in report.diverged[0]
    # R4: the message says what it read and where.
    assert "master volume" in report.diverged[0]
    warnings = push.apply_push_results(conn, [
        {"key": f"perform_batch:{song}", "ok": True,
         "tool": "ableton_automation", "result": batch},
    ], session_id=session)
    assert len(warnings) == 1
    assert "diverged" in warnings[0]
    assert Q.get_performed_automation(conn, master_arc, session) is None


def test_verify_a_lane_tracking_the_curve_is_verified_and_fingerprinted(
    conn, song, session, master_arc,
):
    _, planned = _batch_arcs(_plan(conn, song, session))
    live = _FakeLive(lanes={"master volume": _curve_lane(planned[0])})

    report, batch = _verify(planned, [_recorded(master_arc)], live)

    assert report.verdicts == {master_arc: VERIFY_VERIFIED}
    assert report.diverged == []
    warnings = push.apply_push_results(conn, [
        {"key": f"perform_batch:{song}", "ok": True,
         "tool": "ableton_automation", "result": batch},
    ], session_id=session)
    assert warnings == []
    assert Q.get_performed_automation(conn, master_arc, session) is not None


def test_verify_samples_a_two_point_ramp_at_both_ends_and_the_middle(
    conn, song, session, master_arc,
):
    """Sampling where a flat lane is most visibly wrong: for the 0-16 ramp
    that is 0, 8 and 16, then back to where the playhead was found."""
    _, planned = _batch_arcs(_plan(conn, song, session))
    live = _FakeLive(lanes={"master volume": _curve_lane(planned[0])})

    _verify(planned, [_recorded(master_arc)], live)

    assert live.seeks() == [0.0, 8.0, 16.0, _ENTRY_BEAT]


def test_verify_under_the_override_latch_issues_no_seek(
    conn, song, session, master_arc,
):
    """R5: a latched set plays session clips, not the lanes, so every arc is
    unverifiable and the transport is never touched. The fingerprint is not
    withheld: the check could not look, which is no evidence against the
    handler."""
    _, planned = _batch_arcs(_plan(conn, song, session))
    live = _FakeLive(latched=True, static=0.85)

    report, batch = _verify(planned, [_recorded(master_arc)], live)

    assert report.verdicts == {master_arc: VERIFY_UNVERIFIABLE}
    assert live.seeks() == []
    assert [c[1] for c in live.calls] == ["info"]
    assert any("Back to Arrangement" in n for n in report.notes)
    assert push.apply_push_results(conn, [
        {"key": f"perform_batch:{song}", "ok": True,
         "tool": "ableton_automation", "result": batch},
    ], session_id=session) == []
    assert Q.get_performed_automation(conn, master_arc, session) is not None


def test_verify_never_tries_to_clear_the_latch(conn, song, session, master_arc):
    """Live 12.x ignores the API clear — only the GUI button works — so a
    `back_to_arrangement` call here would be a fix the platform cannot honour.
    The fake raises if one arrives; this pins that none does."""
    _, planned = _batch_arcs(_plan(conn, song, session))
    live = _FakeLive(latched=True)

    _verify(planned, [_recorded(master_arc)], live)

    assert all(c[1] != "back_to_arrangement" for c in live.calls)


def test_verify_refuses_to_seek_a_playing_transport(
    conn, song, session, master_arc,
):
    _, planned = _batch_arcs(_plan(conn, song, session))
    live = _FakeLive(playing=True)

    report, _ = _verify(planned, [_recorded(master_arc)], live)

    assert report.verdicts == {master_arc: VERIFY_UNVERIFIABLE}
    assert live.seeks() == []


def test_verify_states_its_cost_before_the_first_seek(
    conn, song, session, master_arc,
):
    """R1: the transport cost is said before it is incurred."""
    _, planned = _batch_arcs(_plan(conn, song, session))
    live = _FakeLive(lanes={"master volume": _curve_lane(planned[0])})
    notices: list[str] = []

    def notice(msg):
        notices.append(msg)
        live.events.append("NOTICE")

    _verify(planned, [_recorded(master_arc)], live, notice_fn=notice)

    assert len(notices) == 1
    assert "3 seek(s)" in notices[0]
    assert f"beat {_ENTRY_BEAT:g}" in notices[0]
    assert live.events.index("NOTICE") < live.events.index("ableton_session.seek")


def test_verify_returns_the_playhead_when_the_connection_dies_midway(
    conn, song, session, master_arc,
):
    """R7: the restore runs on the failure path too, and a lost connection
    costs the verdict — never the perform result, which still applies."""
    _, planned = _batch_arcs(_plan(conn, song, session))
    live = _FakeLive(die_on_seek=2)

    report, batch = _verify(planned, [_recorded(master_arc)], live)

    assert live.calls[-1] == ("ableton_session", "seek",
                              {"bar": 1, "beat": _ENTRY_BEAT})
    assert report.verdicts == {master_arc: VERIFY_UNVERIFIABLE}
    assert "ConnectionError" in batch["arcs"][0]["verification"]["detail"]
    assert push.apply_push_results(conn, [
        {"key": f"perform_batch:{song}", "ok": True,
         "tool": "ableton_automation", "result": batch},
    ], session_id=session) == []


def test_verify_returns_the_playhead_on_success(conn, song, session, master_arc):
    _, planned = _batch_arcs(_plan(conn, song, session))
    live = _FakeLive(lanes={"master volume": _curve_lane(planned[0])})

    _verify(planned, [_recorded(master_arc)], live)

    assert live.playhead == _ENTRY_BEAT
    assert live.calls[-1] == ("ableton_session", "seek",
                              {"bar": 1, "beat": _ENTRY_BEAT})


def test_verify_does_not_report_a_ramp_shorter_than_one_tick(
    conn, song, session, master,
):
    """R6: a 0.25-beat ramp at 120 BPM is 125 ms, under the recorder's 400 ms
    tick. The recorder lands it as a step a tick late; that is the sub-tick
    warning's to name (#475), and a divergence here would double-report it.
    The reads also cannot tell that arc from a flat lane, so it is honestly
    unverifiable rather than verified."""
    eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume", target_track_id=master,
    )
    M.replace_breakpoints(conn, envelope_id=eid, breakpoints=[
        {"time_beats": 0.0, "value": 0.0},
        {"time_beats": 0.25, "value": 1.0},
        {"time_beats": 8.0, "value": 1.0},
    ])
    _, planned = _batch_arcs(_plan(conn, song, session))
    # The recorder's rendition: the step lands one tick (0.8 beat) late.
    live = _FakeLive(lanes={"master volume": lambda b: 0.0 if b < 0.8 else 1.0})

    report, _ = _verify(planned, [_recorded(eid)], live)

    assert report.verdicts[eid] != VERIFY_DIVERGED
    assert report.verdicts[eid] == VERIFY_UNVERIFIABLE


@pytest.fixture
def zigzag_arc(conn, song, master):
    """Up, down, up over the same span: every ramp's midpoint is 0.5."""
    eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume", target_track_id=master,
    )
    M.replace_breakpoints(conn, envelope_id=eid, breakpoints=[
        {"time_beats": 0.0, "value": 0.0},
        {"time_beats": 4.0, "value": 1.0},
        {"time_beats": 8.0, "value": 0.0},
        {"time_beats": 12.0, "value": 1.0},
    ])
    return eid


@pytest.mark.parametrize("samples", [2, 3, 5])
def test_verify_a_repeating_ride_is_told_from_a_flat_lane(
    conn, song, session, zigzag_arc, samples,
):
    """A correct recording verifies, and a lane stuck at the midpoints' shared
    value diverges. Read at the midpoints alone, the two look the same."""
    _, planned = _batch_arcs(_plan(conn, song, session))

    tracking = _FakeLive(lanes={"master volume": _curve_lane(planned[0])})
    report, _ = _verify(
        planned, [_recorded(zigzag_arc)], tracking, samples_per_arc=samples)
    assert report.verdicts == {zigzag_arc: VERIFY_VERIFIED}
    assert len(tracking.seeks()) <= samples + 1  # and one to restore

    report, _ = _verify(
        planned, [_recorded(zigzag_arc)], _FakeLive(static=0.5),
        samples_per_arc=samples)
    assert report.verdicts == {zigzag_arc: VERIFY_DIVERGED}


def test_verify_reads_only_arcs_the_handler_reports_recorded(
    conn, song, session, master_arc, linked_group,
):
    """An arc the handler already refused is left alone: its fingerprint is
    unwritten either way, and reading it back would spend seeks for nothing."""
    g_eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume",
        target_track_id=linked_group,
    )
    _two_point_ramp(conn, g_eid)
    _, planned = _batch_arcs(_plan(conn, song, session))
    by_id = {a["arc_id"]: a for a in planned}
    live = _FakeLive(lanes={"master volume": _curve_lane(by_id[master_arc])})
    unverified = {"arc_id": g_eid, "automation_state": 1,
                  "updates_written": 0, "outcome": "unverified"}

    report, batch = _verify(planned, [_recorded(master_arc), unverified], live)

    assert report.verdicts == {master_arc: VERIFY_VERIFIED}
    assert "verification" not in batch["arcs"][1]
    assert not any(c[1] == "get_property" for c in live.calls)


def test_verify_a_refused_seek_costs_only_the_arc_that_asked(
    conn, song, session, master_arc, linked_group,
):
    """A seek Live refuses (a beat past the arrangement's extent) leaves that
    arc unverifiable; the connection is fine, so the rest are still read."""
    g_eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume",
        target_track_id=linked_group,
    )
    M.replace_breakpoints(conn, envelope_id=g_eid, breakpoints=[
        {"time_beats": 100.0, "value": 0.2},
        {"time_beats": 108.0, "value": 0.9},
    ])
    _, planned = _batch_arcs(_plan(conn, song, session))
    by_id = {a["arc_id"]: a for a in planned}
    live = _FakeLive(
        lanes={"master volume": _curve_lane(by_id[master_arc]),
               "track 3 volume": _curve_lane(by_id[g_eid])},
        refuse_seek_at={104.0},
    )

    report, _ = _verify(planned, [_recorded(master_arc), _recorded(g_eid)], live)

    assert report.verdicts == {
        master_arc: VERIFY_VERIFIED, g_eid: VERIFY_UNVERIFIABLE,
    }
    assert 108.0 not in live.seeks()  # nothing more is spent on that arc
    assert live.seeks()[-1] == _ENTRY_BEAT


def test_verify_reads_a_group_track_through_its_own_mixer(
    conn, song, session, linked_group,
):
    """The read addresses what the write addressed: a group's volume is read
    from ITS track index, and a lane off the curve there diverges."""
    g_eid = M.create_envelope(
        conn, song_id=song, target_kind="mixer_volume",
        target_track_id=linked_group,
    )
    _two_point_ramp(conn, g_eid)
    _, planned = _batch_arcs(_plan(conn, song, session))
    live = _FakeLive(lanes={"track 3 volume": lambda b: 0.1 + 0.001 * b})

    report, _ = _verify(planned, [_recorded(g_eid)], live)

    assert report.verdicts == {g_eid: VERIFY_DIVERGED}
    reads = [c for c in live.calls if c[1] == "get_property"]
    assert reads and all(
        c[2] == {"track_index": 3, "property": "volume"} for c in reads
    )


def test_verify_reads_a_send_ride_from_the_send_it_wrote(
    conn, song, session, linked_group, linked_return,
):
    """send_level: read through get_sends, picking the send to the arc's own
    (1-based) return — a lane holding the curve verifies, a flat one diverges."""
    eid = M.create_envelope(
        conn, song_id=song, target_kind="send_level",
        target_track_id=linked_group, target_send_return_id=linked_return,
    )
    _two_point_ramp(conn, eid)
    _, planned = _batch_arcs(_plan(conn, song, session))

    tracking = _FakeLive(lanes={"track 3 send 1": _curve_lane(planned[0])})
    report, _ = _verify(planned, [_recorded(eid)], tracking)
    assert report.verdicts == {eid: VERIFY_VERIFIED}
    reads = [c for c in tracking.calls if c[1] == "get_sends"]
    assert reads and all(c[2] == {"track_index": 3} for c in reads)

    # The OTHER send moving with the curve must not rescue this one.
    wrong_send = _FakeLive(lanes={"track 3 send 2": _curve_lane(planned[0])})
    report, _ = _verify(planned, [_recorded(eid)], wrong_send)
    assert report.verdicts == {eid: VERIFY_DIVERGED}


def test_verify_reads_a_return_mixer_ride_from_the_return(
    conn, song, session, linked_return,
):
    eid = M.create_envelope(
        conn, song_id=song, target_kind="return_mixer_volume",
        target_send_return_id=linked_return,
    )
    _two_point_ramp(conn, eid)
    _, planned = _batch_arcs(_plan(conn, song, session))

    tracking = _FakeLive(lanes={"return 1 volume": _curve_lane(planned[0])})
    report, _ = _verify(planned, [_recorded(eid)], tracking)
    assert report.verdicts == {eid: VERIFY_VERIFIED}
    reads = [c for c in tracking.calls if c[:2] == ("ableton_return", "info")]
    assert reads and all(c[2] == {"return_index": 1} for c in reads)

    report, _ = _verify(planned, [_recorded(eid)], _FakeLive(static=0.1))
    assert report.verdicts == {eid: VERIFY_DIVERGED}


def test_verify_reads_a_device_parameter_by_name_on_the_arcs_node(
    conn, song, session, linked_return,
):
    chain = M.create_device_chain(conn, parent_return_id=linked_return)
    device = M.create_device(
        conn, chain_id=chain, position=1, kind="Reverb", display_name="Reverb",
    )
    M.link_db_to_ableton(
        conn, session_id=session, db_kind="device", db_id=device,
        ableton_index=1,
    )
    eid = M.create_envelope(
        conn, song_id=song, target_kind="device_parameter",
        target_device_id=device, parameter_path="Decay Time",
    )
    _two_point_ramp(conn, eid)
    _, planned = _batch_arcs(_plan(conn, song, session))

    tracking = _FakeLive(lanes={"param Decay Time": _curve_lane(planned[0])})
    report, _ = _verify(planned, [_recorded(eid)], tracking)
    assert report.verdicts == {eid: VERIFY_VERIFIED}
    reads = [c for c in tracking.calls if c[1] == "get_parameters"]
    assert reads and all(
        c[2] == {"node": planned[0]["node"], "detail": "summary"} for c in reads
    )

    flat = _FakeLive(lanes={"param Decay Time": lambda b: 0.05})
    report, _ = _verify(planned, [_recorded(eid)], flat)
    assert report.verdicts == {eid: VERIFY_DIVERGED}


def test_verify_a_parameter_missing_from_the_device_is_unverifiable(
    conn, song, session, linked_return,
):
    """The raise sites feeding `unverifiable`: a device that no longer carries
    the arc's parameter, and a track with no send to the arc's return. Neither
    is a divergence — nothing was read — and neither may pass as verified."""
    chain = M.create_device_chain(conn, parent_return_id=linked_return)
    device = M.create_device(
        conn, chain_id=chain, position=1, kind="Reverb", display_name="Reverb",
    )
    M.link_db_to_ableton(
        conn, session_id=session, db_kind="device", db_id=device,
        ableton_index=1,
    )
    eid = M.create_envelope(
        conn, song_id=song, target_kind="device_parameter",
        target_device_id=device, parameter_path="Decay Time",
    )
    _two_point_ramp(conn, eid)
    _, planned = _batch_arcs(_plan(conn, song, session))
    live = _FakeLive(lanes={"param Pre Delay": lambda b: 0.3})  # no Decay Time
    report, _ = _verify(planned, [_recorded(eid)], live)
    assert report.verdicts == {eid: VERIFY_UNVERIFIABLE}


def test_verify_a_missing_send_slot_is_unverifiable(
    conn, song, session, linked_group, linked_return,
):
    eid = M.create_envelope(
        conn, song_id=song, target_kind="send_level",
        target_track_id=linked_group, target_send_return_id=linked_return,
    )
    _two_point_ramp(conn, eid)
    _, planned = _batch_arcs(_plan(conn, song, session))
    planned[0]["return_index"] = 9     # a return the track has no send to
    report, _ = _verify(planned, [_recorded(eid)], _FakeLive())
    assert report.verdicts == {eid: VERIFY_UNVERIFIABLE}


# --- the executor and CLI plumbing ------------------------------------------


class _Resp:
    def __init__(self, ok, result=None, error=None):
        self.ok, self.result, self.error, self.hint = ok, result, error, None


def _execute_send_fn(live, master_arc_id):
    """Adapt a `_FakeLive` to execute_push's `send_fn(Request)` contract, with
    a perform_batch that reports the master arc recorded."""
    log: list[str] = []

    def send(req, **_kwargs):
        log.append(req.action)
        if req.tool == "ableton_automation" and req.action == "perform_batch":
            return _Resp(True, {
                "arcs": [_recorded(a["arc_id"]) for a in req.params["arcs"]],
                "arc_count": len(req.params["arcs"]),
                "record_tempo": 120.0,
            })
        try:
            return _Resp(True, live(req.tool, req.action, req.params))
        except PerformVerifyRefused as exc:
            return _Resp(False, error=str(exc))

    send.log = log
    return send


def test_execute_with_verify_perform_marks_a_diverged_arc_incomplete(
    conn, song, session, master_arc, tmp_path,
):
    from hallucinote.sync import push_execute

    send = _execute_send_fn(_FakeLive(static=0.85), master_arc)
    result = push_execute.execute_push(
        conn=conn, song_id=song, session_id=session, state_dir=tmp_path,
        send_fn=send, only="performed_automation", verify_perform=True,
    )

    assert result.outcome == "incomplete"
    phase = next(p for p in result.phases if p.name == "performed_automation")
    assert phase.status == "incomplete"
    assert any(master_arc in r and "DIVERGED" in r for r in phase.blocked_reasons)
    # The cost was stated, and the verification's own tally reached the report.
    assert any("up to 1 arc(s)" in w for w in result.warnings)
    assert any("1 diverged" in w for w in result.warnings)
    assert Q.get_performed_automation(conn, master_arc, session) is None


def test_execute_without_the_flag_never_seeks(
    conn, song, session, master_arc, tmp_path,
):
    """Default off: no read-back, no transport held, the perform stands."""
    from hallucinote.sync import push_execute

    send = _execute_send_fn(_FakeLive(static=0.85), master_arc)
    result = push_execute.execute_push(
        conn=conn, song_id=song, session_id=session, state_dir=tmp_path,
        send_fn=send, only="performed_automation",
    )

    assert "seek" not in send.log and "info" not in send.log
    assert result.outcome == "ok"
    assert Q.get_performed_automation(conn, master_arc, session) is not None


def test_cli_execute_forwards_verify_perform(
    conn, song, session, tmp_path, monkeypatch,
):
    from hallucinote.sync import push_cli, push_execute

    seen: dict = {}

    def fake_execute(**kwargs):
        seen.update(kwargs)
        return push_execute.ExecuteResult(
            outcome="ok", exit_code=0, phase_halted=None,
        )

    monkeypatch.setattr(push_execute, "execute_push", fake_execute)
    db_path = tmp_path / "perform.db"
    base = ["execute", session, "--db", str(db_path), "--no-coherence-check"]

    assert push_cli.main([*base, "--verify-perform"]) == 0
    assert seen["verify_perform"] is True
    seen.clear()
    assert push_cli.main(base) == 0
    assert seen["verify_perform"] is False
