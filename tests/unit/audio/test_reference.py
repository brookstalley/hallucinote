"""Tonal-balance reference curves: the LTAS and the comparison (#261).

Synthetic fixtures only — no corpus, no shipped curve is needed. A curve is
built here from a pink-noise LTAS, which is exactly how the generator builds one
from a real track, minus the median.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from hallucinote.audio import reference as R
from hallucinote.audio.bark import BARK_EDGES_HZ, bark_ceiling_hz
from hallucinote.audio.onsets import to_mono

from .fixtures import SAMPLE_RATE, pink_noise


def _pink(seed: int, duration_s: float = 20.0) -> np.ndarray:
    return to_mono(pink_noise(duration_s, rng=np.random.default_rng(seed))).astype(np.float64)


def _curve_from(ltas: np.ndarray, *, genre: str = "pink", n_tracks: int = 30) -> R.ReferenceCurve:
    db = R.to_band_db(ltas)
    return R.ReferenceCurve(
        genre=genre,
        label=genre.title(),
        n_tracks=n_tracks,
        ceiling_hz=15500.0,
        band_edges_hz=tuple(float(e) for e in BARK_EDGES_HZ),
        median_db=tuple(float(v) for v in db),
        p25_db=tuple(float(v) - 1.0 for v in db),
        p75_db=tuple(float(v) + 1.0 for v in db),
        code_version="test",
        format_version=R.CURVE_FORMAT_VERSION,
        window=R.ltas_settings(),
    )


def _tilt(mono: np.ndarray, db_per_octave: float, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Shape ``mono`` by a gain linear in log-frequency (pivot 1 kHz)."""
    spectrum = np.fft.rfft(mono)
    freqs = np.maximum(np.fft.rfftfreq(mono.shape[0], d=1.0 / sr), 20.0)
    gain_db = db_per_octave * np.log2(freqs / 1000.0)
    return np.fft.irfft(spectrum * 10.0 ** (gain_db / 20.0), n=mono.shape[0])


def test_ltas_is_a_share_of_the_whole_on_the_bark_grid():
    ltas = R.long_term_average_spectrum(_pink(1, 4.0), SAMPLE_RATE)
    assert ltas.shape == (len(BARK_EDGES_HZ) - 1,)
    assert np.all(ltas > 0)
    assert ltas.sum() == pytest.approx(1.0)


def test_pink_noise_lands_flat_against_a_pink_reference():
    reference = _curve_from(R.long_term_average_spectrum(_pink(1), SAMPLE_RATE))
    measured = R.long_term_average_spectrum(_pink(2), SAMPLE_RATE)
    delta = R.compare_to_reference(measured, reference, sample_rate=SAMPLE_RATE)
    deltas = np.array([b.delta_db for b in delta.bands])
    assert np.max(np.abs(deltas)) < 0.5, deltas


def test_a_spectral_tilt_reads_as_a_monotone_tilt_in_the_delta():
    reference = _curve_from(R.long_term_average_spectrum(_pink(1), SAMPLE_RATE))
    tilted = _tilt(_pink(2), 6.0)
    delta = R.compare_to_reference(
        R.long_term_average_spectrum(tilted, SAMPLE_RATE), reference,
        sample_rate=SAMPLE_RATE,
    )
    deltas = np.array([b.delta_db for b in delta.bands])
    assert np.all(np.diff(deltas) > 0), deltas
    # The tilt pivots rather than shifting: a share can only rise where
    # another falls, so the low end reads negative and the top positive.
    assert deltas[0] < 0 < deltas[-1]


def test_the_delta_is_level_invariant():
    """R7: a quiet mix is level-correct-but-quiet, not a different balance."""
    reference = _curve_from(R.long_term_average_spectrum(_pink(1), SAMPLE_RATE))
    loud = _pink(2)
    a = R.compare_to_reference(
        R.long_term_average_spectrum(loud, SAMPLE_RATE), reference, sample_rate=SAMPLE_RATE
    )
    b = R.compare_to_reference(
        R.long_term_average_spectrum(0.1 * loud, SAMPLE_RATE), reference,
        sample_rate=SAMPLE_RATE,
    )
    np.testing.assert_allclose(
        [x.delta_db for x in a.bands], [x.delta_db for x in b.bands], atol=1e-9
    )


def test_a_curve_off_its_own_total_is_renormalised_before_comparing():
    """Shifting every band of a curve by the same dB is the same curve."""
    ltas = R.long_term_average_spectrum(_pink(1), SAMPLE_RATE)
    base = _curve_from(ltas)
    shifted = R.ReferenceCurve(**{
        **base.__dict__,
        "median_db": tuple(v - 7.0 for v in base.median_db),
        "p25_db": tuple(v - 7.0 for v in base.p25_db),
        "p75_db": tuple(v - 7.0 for v in base.p75_db),
    })
    measured = R.long_term_average_spectrum(_pink(2), SAMPLE_RATE)
    a = R.compare_to_reference(measured, base, sample_rate=SAMPLE_RATE)
    b = R.compare_to_reference(measured, shifted, sample_rate=SAMPLE_RATE)
    for x, y in zip(a.bands, b.bands, strict=True):
        assert x.delta_db == pytest.approx(y.delta_db)
        assert x.reference_p25_db == pytest.approx(y.reference_p25_db)


def test_the_delta_is_bounded_at_the_analysis_ceiling():
    """R4: no band above the top Bark edge, and the bound is stated."""
    reference = _curve_from(R.long_term_average_spectrum(_pink(1, 4.0), SAMPLE_RATE))
    delta = R.compare_to_reference(
        R.long_term_average_spectrum(_pink(2, 4.0), SAMPLE_RATE), reference,
        sample_rate=SAMPLE_RATE,
    )
    assert delta.ceiling_hz == bark_ceiling_hz(SAMPLE_RATE) == 15500.0
    assert max(b.upper_hz for b in delta.bands) == delta.ceiling_hz
    assert delta.n_tracks == 30
    assert "band_sum" in delta.normalisation


def test_a_capture_on_a_shorter_grid_is_refused_not_misaligned():
    reference = _curve_from(R.long_term_average_spectrum(_pink(1, 4.0), SAMPLE_RATE))
    low_sr = 22_050
    measured = R.long_term_average_spectrum(_pink(2, 4.0)[: low_sr * 4], low_sr)
    with pytest.raises(ValueError, match="band grid mismatch"):
        R.compare_to_reference(measured, reference, sample_rate=low_sr)


@pytest.mark.parametrize(("constant", "retuned", "setting"), [
    ("LTAS_N_FFT", 8192, "n_fft"),
    ("LTAS_HOP", 1024, "hop"),
    ("LTAS_WINDOW", "blackman", "type"),
])
def test_a_curve_made_at_other_window_settings_is_refused_by_name(
    tmp_path, monkeypatch, constant, retuned, setting,
):
    """Retuning the LTAS after a curve ships must refuse the old curve, not
    shift every delta by the difference between the two measurements."""
    ltas = R.long_term_average_spectrum(_pink(1, 2.0), SAMPLE_RATE)
    d = _write_curves_dir(tmp_path, _curve_from(ltas))
    was = getattr(R, constant)
    monkeypatch.setattr(R, constant, retuned)
    curve = R.load_reference_curve("pink", d)
    assert curve is not None
    with pytest.raises(ValueError, match=f"window {setting} is {was!r}.*{retuned!r}"):
        R.compare_to_reference(ltas, curve, sample_rate=SAMPLE_RATE)


def test_a_curve_in_another_format_is_refused(tmp_path, monkeypatch):
    ltas = R.long_term_average_spectrum(_pink(1, 2.0), SAMPLE_RATE)
    d = _write_curves_dir(tmp_path, _curve_from(ltas))
    monkeypatch.setattr(R, "CURVE_FORMAT_VERSION", "2")
    curve = R.load_reference_curve("pink", d)
    assert curve is not None
    with pytest.raises(ValueError, match="format_version is '1', this version reads '2'"):
        R.compare_to_reference(ltas, curve, sample_rate=SAMPLE_RATE)


def test_a_curve_whose_manifest_records_no_window_does_not_load(tmp_path):
    ltas = R.long_term_average_spectrum(_pink(1, 2.0), SAMPLE_RATE)
    d = _write_curves_dir(tmp_path, _curve_from(ltas))
    manifest = json.loads((d / "manifest.json").read_text("utf-8"))
    del manifest["window"]
    (d / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(KeyError, match="window"):
        R.load_reference_curve("pink", d)


def test_silence_has_no_spectrum_to_share():
    with pytest.raises(ValueError, match="silent"):
        R.long_term_average_spectrum(np.zeros(SAMPLE_RATE), SAMPLE_RATE)


def test_ltas_refuses_multichannel_input():
    with pytest.raises(ValueError, match="mono"):
        R.long_term_average_spectrum(np.zeros((SAMPLE_RATE, 2)), SAMPLE_RATE)


def test_a_clip_shorter_than_one_frame_still_measures():
    ltas = R.long_term_average_spectrum(_pink(3, 0.05), SAMPLE_RATE)
    assert ltas.sum() == pytest.approx(1.0)


@pytest.mark.parametrize(("raw", "slug"), [
    ("Hip-Hop", "hip-hop"),
    ("hip hop", "hip-hop"),
    ("HIP_HOP", "hip-hop"),
    ("Old-Time / Historic", "old-time-historic"),
    ("  Rock ", "rock"),
])
def test_genre_slug_folds_spelling(raw, slug):
    assert R.genre_slug(raw) == slug


def _write_curves_dir(tmp_path: Path, curve: R.ReferenceCurve) -> Path:
    d = tmp_path / "curves"
    d.mkdir()
    (d / f"{curve.genre}.json").write_text(json.dumps({
        "format_version": "1",
        "genre": curve.genre,
        "label": curve.label,
        "n_tracks": curve.n_tracks,
        "ceiling_hz": curve.ceiling_hz,
        "band_edges_hz": list(curve.band_edges_hz),
        "median_db": list(curve.median_db),
        "p25_db": list(curve.p25_db),
        "p75_db": list(curve.p75_db),
        "code_version": curve.code_version,
    }), encoding="utf-8")
    (d / "manifest.json").write_text(json.dumps({
        "format_version": "1",
        "window": dict(curve.window),
        "curves": {curve.genre: {"file": f"{curve.genre}.json", "label": curve.label,
                                 "n_tracks": curve.n_tracks}},
    }), encoding="utf-8")
    return d


def test_a_curve_is_found_by_any_spelling_of_its_genre(tmp_path):
    ltas = R.long_term_average_spectrum(_pink(1, 2.0), SAMPLE_RATE)
    d = _write_curves_dir(tmp_path, _curve_from(ltas, genre="hip-hop"))
    assert R.available_genres(d) == ["hip-hop"]
    loaded = R.load_reference_curve("Hip Hop", d)
    assert loaded is not None and loaded.genre == "hip-hop"
    assert len(loaded.median_db) == len(BARK_EDGES_HZ) - 1


def test_an_unshipped_genre_has_no_curve_and_no_nearest_match(tmp_path):
    ltas = R.long_term_average_spectrum(_pink(1, 2.0), SAMPLE_RATE)
    d = _write_curves_dir(tmp_path, _curve_from(ltas, genre="rock"))
    assert R.load_reference_curve("Rock & Roll", d) is None
    assert R.load_reference_curve("rock", d) is not None


def test_a_directory_with_no_manifest_ships_no_curves(tmp_path):
    assert R.available_genres(tmp_path) == []
    assert R.load_reference_curve("rock", tmp_path) is None


def test_every_shipped_curve_honours_the_floor_and_the_ceiling():
    """The shipped artifact's contract, true before any curve is generated and
    after: every curve the manifest lists exists, aggregates at least 30
    tracks (R3), and carries no band above the analysis ceiling (R4)."""
    manifest = R.load_manifest()
    assert "curves" in manifest
    for slug, entry in manifest["curves"].items():
        curve = R.load_reference_curve(slug)
        assert curve is not None, slug
        assert curve.window == R.ltas_settings()
        assert curve.format_version == R.CURVE_FORMAT_VERSION
        assert curve.n_tracks >= 30
        assert curve.n_tracks == entry["n_tracks"]
        assert curve.ceiling_hz == 15500.0
        assert max(curve.band_edges_hz) <= 15500.0
        assert len(curve.median_db) == len(curve.band_edges_hz) - 1
