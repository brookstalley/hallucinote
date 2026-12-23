"""Tests for capture.replay_capture and compile_snapshot."""
from __future__ import annotations

import json

import pytest

from hallucinote import kit_library as KL
from hallucinote.capture import (
    SNAPSHOT_SCHEMA_VERSION,
    assemble_snapshot_via_probes,
    capture_plan,
    compile_snapshot,
    inject_browser_paths,
    migrate_snapshot,
    preserve_browser_paths,
    replay_capture,
    snapshot_needs_migration,
)
from hallucinote.db import events as E, init_db, mutations as M, queries as Q
from hallucinote.kits import load_kit
from hallucinote.return_naming import strip_return_slot_prefix

# Several fixtures in this module deliberately use Live's `<letter>-` prefixed
# return names (e.g. `"A-Reverb"`) — they simulate captured Live state, where
# the prefix is part of Live's wire shape. `replay_capture` strips on the way
# in (W4-C convention) and emits a UserWarning. The dedicated warn test
# (`test_replay_warns_when_stripping_slot_prefix`) uses `pytest.warns(...)`
# which overrides this filter for its scope; everywhere else the warn is
# strip-path-working-correctly noise, not a fixture defect.
pytestmark = [
    pytest.mark.filterwarnings(
        r"ignore:.*stripped Live's <letter>- slot prefix.*:UserWarning"
    ),
    # SNP-8R4K chunk 2: many fixtures here are unstamped pre-SNP-8R4K snapshots,
    # so `replay_capture` emits the one-time migration-trigger warning for them.
    # That's working-as-intended noise everywhere except the dedicated warn
    # tests, which use `pytest.warns(...)` (it overrides this filter in scope).
    pytest.mark.filterwarnings(
        r"ignore:.*snapshot predates SNP-8R4K.*:UserWarning"
    ),
]


@pytest.fixture(autouse=True)
def _kit_library_in_tmp(monkeypatch, tmp_path_factory):
    """A safety net, not a precondition: the assembler writes no kit library
    (kits are recorded where a capture is ACCEPTED), and
    test_a_capture_alone_never_touches_the_kit_library guards that. But if it
    ever regresses, every capture test here would write the developer's real
    ~/.hallucinote/kits before the guard reported, so this module points the
    default at a temp file."""
    cache = tmp_path_factory.mktemp("kit-library") / "cache.json"
    monkeypatch.setattr(KL, "cache_path", lambda: cache)


# ---------- W4-C: strip_return_slot_prefix ----------


@pytest.mark.parametrize("inp,expected", [
    ("A-Reverb", "Reverb"),
    ("B-Delay", "Delay"),
    ("Z-Bus", "Bus"),
    # idempotent: already-stripped name passes through
    ("Reverb", "Reverb"),
    # only strips ONCE: "A-B-Comp" -> "B-Comp", not "Comp"
    ("A-B-Comp", "B-Comp"),
    # multi-letter first segment is NOT a slot prefix; pass through
    ("Bus-A", "Bus-A"),
    ("Ghost-Reverb", "Ghost-Reverb"),
    # lowercase first letter is NOT a slot prefix; pass through
    ("a-mine", "a-mine"),
    # empty / None pass through
    ("", ""),
    (None, None),
])
def test_strip_return_slot_prefix(inp, expected):
    assert strip_return_slot_prefix(inp) == expected


@pytest.fixture
def conn(tmp_path):
    c = init_db(tmp_path / "cap.db")
    yield c
    c.close()


def test_replay_warns_when_stripping_slot_prefix(conn):
    """Wave 0 paper-cut: silent strips were a hand-authoring trap. Now warns."""
    snapshot = {
        "song": {"master": {"volume": 0.85, "panning": 0.0}},
        "returns": [
            {"index": 1, "name": "A-Reverb", "volume": 0.8, "panning": 0.0},
            {"index": 2, "name": "B-Delay", "volume": 0.7, "panning": 0.0},
        ],
        "tracks": [],
    }
    with pytest.warns(UserWarning, match=r"stripped Live's <letter>- slot prefix"):
        replay_capture(conn, snapshot, song_name="stripwarn")
    # Both originals appear in the message so the author sees what got changed.
    with pytest.warns(UserWarning, match=r"'A-Reverb'.*'Reverb'"):
        replay_capture(conn, snapshot, song_name="stripwarn2")
    with pytest.warns(UserWarning, match=r"'B-Delay'.*'Delay'"):
        replay_capture(conn, snapshot, song_name="stripwarn3")


def test_replay_does_not_warn_when_no_strip_needed(conn, recwarn):
    """No prefixed returns -> no warning."""
    snapshot = {
        "song": {"master": {"volume": 0.85, "panning": 0.0}},
        "returns": [
            {"index": 1, "name": "Reverb", "volume": 0.8, "panning": 0.0},
            {"index": 2, "name": "Bus-A", "volume": 0.7, "panning": 0.0},  # not stripped
        ],
        "tracks": [],
    }
    replay_capture(conn, snapshot, song_name="nostrip")
    strip_warnings = [
        w for w in recwarn.list
        if issubclass(w.category, UserWarning)
        and "slot prefix" in str(w.message)
    ]
    assert strip_warnings == []


def _sample_snapshot() -> dict:
    return {
        "song": {
            "tempo": 132.0,
            "signature": "4/4",
            "master": {"volume": 0.85, "panning": 0.0},
        },
        "returns": [
            {"index": 1, "name": "A-Reverb", "volume": 0.85, "panning": 0.0},
            {"index": 2, "name": "B-Delay", "volume": 0.85, "panning": 0.0},
        ],
        "tracks": [
            {
                "index": 5, "name": "01 Drums", "type": "midi",
                "volume": 0.6249, "panning": 0.0,
                "sends": {"A-Reverb": 0.0, "B-Delay": 0.1},
            },
            {
                "index": 9, "name": "05 Chorus Pluck", "type": "midi",
                "volume": 0.8149, "panning": 0.25,
                "sends": {"A-Reverb": 0.0, "B-Delay": 0.0},
            },
        ],
    }


def test_replay_creates_song_master_returns_tracks_sends(conn):
    sid = replay_capture(conn, _sample_snapshot(), song_name="t", song_key="Dm")
    song = Q.get_song_by_name(conn, "t")
    assert song["id"] == sid
    assert song["key"] == "Dm"

    tracks = Q.get_tracks_for_song(conn, sid)
    # 2 captured tracks + 1 master row
    assert len(tracks) == 3
    by_name = {t["name"]: t for t in tracks}
    assert by_name["Master"]["kind"] == "master"
    assert by_name["Master"]["volume"] == pytest.approx(0.85)
    assert by_name["Master"]["track_index"] == 0
    assert by_name["01 Drums"]["kind"] == "midi"
    assert by_name["01 Drums"]["volume"] == pytest.approx(0.6249)
    assert by_name["05 Chorus Pluck"]["pan"] == pytest.approx(0.25)

    returns = Q.get_returns_for_song(conn, sid)
    # W4-C: Live's `<letter>-` slot prefix is stripped on capture so the DB
    # stores SUFFIX-only return names. Push re-emits the suffix and Live
    # auto-prefixes back. The snapshot still carries Live's prefixed shape.
    assert [r["name"] for r in returns] == ["Reverb", "Delay"]
    assert returns[0]["position"] == 1

    sends = Q.get_sends_for_song(conn, sid)
    # Drums sends to A and B; Pluck sends to A and B → 4 send rows.
    # Send-side lookup also strips the prefix when matching the snapshot's
    # send map (keyed by Live's prefixed names) against return_ids_by_name.
    assert len(sends) == 4
    drums_to_delay = next(
        s for s in sends if s["from_track_name"] == "01 Drums"
        and s["return_name"] == "Delay"
    )
    assert drums_to_delay["level"] == pytest.approx(0.1)


def test_replay_strips_render_analyzer_suffix_from_returns(conn):
    """SYN-RENDER-RELINK: a snapshot taken after a render carries returns named
    `<letter>-<name> | HallucinoteAnalyzer`. Replay must store the canonical DB
    name (suffix stripped) and still bind sends keyed by the dirty name."""
    snap = {
        "song": {"tempo": 120.0, "signature": "4/4",
                 "master": {"volume": 0.85, "panning": 0.0}},
        "returns": [
            {"index": 1, "name": "A-Reverb | HallucinoteAnalyzer",
             "volume": 0.85, "panning": 0.0},
        ],
        "tracks": [
            {"index": 5, "name": "01 Drums", "type": "midi",
             "volume": 0.7, "panning": 0.0,
             "sends": {"A-Reverb | HallucinoteAnalyzer": 0.3}},
        ],
    }
    sid = replay_capture(conn, snap, song_name="t", song_key="Dm")
    returns = Q.get_returns_for_song(conn, sid)
    assert [r["name"] for r in returns] == ["Reverb"]  # suffix stripped
    sends = Q.get_sends_for_song(conn, sid)
    assert len(sends) == 1
    assert sends[0]["return_name"] == "Reverb"
    assert sends[0]["level"] == pytest.approx(0.3)


def test_replay_is_idempotent_on_duplicate_song(conn):
    """W12-A: replay_capture is now idempotent — running it twice over the
    same snapshot is a no-op for unchanged state. Prior contract (raise)
    pre-dated mutator idempotency."""
    snap = _sample_snapshot()
    sid1 = replay_capture(conn, snap, song_name="t")
    sid2 = replay_capture(conn, snap, song_name="t")
    assert sid1 == sid2
    # Same name resolves to same song; mutators recognize the existing rows
    # and either no-op or update (depending on whether snapshot content
    # differs from DB).


def test_replay_rejects_unknown_track_type(conn):
    snap = {"song": {}, "returns": [], "tracks": [
        {"index": 1, "name": "x", "type": "phantom"},
    ]}
    with pytest.raises(ValueError, match="not in"):
        replay_capture(conn, snap, song_name="t")


def test_replay_rejects_unknown_return_in_send(conn):
    snap = {
        "song": {}, "returns": [],
        "tracks": [{
            "index": 1, "name": "x", "type": "midi",
            "sends": {"Ghost-Reverb": 0.4},
        }],
    }
    with pytest.raises(ValueError, match="not defined in snapshot"):
        replay_capture(conn, snap, song_name="t")


def test_replay_volume_out_of_range_rejected(conn):
    snap = {"song": {}, "returns": [], "tracks": [
        {"index": 1, "name": "x", "type": "midi", "volume": 1.5},
    ]}
    with pytest.raises(ValueError, match="out of range"):
        replay_capture(conn, snap, song_name="t")


def test_replay_skips_missing_fields_gracefully(conn):
    # Minimal snapshot with no master / no mixer fields — should still succeed.
    snap = {"song": {}, "returns": [], "tracks": [
        {"index": 1, "name": "bare", "type": "midi"},
    ]}
    sid = replay_capture(conn, snap, song_name="t")
    tracks = Q.get_tracks_for_song(conn, sid)
    assert len(tracks) == 1
    assert tracks[0]["volume"] is None
    assert tracks[0]["pan"] is None


def test_replay_actor_is_threaded_through_events(conn):
    sid = replay_capture(
        conn, _sample_snapshot(), song_name="t", actor="sync", reason="capture replay"
    )
    actors = {
        row["actor"]
        for row in conn.execute(
            "SELECT DISTINCT actor FROM events WHERE song_id=?", (sid,)
        ).fetchall()
    }
    # All non-system events from this replay carry actor='sync'
    assert actors == {"sync"}


# Song-specific snapshot tests (falling-walking) live at
# `songs/falling-walking/tests/test_capture_replay.py`. This file holds only
# platform-level replay tests that use synthetic snapshots.


# ---------- chunk 4a: device replay ----------


def _snapshot_with_devices() -> dict:
    return {
        "song": {"master": {"volume": 0.85, "panning": 0.0}},
        "returns": [
            {
                "index": 1, "name": "A-Reverb", "volume": 0.85, "panning": 0.0,
                "devices": [{"index": 1, "name": "Reverb", "class": "Reverb"}],
            },
        ],
        "tracks": [
            {
                "index": 5, "name": "01 Drums", "type": "midi",
                "volume": 0.6, "panning": 0.0,
                "sends": {"A-Reverb": 0.0},
                "devices": [
                    {
                        "index": 1, "name": "Late Nite Kit",
                        "class": "Drum Rack",
                        "guess_uri": "query:Drums#FileId_5418",
                        "params_dialed": {
                            "Filter": {"value": "1", "normalized": 0.01},
                            "Filter Type": {"value": "Lowpass"},
                        },
                    },
                    {"index": 2, "name": "EQ Eight", "class": "EQ Eight"},
                ],
            },
        ],
    }


def test_replay_creates_top_level_chain_per_parent(conn):
    replay_capture(conn, _snapshot_with_devices(), song_name="t")
    # 1 track chain + 1 return chain = 2 chains.
    chains = conn.execute("SELECT * FROM device_chains").fetchall()
    assert len(chains) == 2
    # All top-level chains are position=0.
    assert {c["position"] for c in chains} == {0}


def test_replay_creates_devices_with_kind_and_display_name(conn):
    sid = replay_capture(conn, _snapshot_with_devices(), song_name="t")
    drums = next(
        t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "01 Drums"
    )
    devices = Q.get_devices_for_track(conn, drums["id"])
    assert [d["display_name"] for d in devices] == ["Late Nite Kit", "EQ Eight"]
    assert [d["kind"] for d in devices] == ["Drum Rack", "EQ Eight"]
    assert devices[0]["preset_uri"] == "query:Drums#FileId_5418"
    assert devices[1]["preset_uri"] is None


def test_replay_creates_dialed_params(conn):
    sid = replay_capture(conn, _snapshot_with_devices(), song_name="t")
    drums = next(
        t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "01 Drums"
    )
    late_nite = Q.get_devices_for_track(conn, drums["id"])[0]
    params = {p["name"]: p for p in Q.get_device_parameters(conn, late_nite["id"])}
    assert params["Filter"]["value_display"] == "1"
    assert params["Filter"]["value_normalized"] == pytest.approx(0.01)
    # Discrete-enum param carries display only.
    assert params["Filter Type"]["value_display"] == "Lowpass"
    assert params["Filter Type"]["value_normalized"] is None


# ---------- SYN-2D9K: device_parameters orphan reconcile on re-replay ----------


def _snapshot_one_device(params_dialed, *, kind="Operator",
                         class_name="Operator", include_dialed_key=True) -> dict:
    """A minimal snapshot with a single instrument on one track. `params_dialed`
    is included unless `include_dialed_key=False` (to exercise the absent-key,
    'no opinion' branch of the reconcile)."""
    dev = {"index": 1, "name": "Lead", "class": kind, "class_name": class_name}
    if include_dialed_key:
        dev["params_dialed"] = params_dialed
    return {
        "song": {"master": {"volume": 0.85, "panning": 0.0}},
        "returns": [],
        "tracks": [{
            "index": 5, "name": "Lead Trk", "type": "midi",
            "volume": 0.6, "panning": 0.0,
            "devices": [dev],
        }],
    }


def _lead_device(conn, song_id):
    trk = next(t for t in Q.get_tracks_for_song(conn, song_id)
               if t["name"] == "Lead Trk")
    return Q.get_devices_for_track(conn, trk["id"])[0]


def _lead_param_names(conn, song_id) -> set:
    dev = _lead_device(conn, song_id)
    return {p["name"] for p in Q.get_device_parameters(conn, dev["id"])}


def test_re_replay_prunes_params_dropped_from_snapshot(conn):
    """SYN-2D9K: a param removed from a device's params_dialed on re-replay is
    pruned from the DB — the snapshot's dialed set is authoritative."""
    snap1 = _snapshot_one_device({
        "A": {"value": "1", "normalized": 0.1},
        "B": {"value": "2", "normalized": 0.2},
        "C": {"value": "3", "normalized": 0.3},
    })
    song_id = replay_capture(conn, snap1, song_name="syn")
    assert _lead_param_names(conn, song_id) == {"A", "B", "C"}

    snap2 = _snapshot_one_device({"A": {"value": "1", "normalized": 0.1}})
    replay_capture(conn, snap2, song_name="syn")
    assert _lead_param_names(conn, song_id) == {"A"}


def test_device_class_swap_prunes_prior_class_params(conn):
    """The exact SYN-2D9K bug: a track's instrument swapped Operator->Analog
    between captures. create_device UPDATEs the row in place (the device_id is
    REUSED), so without the reconcile the Operator params linger forever (alien:
    116 valid Analog + 92 stale Operator -> 92 set_parameter HALTs). Assert the
    device_id is unchanged (in-place update — the bug's premise) AND the prior
    class's params are gone."""
    operator = _snapshot_one_device(
        {"A Coarse": {"value": "0.5", "normalized": 0.5},
         "Algorithm": {"value": "1", "normalized": 0.0}},
        kind="Operator", class_name="Operator",
    )
    song_id = replay_capture(conn, operator, song_name="syn")
    dev_before = _lead_device(conn, song_id)
    assert {p["name"] for p in Q.get_device_parameters(conn, dev_before["id"])} \
        == {"A Coarse", "Algorithm"}

    analog = _snapshot_one_device(
        {"OSC1 Shape": {"value": "Saw"},
         "Volume": {"value": "0", "normalized": 0.7}},
        kind="Analog", class_name="Analog",
    )
    replay_capture(conn, analog, song_name="syn")
    dev_after = _lead_device(conn, song_id)

    assert dev_after["id"] == dev_before["id"]   # in-place update, reused row
    assert dev_after["kind"] == "Analog"
    names = {p["name"] for p in Q.get_device_parameters(conn, dev_after["id"])}
    assert names == {"OSC1 Shape", "Volume"}     # no Operator orphans survive
    assert "A Coarse" not in names and "Algorithm" not in names


def test_re_replay_unchanged_params_emits_no_removal(conn):
    """Idempotency: re-replaying an unchanged snapshot prunes nothing and emits
    no DEVICE_PARAMETER_REMOVED event (remove_device_parameter no-ops on a row
    that isn't there)."""
    snap = _snapshot_one_device({"A": {"value": "1", "normalized": 0.1},
                                 "B": {"value": "2", "normalized": 0.2}})
    song_id = replay_capture(conn, snap, song_name="syn")

    def removed_count():
        return conn.execute(
            "SELECT COUNT(*) AS n FROM events WHERE kind = ?",
            (E.DEVICE_PARAMETER_REMOVED,),
        ).fetchone()["n"]

    assert removed_count() == 0
    replay_capture(conn, snap, song_name="syn")
    assert _lead_param_names(conn, song_id) == {"A", "B"}
    assert removed_count() == 0


def test_absent_params_dialed_key_preserves_db_params(conn):
    """Tri-state, mirroring the sidechain-source rule: a device entry that OMITS
    `params_dialed` is 'no opinion' — existing DB params are preserved. A
    PRESENT-but-empty `params_dialed` is the explicit 'no dialed params' and
    clears them. (Capture always emits the key; the absent branch protects a
    hand-authored partial snapshot.)"""
    snap1 = _snapshot_one_device({"A": {"value": "1", "normalized": 0.1},
                                  "B": {"value": "2", "normalized": 0.2}})
    song_id = replay_capture(conn, snap1, song_name="syn")
    assert _lead_param_names(conn, song_id) == {"A", "B"}

    # Key omitted -> preserve.
    replay_capture(conn, _snapshot_one_device({}, include_dialed_key=False),
                   song_name="syn")
    assert _lead_param_names(conn, song_id) == {"A", "B"}

    # Present-but-empty -> clear all.
    replay_capture(conn, _snapshot_one_device({}, include_dialed_key=True),
                   song_name="syn")
    assert _lead_param_names(conn, song_id) == set()


def test_replay_reads_preset_query_from_snapshot(conn):
    """Sweep B: a snapshot device with `preset_query` should land in the DB
    with the query JSON-serialized into the devices.preset_query column. The
    push planner reads it back to thread into ableton_device(load,
    preset_query=...) on the consumer's machine."""
    snap = {
        "song": {}, "returns": [],
        "tracks": [{
            "index": 1, "name": "Drums", "type": "midi",
            "devices": [{
                "index": 1, "name": "Some 909 Kit", "class": "Drum Rack",
                "preset_query": {
                    "root": "drums",
                    "pattern": "909",
                    "mode": "substring",
                },
            }],
        }],
    }
    sid = replay_capture(conn, snap, song_name="t")
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "Drums")
    devices = Q.get_devices_for_track(conn, track["id"])
    assert devices[0]["preset_uri"] is None
    stored = devices[0]["preset_query"]
    assert stored is not None
    parsed = json.loads(stored)
    assert parsed == {"root": "drums", "pattern": "909", "mode": "substring"}


def test_replay_reads_audio_file_from_snapshot(conn):
    """SMP-7K2D: a snapshot device with `audio_file` (a sample-instrument)
    lands in `devices.audio_file`, so a sampler's assigned sample round-trips
    as song source-of-truth. Non-sampler devices omit the key → NULL column."""
    snap = {
        "song": {}, "returns": [],
        "tracks": [{
            "index": 1, "name": "Buried We", "type": "midi",
            "devices": [
                {
                    "index": 1, "name": "we-all", "class": "Simpler",
                    "audio_file": "assets/we-all.wav",
                },
                {"index": 2, "name": "EQ Eight", "class": "EQ Eight"},
            ],
        }],
    }
    sid = replay_capture(conn, snap, song_name="t")
    track = next(
        t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "Buried We"
    )
    devices = Q.get_devices_for_track(conn, track["id"])
    assert devices[0]["audio_file"] == "assets/we-all.wav"
    # Non-sampler device omits the key → column stays NULL.
    assert devices[1]["audio_file"] is None


def test_replay_reads_browser_path_from_snapshot(conn):
    """E3 (W13-A v1.0): a snapshot device with `browser_path` lands in
    `devices.browser_path_json` so the push planner can thread it back
    into `ableton_device(action='load', browser_path=[...])` as the
    fallback identity for cross-machine FileId mismatches. Pre-E3
    snapshots without the key still load — column stays NULL."""
    snap = {
        "song": {}, "returns": [],
        "tracks": [{
            "index": 1, "name": "Bass", "type": "midi",
            "devices": [{
                "index": 1, "name": "FatBass", "class": "Massive X",
                "guess_uri": "query:Plugin#FileId_AUTHOR",
                "browser_path": [
                    "plug-ins", "Native Instruments", "Massive X", "FatBass",
                ],
            }],
        }],
    }
    sid = replay_capture(conn, snap, song_name="t")
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "Bass")
    devices = Q.get_devices_for_track(conn, track["id"])
    assert devices[0]["preset_uri"] == "query:Plugin#FileId_AUTHOR"
    stored = devices[0]["browser_path_json"]
    assert stored is not None
    assert json.loads(stored) == [
        "plug-ins", "Native Instruments", "Massive X", "FatBass",
    ]


def test_replay_omits_browser_path_when_snapshot_lacks_key(conn):
    """Pre-E3 snapshots load cleanly with browser_path_json NULL — the
    column is opt-in and absence is the dominant case until snapshots
    recapture against the post-E3 load handler."""
    snap = {
        "song": {}, "returns": [],
        "tracks": [{
            "index": 1, "name": "Synth", "type": "midi",
            "devices": [{"index": 1, "name": "Op", "class": "Operator"}],
        }],
    }
    sid = replay_capture(conn, snap, song_name="t")
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "Synth")
    devices = Q.get_devices_for_track(conn, track["id"])
    assert devices[0]["browser_path_json"] is None


def test_replay_handles_track_with_no_devices(conn):
    """The 4 placeholder tracks in falling-walking carry no `devices` field."""
    snap = {
        "song": {}, "returns": [],
        "tracks": [{"index": 1, "name": "empty", "type": "midi"}],
    }
    sid = replay_capture(conn, snap, song_name="t")
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "empty")
    assert Q.get_device_chains_for_track(conn, track["id"]) == []


def test_replay_rejects_device_missing_class(conn):
    snap = {
        "song": {}, "returns": [],
        "tracks": [{
            "index": 1, "name": "t", "type": "midi",
            "devices": [{"index": 1, "name": "X"}],  # no class
        }],
    }
    with pytest.raises(ValueError, match="missing required keys"):
        replay_capture(conn, snap, song_name="t")


def test_replay_handles_explicit_null_normalized(conn):
    """A future snapshot could ship `"normalized": null` explicitly (rather
    than omitting the key) — that must still produce a NULL value_normalized
    rather than raising on `float(None)`."""
    snap = {
        "song": {}, "returns": [],
        "tracks": [{
            "index": 1, "name": "t", "type": "midi",
            "devices": [{
                "index": 1, "name": "X", "class": "Operator",
                "params_dialed": {
                    "Filter Type": {"value": "Lowpass", "normalized": None},
                },
            }],
        }],
    }
    sid = replay_capture(conn, snap, song_name="t")
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "t")
    device = Q.get_devices_for_track(conn, track["id"])[0]
    params = Q.get_device_parameters(conn, device["id"])
    assert params[0]["value_normalized"] is None


def test_replay_rejects_param_bad_shape(conn):
    snap = {
        "song": {}, "returns": [],
        "tracks": [{
            "index": 1, "name": "t", "type": "midi",
            "devices": [{
                "index": 1, "name": "X", "class": "EQ Eight",
                "params_dialed": {"Freq": "not-a-dict"},  # should be {value, normalized?}
            }],
        }],
    }
    with pytest.raises(ValueError, match="expected dict with a 'value'"):
        replay_capture(conn, snap, song_name="t")


def test_replay_display_string_continuous_param_passes_through(conn, recwarn):
    """BUG4: a hand-authored continuous param as a DISPLAY STRING (no `normalized`)
    stores as value_display and is pushed via the display path (the live setter
    inverts the curve at push time) — no hand-inversion, and no bare-float warning."""
    snap = {
        "song": {}, "returns": [],
        "tracks": [{
            "index": 1, "name": "t", "type": "midi",
            "devices": [{
                "index": 1, "name": "EQ Eight", "class": "EQ Eight",
                "params_dialed": {"1 Frequency A": {"value": "180 Hz"}},
            }],
        }],
    }
    sid = replay_capture(conn, snap, song_name="t")
    assert not [w for w in recwarn if "bare numeric" in str(w.message)]
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "t")
    param = Q.get_device_parameters(conn, Q.get_devices_for_track(conn, track["id"])[0]["id"])[0]
    assert param["value_display"] == "180 Hz"
    assert param["value_normalized"] is None


def test_replay_bare_float_param_no_normalized_warns(conn):
    """BUG4 trap: a bare numeric value with no `normalized` is the authoring
    mistake (stored as the display string, mis-dialed at push) — replay warns and
    points at the two correct forms (explicit `normalized`, or a display string)."""
    snap = {
        "song": {}, "returns": [],
        "tracks": [{
            "index": 1, "name": "t", "type": "midi",
            "devices": [{
                "index": 1, "name": "EQ Eight", "class": "EQ Eight",
                "params_dialed": {"1 Frequency A": {"value": 0.71}},
            }],
        }],
    }
    with pytest.warns(UserWarning, match="bare numeric"):
        sid = replay_capture(conn, snap, song_name="t")
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "t")
    param = Q.get_device_parameters(conn, Q.get_devices_for_track(conn, track["id"])[0]["id"])[0]
    assert param["value_display"] == "0.71"
    assert param["value_normalized"] is None


def test_replay_value_raw_param_stores_raw_with_display_hint(conn, recwarn):
    """DEV-4P7R: a params_dialed entry authored on the raw channel
    ({value: hint, value_raw: 8.0}) stores value_raw + the display as a hint,
    value_normalized NULL — and does NOT trip the bare-numeric warning."""
    snap = {
        "song": {}, "returns": [],
        "tracks": [{
            "index": 1, "name": "t", "type": "midi",
            "devices": [{
                "index": 1, "name": "WT", "class": "Wavetable",
                "params_dialed": {
                    "LFO 1 S. Rate": {"value": "1/2", "value_raw": 8.0},
                },
            }],
        }],
    }
    sid = replay_capture(conn, snap, song_name="t")
    assert not [w for w in recwarn if "bare numeric" in str(w.message)]
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "t")
    param = Q.get_device_parameters(
        conn, Q.get_devices_for_track(conn, track["id"])[0]["id"])[0]
    assert param["value_raw"] == pytest.approx(8.0)
    assert param["value_normalized"] is None
    assert param["value_display"] == "1/2"


def test_replay_value_raw_only_no_value_key(conn):
    """A raw-only entry ({value_raw: 8.0}, no `value`) is accepted — `value`
    becomes an empty display string; push then rides the raw channel."""
    snap = {
        "song": {}, "returns": [],
        "tracks": [{
            "index": 1, "name": "t", "type": "midi",
            "devices": [{
                "index": 1, "name": "WT", "class": "Wavetable",
                "params_dialed": {"LFO 1 S. Rate": {"value_raw": 8.0}},
            }],
        }],
    }
    sid = replay_capture(conn, snap, song_name="t")
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "t")
    param = Q.get_device_parameters(
        conn, Q.get_devices_for_track(conn, track["id"])[0]["id"])[0]
    assert param["value_raw"] == pytest.approx(8.0)
    assert param["value_display"] == ""
    assert param["value_normalized"] is None


# ---------- W7-B: nested rack chains ----------


def _snapshot_with_nested_rack(*, chains: list[dict]) -> dict:
    """Build a single-track snapshot whose track carries one Drum Rack with
    the given nested chains. Each chain is dict-shaped per W6-I/J.
    """
    return {
        "song": {},
        "returns": [],
        "tracks": [{
            "index": 1, "name": "Drums", "type": "midi",
            "devices": [{
                "index": 1, "name": "Drum Rack",
                "class": "Drum Rack",
                "chains": chains,
            }],
        }],
    }


def test_replay_creates_nested_chain_and_device(conn):
    snap = _snapshot_with_nested_rack(chains=[
        {"chain_index": 1, "name": "Kick", "devices": [
            {"index": 1, "name": "Operator", "class": "Operator"},
        ]},
    ])
    sid = replay_capture(conn, snap, song_name="t")
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "Drums")
    top_devs = Q.get_devices_for_track(conn, track["id"])
    assert len(top_devs) == 1
    rack = top_devs[0]
    nested_chains = Q.get_device_chains_for_rack_device(conn, rack["id"])
    assert len(nested_chains) == 1
    assert nested_chains[0]["position"] == 1
    nested_devs = Q.get_devices_for_chain(conn, nested_chains[0]["id"])
    assert [(d["position"], d["kind"], d["display_name"]) for d in nested_devs] == [
        (1, "Operator", "Operator"),
    ]


def test_replay_creates_multiple_nested_chains_ordered_by_chain_index(conn):
    snap = _snapshot_with_nested_rack(chains=[
        {"chain_index": 1, "name": "Kick", "devices": [
            {"index": 1, "name": "Operator", "class": "Operator"},
        ]},
        {"chain_index": 2, "name": "Snare", "devices": [
            {"index": 1, "name": "Drum Synth", "class": "DrumSynths"},
            {"index": 2, "name": "Compressor", "class": "Compressor"},
        ]},
    ])
    sid = replay_capture(conn, snap, song_name="t")
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "Drums")
    rack = Q.get_devices_for_track(conn, track["id"])[0]
    chains = Q.get_device_chains_for_rack_device(conn, rack["id"])
    assert [c["position"] for c in chains] == [1, 2]
    # Chain 2 holds two devices in 1-based position order.
    chain_2_devs = Q.get_devices_for_chain(conn, chains[1]["id"])
    assert [(d["position"], d["kind"]) for d in chain_2_devs] == [
        (1, "DrumSynths"), (2, "Compressor"),
    ]


def test_replay_nested_device_with_dialed_params(conn):
    snap = _snapshot_with_nested_rack(chains=[
        {"chain_index": 1, "devices": [{
            "index": 1, "name": "Operator", "class": "Operator",
            "params_dialed": {
                "Volume": {"value": "-6 dB", "normalized": 0.5},
            },
        }]},
    ])
    sid = replay_capture(conn, snap, song_name="t")
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "Drums")
    rack = Q.get_devices_for_track(conn, track["id"])[0]
    nested_chain = Q.get_device_chains_for_rack_device(conn, rack["id"])[0]
    nested_dev = Q.get_devices_for_chain(conn, nested_chain["id"])[0]
    params = Q.get_device_parameters(conn, nested_dev["id"])
    assert len(params) == 1
    assert params[0]["name"] == "Volume"
    assert params[0]["value_display"] == "-6 dB"
    assert params[0]["value_normalized"] == pytest.approx(0.5)


def test_replay_persists_nested_nested_rack(conn):
    """DEEP-RACK-ADDR: a rack inside a rack chain replays to arbitrary depth —
    the old 'one level only' raise is gone. A depth-2 nested device + its dialed
    param land in the DB, and get_device_nesting_path reports the positional
    address push will use (the durability regression, capture side)."""
    snap = _snapshot_with_nested_rack(chains=[
        {"chain_index": 1, "devices": [{
            "index": 1, "name": "Inner Rack", "class": "Instrument Rack",
            "chains": [{"chain_index": 1, "devices": [{
                "index": 1, "name": "Deep Synth", "class": "Operator",
                "params_dialed": {
                    "Volume": {"value": "-6 dB", "normalized": 0.5},
                },
            }]}],
        }]},
    ])
    sid = replay_capture(conn, snap, song_name="t")
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "Drums")
    outer = Q.get_devices_for_track(conn, track["id"])[0]
    assert outer["kind"] == "Drum Rack"
    # depth-1: Inner Rack sits in the outer rack's chain 1.
    inner_chain = Q.get_device_chains_for_rack_device(conn, outer["id"])[0]
    inner = Q.get_devices_for_chain(conn, inner_chain["id"])[0]
    assert inner["display_name"] == "Inner Rack"
    # depth-2: Deep Synth + its dialed param land under the inner rack.
    deep_chain = Q.get_device_chains_for_rack_device(conn, inner["id"])[0]
    deep = Q.get_devices_for_chain(conn, deep_chain["id"])[0]
    assert deep["display_name"] == "Deep Synth"
    params = Q.get_device_parameters(conn, deep["id"])
    assert [(p["name"], p["value_display"]) for p in params] == [("Volume", "-6 dB")]
    # The positional path push addresses it by — depth-2, both steps 1-based.
    assert Q.get_device_nesting_path(conn, deep["id"]) == [
        {"chain_index": 1, "device_position": 1},
        {"chain_index": 1, "device_position": 1},
    ]
    # A top-level device has an empty path.
    assert Q.get_device_nesting_path(conn, outer["id"]) == []
    # The deep device's top-level ancestor (the linked one) is the outer rack;
    # a top-level device is its own ancestor.
    assert Q.get_top_level_device(conn, deep["id"])["id"] == outer["id"]
    assert Q.get_top_level_device(conn, outer["id"])["id"] == outer["id"]


def test_replay_rejects_chains_on_non_rack(conn):
    """A `chains` field on a non-rack-classed device is malformed — surface it
    rather than silently fabricating nested rows under a Compressor."""
    snap = {
        "song": {}, "returns": [],
        "tracks": [{
            "index": 1, "name": "x", "type": "midi",
            "devices": [{
                "index": 1, "name": "Comp", "class": "Compressor",
                "chains": [{"chain_index": 1, "devices": []}],
            }],
        }],
    }
    with pytest.raises(ValueError, match="not a rack"):
        replay_capture(conn, snap, song_name="t")


def test_replay_rejects_missing_chain_index(conn):
    snap = _snapshot_with_nested_rack(chains=[
        {"devices": []},  # no chain_index
    ])
    with pytest.raises(ValueError, match="missing 'chain_index'"):
        replay_capture(conn, snap, song_name="t")


def test_replay_rejects_chain_index_below_one(conn):
    snap = _snapshot_with_nested_rack(chains=[{"chain_index": 0, "devices": []}])
    with pytest.raises(ValueError, match="must be >= 1"):
        replay_capture(conn, snap, song_name="t")


def test_replay_rack_with_no_chains_field_still_works(conn):
    """A `DrumGroupDevice` without a `chains` field on the snapshot is fine —
    it just doesn't get any nested rows. Useful for snapshots from a pre-W7-B
    agent (back-compat) or racks the agent intentionally skipped probing."""
    snap = {
        "song": {}, "returns": [],
        "tracks": [{
            "index": 1, "name": "x", "type": "midi",
            "devices": [{"index": 1, "name": "R", "class": "Drum Rack"}],
        }],
    }
    sid = replay_capture(conn, snap, song_name="t")
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "x")
    rack = Q.get_devices_for_track(conn, track["id"])[0]
    assert Q.get_device_chains_for_rack_device(conn, rack["id"]) == []


def test_replay_rack_with_empty_chains_array_no_rows(conn):
    snap = _snapshot_with_nested_rack(chains=[])
    sid = replay_capture(conn, snap, song_name="t")
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "Drums")
    rack = Q.get_devices_for_track(conn, track["id"])[0]
    assert Q.get_device_chains_for_rack_device(conn, rack["id"]) == []


# ---------- capture_plan / compile_snapshot ----------


def test_capture_plan_lists_expected_probes():
    plan = capture_plan()
    tools = {p["tool"] for p in plan}
    assert tools == {
        "ableton_session(action='info')",
        # The hand path carries the same playhead precondition `capture execute`
        # enforces in code: read the transport, then park it at beat 0. Without it a
        # by-hand capture taken after a render bakes end-of-song envelope values in
        # as dialed baselines, silently and permanently.
        "ableton_session(action='seek', bar=1, beat=0.0)",
        # SNP-4K7M: master device-chain probe (attached as song.master.devices)
        "ableton_device(action='list', target='master')",
        "ableton_return(action='list')",
        "ableton_track(action='info')",
        "ableton_track(action='get_sends')",
        "ableton_device(action='get_parameters')",
        # W7-B: nested rack chain probe (one level only)
        "ableton_device(action='get_device_chains')",
        # M1-C: per-Drum-Rack pad layout probe
        "ableton_device(action='pad_info')",
    }


def test_capture_plan_states_the_playhead_precondition_before_any_probe():
    """A hand capture hits the same silent-baseline defect `capture execute` refuses,
    so the plan must carry the precondition — and carry it first, since a seek listed
    after the parameter walk documents nothing."""
    plan = capture_plan()
    tools = [p["tool"] for p in plan]
    assert tools[0] == "ableton_session(action='info')"
    assert tools[1] == "ableton_session(action='seek', bar=1, beat=0.0)"
    assert "is_playing" in plan[0]["purpose"]
    assert "current_song_time" in plan[0]["purpose"]
    assert "settled_beats" in plan[1]["purpose"]
    # Every probe that reads a parameter value comes after the park.
    walk = next(i for i, t in enumerate(tools)
                if t == "ableton_device(action='get_parameters')")
    assert walk > 1


def test_compile_snapshot_passes_through_inputs():
    snap = compile_snapshot(
        session_info={
            "tempo": 132.0, "signature": "4/4",
            "master": {"volume": 0.85, "panning": 0.0},
        },
        returns=[{"index": 1, "name": "A", "volume": 0.85}],
        tracks=[{"index": 1, "name": "x", "type": "midi", "volume": 0.5}],
    )
    assert snap["song"]["tempo"] == 132.0
    assert snap["song"]["master"]["volume"] == 0.85
    assert snap["returns"][0]["name"] == "A"
    assert snap["tracks"][0]["name"] == "x"


def test_compile_snapshot_preserves_nested_rack_chains():
    """W19-B: the agent assembles each rack device's nested chains via
    `ableton_device(action='get_device_chains')` and attaches them as the
    device's `chains` field. compile_snapshot is pass-through for those —
    lock the round-trip shape here so a future refactor that "normalises"
    nested chains away surfaces as a test failure, not as silent drop on
    push."""
    nested_chains = [
        {
            "chain_index": 1,
            "name": "Kick",
            "devices": [{"position": 1, "class": "Simpler", "name": "Kick.als"}],
        },
        {
            "chain_index": 2,
            "name": "Snare",
            "devices": [{"position": 1, "class": "Simpler", "name": "Snare.als"}],
        },
    ]
    track = {
        "index": 1, "name": "Drums", "type": "midi",
        "volume": 0.7, "panning": 0.0,
        "devices": [{
            "position": 1, "class": "Drum Rack", "name": "Drum Kit",
            "chains": nested_chains,
        }],
    }
    snap = compile_snapshot(
        session_info={"tempo": 120.0, "signature": "4/4",
                      "master": {"volume": 0.85, "panning": 0.0}},
        returns=[],
        tracks=[track],
    )
    assert snap["tracks"][0]["devices"][0]["chains"] == nested_chains


# ---------- M1-C: Drum Rack pad mapping replay ----------


def _snapshot_with_drum_rack(*, drum_pads: list[dict] | None) -> dict:
    """Build a single-track snapshot with one Drum Rack carrying drum_pads."""
    device = {
        "index": 1, "name": "Late Nite Kit",
        "class": "Drum Rack",
    }
    if drum_pads is not None:
        device["drum_pads"] = drum_pads
    return {
        "song": {},
        "returns": [],
        "tracks": [{
            "index": 1, "name": "Drums", "type": "midi",
            "devices": [device],
        }],
    }


def test_replay_persists_drum_pads_into_drum_pad_mappings(conn):
    snap = _snapshot_with_drum_rack(drum_pads=[
        {"chain_name": "Kick Drum", "midi_note": 36},
        {"chain_name": "Snare Top", "midi_note": 38},
        {"chain_name": "Closed Hat", "midi_note": 42},
    ])
    sid = replay_capture(conn, snap, song_name="t")
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "Drums")
    rack = Q.get_devices_for_track(conn, track["id"])[0]
    rows = Q.get_drum_pad_mappings(conn, rack["id"])
    assert [(r["chain_name"], r["midi_note"]) for r in rows] == [
        ("Kick Drum", 36), ("Snare Top", 38), ("Closed Hat", 42),
    ]


def test_replay_accepts_note_alias_for_midi_note(conn):
    """The MCP pad_info handler returns ``{note: int, name: str, chain_name:
    str}`` per pad — the snapshot may carry either ``midi_note`` (canonical
    snapshot field) or ``note`` (raw passthrough from the MCP probe). Both
    are accepted so the agent can wire either shape."""
    snap = _snapshot_with_drum_rack(drum_pads=[
        {"chain_name": "Kick", "note": 36},
        {"chain_name": "Snare", "note": 38},
    ])
    sid = replay_capture(conn, snap, song_name="t")
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "Drums")
    rack = Q.get_devices_for_track(conn, track["id"])[0]
    rows = Q.get_drum_pad_mappings(conn, rack["id"])
    assert [r["midi_note"] for r in rows] == [36, 38]


def test_replay_rejects_drum_pads_on_non_drum_rack(conn):
    """`drum_pads` only makes sense on DrumGroupDevice."""
    snap = {
        "song": {}, "returns": [],
        "tracks": [{
            "index": 1, "name": "Synth", "type": "midi",
            "devices": [{
                "index": 1, "name": "Wavetable", "class": "Wavetable",
                "drum_pads": [{"chain_name": "Pad", "midi_note": 36}],
            }],
        }],
    }
    with pytest.raises(ValueError, match="not 'Drum Rack'"):
        replay_capture(conn, snap, song_name="t")


def test_replay_drum_rack_without_drum_pads_field_still_works(conn):
    """Drum Racks captured by a pre-M1-C agent (no pad_info probe) replay
    cleanly without drum_pads — no error, just no pad mappings persisted."""
    snap = _snapshot_with_drum_rack(drum_pads=None)
    sid = replay_capture(conn, snap, song_name="t")
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "Drums")
    rack = Q.get_devices_for_track(conn, track["id"])[0]
    assert Q.get_drum_pad_mappings(conn, rack["id"]) == []


# ---------- E3: inject_browser_paths / preserve_browser_paths ----------
# Arc 7-tail / E3, snapshot-write side of W13-A v1.0. The READ side
# (`replay_capture` consumes `browser_path`, push planner threads it back)
# shipped in E3; these helpers cover the producer side so the cross-machine
# fallback identity round-trips through capture.


def _snapshot_with_one_track_one_device(class_name: str = "Operator") -> dict:
    """Minimal fixture: one track, one device, no browser_path yet."""
    return {
        "song": {"tempo": 120.0, "signature": "4/4"},
        "returns": [],
        "tracks": [{
            "index": 1, "name": "T1", "type": "midi",
            "devices": [{
                "index": 1, "name": class_name, "class": class_name,
            }],
        }],
    }


def _snapshot_with_one_return_one_device(class_name: str = "Reverb") -> dict:
    return {
        "song": {}, "returns": [{
            "index": 1, "name": "Reverb",
            "devices": [{
                "index": 1, "name": class_name, "class": class_name,
            }],
        }],
        "tracks": [],
    }


def test_inject_browser_paths_attaches_to_track_device():
    """The agent collects `resolved_path` per load, then passes it here so
    the snapshot captures cross-machine fallback identity."""
    snap = _snapshot_with_one_track_one_device()
    inject_browser_paths(snap, [
        {"track_index": 1, "device_index": 1,
         "browser_path": ["instruments", "Operator"]},
    ])
    assert snap["tracks"][0]["devices"][0]["browser_path"] == [
        "instruments", "Operator",
    ]


def test_inject_browser_paths_attaches_to_return_device():
    snap = _snapshot_with_one_return_one_device()
    inject_browser_paths(snap, [
        {"return_index": 1, "device_index": 1,
         "browser_path": ["audio-effects", "Reverb"]},
    ])
    assert snap["returns"][0]["devices"][0]["browser_path"] == [
        "audio-effects", "Reverb",
    ]


def test_inject_browser_paths_empty_loads_is_noop():
    snap = _snapshot_with_one_track_one_device()
    before = json.dumps(snap, sort_keys=True)
    inject_browser_paths(snap, [])
    assert json.dumps(snap, sort_keys=True) == before


def test_inject_browser_paths_multiple_records():
    """One snapshot, two loads on different tracks — both land."""
    snap = {
        "song": {}, "returns": [],
        "tracks": [
            {"index": 1, "name": "T1", "type": "midi",
             "devices": [{"index": 1, "name": "Operator", "class": "Operator"}]},
            {"index": 2, "name": "T2", "type": "midi",
             "devices": [{"index": 1, "name": "Wavetable", "class": "Wavetable"}]},
        ],
    }
    inject_browser_paths(snap, [
        {"track_index": 1, "device_index": 1,
         "browser_path": ["instruments", "Operator"]},
        {"track_index": 2, "device_index": 1,
         "browser_path": ["instruments", "Wavetable"]},
    ])
    assert snap["tracks"][0]["devices"][0]["browser_path"] == [
        "instruments", "Operator",
    ]
    assert snap["tracks"][1]["devices"][0]["browser_path"] == [
        "instruments", "Wavetable",
    ]


def test_inject_browser_paths_overwrites_existing():
    """A second injection of the same slot replaces (most-recent-load wins)."""
    snap = _snapshot_with_one_track_one_device()
    inject_browser_paths(snap, [
        {"track_index": 1, "device_index": 1,
         "browser_path": ["instruments", "Old"]},
    ])
    inject_browser_paths(snap, [
        {"track_index": 1, "device_index": 1,
         "browser_path": ["instruments", "New"]},
    ])
    assert snap["tracks"][0]["devices"][0]["browser_path"] == [
        "instruments", "New",
    ]


@pytest.mark.parametrize("record,match", [
    # missing browser_path
    ({"track_index": 1, "device_index": 1}, "non-empty browser_path"),
    # empty browser_path
    ({"track_index": 1, "device_index": 1, "browser_path": []},
     "non-empty browser_path"),
    # non-string element in browser_path
    ({"track_index": 1, "device_index": 1, "browser_path": ["a", 5]},
     "non-empty browser_path"),
    # missing device_index
    ({"track_index": 1, "browser_path": ["a", "b"]}, "device_index"),
    # device_index < 1
    ({"track_index": 1, "device_index": 0, "browser_path": ["a"]},
     "device_index must be >= 1"),
    # neither track_index nor return_index
    ({"device_index": 1, "browser_path": ["a"]}, "track_index or return_index"),
    # both track_index and return_index
    ({"track_index": 1, "return_index": 1, "device_index": 1,
      "browser_path": ["a"]}, "track_index or return_index"),
])
def test_inject_browser_paths_rejects_malformed_records(record, match):
    snap = _snapshot_with_one_track_one_device()
    with pytest.raises(ValueError, match=match):
        inject_browser_paths(snap, [record])


def test_inject_browser_paths_raises_on_missing_track():
    """Stale agent state: load record points at a track that's not in the
    snapshot. Better to fail loud than silently drop the path."""
    snap = _snapshot_with_one_track_one_device()
    with pytest.raises(ValueError, match="no track with index=99"):
        inject_browser_paths(snap, [
            {"track_index": 99, "device_index": 1,
             "browser_path": ["instruments", "Operator"]},
        ])


def test_inject_browser_paths_raises_on_missing_return():
    snap = _snapshot_with_one_return_one_device()
    with pytest.raises(ValueError, match="no return with index=99"):
        inject_browser_paths(snap, [
            {"return_index": 99, "device_index": 1,
             "browser_path": ["audio-effects", "Reverb"]},
        ])


def test_inject_browser_paths_raises_on_missing_device():
    snap = _snapshot_with_one_track_one_device()
    with pytest.raises(ValueError, match="no device at index=5"):
        inject_browser_paths(snap, [
            {"track_index": 1, "device_index": 5,
             "browser_path": ["instruments", "Operator"]},
        ])


def test_compile_snapshot_accepts_browser_paths():
    """The composed entry point: agent passes loads alongside the probed
    state so the snapshot leaves compile_snapshot already enriched."""
    snap = compile_snapshot(
        session_info={"tempo": 120.0, "signature": "4/4"},
        returns=[],
        tracks=[{
            "index": 1, "name": "T1", "type": "midi",
            "devices": [{"index": 1, "name": "Operator", "class": "Operator"}],
        }],
        browser_paths=[{
            "track_index": 1, "device_index": 1,
            "browser_path": ["instruments", "Operator"],
        }],
    )
    assert snap["tracks"][0]["devices"][0]["browser_path"] == [
        "instruments", "Operator",
    ]


def test_compile_snapshot_browser_paths_none_is_noop():
    snap = compile_snapshot(
        session_info={"tempo": 120.0, "signature": "4/4"},
        returns=[],
        tracks=[{
            "index": 1, "name": "T1", "type": "midi",
            "devices": [{"index": 1, "name": "Operator", "class": "Operator"}],
        }],
        browser_paths=None,
    )
    assert "browser_path" not in snap["tracks"][0]["devices"][0]


def test_inject_then_replay_round_trips(conn):
    """End-to-end: inject browser_path on a snapshot device, replay into
    DB, confirm `devices.browser_path_json` is populated. Closes the
    snapshot-write-to-DB-read loop."""
    snap = _snapshot_with_one_track_one_device(class_name="Operator")
    inject_browser_paths(snap, [
        {"track_index": 1, "device_index": 1,
         "browser_path": ["instruments", "Operator"]},
    ])
    sid = replay_capture(conn, snap, song_name="t")
    track = next(t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "T1")
    device = Q.get_devices_for_track(conn, track["id"])[0]
    assert device["browser_path_json"] == json.dumps(
        ["instruments", "Operator"]
    )


def test_preserve_browser_paths_copies_matching_track_device():
    old = _snapshot_with_one_track_one_device()
    old["tracks"][0]["devices"][0]["browser_path"] = ["instruments", "Operator"]
    new = _snapshot_with_one_track_one_device()
    preserve_browser_paths(old, new)
    assert new["tracks"][0]["devices"][0]["browser_path"] == [
        "instruments", "Operator",
    ]


def test_preserve_browser_paths_copies_matching_return_device():
    old = _snapshot_with_one_return_one_device()
    old["returns"][0]["devices"][0]["browser_path"] = ["audio-effects", "Reverb"]
    new = _snapshot_with_one_return_one_device()
    preserve_browser_paths(old, new)
    assert new["returns"][0]["devices"][0]["browser_path"] == [
        "audio-effects", "Reverb",
    ]


def test_preserve_browser_paths_does_not_overwrite_new_value():
    """If `new` already has a browser_path (e.g. just-loaded), the fresh
    value wins over the old one."""
    old = _snapshot_with_one_track_one_device()
    old["tracks"][0]["devices"][0]["browser_path"] = ["instruments", "Old"]
    new = _snapshot_with_one_track_one_device()
    new["tracks"][0]["devices"][0]["browser_path"] = ["instruments", "New"]
    preserve_browser_paths(old, new)
    assert new["tracks"][0]["devices"][0]["browser_path"] == [
        "instruments", "New",
    ]


def test_preserve_browser_paths_drops_on_class_mismatch():
    """If the device at the same position has a different class, the user
    swapped instruments — the old browser_path is stale and shouldn't
    carry forward."""
    old = _snapshot_with_one_track_one_device(class_name="Operator")
    old["tracks"][0]["devices"][0]["browser_path"] = ["instruments", "Operator"]
    new = _snapshot_with_one_track_one_device(class_name="Wavetable")
    preserve_browser_paths(old, new)
    assert "browser_path" not in new["tracks"][0]["devices"][0]


def test_preserve_browser_paths_drops_on_position_change():
    """Device at index 1 in old, now at index 2 in new — old path is stale."""
    old = _snapshot_with_one_track_one_device(class_name="Operator")
    old["tracks"][0]["devices"][0]["browser_path"] = ["instruments", "Operator"]
    new = {
        "song": {}, "returns": [],
        "tracks": [{
            "index": 1, "name": "T1", "type": "midi",
            "devices": [
                {"index": 1, "name": "EQ Eight", "class": "EQ Eight"},
                {"index": 2, "name": "Operator", "class": "Operator"},
            ],
        }],
    }
    preserve_browser_paths(old, new)
    # The EQ Eight at new position 1 has a different class — no carry forward.
    assert "browser_path" not in new["tracks"][0]["devices"][0]
    # The Operator at new position 2 was at position 1 in old, position
    # identity doesn't match, so no carry forward either. Stale-position
    # paths are dropped intentionally.
    assert "browser_path" not in new["tracks"][0]["devices"][1]


def test_preserve_browser_paths_handles_missing_old_entry():
    """New device at a slot that didn't exist in old — no error, no path."""
    old = {"song": {}, "returns": [], "tracks": []}
    new = _snapshot_with_one_track_one_device()
    preserve_browser_paths(old, new)
    assert "browser_path" not in new["tracks"][0]["devices"][0]


def test_preserve_browser_paths_empty_old_is_noop():
    new = _snapshot_with_one_track_one_device()
    new["tracks"][0]["devices"][0]["browser_path"] = ["instruments", "Operator"]
    before = json.dumps(new, sort_keys=True)
    preserve_browser_paths({"song": {}, "returns": [], "tracks": []}, new)
    assert json.dumps(new, sort_keys=True) == before


# ---------------------------------------------------------------------------
# SNP-8R4K chunk 1 — analyzer exclusion at the capture boundary
# (compile_snapshot drop + dense renumber; _replay_devices defensive skip)
# ---------------------------------------------------------------------------

ANALYZER = "HallucinoteAnalyzer"


def _analyzer_device(index: int) -> dict:
    """A snapshot device entry shaped like a captured HallucinoteAnalyzer."""
    return {
        "index": index,
        "name": ANALYZER,
        "class": "Max Audio Effect",
        "class_name": "MxDeviceAudioEffect",
        "params_dialed": {"Peak": {"value": "0.5", "normalized": 0.5}},
    }


def test_compile_snapshot_drops_analyzer_last_on_track():
    """Analyzer as the LAST device on a track is dropped; survivors stay 1..N."""
    snap = compile_snapshot(
        session_info={"tempo": 120.0, "signature": "4/4", "master": {}},
        returns=[],
        tracks=[{
            "index": 1, "name": "Drums", "type": "midi",
            "devices": [
                {"index": 1, "name": "Operator", "class": "Operator"},
                {"index": 2, "name": "EQ Eight", "class": "EQ Eight"},
                _analyzer_device(3),
            ],
        }],
    )
    devs = snap["tracks"][0]["devices"]
    assert [d["name"] for d in devs] == ["Operator", "EQ Eight"]
    assert [d["index"] for d in devs] == [1, 2]
    assert all(d["name"] != ANALYZER for d in devs)


def test_compile_snapshot_drops_interleaved_analyzer_and_densifies():
    """THE off-by-one regression: an INTERLEAVED analyzer must not shift the
    authored device that follows it. Survivors renumber to dense 1..N."""
    snap = compile_snapshot(
        session_info={"tempo": 120.0, "signature": "4/4", "master": {}},
        returns=[],
        tracks=[{
            "index": 1, "name": "Drums", "type": "midi",
            "devices": [
                {"index": 1, "name": "Operator", "class": "Operator"},
                _analyzer_device(2),
                {"index": 3, "name": "EQ Eight", "class": "EQ Eight"},
                {"index": 4, "name": "Saturator", "class": "Saturator"},
            ],
        }],
    )
    devs = snap["tracks"][0]["devices"]
    assert [d["name"] for d in devs] == ["Operator", "EQ Eight", "Saturator"]
    # EQ Eight (raw index 3) lands at dense position 2, NOT 3 — no off-by-one.
    assert [d["index"] for d in devs] == [1, 2, 3]


def test_compile_snapshot_drops_analyzer_on_returns_too():
    snap = compile_snapshot(
        session_info={"tempo": 120.0, "signature": "4/4", "master": {}},
        returns=[{
            "index": 1, "name": "A-Reverb",
            "devices": [
                {"index": 1, "name": "Reverb", "class": "Reverb"},
                _analyzer_device(2),
            ],
        }],
        tracks=[],
    )
    devs = snap["returns"][0]["devices"]
    assert [d["name"] for d in devs] == ["Reverb"]
    assert devs[0]["index"] == 1


def test_compile_snapshot_does_not_mutate_caller_devices():
    """Filtering/renumbering happens on copies — caller's input is untouched."""
    track_devices = [
        {"index": 1, "name": "Operator", "class": "Operator"},
        _analyzer_device(2),
        {"index": 3, "name": "EQ Eight", "class": "EQ Eight"},
    ]
    tracks = [{"index": 1, "name": "Drums", "type": "midi",
               "devices": track_devices}]
    compile_snapshot(
        session_info={"master": {}}, returns=[], tracks=tracks,
    )
    # Original list still has 3 entries with their original indices.
    assert len(track_devices) == 3
    assert track_devices[2]["index"] == 3


def test_compile_snapshot_passes_through_parent_without_devices():
    snap = compile_snapshot(
        session_info={"master": {}},
        returns=[],
        tracks=[{"index": 1, "name": "Empty", "type": "midi"}],
    )
    assert "devices" not in snap["tracks"][0]


def test_replay_skips_analyzer_row_from_polluted_snapshot(conn):
    """Defensive: a legacy-polluted snapshot (analyzer entry survived on disk)
    must not write an analyzer device row, and survivors land at dense
    positions (no hole left by the dropped analyzer)."""
    snapshot = {
        "song": {"master": {"volume": 0.85, "panning": 0.0}},
        "returns": [],
        "tracks": [{
            "index": 1, "name": "Drums", "type": "midi",
            "volume": 0.6, "panning": 0.0,
            "devices": [
                {"index": 1, "name": "Operator", "class": "Operator"},
                _analyzer_device(2),
                {"index": 3, "name": "EQ Eight", "class": "EQ Eight"},
            ],
        }],
    }
    sid = replay_capture(conn, snapshot, song_name="t")
    drums = next(
        t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "Drums"
    )
    devices = Q.get_devices_for_track(conn, drums["id"])
    assert [d["display_name"] for d in devices] == ["Operator", "EQ Eight"]
    # Dense positions: EQ Eight at 2 (not 3), no analyzer row at all.
    assert [d["position"] for d in devices] == [1, 2]
    assert all(d["display_name"] != ANALYZER for d in devices)
    # And no analyzer row anywhere in the DB.
    rows = conn.execute(
        "SELECT COUNT(*) AS n FROM devices WHERE display_name = ?",
        (ANALYZER,),
    ).fetchone()
    assert rows["n"] == 0


def test_capture_replay_roundtrip_is_analyzer_free_and_dense(conn):
    """Round-trip: a Live chain with an interleaved analyzer → compile_snapshot
    → replay → DB has only authored devices at dense positions. Re-running
    replay is stable (no accumulation, no position drift)."""
    snap = compile_snapshot(
        session_info={"tempo": 120.0, "signature": "4/4",
                      "master": {"volume": 0.85, "panning": 0.0}},
        returns=[],
        tracks=[{
            "index": 1, "name": "Drums", "type": "midi",
            "volume": 0.6, "panning": 0.0,
            "devices": [
                {"index": 1, "name": "Operator", "class": "Operator"},
                _analyzer_device(2),
                {"index": 3, "name": "EQ Eight", "class": "EQ Eight"},
            ],
        }],
    )
    sid = replay_capture(conn, snap, song_name="t")

    def _positions():
        drums = next(
            t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "Drums"
        )
        return [
            (d["position"], d["display_name"])
            for d in Q.get_devices_for_track(conn, drums["id"])
        ]

    expected = [(1, "Operator"), (2, "EQ Eight")]
    assert _positions() == expected
    # Re-replay the SAME snapshot: idempotent, no analyzer, no drift.
    replay_capture(conn, snap, song_name="t")
    assert _positions() == expected
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM devices WHERE display_name = ?", (ANALYZER,)
    ).fetchone()["n"] == 0


# ---------------------------------------------------------------------------
# SNP-8R4K chunk 2 — snapshot schema version + at-rest migration
# (SNAPSHOT_SCHEMA_VERSION stamp, migrate_snapshot, snapshot_needs_migration,
#  replay_capture migration-trigger warning)
# ---------------------------------------------------------------------------


def _polluted_snapshot() -> dict:
    """A pre-SNP-8R4K snapshot: unstamped, analyzer entries on a track AND a
    return, both last AND interleaved."""
    return {
        "song": {"master": {"volume": 0.85, "panning": 0.0}},
        "tracks": [{
            "index": 1, "name": "Drums", "type": "midi",
            "volume": 0.6, "panning": 0.0,
            "devices": [
                {"index": 1, "name": "Operator", "class": "Operator"},
                _analyzer_device(2),  # interleaved
                {"index": 3, "name": "EQ Eight", "class": "EQ Eight"},
                _analyzer_device(4),  # last
            ],
        }],
        "returns": [{
            "index": 1, "name": "A-Reverb",
            "devices": [
                {"index": 1, "name": "Reverb", "class": "Reverb"},
                _analyzer_device(2),  # last
            ],
        }],
    }


def test_compile_snapshot_stamps_schema_version():
    snap = compile_snapshot(
        session_info={"tempo": 120.0, "signature": "4/4", "master": {}},
        returns=[],
        tracks=[{"index": 1, "name": "x", "type": "midi"}],
    )
    assert snap["snapshot_version"] == SNAPSHOT_SCHEMA_VERSION


def test_migrate_snapshot_strips_analyzers_densifies_and_stamps():
    """A polluted snapshot (analyzers last + interleaved, on tracks AND returns)
    → analyzer-free, dense positions, version-stamped, accurate report."""
    snapshot = _polluted_snapshot()
    cleaned, report = migrate_snapshot(snapshot)

    track_devs = cleaned["tracks"][0]["devices"]
    assert [d["name"] for d in track_devs] == ["Operator", "EQ Eight"]
    assert [d["index"] for d in track_devs] == [1, 2]
    assert all(d["name"] != ANALYZER for d in track_devs)

    return_devs = cleaned["returns"][0]["devices"]
    assert [d["name"] for d in return_devs] == ["Reverb"]
    assert [d["index"] for d in return_devs] == [1]

    assert cleaned["snapshot_version"] == SNAPSHOT_SCHEMA_VERSION

    assert report["total_removed"] == 3  # 2 on the track, 1 on the return
    assert report["version_before"] is None
    assert report["version_after"] == SNAPSHOT_SCHEMA_VERSION
    by_parent = {(s["kind"], s["parent"]): s["removed"] for s in report["stripped"]}
    assert by_parent == {("track", "Drums"): 2, ("return", "A-Reverb"): 1}


def test_migrate_snapshot_does_not_mutate_input():
    snapshot = _polluted_snapshot()
    # Snapshot of the input shape before migrating, for an equality assertion.
    before = json.loads(json.dumps(snapshot))
    migrate_snapshot(snapshot)
    assert snapshot == before


def test_migrate_snapshot_clean_stamped_is_noop():
    """A clean + stamped snapshot → migrate is a no-op (total_removed=0)."""
    clean = {
        "snapshot_version": SNAPSHOT_SCHEMA_VERSION,
        "song": {"master": {}},
        "tracks": [{
            "index": 1, "name": "Drums", "type": "midi",
            "devices": [{"index": 1, "name": "Operator", "class": "Operator"}],
        }],
        "returns": [],
    }
    cleaned, report = migrate_snapshot(clean)
    assert report["total_removed"] == 0
    assert report["stripped"] == []
    assert report["version_before"] == SNAPSHOT_SCHEMA_VERSION
    assert cleaned["tracks"][0]["devices"][0]["name"] == "Operator"
    assert not snapshot_needs_migration(clean)


# ---------------------------------------------------------------------------
# SNP-4K7M — master-track device snapshot authorship
# ---------------------------------------------------------------------------


def _master_id(conn, sid):
    master = next(
        t for t in Q.get_tracks_for_song(conn, sid) if t["kind"] == "master"
    )
    return master["id"]


def test_replay_creates_master_device_chain(conn):
    """SNP-4K7M: a master with a `devices` array materializes a master device
    chain (parent_track_id = master) — the authorship middle DEV-6M2K's push
    side was missing."""
    snap = {
        "song": {"master": {
            "volume": 0.85, "panning": 0.0,
            "devices": [
                {"index": 1, "name": "Glue Compressor", "class": "Glue Compressor"},
                {"index": 2, "name": "Limiter", "class": "Limiter",
                 "params_dialed": {"Ceiling": {"value": "-0.3", "normalized": 0.97}}},
            ],
        }},
        "returns": [],
        "tracks": [],
    }
    sid = replay_capture(conn, snap, song_name="t")
    mid = _master_id(conn, sid)
    chains = conn.execute(
        "SELECT * FROM device_chains WHERE parent_track_id = ?", (mid,)
    ).fetchall()
    assert len(chains) == 1
    assert chains[0]["position"] == 0
    devices = Q.get_devices_for_track(conn, mid)
    assert [d["display_name"] for d in devices] == ["Glue Compressor", "Limiter"]
    assert [d["kind"] for d in devices] == ["Glue Compressor", "Limiter"]


def test_replay_master_without_devices_creates_no_chain(conn):
    """A {volume, panning}-only master → no master chain (back-compat)."""
    snap = {
        "song": {"master": {"volume": 0.85, "panning": 0.0}},
        "returns": [], "tracks": [],
    }
    sid = replay_capture(conn, snap, song_name="t")
    mid = _master_id(conn, sid)
    chains = conn.execute(
        "SELECT * FROM device_chains WHERE parent_track_id = ?", (mid,)
    ).fetchall()
    assert chains == []


def test_compile_snapshot_drops_analyzer_on_master_too():
    """SNP-4K7M: the master joins the analyzer strip (the one parent the
    SNP-8R4K filter skipped while the master had no device array)."""
    snap = compile_snapshot(
        session_info={"tempo": 120.0, "signature": "4/4", "master": {
            "volume": 0.85, "panning": 0.0,
            "devices": [
                {"index": 1, "name": "Limiter", "class": "Limiter"},
                _analyzer_device(2),
            ],
        }},
        returns=[], tracks=[],
    )
    devs = snap["song"]["master"]["devices"]
    assert [d["name"] for d in devs] == ["Limiter"]
    assert devs[0]["index"] == 1


def test_compile_snapshot_master_without_devices_passes_through():
    """A {volume, panning}-only master is carried through unchanged."""
    snap = compile_snapshot(
        session_info={"tempo": 120.0, "signature": "4/4",
                      "master": {"volume": 0.85, "panning": 0.0}},
        returns=[], tracks=[],
    )
    assert snap["song"]["master"] == {"volume": 0.85, "panning": 0.0}


def test_migrate_snapshot_strips_master_analyzer():
    """SNP-4K7M: at-rest migration cleans a polluted master too, reporting it."""
    snapshot = {
        "song": {"master": {
            "volume": 0.85, "panning": 0.0,
            "devices": [
                {"index": 1, "name": "Limiter", "class": "Limiter"},
                _analyzer_device(2),
            ],
        }},
        "tracks": [], "returns": [],
    }
    cleaned, report = migrate_snapshot(snapshot)
    master_devs = cleaned["song"]["master"]["devices"]
    assert [d["name"] for d in master_devs] == ["Limiter"]
    assert [d["index"] for d in master_devs] == [1]
    assert report["total_removed"] == 1
    by_parent = {(s["kind"], s["parent"]): s["removed"] for s in report["stripped"]}
    assert by_parent == {("master", "Master"): 1}


def test_snapshot_needs_migration_detects_polluted_master():
    """A version-stamped snapshot whose MASTER still carries an analyzer must
    still migrate (the pollution trigger now covers the master)."""
    snapshot = {
        "snapshot_version": SNAPSHOT_SCHEMA_VERSION,
        "song": {"master": {
            "volume": 0.85, "panning": 0.0,
            "devices": [_analyzer_device(1)],
        }},
        "tracks": [], "returns": [],
    }
    assert snapshot_needs_migration(snapshot)


def test_master_device_roundtrip_compile_replay(conn):
    """Full SNP-4K7M loop: compile a snapshot with a probed master chain (an
    analyzer present, filtered at compile) → replay → the master chain
    materializes with only the authored devices."""
    snap = compile_snapshot(
        session_info={"tempo": 120.0, "signature": "4/4", "master": {
            "volume": 0.85, "panning": 0.0,
            "devices": [
                {"index": 1, "name": "Limiter", "class": "Limiter"},
                _analyzer_device(2),
            ],
        }},
        returns=[], tracks=[],
    )
    sid = replay_capture(conn, snap, song_name="t")
    mid = _master_id(conn, sid)
    devices = Q.get_devices_for_track(conn, mid)
    assert [d["display_name"] for d in devices] == ["Limiter"]


def test_snapshot_needs_migration_true_for_unstamped():
    """Unstamped (missing snapshot_version) but otherwise clean → needs it."""
    snap = {
        "song": {"master": {}},
        "tracks": [{
            "index": 1, "name": "Drums", "type": "midi",
            "devices": [{"index": 1, "name": "Operator", "class": "Operator"}],
        }],
        "returns": [],
    }
    assert snapshot_needs_migration(snap) is True


def test_snapshot_needs_migration_true_for_polluted_but_stamped():
    """A stamped-but-still-polluted snapshot must still trigger the cleanup —
    the analyzer-entry check is independent of the version stamp."""
    snap = {
        "snapshot_version": SNAPSHOT_SCHEMA_VERSION,
        "song": {"master": {}},
        "tracks": [{
            "index": 1, "name": "Drums", "type": "midi",
            "devices": [
                {"index": 1, "name": "Operator", "class": "Operator"},
                _analyzer_device(2),
            ],
        }],
        "returns": [],
    }
    assert snapshot_needs_migration(snap) is True


def test_snapshot_needs_migration_false_for_clean_stamped():
    snap = {
        "snapshot_version": SNAPSHOT_SCHEMA_VERSION,
        "song": {"master": {}},
        "tracks": [{
            "index": 1, "name": "Drums", "type": "midi",
            "devices": [{"index": 1, "name": "Operator", "class": "Operator"}],
        }],
        "returns": [{"index": 1, "name": "Reverb",
                     "devices": [{"index": 1, "name": "Reverb", "class": "Reverb"}]}],
    }
    assert snapshot_needs_migration(snap) is False


def test_compile_snapshot_output_does_not_need_migration():
    """A fresh compile is stamped + analyzer-free, so it never re-triggers."""
    snap = compile_snapshot(
        session_info={"tempo": 120.0, "signature": "4/4", "master": {}},
        returns=[{"index": 1, "name": "A-Reverb",
                  "devices": [{"index": 1, "name": "Reverb", "class": "Reverb"},
                              _analyzer_device(2)]}],
        tracks=[{"index": 1, "name": "Drums", "type": "midi",
                 "devices": [{"index": 1, "name": "Operator", "class": "Operator"},
                             _analyzer_device(2)]}],
    )
    assert snapshot_needs_migration(snap) is False


def test_replay_warns_on_needs_migration_snapshot(conn):
    """A needs-migration snapshot triggers the build-time guidance warning that
    names the analyzer count + the migrate command.

    The command is pinned in its runnable plugin-env form: the bare
    ``python -m hallucinote.tools.capture_cli`` invocation this used to name
    fails to import outside the plugin env (issue #449).
    """
    snapshot = _polluted_snapshot()
    with pytest.warns(
        UserWarning, match=r"predates SNP-8R4K.*hallucinote\.cli capture migrate"
    ):
        replay_capture(conn, snapshot, song_name="t")
    # DB is clean regardless (chunk 1's _replay_devices strips analyzers).
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM devices WHERE display_name = ?", (ANALYZER,)
    ).fetchone()["n"] == 0


def test_replay_warning_names_analyzer_count(conn):
    snapshot = _polluted_snapshot()  # 3 analyzer entries total
    with pytest.warns(UserWarning, match=r"3 analyzer device entries"):
        replay_capture(conn, snapshot, song_name="t")


def test_replay_warning_unstamped_clean_says_unstamped(conn):
    """An unstamped but analyzer-free snapshot warns with the unstamped phrasing
    (no analyzer count to name)."""
    snapshot = {
        "song": {"master": {}},
        "tracks": [{
            "index": 1, "name": "Drums", "type": "midi",
            "devices": [{"index": 1, "name": "Operator", "class": "Operator"}],
        }],
        "returns": [],
    }
    with pytest.warns(UserWarning, match=r"unstamped/pre-SNP-8R4K"):
        replay_capture(conn, snapshot, song_name="t")


def test_replay_does_not_warn_on_clean_stamped_snapshot(conn, recwarn):
    """A clean + stamped snapshot must NOT emit the migration-trigger warning;
    the DB result is identical to the polluted-then-stripped case."""
    snapshot = {
        "snapshot_version": SNAPSHOT_SCHEMA_VERSION,
        "song": {"master": {"volume": 0.85, "panning": 0.0}},
        "tracks": [{
            "index": 1, "name": "Drums", "type": "midi",
            "volume": 0.6, "panning": 0.0,
            "devices": [
                {"index": 1, "name": "Operator", "class": "Operator"},
                {"index": 2, "name": "EQ Eight", "class": "EQ Eight"},
            ],
        }],
        "returns": [],
    }
    sid = replay_capture(conn, snapshot, song_name="t")
    migration_warnings = [
        w for w in recwarn.list
        if issubclass(w.category, UserWarning)
        and "predates SNP-8R4K" in str(w.message)
    ]
    assert migration_warnings == []
    # DB result is the same as the polluted-then-stripped case: two authored
    # devices at dense positions, no analyzer row.
    drums = next(
        t for t in Q.get_tracks_for_song(conn, sid) if t["name"] == "Drums"
    )
    devices = Q.get_devices_for_track(conn, drums["id"])
    assert [(d["position"], d["display_name"]) for d in devices] == [
        (1, "Operator"), (2, "EQ Eight"),
    ]



# ---------- kit library: an ACCEPTED capture records its Drum Racks ----------

KIT_QUERY = {"root": "drums", "pattern": "Kit-Core 909"}


def _kit_probe(pads, *, name="Kit-Core 909"):
    """Fake Live: one track holding one Drum Rack whose pad_info is `pads`."""
    def probe(tool, action, **params):
        if (tool, action) == ("ableton_session", "info"):
            return {"tempo": 120.0,
                    "signature": {"numerator": 4, "denominator": 4},
                    "master": {"volume": 0.85, "panning": 0.0},
                    "track_count": 1, "return_count": 0}
        if (tool, action) == ("ableton_return", "list"):
            return {"returns": []}
        if (tool, action) == ("ableton_track", "info"):
            return {"track_index": params["track_index"], "name": "Drums",
                    "kind": "midi", "volume": 0.7, "panning": 0.0}
        if (tool, action) == ("ableton_track", "get_sends"):
            return {"sends": []}
        if (tool, action) == ("ableton_device", "list"):
            if params.get("master"):
                return {"devices": []}
            return {"devices": [{
                "device_index": 1, "name": name, "class_name": "DrumGroupDevice",
                "class_display_name": "Drum Rack",
            }]}
        if (tool, action) == ("ableton_device", "get_device_chains"):
            return {"chains": []}
        if (tool, action) == ("ableton_device", "pad_info"):
            return {"pads": [{"note": n, "chain_name": c} for c, n in pads]}
        if (tool, action) == ("ableton_device", "get_parameters"):
            return {"parameters": []}
        if (tool, action) == ("ableton_device", "get_input_routing"):
            return {"has_input_routing": False}
        raise AssertionError(f"unrouted probe {tool}.{action} {params}")
    return probe


def _old_snapshot_with_preset():
    """The song's committed snapshot: the rack was loaded by preset_query, which
    the live walk cannot see and the preserve pass carries forward."""
    return {"song": {}, "returns": [], "tracks": [{
        "index": 1, "name": "Drums", "type": "midi",
        "devices": [{"index": 1, "class": "Drum Rack", "name": "Kit-Core 909",
                     "preset_query": dict(KIT_QUERY)}],
    }]}


def _capture(tmp_path, song, pads, **kw):
    """A capture only: the candidate snapshot, nothing recorded anywhere."""
    return assemble_snapshot_via_probes(
        _kit_probe(pads, **kw.pop("probe_kw", {})),
        old_snapshot=kw.pop("old", _old_snapshot_with_preset()),
        song_dir=tmp_path / song,
    )


def _accept(snap, song, library):
    """What `/song-snapshot` does once the author says yes: record the
    now-canonical snapshot's kits."""
    return KL.record_snapshot(snap, source_song=song, path=library)


def _captured_and_accepted(tmp_path, song, pads, library, **kw):
    snap = _capture(tmp_path, song, pads, **kw)
    _accept(snap, song, library)
    return snap


@pytest.fixture
def library_guard(tmp_path, monkeypatch):
    """Point the default library at a temp file and fail on any write, so a
    capture that reaches the library ambiently is caught rather than landing in
    the developer's home directory."""
    library = tmp_path / "default-kits" / "cache.json"
    monkeypatch.setattr(KL, "cache_path", lambda: library)

    def refuse(*a, **k):
        raise AssertionError("capture wrote the kit library before acceptance")

    monkeypatch.setattr(KL, "write_cache", refuse)
    return library


def test_a_capture_alone_never_touches_the_kit_library(tmp_path, library_guard):
    """The capture is a candidate the author may still reject, so building it
    records nothing: a rejected capture leaves the library exactly as it was."""
    snap = _capture(tmp_path, "song-a", [("Kick", 36), ("Snare", 38)])
    assert snap["tracks"][0]["devices"][0]["drum_pads"] == [
        {"chain_name": "Kick", "midi_note": 36},
        {"chain_name": "Snare", "midi_note": 38},
    ]
    assert not library_guard.exists()


def test_a_rejected_capture_leaves_the_prior_entry_in_place(tmp_path):
    library = tmp_path / "kits" / "cache.json"
    _captured_and_accepted(tmp_path, "song-a", [("Kick", 36), ("Ride", 51)], library)
    before = library.read_text()
    # A later capture with a different layout, which the author then rejects:
    # /song-snapshot's "no" deletes the refresh and never runs `kits record`.
    _capture(tmp_path, "song-a", [("Kick", 36), ("Cowbell", 51)])
    assert library.read_text() == before


def test_an_accepted_capture_with_drum_pads_writes_a_kit_library_entry(tmp_path):
    library = tmp_path / "kits" / "cache.json"
    snap = _captured_and_accepted(
        tmp_path, "song-a", [("Kick", 36), ("Snare", 38)], library,
    )
    identity = KL.kit_identity({"preset_query": KIT_QUERY})
    entry = KL.lookup(identity, path=library)
    assert entry is not None
    assert entry["mappings"] == [
        {"chain_name": "Kick", "midi_note": 36},
        {"chain_name": "Snare", "midi_note": 38},
    ]
    assert entry["source_song"] == "song-a"
    assert entry["captured_at"] == snap["captured_at"]
    assert entry["label"] == "Kit-Core 909"
    # The identity came from the carried-forward preset, not the weak name.
    assert entry["tier"] == KL.TIER_PRESET_QUERY


def test_a_capture_without_a_preset_records_under_the_name_tier(tmp_path):
    library = tmp_path / "kits" / "cache.json"
    _captured_and_accepted(tmp_path, "song-a", [("Kick", 36)], library, old=None)
    kits = KL.read_cache(library)["kits"]
    assert [KL.identity_tier(i) for i in kits] == [KL.TIER_NAME]


def test_an_unnamed_rack_is_not_recorded(tmp_path):
    library = tmp_path / "kits" / "cache.json"
    snap = _capture(tmp_path, "song-a", [("Kick", 36)], old=None,
                    probe_kw={"name": "Drum Rack"})
    assert _accept(snap, "song-a", library) == [
        {"identity": None, "label": "Drum Rack", "status": "no identity"},
    ]
    assert KL.read_cache(library) is None


def test_a_capture_without_pads_records_nothing(tmp_path):
    library = tmp_path / "kits" / "cache.json"
    snap = _capture(tmp_path, "song-a", [])
    assert "drum_pads" not in snap["tracks"][0]["devices"][0]
    assert _accept(snap, "song-a", library) == []
    assert KL.read_cache(library) is None


def test_an_unreadable_kit_library_never_affects_the_capture(tmp_path):
    """The capture completes whatever state the library is in; recording the
    accepted snapshot then refuses loudly and leaves the corrupt file for the
    author to reset, rather than replacing it."""
    library = tmp_path / "kits" / "cache.json"
    library.parent.mkdir(parents=True)
    library.write_text("{corrupt")
    snap = _capture(tmp_path, "song-a", [("Kick", 36)])
    assert snap["tracks"][0]["devices"][0]["drum_pads"] == [
        {"chain_name": "Kick", "midi_note": 36},
    ]
    with pytest.raises(ValueError, match="unreadable"):
        _accept(snap, "song-a", library)
    assert library.read_text() == "{corrupt"


def _song_with_preset_rack(conn, name):
    sid = M.create_song(conn, name=name, key="C")
    tid = M.create_track(conn, song_id=sid, track_index=1, name="Drums", kind="midi")
    ch = M.create_device_chain(conn, parent_track_id=tid, position=0)
    return M.create_device(conn, chain_id=ch, position=1, kind="Drum Rack",
                           display_name="Kit-Core 909",
                           class_name="DrumGroupDevice", preset_query=KIT_QUERY)


def test_song_a_capture_seeds_new_song_b_and_b_never_alters_a(tmp_path):
    """End to end: song A's accepted capture fills the library; song B (its own
    DB, no pad_info of its own) resolves the kit from it; song B's later,
    different capture changes nothing until it is accepted, then replaces the
    shared entry but never song A's own mapping, and song A is told they
    disagree."""
    library = tmp_path / "kits" / "cache.json"

    snap_a = _captured_and_accepted(
        tmp_path, "song-a", [("Kick", 36), ("Ride", 51)], library,
    )
    conn_a = init_db(tmp_path / "a.db")
    sid_a = replay_capture(conn_a, snap_a, song_name="song-a")
    drums_a = next(t for t in Q.get_tracks_for_song(conn_a, sid_a)
                   if t["name"] == "Drums")
    rack_a = Q.get_devices_for_track(conn_a, drums_a["id"])[0]["id"]

    conn_b = init_db(tmp_path / "b.db")
    rack_b = _song_with_preset_rack(conn_b, "song-b")
    with pytest.warns(UserWarning, match="seeded 2 pad mappings"):
        kit_b = load_kit(conn_b, rack_b, seed_from_library=True,
                         library_path=library)
    assert kit_b.pitch_of("ride") == 51

    snap_b = _capture(tmp_path, "song-b", [("Kick", 36), ("Cowbell", 51)])
    identity = KL.kit_identity({"preset_query": KIT_QUERY})
    assert KL.lookup(identity, path=library)["source_song"] == "song-a"
    with pytest.warns(UserWarning, match="different pads"):
        _accept(snap_b, "song-b", library)
    assert KL.lookup(identity, path=library)["source_song"] == "song-b"
    a_rows = [(r["chain_name"], r["midi_note"])
              for r in Q.get_drum_pad_mappings(conn_a, rack_a)]
    assert a_rows == [("Kick", 36), ("Ride", 51)]
    with pytest.warns(UserWarning, match="song's own mapping is kept"):
        kit_a = load_kit(conn_a, rack_a, seed_from_library=True,
                         library_path=library)
    assert kit_a.pitch_of("ride") == 51
    conn_a.close()
    conn_b.close()
