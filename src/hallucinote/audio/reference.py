"""Tonal-balance reference curves — the consumer half.

A reference curve is the per-band MEDIAN long-term average spectrum (LTAS) of
at least 30 professionally-mixed tracks sharing a genre tag, measured on the
same Bark grid the masking and timbre lenses use (``bark.py``). The curves ship
as JSON under ``reference_curves/``; ``tools/build_reference_curves.py`` builds
them offline from a maintainer's local, licence-filtered corpus. This module
never touches a corpus: it measures a master's LTAS and compares it to a shipped
curve.

The comparison is level-invariant by construction. Each spectrum is normalised
to its own band-summed total before anything is compared, so every band reads
as "this band's share of the whole" in dB. A quiet mix and a loud mix with the
same balance produce the same delta: loudness is the loudness lens's question,
not this one's.

Neutral evidence only. The delta names where a mix's energy sits relative to
the genre median, band by band, beside the spread of the tracks behind that
median. It carries no finding kind and no verdict: a mix brighter than the
median may be a mistake or may be the point, and only the song's intent says
which.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from .bark import aggregate_to_bands, bark_band_map, bark_edges_hz
from .report import ReferenceBandDelta, ReferenceCurveDelta

# The LTAS window. Long frames because the measurement is a whole-file average,
# not a time series: frequency resolution matters (the lowest Bark band is only
# 100 Hz wide) and time resolution does not. The generator records these in the
# manifest (``ltas_settings``), and ``compare_to_reference`` refuses a curve
# measured at any others.
LTAS_N_FFT = 4096
LTAS_HOP = 2048
LTAS_WINDOW = "hann"

# Frames transformed per block. Bounds memory on a whole song (a five-minute
# master is ~6 500 frames) without changing the result: the power sum is
# accumulated across blocks.
_BLOCK_FRAMES = 256

CURVE_FORMAT_VERSION = "1"

NORMALISATION = (
    "band_sum: each spectrum's Bark-band powers are divided by their own total "
    "and expressed in dB (0 dB = the whole spectrum); a curve is the per-band "
    "median of its tracks' normalised spectra, re-normalised to its own total"
)

# Where the shipped curves live. A module attribute rather than a constant
# baked into each call so a test can point the consumer at a fixture directory.
CURVES_DIR = Path(__file__).resolve().parent / "reference_curves"
MANIFEST_NAME = "manifest.json"

_SLUG_SEP = re.compile(r"[^a-z0-9]+")


def ltas_settings() -> dict[str, Any]:
    """How :func:`long_term_average_spectrum` measures right now, as the
    manifest's ``window`` records it. The generator writes this and
    :func:`compare_to_reference` checks it, so the two cannot describe the
    measurement differently."""
    return {
        "type": LTAS_WINDOW,
        "n_fft": LTAS_N_FFT,
        "hop": LTAS_HOP,
        "span": "whole file, mono sum",
    }


def genre_slug(genre: str) -> str:
    """The comparable form of a genre name: lowercase, every run of
    non-alphanumerics collapsed to one hyphen. ``"Hip-Hop"``, ``"hip hop"`` and
    ``"HIP_HOP"`` all read ``"hip-hop"``; ``"Old-Time / Historic"`` reads
    ``"old-time-historic"``. The generator names curve files with it and the
    consumer looks declared genres up with it, so the two cannot disagree."""
    return _SLUG_SEP.sub("-", genre.strip().lower()).strip("-")


def long_term_average_spectrum(mono: np.ndarray, sr: int) -> np.ndarray:
    """Whole-file Bark-band power of ``mono``, normalised to sum to 1.

    Hann-windowed frames of ``LTAS_N_FFT`` samples at ``LTAS_HOP``; the tail is
    zero-padded so every sample lands in a frame. Power is summed over every
    frame, binned onto the Bark grid for ``sr`` (bins above the analysis ceiling
    are dropped by the grid itself), then divided by the band total — so the
    result says where the energy sits, never how much of it there is.

    Raises ``ValueError`` on a non-1-D input or on silence, where a share of
    nothing is undefined.
    """
    x = np.asarray(mono, dtype=np.float64)
    if x.ndim != 1:
        raise ValueError(f"long_term_average_spectrum needs mono audio, got shape {x.shape}")
    n_fft, hop = LTAS_N_FFT, LTAS_HOP
    if x.shape[0] < n_fft:
        x = np.pad(x, (0, n_fft - x.shape[0]))
    remainder = (x.shape[0] - n_fft) % hop
    if remainder:
        x = np.pad(x, (0, hop - remainder))
    # Periodic Hann: the analysis form (a symmetric window double-counts the
    # frame edge when frames overlap).
    window = np.hanning(n_fft + 1)[:-1]
    frames = np.lib.stride_tricks.sliding_window_view(x, n_fft)[::hop]
    power = np.zeros(n_fft // 2 + 1, dtype=np.float64)
    for start in range(0, frames.shape[0], _BLOCK_FRAMES):
        block = frames[start:start + _BLOCK_FRAMES] * window
        power += (np.abs(np.fft.rfft(block, axis=1)) ** 2).sum(axis=0)
    bands = aggregate_to_bands(power[:, None], bark_band_map(sr, n_fft))[:, 0]
    total = float(bands.sum())
    if not np.isfinite(total) or total <= 0.0:
        raise ValueError("silent input: no energy inside the Bark grid to normalise")
    return bands / total


def to_band_db(shares: np.ndarray) -> np.ndarray:
    """Band shares → dB relative to their own total. A band with no energy
    reads ``-inf``, which the report serialises as ``null``."""
    s = np.asarray(shares, dtype=np.float64)
    with np.errstate(divide="ignore"):
        return 10.0 * np.log10(s / s.sum())


@dataclass(frozen=True)
class ReferenceCurve:
    """One shipped genre curve: ``<genre>.json``, plus the measurement settings
    the manifest records for every curve beside it."""
    genre: str                       # slug; the file's stem
    label: str                       # the genre name as the corpus spelled it
    n_tracks: int
    ceiling_hz: float
    band_edges_hz: tuple[float, ...]
    median_db: tuple[float, ...]
    p25_db: tuple[float, ...]
    p75_db: tuple[float, ...]
    code_version: str
    format_version: str
    window: Mapping[str, Any]        # the manifest's ``window``: see ltas_settings

    @classmethod
    def from_json_dict(
        cls, data: dict[str, Any], *, window: Mapping[str, Any],
    ) -> ReferenceCurve:
        return cls(
            genre=str(data["genre"]),
            label=str(data["label"]),
            n_tracks=int(data["n_tracks"]),
            ceiling_hz=float(data["ceiling_hz"]),
            band_edges_hz=tuple(float(e) for e in data["band_edges_hz"]),
            median_db=tuple(float(v) for v in data["median_db"]),
            p25_db=tuple(float(v) for v in data["p25_db"]),
            p75_db=tuple(float(v) for v in data["p75_db"]),
            code_version=str(data["code_version"]),
            format_version=str(data["format_version"]),
            window=dict(window),
        )


def _curves_dir(curves_dir: Path | str | None) -> Path:
    return Path(curves_dir) if curves_dir is not None else CURVES_DIR


def load_manifest(curves_dir: Path | str | None = None) -> dict[str, Any]:
    """The curves manifest, or an empty one when none exists. The manifest is
    the index: a curve file it does not list is not a shipped curve."""
    path = _curves_dir(curves_dir) / MANIFEST_NAME
    if not path.is_file():
        return {"curves": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def available_genres(curves_dir: Path | str | None = None) -> list[str]:
    """Slugs of every genre with a shipped curve, sorted."""
    return sorted(load_manifest(curves_dir).get("curves", {}))


def load_reference_curve(
    genre: str, curves_dir: Path | str | None = None,
) -> ReferenceCurve | None:
    """The shipped curve for ``genre`` (matched by :func:`genre_slug`), or
    ``None`` when there is none. Never a nearest match: a guessed genre is a
    comparison against something the song never claimed to be.

    Raises ``KeyError`` when the manifest records no ``window`` or the curve no
    ``format_version``: nothing would then show how the curve was measured.
    """
    slug = genre_slug(genre)
    manifest = load_manifest(curves_dir)
    entry = manifest.get("curves", {}).get(slug)
    if entry is None:
        return None
    path = _curves_dir(curves_dir) / entry["file"]
    return ReferenceCurve.from_json_dict(
        json.loads(path.read_text(encoding="utf-8")), window=manifest["window"],
    )


def _refuse_other_settings(reference: ReferenceCurve) -> None:
    """Raise ``ValueError``, naming each difference, when ``reference`` was not
    written in this format or measured the way a master is measured now."""
    differences = []
    if reference.format_version != CURVE_FORMAT_VERSION:
        differences.append(
            f"format_version is {reference.format_version!r}, this version "
            f"reads {CURVE_FORMAT_VERSION!r}"
        )
    now = ltas_settings()
    for key in sorted(set(now) | set(reference.window)):
        made_with, measured_with = reference.window.get(key), now.get(key)
        if made_with != measured_with:
            differences.append(
                f"window {key} is {made_with!r}, a master is measured at "
                f"{measured_with!r}"
            )
    if differences:
        raise ValueError(
            f"the {reference.genre!r} curve was made at other settings: "
            + "; ".join(differences)
            + ". Re-run tools/build_reference_curves.py"
        )


def compare_to_reference(
    measured: np.ndarray, reference: ReferenceCurve, *, sample_rate: int,
) -> ReferenceCurveDelta:
    """Per-band dB delta of a measured LTAS against a reference curve.

    ``measured`` is :func:`long_term_average_spectrum` output for audio at
    ``sample_rate``. Both sides are normalised to their own band-summed total
    before subtracting, so the delta is level-invariant. The reference's
    quartiles ride along, shifted by the same normalisation, so a reader can
    tell a delta inside the genre's own spread from one outside it.

    Raises ``ValueError`` when the curve was written in another format or
    measured with another window (the message names each setting that differs),
    and when the two were measured on different grids (a
    capture whose Nyquist falls below the analysis ceiling has fewer bands),
    because comparing band ``k`` of one grid with band ``k`` of another
    compares different frequencies.
    """
    _refuse_other_settings(reference)
    edges = bark_edges_hz(sample_rate)
    ref_edges = np.asarray(reference.band_edges_hz, dtype=np.float64)
    if edges.shape != ref_edges.shape or not np.allclose(edges, ref_edges):
        raise ValueError(
            f"band grid mismatch: the capture at {sample_rate} Hz has "
            f"{len(edges) - 1} Bark bands up to {edges[-1]:.0f} Hz, the "
            f"{reference.genre!r} curve has {len(ref_edges) - 1} up to "
            f"{ref_edges[-1]:.0f} Hz"
        )
    measured_db = to_band_db(measured)
    ref_median = np.asarray(reference.median_db, dtype=np.float64)
    # Re-normalise defensively: a curve written by the generator already sums
    # to 0 dB, and this makes R7 hold for any curve regardless.
    offset = 10.0 * np.log10(np.sum(10.0 ** (ref_median / 10.0)))
    ref_db = ref_median - offset
    p25 = np.asarray(reference.p25_db, dtype=np.float64) - offset
    p75 = np.asarray(reference.p75_db, dtype=np.float64) - offset
    bands = tuple(
        ReferenceBandDelta(
            lower_hz=float(edges[k]),
            upper_hz=float(edges[k + 1]),
            measured_db=float(measured_db[k]),
            reference_db=float(ref_db[k]),
            delta_db=float(measured_db[k] - ref_db[k]),
            reference_p25_db=float(p25[k]),
            reference_p75_db=float(p75[k]),
        )
        for k in range(len(edges) - 1)
    )
    return ReferenceCurveDelta(
        genre=reference.genre,
        reference_label=reference.label,
        n_tracks=reference.n_tracks,
        ceiling_hz=float(edges[-1]),
        normalisation=NORMALISATION,
        curve_code_version=reference.code_version,
        bands=bands,
    )


__all__ = [
    "CURVE_FORMAT_VERSION",
    "CURVES_DIR",
    "LTAS_HOP",
    "LTAS_N_FFT",
    "LTAS_WINDOW",
    "MANIFEST_NAME",
    "NORMALISATION",
    "ReferenceCurve",
    "available_genres",
    "compare_to_reference",
    "genre_slug",
    "load_manifest",
    "load_reference_curve",
    "long_term_average_spectrum",
    "ltas_settings",
    "to_band_db",
]
