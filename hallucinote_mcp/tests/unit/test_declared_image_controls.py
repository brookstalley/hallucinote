"""``_collect_declared_image_controls`` — the DB walk behind image realization.

This walk is the half of the image-control pairing that cannot live in
``analyze_mix`` (which is DB-agnostic by contract), and a real defect shipped
inside it: it originally walked only tracks, making a width control on a return
INVISIBLE rather than skipped — which the report would then render as "none
recognised" when one was authored. These tests pin the walk itself, on both
image axes.
"""
from __future__ import annotations

from pathlib import Path

from hallucinote.db import mutations as M
from hallucinote.db.connection import init_db
from hallucinote_mcp.server_side.analysis import _collect_declared_image_controls


def _song_with_devices(tmp_path: Path):
    conn = init_db(tmp_path / "s.db")
    conn.execute("INSERT INTO songs (id, name) VALUES (?, ?)", ("song-1", "s"))

    track = M.create_track(conn, song_id="song-1", track_index=3, name="Rhythm Gtr")
    t_chain = M.create_device_chain(conn, parent_track_id=track, position=0)
    utility = M.create_device(
        conn, chain_id=t_chain, position=1, kind="Utility",
        display_name="Utility", class_name="StereoGain",
    )
    M.set_device_parameter(
        conn, device_id=utility, name="Stereo Width", value_display="165 %",
    )
    # A non-width parameter on the SAME device must not be collected.
    M.set_device_parameter(
        conn, device_id=utility, name="Gain", value_display="0.0 dB",
    )
    # A device with no width control at all.
    other = M.create_device(
        conn, chain_id=t_chain, position=2, kind="Saturator",
        display_name="Saturator", class_name="Saturator",
    )
    M.set_device_parameter(
        conn, device_id=other, name="Drive", value_display="12.0 dB",
    )

    ret = M.create_return(conn, song_id="song-1", name="B-Room", position=2)
    r_chain = M.create_device_chain(conn, parent_return_id=ret, position=0)
    r_utility = M.create_device(
        conn, chain_id=r_chain, position=1, kind="Utility",
        display_name="Utility", class_name="StereoGain",
    )
    M.set_device_parameter(
        conn, device_id=r_utility, name="Stereo Width", value_display="140 %",
    )
    conn.commit()
    return conn


def test_collects_only_width_parameters(tmp_path: Path):
    conn = _song_with_devices(tmp_path)
    controls = _collect_declared_image_controls(conn, "song-1")
    assert {c.parameter_name for c in controls} == {"Stereo Width"}
    assert {c.axis for c in controls} == {"width"}
    # Gain and Drive sit on collected/adjacent devices and must not appear.
    assert len(controls) == 2


def test_translates_db_uuids_to_capture_surface_ids(tmp_path: Path):
    """The whole reason this lives in the handler: the DB is keyed by UUID and
    captures by surface index, so an untranslated id would silently join nothing.
    """
    conn = _song_with_devices(tmp_path)
    controls = _collect_declared_image_controls(conn, "song-1")
    by_surface = {c.surface_id: c for c in controls}
    assert set(by_surface) == {"track:3", "return:2"}
    assert by_surface["track:3"].declared_display == "165 %"
    assert by_surface["return:2"].declared_display == "140 %"
    assert by_surface["track:3"].device_name == "Utility"


def test_a_return_side_control_is_collected(tmp_path: Path):
    """The regression for the defect that shipped: returns were not walked, so a
    width control on a reverb bus produced no record at all."""
    conn = _song_with_devices(tmp_path)
    controls = _collect_declared_image_controls(conn, "song-1")
    assert any(c.surface_id == "return:2" for c in controls)


def test_song_with_no_width_controls_collects_nothing(tmp_path: Path):
    conn = init_db(tmp_path / "empty.db")
    conn.execute("INSERT INTO songs (id, name) VALUES (?, ?)", ("song-2", "e"))
    track = M.create_track(conn, song_id="song-2", track_index=1, name="Drums")
    chain = M.create_device_chain(conn, parent_track_id=track, position=0)
    dev = M.create_device(
        conn, chain_id=chain, position=1, kind="Saturator",
        display_name="Saturator", class_name="Saturator",
    )
    M.set_device_parameter(conn, device_id=dev, name="Drive", value_display="6.0 dB")
    conn.commit()
    assert _collect_declared_image_controls(conn, "song-2") == []


def test_a_control_left_at_unity_is_not_a_declaration(tmp_path: Path):
    """Presence in the DB is not evidence of intent.

    A pull writes a row for EVERY parameter Live reports, not only the ones an
    author touched, so every untouched Utility in a song carries a ``Stereo
    Width`` at Live's default ``100 %``. Collecting those would hand /mix-review
    a "declared 100 %" for a width nobody set — and a naturally wide stem
    carrying one then presents as ``declared 100 % / measured -3 dB``, a
    contradiction with an intent that was never expressed.
    """
    conn = init_db(tmp_path / "s.db")
    conn.execute("INSERT INTO songs (id, name) VALUES (?, ?)", ("song-1", "s"))
    track = M.create_track(conn, song_id="song-1", track_index=0, name="Pad")
    chain = M.create_device_chain(conn, parent_track_id=track, position=0)
    untouched = M.create_device(
        conn, chain_id=chain, position=1, kind="Utility",
        display_name="Utility", class_name="StereoGain",
    )
    M.set_device_parameter(
        conn, device_id=untouched, name="Stereo Width", value_display="100 %",
    )
    conn.commit()

    assert _collect_declared_image_controls(conn, "song-1") == []

    # The same device, dialled — now it IS a declaration.
    M.set_device_parameter(
        conn, device_id=untouched, name="Stereo Width", value_display="165 %",
    )
    conn.commit()
    controls = _collect_declared_image_controls(conn, "song-1")
    assert [c.declared_display for c in controls] == ["165 %"]


# ---------------------------------------------------------------------------
# The position axis.
# ---------------------------------------------------------------------------


def _song_with_one_track(tmp_path: Path):
    conn = init_db(tmp_path / "p.db")
    conn.execute("INSERT INTO songs (id, name) VALUES (?, ?)", ("song-1", "s"))
    track = M.create_track(conn, song_id="song-1", track_index=4, name="Lead")
    chain = M.create_device_chain(conn, parent_track_id=track, position=0)
    return conn, chain


def _device(conn, chain, position: int, kind: str, class_name: str, **params):
    dev = M.create_device(
        conn, chain_id=chain, position=position, kind=kind,
        display_name=kind, class_name=class_name,
    )
    for name, display in params.items():
        M.set_device_parameter(
            conn, device_id=dev, name=name, value_display=display,
        )
    return dev


def test_a_dialled_pan_is_collected_on_the_position_axis(tmp_path: Path):
    conn, chain = _song_with_one_track(tmp_path)
    _device(conn, chain, 1, "Utility", "StereoGain", Balance="30L")
    _device(conn, chain, 2, "Operator", "Operator", Panorama="12R")
    _device(conn, chain, 3, "Simpler", "OriginalSimpler", Pan="  1R")
    conn.commit()

    controls = _collect_declared_image_controls(conn, "song-1")

    by_name = {c.parameter_name: c for c in controls}
    assert set(by_name) == {"Balance", "Panorama", "Pan"}
    assert {c.axis for c in controls} == {"position"}
    assert {c.surface_id for c in controls} == {"track:4"}
    # Quoted verbatim, as authored — nothing downstream parses the unit.
    assert by_name["Balance"].declared_display == "30L"
    assert by_name["Pan"].declared_display == "  1R"


def test_a_pan_left_at_centre_is_not_a_declaration(tmp_path: Path):
    """The pan half of the identity rule: every untouched Utility carries a
    ``Balance`` at ``C``, and collecting it would hand /mix-review a "declared
    centre" for a surface nobody placed."""
    conn, chain = _song_with_one_track(tmp_path)
    dev = _device(conn, chain, 1, "Utility", "StereoGain", Balance="C")
    conn.commit()
    assert _collect_declared_image_controls(conn, "song-1") == []

    M.set_device_parameter(conn, device_id=dev, name="Balance", value_display="50L")
    conn.commit()
    assert [c.declared_display for c in _collect_declared_image_controls(
        conn, "song-1"
    )] == ["50L"]


def test_near_miss_parameters_are_not_collected(tmp_path: Path):
    """``Spread`` on a Phaser-Flanger spreads notches within a channel; the
    per-oscillator pans place a voice inside the instrument; ``Mid/Side
    Balance`` trades mid against side. None of them is an image control, and a
    substring match would have collected every one."""
    conn, chain = _song_with_one_track(tmp_path)
    _device(conn, chain, 1, "PhaserFlanger", "PhaserNew", Spread="75 %")
    _device(conn, chain, 2, "Wavetable", "InstrumentVector", **{"Osc 1 Pan": "10L"})
    _device(conn, chain, 3, "Analog", "UltraAnalog", **{"AMP1 Pan": "1R"})
    _device(conn, chain, 4, "Utility", "StereoGain", **{"Mid/Side Balance": "40 %"})
    conn.commit()
    assert _collect_declared_image_controls(conn, "song-1") == []


def test_a_pan_name_on_a_device_outside_its_evidence_is_not_collected(tmp_path: Path):
    """A bare ``Pan`` / ``Balance`` also appears on third-party plugins, whose
    centre may display as ``0.00`` or ``50 %`` and whose ``Balance`` may be a
    wet/dry mix. Recognised by name alone, every untouched instance would be a
    fabricated position declaration, so a pan name counts only on the device
    kinds its evidence covers."""
    conn, chain = _song_with_one_track(tmp_path)
    _device(conn, chain, 1, "SomeVST", "PluginDevice", Pan="0.00", Balance="50 %")
    _device(conn, chain, 2, "Utility", "StereoGain", Balance="30L")
    conn.commit()

    controls = _collect_declared_image_controls(conn, "song-1")

    assert [(c.device_name, c.parameter_name, c.declared_display)
            for c in controls] == [("Utility", "Balance", "30L")]
