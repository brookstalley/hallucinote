"""Declared stereo-image controls joined against the measured image.

The join is the point: catching a width control that does nothing, or a pan that
landed somewhere else, needs BOTH the declaration and the rendered audio, which
is why no DAW reports it. Both axes — width and position — run through one
pairing, and neither emits a grade: that is what keeps this lens a measurement.
"""
from __future__ import annotations

import dataclasses

import pytest

from hallucinote.audio.analyze import (
    IMAGE_CONTROL_PARAMETERS,
    IMAGE_CONTROLS,
    DeclaredImageControl,
    RecognisedImageControl,
    _realize_image_controls,
)
from hallucinote.audio.imaging import ImagingMetrics
from hallucinote.audio.report import (
    ImageControlRealization,
    LoudnessMetrics,
    StemMetrics,
    StereoMetrics,
)


def _scope_notes(skipped: list[dict]) -> list[dict]:
    return [s for s in skipped if s["kind"] == "image_realization_scope"]


def _other_skips(skipped: list[dict]) -> list[dict]:
    return [s for s in skipped if s["kind"] != "image_realization_scope"]


def _imaging(position: float, width: float) -> ImagingMetrics:
    return ImagingMetrics(
        balance_db=0.0,
        mid_side_ratio_db=0.0,
        position=position,
        width=width,
        band_images=[],
        skipped=None,
    )


def _stem(
    track_id: str,
    name: str,
    corr: float,
    loss: float,
    *,
    imaging: ImagingMetrics | None = None,
) -> StemMetrics:
    return StemMetrics(
        track_id=track_id,
        surface_kind="track",
        surface_name=name,
        loudness=LoudnessMetrics(
            lufs_i=-20.0, lufs_s_median=-20.0, lufs_m_peak=-18.0, true_peak_dbtp=-3.0
        ),
        stereo=StereoMetrics(correlation=corr, mono_sum_loss_db=loss),
        imaging=imaging,
    )


def _control(surface: str, declared: str) -> DeclaredImageControl:
    return DeclaredImageControl(
        surface_id=surface,
        device_name="Utility",
        parameter_name="Stereo Width",
        declared_display=declared,
        axis="width",
    )


def _pan(surface: str, declared: str) -> DeclaredImageControl:
    return DeclaredImageControl(
        surface_id=surface,
        device_name="Utility",
        parameter_name="Balance",
        declared_display=declared,
        axis="position",
    )


def test_no_op_and_real_width_are_both_representable():
    """The two rows that made the case on the-argument: the most aggressive
    declared setting producing the least effect, beside a milder one doing real
    work. No threshold is applied — the PAIRING is the evidence."""
    stems = [
        _stem("track:9", "Drone", 0.896, -0.23),
        _stem("track:6", "Brass Section", 0.035, -2.86),
    ]
    declared = [_control("track:9", "165 %"), _control("track:6", "125 %")]

    realizations, skipped = _realize_image_controls(declared, stems)

    assert _other_skips(skipped) == []
    by_name = {r.surface_name: r for r in realizations}
    # The no-op: highest declared value, lowest measured effect.
    assert by_name["Drone"].declared_display == "165 %"
    assert by_name["Drone"].mono_sum_loss_db > -1.0
    # Real width, from a lower declared setting.
    assert by_name["Brass Section"].declared_display == "125 %"
    assert by_name["Brass Section"].mono_sum_loss_db < -2.0
    assert {r.axis for r in realizations} == {"width"}


def test_no_declared_controls_is_recorded_not_silently_absent():
    realizations, skipped = _realize_image_controls(
        [], [_stem("track:1", "Drums", 0.8, -0.5)]
    )
    assert realizations == []
    assert len(skipped) == 1
    assert skipped[0]["kind"] == "image_realization_scope"
    assert "not necessarily every one AUTHORED" in skipped[0]["reason"]


def test_recognition_scope_is_disclosed_even_when_controls_WERE_found():
    """The partial case is the dangerous one, and it is the common one.

    One control recognised and three missed produces a NON-EMPTY list, which a
    reader takes for the complete set of declared image controls and concludes
    an unlisted one is absent or fine. Disclosing only in the zero case leaves
    exactly that reading unguarded, so the note rides every analysis.
    """
    realizations, skipped = _realize_image_controls(
        [_control("track:9", "165 %")], [_stem("track:9", "Drone", 0.896, -0.23)]
    )
    assert len(realizations) == 1
    notes = _scope_notes(skipped)
    assert len(notes) == 1
    reason = notes[0]["reason"]
    assert "1 image control(s) RECOGNISED" in reason
    # The three blind spots a reader must know about before reading an absence.
    assert "Stereo Width" in reason
    assert "nested chain" in reason
    assert "unity" in reason


@pytest.mark.parametrize("declared", [[], [_pan("track:1", "50L")]])
def test_scope_note_names_both_axes_on_every_report(declared):
    """An absence on EITHER axis reads as "not recognised" only if the note says
    which names each axis recognises — including when nothing was declared at
    all, which is the report most likely to be misread as "nothing authored"."""
    _, skipped = _realize_image_controls(
        declared,
        [_stem("track:1", "Pad", 0.5, -1.0, imaging=_imaging(-0.9, 0.2))],
    )
    (note,) = _scope_notes(skipped)
    reason = note["reason"]
    assert "width:" in reason and "position:" in reason
    for name in IMAGE_CONTROL_PARAMETERS:
        assert name in reason, name
    # Both identity values, since either one hides a control from the list.
    assert "unity width" in reason
    assert "centre pan" in reason
    # The pan a reader is most likely to look for here and not find.
    assert "MIXER pan" in reason


def test_declared_control_on_an_uncaptured_surface_is_reported_not_dropped():
    """A declaration we cannot check must say so — silently omitting it would
    read as 'nothing declared', which is a different and wrong statement."""
    realizations, skipped = _realize_image_controls(
        [_control("track:42", "150 %")], [_stem("track:1", "Drums", 0.8, -0.5)]
    )
    assert realizations == []
    others = _other_skips(skipped)
    assert len(others) == 1
    assert "track:42" in others[0]["reason"]
    assert len(_scope_notes(skipped)) == 1


def test_stem_without_measured_stereo_is_skipped_not_guessed():
    stem = StemMetrics(
        track_id="track:1",
        surface_kind="track",
        surface_name="Drums",
        loudness=LoudnessMetrics(
            lufs_i=-20.0, lufs_s_median=-20.0, lufs_m_peak=-18.0, true_peak_dbtp=-3.0
        ),
        stereo=None,
    )
    realizations, skipped = _realize_image_controls(
        [_control("track:1", "150 %")], [stem]
    )
    assert realizations == []
    assert len(_other_skips(skipped)) == 1


def test_width_control_on_a_return_is_joined_not_reported_unmeasurable():
    """A width control on a reverb/delay bus is an ordinary move.

    The join receives tracks AND returns; a version that saw only tracks would
    report such a control as unmeasurable when its audio was captured all along.
    """
    surfaces = [
        _stem("track:1", "Drums", 0.8, -0.5),
        StemMetrics(
            track_id="return:2",
            surface_kind="return",
            surface_name="B-Room",
            loudness=LoudnessMetrics(
                lufs_i=-30.0, lufs_s_median=-30.0, lufs_m_peak=-28.0,
                true_peak_dbtp=-12.0,
            ),
            stereo=StereoMetrics(correlation=0.407, mono_sum_loss_db=-1.9),
        ),
    ]
    realizations, skipped = _realize_image_controls(
        [_control("return:2", "140 %")], surfaces
    )
    assert _other_skips(skipped) == []
    assert len(realizations) == 1
    assert realizations[0].surface_name == "B-Room"
    assert realizations[0].mono_sum_loss_db == -1.9


# ---------------------------------------------------------------------------
# The position axis.
# ---------------------------------------------------------------------------


def test_centre_pan_rendering_hard_left_is_a_paired_row_with_no_grade():
    """The determinate pan bug: a control declaring centre, a stem measuring
    -0.9. The row sets the two side by side and says nothing about them."""
    realizations, skipped = _realize_image_controls(
        [_pan("track:3", "C")],
        [_stem("track:3", "Lead", 0.99, -0.1, imaging=_imaging(-0.9, 0.01))],
    )
    assert _other_skips(skipped) == []
    (row,) = realizations
    assert row.axis == "position"
    assert row.declared_display == "C"
    assert row.position == -0.9
    assert row.width == 0.01
    # The other axis's readings ride along, since the surface measured them.
    assert row.correlation == 0.99
    assert row.mono_sum_loss_db == -0.1


def test_a_declared_hard_pan_measuring_centre_is_a_paired_row():
    realizations, _ = _realize_image_controls(
        [_pan("track:3", "50R")],
        [_stem("track:3", "Lead", 0.99, -0.1, imaging=_imaging(0.02, 0.01))],
    )
    (row,) = realizations
    assert (row.declared_display, row.position) == ("50R", 0.02)


def test_the_realization_row_carries_no_grade():
    """The regression that matters most for this lens: a severity, a verdict or
    a threshold appearing on the row is the moment it stops being a measurement
    and starts grading taste, which waits on declared image intent. The field
    set is pinned exactly, so adding any field is a decision someone has to make
    here rather than a drift nobody sees."""
    names = {f.name for f in dataclasses.fields(ImageControlRealization)}
    assert names == {
        "surface_id", "surface_name", "device_name", "parameter_name", "axis",
        "declared_display", "correlation", "mono_sum_loss_db", "position",
        "width",
    }


def test_a_position_control_without_imaging_is_skipped_with_a_reason():
    """`position` is the evidence for a pan; without the imaging lens there is
    nothing to set beside it. Skipped and said so — never dropped, and never a
    row with a null where the evidence should be."""
    realizations, skipped = _realize_image_controls(
        [_pan("track:3", "50L")],
        [_stem("track:3", "Lead", 0.99, -0.1, imaging=None)],
    )
    assert realizations == []
    (other,) = _other_skips(skipped)
    assert other["kind"] == "image_realization"
    assert "imaging" in other["reason"]
    assert "'Balance'" in other["reason"]


def test_a_width_control_without_imaging_still_pairs_with_stereo():
    """A width control's evidence is the mono-sum loss, which `stereo` carries;
    losing the imaging lens must not cost the width rows that shipped before
    it. The imaging readings are simply absent."""
    realizations, skipped = _realize_image_controls(
        [_control("track:9", "165 %")],
        [_stem("track:9", "Drone", 0.896, -0.23, imaging=None)],
    )
    assert _other_skips(skipped) == []
    (row,) = realizations
    assert row.mono_sum_loss_db == -0.23
    assert row.position is None
    assert row.width is None


def test_a_width_control_with_imaging_carries_position_and_width():
    realizations, _ = _realize_image_controls(
        [_control("track:9", "165 %")],
        [_stem("track:9", "Drone", 0.896, -0.23, imaging=_imaging(0.1, 0.11))],
    )
    (row,) = realizations
    assert (row.position, row.width) == (0.1, 0.11)


def test_an_unknown_axis_is_refused():
    with pytest.raises(ValueError, match="axis"):
        DeclaredImageControl(
            surface_id="track:1", device_name="Utility",
            parameter_name="Mid/Side Balance", declared_display="40 %",
            axis="depth",  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="axis"):
        ImageControlRealization(
            surface_id="track:1", surface_name="x", device_name="Utility",
            parameter_name="Balance", axis="depth",  # type: ignore[arg-type]
            declared_display="C", correlation=None, mono_sum_loss_db=None,
            position=None, width=None,
        )


# ---------------------------------------------------------------------------
# Recognition: a closed table of exact names.
# ---------------------------------------------------------------------------


def test_recognition_maps_each_name_to_its_axis():
    assert IMAGE_CONTROL_PARAMETERS["Stereo Width"] == "width"
    for pan in ("Balance", "Pan", "Panorama"):
        assert IMAGE_CONTROL_PARAMETERS[pan] == "position", pan


@pytest.mark.parametrize(
    "name",
    [
        # Phaser-Flanger's notch spread: within a channel, not across the field.
        "Spread",
        # Utility's mid-against-side trade: neither a pan nor a percentage width.
        "Mid/Side Balance",
        # Per-voice pans place a voice inside the instrument, not the instrument.
        "Osc 1 Pan",
        "AMP1 Pan",
        "Pan < Rnd",
    ],
)
def test_near_miss_names_are_not_image_controls(name):
    assert name not in IMAGE_CONTROL_PARAMETERS


def test_a_recognised_name_cannot_omit_where_it_applies():
    """An entry with no device kinds would match every device, turning each
    untouched third-party "Pan" into a fabricated declaration."""
    with pytest.raises(TypeError, match="device_kinds"):
        RecognisedImageControl("position")  # type: ignore[call-arg]
    assert set(IMAGE_CONTROL_PARAMETERS) == set(IMAGE_CONTROLS)


def test_the_recognition_table_cannot_be_mutated_in_place():
    """The scope note quotes this table on every report; a caller growing it at
    runtime would make the note describe a table the collector never saw."""
    with pytest.raises(TypeError):
        IMAGE_CONTROL_PARAMETERS["Spread"] = "width"  # type: ignore[index]
    with pytest.raises(TypeError):
        IMAGE_CONTROLS["Spread"] = RecognisedImageControl("width", None)  # type: ignore[index]


# ---------------------------------------------------------------------------
# Serialization. The handler dumps with allow_nan=False, so an un-collapsed NaN
# is a hard failure at write time rather than a bad number in the file — and the
# populated branch of both new blocks was previously unexercised.
# ---------------------------------------------------------------------------


def test_stereo_and_image_blocks_serialize_and_survive_allow_nan_false():
    import json

    from hallucinote.audio.report import MixReport

    report = MixReport(
        song_slug="s",
        captures_dir="captures/x",
        captured_at="20260810T000000Z",
        analyzer_signature="sig",
        master=_stem("master", "Main", 0.5, -1.2),
        stems=[
            _stem("track:1", "Wide", 0.2, -2.5),
            # NaN is the unmeasurable sentinel — it MUST collapse to null.
            _stem("track:2", "Silent", float("nan"), float("nan")),
        ],
        image_realizations=[
            ImageControlRealization(
                surface_id="track:1",
                surface_name="Wide",
                device_name="Utility",
                parameter_name="Stereo Width",
                axis="width",
                declared_display="150 %",
                correlation=0.2,
                mono_sum_loss_db=-2.5,
                position=None,
                width=None,
            ),
            ImageControlRealization(
                surface_id="track:2",
                surface_name="Silent",
                device_name="Utility",
                parameter_name="Balance",
                axis="position",
                declared_display="30L",
                correlation=float("nan"),
                mono_sum_loss_db=float("nan"),
                position=float("nan"),
                width=float("nan"),
            ),
        ],
    )

    payload = report.to_json_dict()
    # The whole point of the sentinel contract: this raises on a stray NaN.
    text = json.dumps(payload, allow_nan=False)
    round_tripped = json.loads(text)

    wide, silent = round_tripped["stems"]
    assert wide["stereo"] == {"correlation": 0.2, "mono_sum_loss_db": -2.5}
    assert silent["stereo"] == {"correlation": None, "mono_sum_loss_db": None}

    assert "width_realizations" not in round_tripped
    w_wide, w_silent = round_tripped["image_realizations"]
    assert w_wide["axis"] == "width"
    assert w_wide["declared_display"] == "150 %"
    assert w_wide["mono_sum_loss_db"] == -2.5
    assert w_wide["position"] is None
    assert w_silent["axis"] == "position"
    assert w_silent["declared_display"] == "30L"
    for key in ("correlation", "mono_sum_loss_db", "position", "width"):
        assert w_silent[key] is None, key
    # No grade survives into the wire format either.
    assert not {"severity", "verdict", "within_tolerance"} & set(w_silent)


def test_stem_without_stereo_serializes_as_null_block():
    """Hand-built fixtures and pre-stereo baselines must stay valid."""
    from hallucinote.audio.report import (
        LoudnessMetrics as _L,
        MixReport,
        StemMetrics as _S,
    )

    stem = _S(
        track_id="track:1",
        surface_kind="track",
        surface_name="Drums",
        loudness=_L(
            lufs_i=-20.0, lufs_s_median=-20.0, lufs_m_peak=-18.0, true_peak_dbtp=-3.0
        ),
    )
    report = MixReport(
        song_slug="s",
        captures_dir="captures/x",
        captured_at="20260810T000000Z",
        analyzer_signature="sig",
        master=stem,
        stems=[stem],
    )
    payload = report.to_json_dict()
    assert payload["stems"][0]["stereo"] is None
    assert payload["image_realizations"] == []
