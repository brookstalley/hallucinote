"""The machine-local kit library: identity, cache I/O, record/forget, CLI."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

from hallucinote import kit_library as KL

PADS_A = [
    {"chain_name": "Kick", "midi_note": 36},
    {"chain_name": "Snare", "midi_note": 38},
]
PADS_B = [
    {"chain_name": "Kick", "midi_note": 36},
    {"chain_name": "Clap", "midi_note": 39},
]


@pytest.fixture
def cache(tmp_path) -> Path:
    return tmp_path / "kits" / "cache.json"


# --- identity -----------------------------------------------------------------


def test_identity_is_stable_across_devices_with_the_same_preset_query():
    """A DB row (JSON text), a snapshot dict and a path-shape string for the
    same query, with and without resolver defaults, name one kit — capture
    writes from the snapshot shape and load_kit reads from the row shape."""
    row = {
        "preset_query": json.dumps({"root": "drums", "pattern": "Kit-Core 909"}),
        "display_name": "Kit-Core 909", "class_name": "DrumGroupDevice",
    }
    snap_dict = {"preset_query": {"root": "drums", "pattern": "Kit-Core 909"},
                 "name": "Renamed In Live"}
    snap_path = {"preset_query": "Drums/Kit-Core 909", "name": "x"}
    explicit = {"preset_query": {"root": "drums", "pattern": "Kit-Core 909",
                                 "mode": "substring", "case_sensitive": False,
                                 "path_prefix": []}}
    ids = {KL.kit_identity(d) for d in (row, snap_dict, snap_path, explicit)}
    assert len(ids) == 1
    (identity,) = ids
    assert identity.startswith("preset_query:")
    assert KL.identity_tier(identity) == KL.TIER_PRESET_QUERY
    assert not KL.is_weak(identity)


def test_identity_differs_when_the_query_differs():
    a = KL.kit_identity({"preset_query": {"root": "drums", "pattern": "909"}})
    b = KL.kit_identity({"preset_query": {"root": "drums", "pattern": "808"}})
    c = KL.kit_identity({"preset_query": {"root": "drums", "pattern": "909",
                                          "mode": "exact"}})
    assert len({a, b, c}) == 3


def test_identity_falls_to_browser_path_then_name_and_records_the_tier():
    bp_row = {"browser_path_json": json.dumps(["Drums", "Kits", "Hot Rod Kit.adg"]),
              "display_name": "Hot Rod Kit", "class_name": "DrumGroupDevice"}
    bp_snap = {"browser_path": ["Drums", "Kits", "Hot Rod Kit.adg"], "name": "Other"}
    bp = KL.kit_identity(bp_row)
    assert bp == KL.kit_identity(bp_snap)
    assert KL.identity_tier(bp) == KL.TIER_BROWSER_PATH

    name_row = {"display_name": "Hot Rod Kit", "class_name": "DrumGroupDevice"}
    name_snap = {"name": "Hot Rod Kit", "class_name": "DrumGroupDevice",
                 "class": "Drum Rack"}
    weak = KL.kit_identity(name_row)
    assert weak == KL.kit_identity(name_snap)
    assert KL.identity_tier(weak) == KL.TIER_NAME
    assert KL.is_weak(weak)
    assert len({bp, weak}) == 2


def test_preset_uri_never_enters_identity():
    """It carries a per-machine FileId: the same kit on two machines must not
    produce two identities."""
    here = {"preset_uri": "query:Drums#FileId_1234", "display_name": "Kit",
            "class_name": "DrumGroupDevice"}
    there = {"preset_uri": "query:Drums#FileId_9876", "display_name": "Kit",
             "class_name": "DrumGroupDevice"}
    assert KL.kit_identity(here) == KL.kit_identity(there)


@pytest.mark.parametrize("device", [
    {"display_name": "", "class_name": "DrumGroupDevice"},
    {"name": None},
    {"display_name": "Drum Rack", "class_name": "DrumGroupDevice", "kind": "Drum Rack"},
    {"name": "drum rack"},
    {"name": "DrumGroupDevice", "class_name": "DrumGroupDevice"},
])
def test_an_unnamed_rack_has_no_identity(device):
    assert KL.kit_identity(device) is None


def test_identity_reads_a_sqlite_row(tmp_path):
    from hallucinote.db import init_db, mutations as M, queries as Q

    conn = init_db(tmp_path / "t.db")
    sid = M.create_song(conn, name="t", key="C")
    tid = M.create_track(conn, song_id=sid, track_index=1, name="D", kind="midi")
    ch = M.create_device_chain(conn, parent_track_id=tid, position=0)
    did = M.create_device(conn, chain_id=ch, position=1, kind="Drum Rack",
                          display_name="909", preset_query="Drums/Kit-Core 909")
    row = Q.get_device(conn, did)
    assert KL.kit_identity(row) == KL.kit_identity(
        {"preset_query": "Drums/Kit-Core 909"})
    conn.close()


def test_identity_tier_rejects_a_non_identity():
    with pytest.raises(ValueError, match="not a kit identity"):
        KL.identity_tier("sha:abc")


# --- mappings -------------------------------------------------------------------


def test_normalize_mappings_sorts_and_accepts_the_note_alias():
    out = KL.normalize_mappings([
        {"chain_name": "Snare", "note": 38}, {"chain_name": "Kick", "midi_note": 36},
    ])
    assert out == PADS_A


@pytest.mark.parametrize("bad", [
    [{"chain_name": "", "midi_note": 36}],
    [{"chain_name": "K", "midi_note": 128}],
    [{"chain_name": "K", "midi_note": "36"}],
    [{"chain_name": "K", "midi_note": True}],
    [{"chain_name": "K", "midi_note": 36}, {"chain_name": "L", "midi_note": 36}],
    ["not a mapping"],
])
def test_normalize_mappings_rejects_invalid_pads(bad):
    with pytest.raises(ValueError):
        KL.normalize_mappings(bad)


# --- read / write -----------------------------------------------------------------


def test_cache_lives_in_the_user_home_outside_any_repo():
    p = KL.cache_path()
    assert p == Path.home() / ".hallucinote" / "kits" / "cache.json"
    repo_root = Path(__file__).resolve().parents[2]
    assert repo_root not in p.parents


def test_absent_cache_reads_as_none(cache):
    assert KL.read_cache(cache) is None
    assert KL.lookup("name:0000", path=cache) is None


@pytest.mark.parametrize("content", [
    "{not json",
    json.dumps({"schema_version": 99, "kits": {}}),
    json.dumps([1, 2]),
    json.dumps({"schema_version": KL.SCHEMA_VERSION}),
    json.dumps({"schema_version": KL.SCHEMA_VERSION,
                "kits": {"bogus:1": {"mappings": PADS_A}}}),
    json.dumps({"schema_version": KL.SCHEMA_VERSION,
                "kits": {"name:1": {"mappings": [{"chain_name": "K",
                                                  "midi_note": 300}]}}}),
    json.dumps({"schema_version": KL.SCHEMA_VERSION,
                "kits": {"name:1": {"mappings": []}}}),
])
def test_corrupt_or_wrong_version_cache_raises_rather_than_reading_empty(cache, content):
    cache.parent.mkdir(parents=True)
    cache.write_text(content)
    with pytest.raises(ValueError, match="kit library"):
        KL.read_cache(cache)
    with pytest.raises(ValueError):
        KL.lookup("name:1", path=cache)


def test_record_then_lookup_round_trips(cache):
    ident = KL.kit_identity({"preset_query": "Drums/909"})
    assert KL.record(ident, reversed(PADS_A), source_song="a",
                     captured_at="2026-09-01T00:00:00.000Z", label="909",
                     path=cache) == "new"
    entry = KL.lookup(ident, path=cache)
    assert entry["mappings"] == PADS_A
    assert entry["source_song"] == "a"
    assert entry["tier"] == KL.TIER_PRESET_QUERY
    assert entry["label"] == "909"
    assert entry["previous"] == []
    # Atomic write leaves no temp file behind.
    assert sorted(p.name for p in cache.parent.iterdir()) == ["cache.json"]


def test_recording_the_same_pads_again_writes_nothing(cache):
    ident = KL.kit_identity({"preset_query": "Drums/909"})
    KL.record(ident, PADS_A, source_song="a", captured_at="t1", path=cache)
    before = cache.read_text()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert KL.record(ident, PADS_A, source_song="b", captured_at="t2",
                         path=cache) == "unchanged"
    assert cache.read_text() == before


def test_a_disagreeing_capture_wins_keeps_the_prior_and_warns(cache):
    ident = KL.kit_identity({"preset_query": "Drums/909"})
    KL.record(ident, PADS_A, source_song="a", captured_at="t1", label="909",
              path=cache)
    with pytest.warns(UserWarning, match=r"different pads in song a .*song b"):
        status = KL.record(ident, PADS_B, source_song="b", captured_at="t2",
                           path=cache)
    assert status == "replaced"
    entry = KL.lookup(ident, path=cache)
    assert entry["mappings"] == PADS_B
    assert entry["source_song"] == "b"
    assert entry["label"] == "909"  # kept when the later capture passes none
    assert entry["previous"] == [
        {"mappings": PADS_A, "source_song": "a", "captured_at": "t1"},
    ]


def test_previous_is_capped(cache):
    ident = KL.kit_identity({"preset_query": "Drums/909"})
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for i in range(KL.MAX_PREVIOUS + 5):
            KL.record(ident, [{"chain_name": "Kick", "midi_note": i}],
                      source_song=f"s{i}", captured_at=f"t{i}", path=cache)
    entry = KL.lookup(ident, path=cache)
    assert len(entry["previous"]) == KL.MAX_PREVIOUS
    assert entry["previous"][0]["source_song"] == f"s{KL.MAX_PREVIOUS + 3}"


def test_record_refuses_to_overwrite_a_corrupt_cache(cache):
    cache.parent.mkdir(parents=True)
    cache.write_text("{broken")
    with pytest.raises(ValueError):
        KL.record("name:1", PADS_A, source_song="a", captured_at="t", path=cache)
    assert cache.read_text() == "{broken"


def test_record_rejects_empty_mappings(cache):
    with pytest.raises(ValueError, match="at least one"):
        KL.record("name:1", [], source_song="a", captured_at="t", path=cache)


def test_forget_one_entry_and_the_whole_cache(cache):
    a = KL.kit_identity({"preset_query": "Drums/909"})
    b = KL.kit_identity({"preset_query": "Drums/808"})
    for ident in (a, b):
        KL.record(ident, PADS_A, source_song="s", captured_at="t", path=cache)
    assert KL.forget(a, path=cache) is True
    assert KL.forget(a, path=cache) is False
    assert KL.lookup(b, path=cache) is not None
    cache.write_text("{corrupt")  # --all is how a corrupt cache is reset
    assert KL.forget(None, path=cache) is True
    assert not cache.exists()
    assert KL.forget(None, path=cache) is False



# --- record_snapshot: recording an accepted snapshot ---------------------------

KIT_909 = {"root": "drums", "pattern": "Kit-Core 909"}


def _snapshot(*devices, master_devices=(), returns=()):
    return {
        "captured_at": "2026-09-23T12:00:00Z",
        "song": {"master": {"devices": list(master_devices)}},
        "returns": list(returns),
        "tracks": [{"index": 1, "name": "Drums", "devices": list(devices)}],
    }


def _rack(pads, **ident):
    d = {"index": 1, "class": "Drum Rack", "name": "Kit-Core 909"}
    d.update(ident)
    if pads is not None:
        d["drum_pads"] = pads
    return d


def test_record_snapshot_reads_identity_from_the_snapshot(cache):
    snap = _snapshot(_rack(PADS_A, preset_query=dict(KIT_909)))
    results = KL.record_snapshot(snap, source_song="song-a", path=cache)
    identity = KL.kit_identity({"preset_query": KIT_909})
    assert results == [
        {"identity": identity, "label": "Kit-Core 909", "status": "new"},
    ]
    entry = KL.lookup(identity, path=cache)
    assert entry["tier"] == KL.TIER_PRESET_QUERY
    assert entry["source_song"] == "song-a"
    assert entry["captured_at"] == "2026-09-23T12:00:00Z"
    assert KL.record_snapshot(snap, source_song="song-a", path=cache)[0]["status"] \
        == "unchanged"


def test_record_snapshot_walks_tracks_returns_and_master(cache):
    snap = _snapshot(
        _rack(PADS_A, browser_path=["Drums", "A.adg"]),
        master_devices=[_rack(PADS_B, browser_path=["Drums", "M.adg"])],
        returns=[{"index": 1, "devices": [_rack(PADS_A, browser_path=["Drums", "R.adg"])]}],
    )
    statuses = [r["status"] for r in KL.record_snapshot(snap, source_song=None, path=cache)]
    assert statuses == ["new", "new", "new"]
    assert len(KL.read_cache(cache)["kits"]) == 3


def test_record_snapshot_skips_what_it_cannot_record(cache):
    """An unnamed rack and a rack with invalid pads are reported, not written,
    and neither stops the rest of the snapshot from recording."""
    bad = [{"chain_name": "A", "midi_note": 36}, {"chain_name": "B", "midi_note": 36}]
    snap = _snapshot(
        _rack(PADS_A, name="Drum Rack"),
        _rack(bad, preset_query="Drums/Broken"),
        _rack(None, preset_query="Drums/Padless"),
        _rack(PADS_B, preset_query=dict(KIT_909)),
    )
    results = KL.record_snapshot(snap, source_song="s", path=cache)
    assert [r["status"].split(":")[0] for r in results] == [
        "no identity", "invalid", "new",
    ]
    assert list(KL.read_cache(cache)["kits"]) == [
        KL.kit_identity({"preset_query": KIT_909}),
    ]


def test_record_snapshot_refuses_an_unreadable_library_before_writing(cache):
    cache.parent.mkdir(parents=True)
    cache.write_text("{broken")
    with pytest.raises(ValueError, match="unreadable"):
        KL.record_snapshot(_snapshot(_rack(PADS_A)), source_song="s", path=cache)
    assert cache.read_text() == "{broken"


# --- CLI -------------------------------------------------------------------------


def test_cli_list_and_forget(cache, monkeypatch, capsys):
    monkeypatch.setattr(KL, "cache_path", lambda: cache)
    assert KL._main(["list"]) == 0
    assert "no kits yet" in capsys.readouterr().out

    ident = KL.kit_identity({"name": "Hot Rod Kit", "class_name": "DrumGroupDevice"})
    KL.record(ident, PADS_A, source_song="a", captured_at="t", label="Hot Rod Kit",
              path=cache)
    assert KL._main(["list"]) == 0
    out = capsys.readouterr().out
    assert ident in out and "Hot Rod Kit" in out and "2 pads" in out
    assert "weak identity" in out

    assert KL._main(["forget", ident]) == 0
    assert f"forgot {ident}" in capsys.readouterr().out
    assert KL._main(["bogus"]) == 2
    assert KL._main([]) == 2

    cache.write_text("{corrupt")
    assert KL._main(["list"]) == 1
    assert "unreadable" in capsys.readouterr().err
    assert KL._main(["forget", "--all"]) == 0
    assert not cache.exists()



def _write_song_snapshot(root: Path, slug: str, snap: dict, name="captured_session.json"):
    song_dir = root / "songs" / slug
    song_dir.mkdir(parents=True, exist_ok=True)
    path = song_dir / name
    path.write_text(json.dumps(snap))
    return path


def test_cli_record_takes_the_song_from_the_canonical_snapshot_dir(
    cache, tmp_path, monkeypatch, capsys,
):
    monkeypatch.setattr(KL, "cache_path", lambda: cache)
    snap = _snapshot(_rack(PADS_A, preset_query=dict(KIT_909)))
    path = _write_song_snapshot(tmp_path, "song-a", snap)
    assert KL._main(["record", str(path)]) == 0
    out = capsys.readouterr().out
    assert "song song-a" in out and "new" in out
    identity = KL.kit_identity({"preset_query": KIT_909})
    assert KL.lookup(identity, path=cache)["source_song"] == "song-a"


def test_cli_record_song_flag_wins_and_other_files_guess_no_song(
    cache, tmp_path, monkeypatch, capsys,
):
    """`--song` names the source; a snapshot at any other filename (an
    `--output` escape hatch, a scratch copy) records no song rather than a
    directory name that means nothing."""
    monkeypatch.setattr(KL, "cache_path", lambda: cache)
    identity = KL.kit_identity({"preset_query": KIT_909})
    scratch = tmp_path / "scratch" / "capture.json"
    scratch.parent.mkdir()
    scratch.write_text(json.dumps(_snapshot(_rack(PADS_A, preset_query=dict(KIT_909)))))
    assert KL._main(["record", str(scratch)]) == 0
    assert KL.lookup(identity, path=cache)["source_song"] is None

    snap_b = _snapshot(_rack(PADS_B, preset_query=dict(KIT_909)))
    path = _write_song_snapshot(tmp_path, "dir-name", snap_b)
    with pytest.warns(UserWarning, match="different pads"):
        assert KL._main(["record", str(path), "--song", "song-b"]) == 0
    assert KL.lookup(identity, path=cache)["source_song"] == "song-b"


def test_cli_record_refuses_a_pending_refresh(cache, tmp_path, monkeypatch, capsys):
    """A `.refresh.json` is the capture the author has not accepted yet."""
    monkeypatch.setattr(KL, "cache_path", lambda: cache)
    snap = _snapshot(_rack(PADS_A, preset_query=dict(KIT_909)))
    path = _write_song_snapshot(
        tmp_path, "song-a", snap, name="captured_session.refresh.json",
    )
    assert KL._main(["record", str(path)]) == 2
    assert "pending refresh" in capsys.readouterr().err
    assert not cache.exists()


def test_cli_record_errors(cache, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(KL, "cache_path", lambda: cache)
    assert KL._main(["record"]) == 2
    assert KL._main(["record", "a.json", "b.json"]) == 2
    assert KL._main(["record", "a.json", "--song"]) == 2
    assert KL._main(["record", str(tmp_path / "missing.json")]) == 2
    path = _write_song_snapshot(tmp_path, "song-a", _snapshot(_rack(PADS_A)))
    cache.parent.mkdir(parents=True)
    cache.write_text("{corrupt")
    capsys.readouterr()
    assert KL._main(["record", str(path)]) == 1
    assert "nothing recorded" in capsys.readouterr().err
    assert cache.read_text() == "{corrupt"

    empty = _write_song_snapshot(tmp_path, "song-b", _snapshot(_rack(None)))
    cache.unlink()
    assert KL._main(["record", str(empty)]) == 0
    assert "no captured drum-pad layouts" in capsys.readouterr().out
    assert not cache.exists()


def test_module_imports_no_database_code():
    """The library is pure: the DB is the caller's problem."""
    probe = (
        "import sys, hallucinote.kit_library;"
        "print(','.join(sorted(m for m in sys.modules"
        " if m.startswith('hallucinote.db') or m.startswith('hallucinote_mcp'))))"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True,
        cwd=str(Path(__file__).resolve().parents[2]),
        env={**os.environ, "PYTHONPATH": "src"},
    )
    assert out.stdout.strip() == ""
