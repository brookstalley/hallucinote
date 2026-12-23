"""#220 — ``build.py`` prose that names a device the song does not build.

The retired ``angle-of-the-light`` said its octave drop "rides a Shifter
device-parameter envelope"; its snapshot had no Shifter, and every later reader
took the docstring's word for it. These tests pin the check that would have
caught it: prose scanned against a device vocabulary from the browser inventory
cache, looked up in the snapshot and the DB, reporting only.

No test reads the real machine cache: every vocabulary here is a synthetic
cache dict or file.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from hallucinote.db import init_db, mutations as M
from hallucinote.tools import prose_drift as P

FIXTURES = Path(__file__).parent / "fixtures" / "prose_drift"
PHANTOM_BUILD = FIXTURES / "phantom_shifter_build.py.txt"
PHANTOM_SNAPSHOT = FIXTURES / "phantom_shifter_snapshot.json"


def _entry(root: str, *path: str, loadable: bool = True) -> dict:
    return {
        "root": root,
        "path": [root, *path],
        "name": path[-1],
        "uri": f"query:{root}#{path[-1]}",
        "is_loadable": loadable,
    }


def _cache(*entries: dict) -> dict:
    return {"schema_version": 1, "captured_at": "2026-09-01T00:00:00+00:00",
            "entries": list(entries)}


# The shape of a real cache: devices at the root's first level, presets and
# samples as files beneath them, and roots whose names are not devices.
CACHE = _cache(
    _entry("audio_effects", "Shifter"),
    _entry("audio_effects", "Shifter", "Octave Down.adv"),
    _entry("audio_effects", "Auto Filter"),
    _entry("audio_effects", "Filter"),  # synthetic: makes longest-match testable
    _entry("audio_effects", "Filter Delay"),
    _entry("audio_effects", "Reverb"),
    _entry("audio_effects", "Saturator"),
    _entry("audio_effects", "Saturator", "Hard Punch.adv"),
    _entry("audio_effects", "Envelope Follower"),
    _entry("instruments", "Operator"),
    _entry("instruments", "Electric"),
    _entry("instruments", "Simpler"),
    _entry("drums", "Drum Rack"),
    _entry("drums", "Drum Hits", "Kick", "Kick 909 2.wav"),
    _entry("drums", "808 Core Kit.adg"),
    _entry("midi_effects", "Arpeggiator"),
    _entry("midi_effects", "Arpeggiator", "Classic Up.adv"),
    _entry("midi_effects", "Chord"),
    _entry("midi_effects", "Note Length"),
    _entry("midi_effects", "Pitch"),
    _entry("midi_effects", "Random"),
    _entry("midi_effects", "Scale"),
    _entry("midi_effects", "Velocity"),
    _entry("packs", "Grand Piano"),
    _entry("plugins", "Serum"),
    _entry("user_library", "Presets", loadable=False),
)
VOCAB = P.device_vocabulary(CACHE)


@pytest.fixture
def db(tmp_path):
    conn = init_db(tmp_path / "s.db")
    song_id = M.create_song(conn, name="a-song", title="A Song")
    yield conn, song_id
    conn.close()


def _track_chain(conn, song_id, index=1):
    track_id = M.create_track(conn, song_id=song_id, track_index=index,
                              name=f"{index:02d} Track")
    return M.create_device_chain(conn, parent_track_id=track_id)


def _nested_device(conn, song_id, kind, *, display_name=None):
    """A device two levels down: track chain -> rack -> rack chain -> device.

    Nested on purpose: the built-state lookup must walk rack chains, and a
    top-level-only query would miss it."""
    chain = _track_chain(conn, song_id)
    rack = M.create_device(conn, chain_id=chain, position=1,
                           kind="Audio Effect Rack", display_name="Rack")
    inner = M.create_device_chain(conn, parent_rack_device_id=rack)
    return M.create_device(conn, chain_id=inner, position=1, kind=kind,
                           display_name=display_name or kind)


def _automate(conn, song_id, device_id, param="Pitch"):
    M.create_envelope(conn, song_id=song_id, target_kind="device_parameter",
                      target_device_id=device_id, parameter_path=param)


def _scan(source, *, built=(), automated=(), has_envelopes=True, shown=()):
    return P.scan_prose(source, vocabulary=VOCAB, built=set(built),
                        automated=set(automated),
                        song_has_envelopes=has_envelopes, display_names=shown)


def _song_dir(tmp_path, build_source, snapshot=None):
    song_dir = tmp_path / "song"
    song_dir.mkdir(exist_ok=True)
    (song_dir / "build.py").write_text(build_source)
    if snapshot is not None:
        (song_dir / "captured_session.json").write_text(json.dumps(snapshot))
    return song_dir


def _detect(conn, song_id, song_dir):
    return P.detect_prose_drift(
        conn, song_id=song_id, build_py_path=song_dir / "build.py",
        snapshot_path=song_dir / "captured_session.json", vocabulary=VOCAB,
    )


# --- what counts as prose ------------------------------------------------------


def test_extract_prose_reads_docstrings_and_comments_and_nothing_else():
    source = (
        '"""Module doc names Reverb."""\n'
        "import x  # trailing comment\n"
        "\n"
        "class K:\n"
        '    """Class doc."""\n'
        "\n"
        "def f():\n"
        '    """Line one.\n'
        "\n"
        '    Line three."""\n'
        '    kind = "Shifter"\n'
        '    notes = ["Operator", 60]\n'
        "    # a comment\n"
        "    # continued\n"
        "    return kind\n"
    )
    got = [(p.lineno, p.text) for p in P.extract_prose(source)]
    assert got == [
        (1, "Module doc names Reverb."),
        (2, "trailing comment"),
        (5, "Class doc."),
        (8, "Line one."),
        (9, ""),
        (10, "    Line three."),
        (13, "a comment"),
        (14, "continued"),
    ]


def test_string_literals_used_as_data_are_never_mentions():
    source = 'def f():\n    return M.create_device(kind="Shifter")  # builds it\n'
    assert _scan(source) == []


# --- the vocabulary ------------------------------------------------------------


def test_vocabulary_is_devices_from_device_roots_only():
    assert VOCAB == {
        "Shifter", "Auto Filter", "Filter", "Filter Delay", "Reverb", "Saturator",
        "Envelope Follower", "Operator", "Electric", "Simpler", "Drum Rack",
        "Arpeggiator", "Chord", "Note Length", "Pitch", "Random", "Scale",
        "Velocity",
    }


def test_vocabulary_excludes_presets_samples_and_kits():
    """A preset or sample is a file in the browser; prose names the device."""
    assert not {"Octave Down.adv", "Kick 909 2.wav", "808 Core Kit.adg"} & VOCAB


def test_vocabulary_includes_midi_effects_named_with_musical_words():
    """Owner ruling 2026-12-22 (#220): MIDI effects are checked. Telling the
    device from the word is the matcher's job, never the vocabulary's."""
    assert {"Arpeggiator", "Note Length"} | P.COMMON_WORD_DEVICES <= VOCAB


def test_vocabulary_falls_back_to_the_path_leaf_when_name_is_missing():
    entry = _entry("audio_effects", "Redux")
    del entry["name"]
    assert P.device_vocabulary(_cache(entry)) == {"Redux"}


# --- the phantom Shifter (the acceptance case) -----------------------------------


def test_phantom_shifter_fixture_is_flagged(db, tmp_path):
    """02be0ec's outro docstring against 02be0ec's own device list."""
    conn, song_id = db
    song_dir = _song_dir(tmp_path, PHANTOM_BUILD.read_text(),
                         json.loads(PHANTOM_SNAPSHOT.read_text()))
    drift = _detect(conn, song_id, song_dir)

    assert [(f.kind, f.device) for f in drift.findings] == [("absent", "Shifter")]
    finding = drift.findings[0]
    line = PHANTOM_BUILD.read_text().splitlines()[finding.lineno - 1]
    assert "a Shifter device-parameter envelope" in line
    assert "Shifter device-parameter envelope" in finding.excerpt
    report = drift.describe()
    assert "Shifter" in report and "captured_session.json and the DB" in report
    assert f"build.py:{finding.lineno}" in report


def test_phantom_prose_is_silent_once_the_shifter_is_built_and_automated(db, tmp_path):
    """What 97816e1 did: build the Shifter and its envelope. The snapshot nests
    it inside a rack chain, as does the DB, so both lookups must recurse."""
    conn, song_id = db
    snapshot = json.loads(PHANTOM_SNAPSHOT.read_text())
    snapshot["tracks"][0]["devices"].append({
        "class": "Audio Effect Rack", "name": "Octave Rack",
        "chains": [{"devices": [{"class": "Shifter", "name": "Shifter"}]}],
    })
    _automate(conn, song_id, _nested_device(conn, song_id, "Shifter"))
    song_dir = _song_dir(tmp_path, PHANTOM_BUILD.read_text(), snapshot)

    assert not _detect(conn, song_id, song_dir)


def test_nested_snapshot_device_counts_as_built():
    snapshot = {"tracks": [{"devices": [{
        "class": "Instrument Rack",
        "chains": [{"devices": [{
            "class": "Audio Effect Rack",
            "chains": [{"devices": [{"class": "Shifter", "class_name": "Shifter"}]}],
        }]}],
    }]}], "returns": [{"devices": [{"class": "Reverb"}]}],
        # capture writes the master under `song` (captured_session.json has no
        # top-level master), so the fixture carries the shape production writes.
        "song": {"master": {"devices": [{"class": "Saturator"}]}}}
    assert {"Shifter", "Reverb", "Saturator"} <= P.snapshot_device_names(snapshot)


def test_nested_db_device_counts_as_built(db):
    conn, song_id = db
    _nested_device(conn, song_id, "Shifter")
    assert "Shifter" in P.built_devices(conn, song_id, None)


def test_a_device_on_a_return_or_the_master_counts_as_built(db):
    conn, song_id = db
    ret = M.create_return(conn, song_id=song_id, name="A Reverb", position=0)
    chain = M.create_device_chain(conn, parent_return_id=ret)
    M.create_device(conn, chain_id=chain, position=1, kind="Reverb",
                    display_name="Reverb")
    master = M.create_track(conn, song_id=song_id, track_index=0,
                            name="Master", kind="master")
    chain = M.create_device_chain(conn, parent_track_id=master)
    M.create_device(conn, chain_id=chain, position=1, kind="Saturator",
                    display_name="Saturator")
    assert {"Reverb", "Saturator"} <= P.built_devices(conn, song_id, None)


def test_another_songs_devices_do_not_back_this_songs_prose(db):
    conn, song_id = db
    other = M.create_song(conn, name="other", title="Other")
    _nested_device(conn, other, "Shifter")
    assert "Shifter" not in P.built_devices(conn, song_id, None)


# --- matching rules ------------------------------------------------------------


def test_auto_filter_never_matches_as_filter():
    source = "# The Auto Filter opens over the bridge.\n"
    assert _scan(source, built={"Auto Filter"}) == []
    got = _scan(source, built={"Filter"})
    assert [(f.kind, f.device) for f in got] == [("absent", "Auto Filter")]


def test_the_longest_name_wins_where_a_shorter_one_is_its_prefix():
    """`Filter` is a prefix of `Filter Delay`; tried first, it would match and
    report a Filter the prose never named."""
    assert _scan("# The Filter Delay ping-pongs.\n", built={"Filter Delay"}) == []


def test_capitalisation_is_browser_exact():
    assert _scan("# a touch of reverb and some shifter wobble\n") == []


def test_a_hyphenated_word_is_not_a_mention():
    assert _scan("# a Reverb-like smear\n") == []


def test_a_code_identifier_in_prose_is_not_a_mention():
    assert _scan("# see `Operator.params` and Simpler(...) for the shape\n") == []


def test_a_name_wrapped_across_docstring_lines_is_one_mention():
    source = 'def f():\n    """The Auto\n    Filter sweeps."""\n'
    got = _scan(source, built={"Filter"})
    assert [(f.lineno, f.device) for f in got] == [(2, "Auto Filter")]


def test_a_built_devices_display_name_is_not_read_as_its_device_word():
    """`Electric Bass Palm` is a built rack's name; `Electric` inside it is
    not a claim that an Electric instrument exists."""
    source = "# The Electric Bass Palm rack has no samples below E1.\n"
    assert _scan(source, shown={"Electric Bass Palm"}) == []
    assert [f.device for f in _scan(source)] == ["Electric"]


# --- MIDI effects, some of them named with musical words -------------------------


@pytest.mark.parametrize("prose, device", [
    ("Arpeggiator runs the lead in 16ths.", "Arpeggiator"),
    ("The lead rides an Arpeggiator at 1/16.", "Arpeggiator"),
    ("Note Length shortens every stab.", "Note Length"),
    ("The Scale snaps the lead to D dorian.", "Scale"),
    ("The hats go through a Random before the rack.", "Random"),
    ("The hats go through a `Random` before the rack.", "Random"),
    ("Pads stack fifths with Chord on the bus.", "Chord"),
    ("Scale device snaps the lead to D dorian.", "Scale"),
    ("Velocity MIDI effect evens the hats.", "Velocity"),
    ("The bass drops an octave: Pitch -> Operator.", "Pitch"),
    ("Operator is fed by Simpler + Velocity.", "Velocity"),
])
def test_a_phantom_midi_effect_named_as_a_device_is_reported(prose, device):
    got = _scan(f"# {prose}\n", built={"Operator", "Simpler"})
    assert [(f.kind, f.device) for f in got] == [("absent", device)]
    assert _scan(f"# {prose}\n", built={"Operator", "Simpler", device}) == []


@pytest.mark.parametrize("prose", [
    "the chord lands on the downbeat",
    "The chord lands on the downbeat.",
    # Every shape below is a false finding plain matching made on a real song.
    "Chord roots (MIDI).",
    "Chord voicings (Em / G / D / C / B7 pattern).",
    "Scale the peak's DISTANCE from baseline by the depth knob.",
    "----------------- Pitch vocabulary.",
    "Pitch constants — only the notes the melodies use.",
    "Velocity stays in the floor: the unease is the harmony.",
    "`Pitch Coarse` is the real parameter name.",
    # Near neighbours of those shapes.
    "The level is flat. Velocity can't do this.",
    "Notes: Velocity stays low (Random is avoided).",
    "The Pitch knob stays put and the Velocity curve falls.",
    "Set the Pitch Coarse by ear.",
    "The melody uses the D Minor Scale throughout.",
])
def test_a_musical_word_in_ordinary_prose_is_not_a_midi_effect(prose):
    assert _scan(f"# {prose}\n") == []


def test_a_wrapped_common_word_counts_only_when_the_line_before_leads_on():
    got = _scan("# The hats go through a\n# Random before the rack.\n")
    assert [(f.lineno, f.device) for f in got] == [(2, "Random")]
    assert _scan("# intro, verse and hook\n# Velocity stays low.\n") == []


# --- waivers -------------------------------------------------------------------


def test_waiver_on_the_mention_line_suppresses_it():
    source = "# Tried a Shifter here  hallucinote:allow device-prose -- cut in v2\n"
    assert _scan(source) == []


def test_waiver_alone_on_the_line_before_suppresses_the_next_line():
    source = (
        "# hallucinote:allow device-prose -- the Shifter was tried and cut\n"
        "# An earlier draft rode a Shifter here.\n"
        "# A Shifter also appears here, unwaived.\n"
    )
    got = _scan(source)
    assert [(f.lineno, f.device) for f in got] == [(3, "Shifter")]


def test_a_standalone_waiver_does_not_reach_past_the_next_line():
    """The contract is "on the mention's line, or alone on the line BEFORE it":
    a marker above a code line must not silence a comment further down."""
    source = (
        "# hallucinote:allow device-prose -- the Shifter was tried and cut\n"
        "x = 1\n"
        "# A Shifter rides the drop here.\n"
    )
    got = _scan(source)
    assert [(f.lineno, f.device) for f in got] == [(3, "Shifter")]


def test_waiver_inside_a_docstring_suppresses_the_next_docstring_line():
    source = (
        'def f():\n'
        '    """hallucinote:allow device-prose -- historical note\n'
        '    The first draft used a Shifter."""\n'
    )
    assert _scan(source) == []


def test_waiver_without_a_reason_is_an_error_and_suppresses_nothing():
    for marker in ("hallucinote:allow device-prose",
                   "hallucinote:allow device-prose --",
                   "hallucinote:allow device-prose --   "):
        source = f"# A Shifter here  {marker}\n"
        got = _scan(source)
        assert sorted(f.kind for f in got) == ["absent", "bare-waiver"], marker


def test_the_waiver_reason_is_not_itself_scanned():
    source = "# hallucinote:allow device-prose -- a Shifter was discussed\n"
    assert _scan(source) == []


# --- envelopes -----------------------------------------------------------------


def test_device_and_envelope_in_one_sentence_needs_an_envelope_row():
    source = "# The Reverb tail rides an envelope into the outro.\n"
    got = _scan(source, built={"Reverb"})
    assert [(f.kind, f.device) for f in got] == [("no-envelope", "Reverb")]
    assert _scan(source, built={"Reverb"}, automated={"Reverb"}) == []


def test_automation_word_in_another_sentence_is_not_the_devices_claim():
    source = "# The Reverb stays static. Automation lives on the bus.\n"
    assert _scan(source, built={"Reverb"}) == []


def test_envelope_row_lookup_reads_the_db(db, tmp_path):
    conn, song_id = db
    device = _nested_device(conn, song_id, "Reverb")
    song_dir = _song_dir(tmp_path, "# The Reverb automation swells.\n")
    drift = _detect(conn, song_id, song_dir)
    assert [(f.kind, f.device) for f in drift.findings] == [("no-envelope", "Reverb")]

    _automate(conn, song_id, device, param="Dry/Wet")
    assert not _detect(conn, song_id, song_dir)


def test_a_snapshot_only_device_said_to_be_automated_is_reported(db, tmp_path):
    """Envelopes live only in the DB, so a device the snapshot declares but the
    DB carries no envelope for has not been automated."""
    conn, song_id = db
    snapshot = {"tracks": [{"devices": [{"class": "Shifter"}]}]}
    song_dir = _song_dir(tmp_path, PHANTOM_BUILD.read_text(), snapshot)
    drift = _detect(conn, song_id, song_dir)
    assert [(f.kind, f.device) for f in drift.findings] == [("no-envelope", "Shifter")]


def test_automation_prose_in_a_song_with_no_envelopes_is_reported_once():
    source = (
        "# automation arrives later\n"
        "\n"
        'def f():\n    """The envelope work is in the mix pass."""\n'
        "# more automation talk\n"
    )
    got = _scan(source, has_envelopes=False)
    assert [(f.kind, f.lineno) for f in got] == [("no-song-envelopes", 1)]
    assert _scan(source, has_envelopes=True) == []


def test_a_waived_automation_word_does_not_count():
    source = "# no automation here  hallucinote:allow device-prose -- generic\n"
    assert _scan(source, has_envelopes=False) == []


def test_a_device_named_with_the_word_is_not_an_automation_claim():
    source = "# The Envelope Follower drives the gate.\n"
    assert _scan(source, built={"Envelope Follower"}, has_envelopes=False) == []


# --- entry points ----------------------------------------------------------------


def _write_cache(path: Path, data) -> Path:
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return path


@pytest.mark.parametrize("contents", [
    None,                                   # no cache at all
    "{not json",                            # unreadable
    {"schema_version": 99, "entries": []},  # unknown schema
    _cache(_entry("packs", "Grand Piano")),  # no device entries
])
def test_main_exits_two_when_no_vocabulary_is_available(tmp_path, capsys, contents):
    cache = tmp_path / "cache.json"
    if contents is not None:
        _write_cache(cache, contents)
    assert P.main(["any-song", "--cache", str(cache)]) == 2
    err = capsys.readouterr().err
    assert "cannot run" in err and "inventory refresh" in err


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """A songs workspace holding one song whose DB sits where the CLI looks."""
    from hallucinote.db.connection import resolve_db_path

    monkeypatch.setenv("HALLUCINOTE_SONGS_ROOT", str(tmp_path / "songs"))
    song_dir = tmp_path / "songs" / "phantom"
    song_dir.mkdir(parents=True)
    conn = init_db(resolve_db_path("phantom"))
    song_id = M.create_song(conn, name="phantom", title="Phantom")
    cache = _write_cache(tmp_path / "cache.json", CACHE)
    (song_dir / "build.py").write_text(PHANTOM_BUILD.read_text())
    (song_dir / "captured_session.json").write_text(PHANTOM_SNAPSHOT.read_text())
    yield conn, song_id, song_dir, cache
    conn.close()


def test_main_exits_one_on_the_phantom_and_names_it(workspace, capsys):
    _conn, _song_id, _song_dir, cache = workspace
    assert P.main(["phantom", "--cache", str(cache)]) == 1
    assert "Shifter" in capsys.readouterr().err


def test_main_exits_zero_when_the_prose_is_backed(workspace, capsys):
    conn, song_id, _song_dir, cache = workspace
    _automate(conn, song_id, _nested_device(conn, song_id, "Shifter"))
    conn.commit()
    assert P.main(["phantom", "--cache", str(cache)]) == 0
    assert "is backed" in capsys.readouterr().err


def test_main_exits_two_without_a_db(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HALLUCINOTE_SONGS_ROOT", str(tmp_path / "songs"))
    (tmp_path / "songs" / "nodb").mkdir(parents=True)
    cache = _write_cache(tmp_path / "cache.json", CACHE)
    assert P.main(["nodb", "--cache", str(cache)]) == 2
    assert "no DB" in capsys.readouterr().err


def test_build_close_hook_reports_drift(db, tmp_path, capsys):
    conn, song_id = db
    song_dir = _song_dir(tmp_path, PHANTOM_BUILD.read_text(),
                         json.loads(PHANTOM_SNAPSHOT.read_text()))
    cache = _write_cache(tmp_path / "cache.json", CACHE)
    assert P.warn_on_prose_drift(conn, song_id=song_id, song_dir=song_dir,
                                 cache_file=cache) is True
    assert "Shifter" in capsys.readouterr().err


def test_build_close_hook_says_so_when_it_could_not_check(db, tmp_path, capsys):
    """A check that did not run must not look like one that passed."""
    conn, song_id = db
    song_dir = _song_dir(tmp_path, PHANTOM_BUILD.read_text())
    assert P.warn_on_prose_drift(conn, song_id=song_id, song_dir=song_dir,
                                 cache_file=tmp_path / "absent.json") is False
    assert "not checked" in capsys.readouterr().err


def test_build_close_hook_never_raises(db, tmp_path, caplog):
    conn, song_id = db
    cache = _write_cache(tmp_path / "cache.json", CACHE)
    song_dir = tmp_path / "no-build-py"
    song_dir.mkdir()
    assert P.warn_on_prose_drift(conn, song_id=song_id, song_dir=song_dir,
                                 cache_file=cache) is False
    assert "prose drift check failed" in caplog.text


# --- the song template -----------------------------------------------------------


def test_scaffolded_build_runs_the_check_and_its_own_prose_is_silent(tmp_path):
    """A fresh song has no envelopes and only the synthetic snapshot's devices,
    so any device name or automation word in the template's own prose would be
    reported on every new song's first build."""
    from hallucinote.tools.scaffold_song import ScaffoldRequest, scaffold_song

    result = scaffold_song(
        ScaffoldRequest(slug="fresh", title="Fresh", tempo=120.0, numerator=4,
                        denominator=4, sections=("intro", "verse")),
        songs_root=tmp_path,
    )
    source = (result.song_dir / "build.py").read_text()
    assert "warn_on_prose_drift(" in source
    snapshot = json.loads((result.song_dir / "captured_session.json").read_text())
    assert _scan(source, built=P.snapshot_device_names(snapshot),
                 has_envelopes=False) == []
