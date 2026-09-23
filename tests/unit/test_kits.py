"""`load_kit`'s kit-library seeding path: seed an unmapped song, never touch a
mapped one, warn on disagreement, and degrade without blocking."""
from __future__ import annotations

import warnings

import pytest

from hallucinote import kit_library as KL
from hallucinote.db import events as E, init_db, mutations as M, queries as Q
from hallucinote.kits import load_kit

QUERY = "Drums/Kit-Core 909"
LIBRARY_PADS = [
    {"chain_name": "Kick 909", "midi_note": 36},
    {"chain_name": "Snare 909", "midi_note": 38},
    {"chain_name": "Ride 909", "midi_note": 51},
]
SONG_PADS = [
    {"chain_name": "Kick 909", "midi_note": 36},
    {"chain_name": "Clap 909", "midi_note": 39},
]


@pytest.fixture
def conn(tmp_path):
    c = init_db(tmp_path / "song.db")
    yield c
    c.close()


@pytest.fixture
def library(tmp_path):
    return tmp_path / "kits" / "cache.json"


def _drum_rack(conn, *, preset_query=QUERY, display_name="Kit-Core 909"):
    sid = M.create_song(conn, name="b", key="C")
    tid = M.create_track(conn, song_id=sid, track_index=1, name="Drums", kind="midi")
    ch = M.create_device_chain(conn, parent_track_id=tid, position=0)
    return M.create_device(
        conn, chain_id=ch, position=1, kind="Drum Rack",
        display_name=display_name, class_name="DrumGroupDevice",
        preset_query=preset_query,
    )


def _record(library, device, pads=LIBRARY_PADS, song="song-a"):
    KL.record(KL.kit_identity(device), pads, source_song=song,
              captured_at="2026-09-01T00:00:00.000Z", path=library)


def _pad_events(conn, device_id):
    return [
        r for r in conn.execute(
            "SELECT * FROM events WHERE kind = ?", (E.DRUM_PAD_MAPPINGS_REPLACED,),
        ).fetchall()
        if device_id in r["payload_json"]
    ]


def _pairs(conn, device_id):
    return [(r["chain_name"], r["midi_note"])
            for r in Q.get_drum_pad_mappings(conn, device_id)]


def test_an_unmapped_device_is_seeded_through_the_mutator(conn, library):
    did = _drum_rack(conn)
    _record(library, {"preset_query": QUERY})
    with pytest.warns(UserWarning, match=r"seeded 3 pad mappings .*song-a"):
        kit = load_kit(conn, did, seed_from_library=True, library_path=library)
    assert kit.kick == 36 and kit.snare == 38 and kit.pitch_of("ride") == 51
    assert _pairs(conn, did) == [(p["chain_name"], p["midi_note"]) for p in LIBRARY_PADS]
    events = _pad_events(conn, did)
    assert len(events) == 1
    assert "seeded from kit library" in events[0]["reason"]


def test_a_seeded_song_is_quiet_on_its_next_build(conn, library):
    did = _drum_rack(conn)
    _record(library, {"preset_query": QUERY})
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        load_kit(conn, did, seed_from_library=True, library_path=library)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        load_kit(conn, did, seed_from_library=True, library_path=library)
    assert len(_pad_events(conn, did)) == 1


def test_a_mapped_device_is_never_touched(conn, library):
    """R3: the song's own mapping wins for that song, even over a library
    entry for the same kit."""
    did = _drum_rack(conn)
    M.replace_drum_pad_mappings(conn, device_id=did, mappings=SONG_PADS)
    _record(library, {"preset_query": QUERY})
    before = len(_pad_events(conn, did))
    with pytest.warns(UserWarning, match=r"differs from the kit library.*song's own"):
        kit = load_kit(conn, did, seed_from_library=True, library_path=library)
    assert _pairs(conn, did) == [("Kick 909", 36), ("Clap 909", 39)]
    assert len(_pad_events(conn, did)) == before
    assert kit.mappings_by_note == {36: "Kick 909", 39: "Clap 909"}


def test_a_mapped_device_that_agrees_with_the_library_is_silent(conn, library):
    did = _drum_rack(conn)
    M.replace_drum_pad_mappings(conn, device_id=did, mappings=LIBRARY_PADS)
    _record(library, {"preset_query": QUERY})
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        load_kit(conn, did, seed_from_library=True, library_path=library)


def test_an_absent_library_degrades_silently_to_the_unseeded_path(conn, library):
    """R5: a fresh machine is not an error."""
    did = _drum_rack(conn)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        kit = load_kit(conn, did, seed_from_library=True, library_path=library)
    assert kit.mappings_by_note == {}
    assert _pad_events(conn, did) == []


def test_a_library_without_this_kit_degrades_silently(conn, library):
    did = _drum_rack(conn)
    _record(library, {"preset_query": "Drums/Some Other Kit"})
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        kit = load_kit(conn, did, seed_from_library=True, library_path=library)
    assert kit.mappings_by_note == {}


def test_a_corrupt_library_warns_and_never_blocks(conn, library):
    did = _drum_rack(conn)
    library.parent.mkdir(parents=True)
    library.write_text("{corrupt")
    with pytest.warns(UserWarning, match="kit library not consulted"):
        kit = load_kit(conn, did, seed_from_library=True, library_path=library)
    assert kit.mappings_by_note == {}
    assert _pad_events(conn, did) == []


def test_a_weak_name_identity_seed_says_so(conn, library):
    did = _drum_rack(conn, preset_query=None, display_name="Hot Rod Kit")
    device = Q.get_device(conn, did)
    assert KL.is_weak(KL.kit_identity(device))
    _record(library, device)
    with pytest.warns(UserWarning, match="kit's name only"):
        load_kit(conn, did, seed_from_library=True, library_path=library)
    assert len(_pairs(conn, did)) == 3


def test_an_unnamed_rack_is_never_seeded(conn, library):
    did = _drum_rack(conn, preset_query=None, display_name="Drum Rack")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        kit = load_kit(conn, did, seed_from_library=True, library_path=library)
    assert kit.mappings_by_note == {}


def test_seeding_is_opt_in(conn, library, monkeypatch):
    """Without the flag load_kit reads only the song: it never touches the
    user's home directory, and never writes."""
    did = _drum_rack(conn)
    _record(library, {"preset_query": QUERY})
    monkeypatch.setattr(KL, "cache_path", lambda: library)
    kit = load_kit(conn, did)
    assert kit.mappings_by_note == {}
    assert _pad_events(conn, did) == []


def test_a_kit_captured_in_song_a_resolves_in_new_song_b(tmp_path, library):
    """The acceptance: song B, a separate DB, resolves the kit from what song
    A's capture recorded — with no pad_info of its own."""
    conn_b = init_db(tmp_path / "b.db")
    try:
        did = _drum_rack(conn_b)
        _record(library, {"preset_query": {"root": "drums", "pattern": "Kit-Core 909"}})
        with pytest.warns(UserWarning, match="seeded"):
            kit = load_kit(conn_b, did, name="909", seed_from_library=True,
                           library_path=library)
        assert kit.name == "909"
        assert kit.pitch_of("ride") == 51
    finally:
        conn_b.close()
