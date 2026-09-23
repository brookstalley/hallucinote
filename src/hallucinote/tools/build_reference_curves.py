"""Build the per-genre tonal-balance reference curves from a local corpus.

An offline maintainer tool, never on the analysis path. It reads a corpus the
maintainer already has on disk plus its metadata CSV, keeps only tracks whose
licence is on the allow-list and whose bit rate clears the floor, measures each
survivor's long-term Bark spectrum with the SAME function the analysis uses on a
master (``hallucinote.audio.reference.long_term_average_spectrum``), and writes
per genre the median of those spectra:

    <out>/<genre-slug>.json   the curve: median + quartiles per Bark band
    <out>/manifest.json       the index the analysis reads, plus provenance:
                              every contributing track, the rejection counts,
                              the settings and the code version
    <out>/ATTRIBUTION.md      the credit CC BY requires, one line per track

Nothing else ships: no audio, and no single track's spectrum. A genre with
fewer than ``MIN_TRACKS_PER_CURVE`` survivors emits no curve and is named in the
manifest as under-populated.

Licences are an ALLOW-list. Only CC0 and CC BY (any version) pass. A licence
carrying NC, ND or SA is excluded, and so is any string this parser does not
recognise — an unknown licence is never admitted by default. Unrecognised
strings are counted in the manifest so the parser can be extended on evidence.

Metadata comes in either of two shapes, detected from the header:

* the FMA research dataset's ``fma_metadata/tracks.csv`` — a two-level header
  (``track.license``, ``track.bit_rate``, ``track.genre_top``, ``track.title``,
  ``artist.name``) with ``track_id`` as the index; audio is found at FMA's
  ``<corpus>/<first three digits>/<six-digit id>.mp3`` layout;
* a flat CSV with the columns ``track_id``, ``licence`` (or ``license``),
  ``bit_rate`` (bits per second, as FMA records it) and ``genre``, plus optional
  ``artist``, ``title``, ``source`` and ``path`` (relative to ``--corpus``).

Re-running over the same corpus reproduces every output byte for byte: no
timestamps, a fixed track order, rounded floats.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from hallucinote.audio import bark as _bark_module, reference as _reference_module
from hallucinote.audio.bark import BARK_EDGES_HZ, bark_edges_hz
from hallucinote.audio.onsets import to_mono
from hallucinote.audio.reference import (
    CURVE_FORMAT_VERSION,
    CURVES_DIR,
    LTAS_HOP,
    LTAS_N_FFT,
    LTAS_WINDOW,
    MANIFEST_NAME,
    NORMALISATION,
    genre_slug,
    long_term_average_spectrum,
    to_band_db,
)

# A median over fewer tracks reflects those arrangements more than their genre.
# A judgement, not a measured threshold: the per-band spread the curves record
# is the evidence that would move it.
MIN_TRACKS_PER_CURVE = 30
# How many survivors a genre's curve is built from when more are available.
DEFAULT_MAX_PER_GENRE = 50
# Below this an MP3's encoder lowpass and artefacts intrude on the spectrum.
MIN_BIT_RATE_BPS = 192_000
ALLOWED_LICENCE_TIERS = ("CC0", "CC BY")

_ROUND = 4  # decimal places for every emitted dB value

# Rejection reasons, in the order they are tested.
R_LICENCE_NC = "licence_nc"
R_LICENCE_ND = "licence_nd"
R_LICENCE_SA = "licence_sa"
R_LICENCE_UNRECOGNISED = "licence_unrecognised"
R_BIT_RATE_UNPARSEABLE = "bit_rate_unparseable"
R_BIT_RATE_BELOW_FLOOR = "bit_rate_below_floor"
R_NO_GENRE = "no_genre"
R_AUDIO_MISSING = "audio_missing"
R_AUDIO_UNREADABLE = "audio_unreadable"
R_SAMPLE_RATE = "sample_rate_below_ceiling"
R_SILENT = "silent"
R_BAND_EMPTY = "band_empty"

# The full grid every curve covers: what `bark_edges_hz` returns at any sample
# rate whose Nyquist clears the top Bark edge (44.1 and 48 kHz both do).
_FULL_GRID_HZ = np.asarray(BARK_EDGES_HZ, dtype=np.float64)

_VERSION_RE = re.compile(r"^\d+(?:\.\d+)*$")
# Words a CC licence title carries besides its elements and version. A closed
# set on purpose: a word outside it makes the string unrecognised, and a ported
# jurisdiction ("Attribution 3.0 Germany") is excluded until someone adds it.
_LICENCE_FILLER = frozenset({
    "creative", "commons", "license", "licence", "international", "unported",
    "generic", "universal", "united", "states", "us", "public", "domain",
    "dedication",
})
_CC_URL_RE = re.compile(
    r"creativecommons\.org/(licenses|publicdomain)/([a-z0-9-]+)/"
)


def classify_licence(text: str | None) -> tuple[str | None, str | None]:
    """``(tier, None)`` for an admitted licence, ``(None, reason)`` otherwise.

    Tiers are ``"CC0"`` and ``"CC BY"``. Exclusions are tested first, so a
    BY-NC-SA licence reports as NC whatever else it carries; anything that is
    neither excluded nor recognised is ``licence_unrecognised``.
    """
    s = (text or "").strip().lower()
    if not s:
        return None, R_LICENCE_UNRECOGNISED
    url = _CC_URL_RE.search(s)
    if url is not None:
        kind, elements = url.group(1), url.group(2).split("-")
        if kind == "publicdomain":
            return ("CC0", None) if elements == ["zero"] else (None, R_LICENCE_UNRECOGNISED)
        tokens = elements
    else:
        tokens = re.findall(r"[a-z0-9]+(?:\.[0-9]+)*", s)
    joined = "".join(t for t in tokens if not _VERSION_RE.match(t))
    token_set = set(tokens)
    if "nc" in token_set or "noncommercial" in joined:
        return None, R_LICENCE_NC
    if "nd" in token_set or "noderiv" in joined:
        return None, R_LICENCE_ND
    if "sa" in token_set or "sharealike" in joined:
        return None, R_LICENCE_SA
    core = [
        t for t in tokens
        if t not in _LICENCE_FILLER and not _VERSION_RE.match(t) and t != "cc"
    ]
    if core == ["cc0"]:
        return "CC0", None
    if core in (["attribution"], ["by"]):
        return "CC BY", None
    return None, R_LICENCE_UNRECOGNISED


def parse_bit_rate(raw: str | None) -> tuple[int | None, str | None]:
    """``(bps, None)`` when the rate clears the floor, ``(None, reason)`` when
    it does not or cannot be read. Bits per second, as FMA records it."""
    try:
        bps = int(float((raw or "").strip()))
    except ValueError:
        return None, R_BIT_RATE_UNPARSEABLE
    if bps < MIN_BIT_RATE_BPS:
        return None, R_BIT_RATE_BELOW_FLOOR
    return bps, None


@dataclass(frozen=True)
class TrackRow:
    track_id: str
    artist: str
    title: str
    licence: str
    bit_rate: str
    genre: str
    source: str
    path: Path


def _fma_audio_path(corpus: Path, track_id: str) -> Path:
    tid = f"{int(track_id):06d}"
    return corpus / tid[:3] / f"{tid}.mp3"


def read_metadata(metadata: Path, corpus: Path, dataset: str) -> list[TrackRow]:
    """Every row of ``metadata`` as a :class:`TrackRow`, in file order."""
    with metadata.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    if not rows:
        return []
    is_fma = (
        len(rows) >= 3 and rows[0] and rows[0][0] == ""
        and rows[2] and rows[2][0] == "track_id"
    )
    if is_fma:
        keys = [
            f"{top}.{field}" if top else field
            for top, field in zip(rows[0], rows[1], strict=False)
        ]
        body = rows[3:]

        def get(rec: dict[str, str], *names: str) -> str:
            for n in names:
                if n in rec:
                    return rec[n]
            return ""

        out = []
        for raw in body:
            if not raw or not raw[0].strip():
                continue
            rec = dict(zip(keys, raw, strict=False))
            tid = raw[0].strip()
            out.append(TrackRow(
                track_id=tid,
                artist=get(rec, "artist.name"),
                title=get(rec, "track.title"),
                licence=get(rec, "track.license"),
                bit_rate=get(rec, "track.bit_rate"),
                genre=get(rec, "track.genre_top"),
                source=dataset,
                path=_fma_audio_path(corpus, tid),
            ))
        return out

    header = [h.strip().lower() for h in rows[0]]
    missing = {"track_id", "bit_rate", "genre"} - set(header)
    if not {"licence", "license"} & set(header):
        missing.add("licence")
    if missing:
        raise ValueError(
            f"{metadata}: not FMA's tracks.csv, and missing the flat-CSV "
            f"column(s) {sorted(missing)}"
        )
    out = []
    for raw in rows[1:]:
        if not raw or not any(c.strip() for c in raw):
            continue
        rec = {h: v.strip() for h, v in zip(header, raw, strict=False)}
        tid = rec["track_id"]
        path = (
            corpus / rec["path"] if rec.get("path")
            else _fma_audio_path(corpus, tid)
        )
        out.append(TrackRow(
            track_id=tid,
            artist=rec.get("artist", ""),
            title=rec.get("title", ""),
            licence=rec.get("licence") or rec.get("license", ""),
            bit_rate=rec["bit_rate"],
            genre=rec["genre"],
            source=rec.get("source") or dataset,
            path=path,
        ))
    return out


def _measure(path: Path) -> tuple[np.ndarray | None, str | None]:
    """A track's LTAS, or the reason it has none."""
    if not path.is_file():
        return None, R_AUDIO_MISSING
    try:
        audio, sr = sf.read(str(path), dtype="float64", always_2d=True)
    except (RuntimeError, OSError, ValueError):
        return None, R_AUDIO_UNREADABLE
    # The curve must cover the whole grid: a source whose Nyquist falls below
    # the analysis ceiling would contribute fewer bands than the curve has.
    if bark_edges_hz(sr)[-1] < _FULL_GRID_HZ[-1]:
        return None, R_SAMPLE_RATE
    # The analysis mono-sums a master the same way, so both sides of the
    # comparison fold stereo identically.
    mono = to_mono(audio) if audio.shape[1] == 2 else audio.mean(axis=1)
    try:
        ltas = long_term_average_spectrum(mono, int(sr))
    except ValueError:
        return None, R_SILENT
    # A band with no energy at all has no dB value, and one such track would
    # drag its band's median toward -inf. Real program material never does
    # this; a track that does is not a reference for anything.
    if np.any(ltas <= 0.0):
        return None, R_BAND_EMPTY
    return ltas, None


def _selection_key(track_id: str) -> str:
    """A stable, id-order-independent shuffle: survivors are taken in the order
    of their id's hash, so a capped genre samples across the whole corpus rather
    than its oldest uploads."""
    return hashlib.sha256(track_id.encode("utf-8")).hexdigest()


def code_version() -> str:
    """Content hash of the code a curve depends on: the Bark grid, the LTAS and
    this generator. Any change there can change the curves; nothing else can."""
    digest = hashlib.sha256()
    for module in (_bark_module, _reference_module, sys.modules[__name__]):
        path = Path(module.__file__ or "")
        digest.update(path.name.encode("utf-8") + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return digest.hexdigest()[:12]


def _r(values: Iterable[float]) -> list[float]:
    return [round(float(v), _ROUND) for v in values]


def _dump(obj: Any) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def build_curves(
    rows: Sequence[TrackRow],
    out_dir: Path,
    *,
    max_per_genre: int = DEFAULT_MAX_PER_GENRE,
    min_tracks: int = MIN_TRACKS_PER_CURVE,
) -> dict[str, Any]:
    """Filter, measure, aggregate and write. Returns the manifest written."""
    if min_tracks < MIN_TRACKS_PER_CURVE:
        raise ValueError(
            f"min_tracks={min_tracks} is below the {MIN_TRACKS_PER_CURVE}-track "
            "floor under which a median reflects its tracks, not their genre"
        )
    if max_per_genre < min_tracks:
        raise ValueError(f"max_per_genre={max_per_genre} is below min_tracks={min_tracks}")

    rejected: Counter[str] = Counter()
    unrecognised: Counter[str] = Counter()
    candidates: dict[str, list[tuple[TrackRow, str]]] = {}
    labels: dict[str, str] = {}
    for row in rows:
        tier, reason = classify_licence(row.licence)
        if reason is not None:
            rejected[reason] += 1
            if reason == R_LICENCE_UNRECOGNISED:
                unrecognised[row.licence.strip()] += 1
            continue
        _bps, reason = parse_bit_rate(row.bit_rate)
        if reason is not None:
            rejected[reason] += 1
            continue
        slug = genre_slug(row.genre or "")
        if not slug:
            rejected[R_NO_GENRE] += 1
            continue
        labels.setdefault(slug, row.genre.strip())
        assert tier is not None
        candidates.setdefault(slug, []).append((row, tier))

    edges = _FULL_GRID_HZ
    version = code_version()
    curves: dict[str, Any] = {}
    under_populated: dict[str, int] = {}
    tracks_by_genre: dict[str, list[dict[str, str]]] = {}
    candidate_counts: dict[str, int] = {}
    for slug in sorted(candidates):
        pool = sorted(candidates[slug], key=lambda rt: _selection_key(rt[0].track_id))
        candidate_counts[slug] = len(pool)
        used: list[tuple[TrackRow, str, np.ndarray]] = []
        for row, tier in pool:
            if len(used) >= max_per_genre:
                break
            ltas, reason = _measure(row.path)
            if reason is not None:
                rejected[reason] += 1
                continue
            assert ltas is not None
            used.append((row, tier, ltas))
        if len(used) < min_tracks:
            under_populated[slug] = len(used)
            continue
        # Manifest order is by track id (numeric ids numerically), independent
        # of the selection order.
        used.sort(key=lambda u: (len(u[0].track_id), u[0].track_id))
        per_track_db = np.stack([to_band_db(u[2]) for u in used])
        median = np.median(per_track_db, axis=0)
        p25, p75 = np.percentile(per_track_db, [25, 75], axis=0)
        # Re-normalise the median curve to its own total so it reads on the
        # same footing as each measured spectrum; the quartiles move with it.
        offset = 10.0 * np.log10(np.sum(10.0 ** (median / 10.0)))
        curve = {
            "format_version": CURVE_FORMAT_VERSION,
            "genre": slug,
            "label": labels[slug],
            "n_tracks": len(used),
            "ceiling_hz": float(edges[-1]),
            "band_edges_hz": [float(e) for e in edges],
            "normalisation": NORMALISATION,
            "median_db": _r(median - offset),
            "p25_db": _r(p25 - offset),
            "p75_db": _r(p75 - offset),
            "code_version": version,
        }
        file_name = f"{slug}.json"
        curves[slug] = {"file": file_name, "label": labels[slug], "n_tracks": len(used)}
        tracks_by_genre[slug] = [
            {
                "track_id": row.track_id,
                "artist": row.artist,
                "title": row.title,
                "licence": row.licence.strip(),
                "licence_tier": tier,
                "source": row.source,
            }
            for row, tier, _ltas in used
        ]
        (out_dir / file_name).write_text(_dump(curve), encoding="utf-8")

    manifest: dict[str, Any] = {
        "format_version": CURVE_FORMAT_VERSION,
        "status": "generated" if curves else "no genre reached the track floor",
        "code_version": version,
        "ceiling_hz": float(edges[-1]),
        "band_edges_hz": [float(e) for e in edges],
        "window": {
            "type": LTAS_WINDOW,
            "n_fft": LTAS_N_FFT,
            "hop": LTAS_HOP,
            "span": "whole file, mono sum",
        },
        "normalisation": NORMALISATION,
        "aggregate": "per-band median; quartiles recorded beside it",
        "allowed_licence_tiers": list(ALLOWED_LICENCE_TIERS),
        "min_bit_rate_bps": MIN_BIT_RATE_BPS,
        "min_tracks_per_curve": min_tracks,
        "max_tracks_per_curve": max_per_genre,
        "curves": curves,
        "under_populated": under_populated,
        "candidates_per_genre": candidate_counts,
        "rejected": dict(sorted(rejected.items())),
        "unrecognised_licences": dict(sorted(unrecognised.items())),
        "tracks": tracks_by_genre,
    }
    (out_dir / MANIFEST_NAME).write_text(_dump(manifest), encoding="utf-8")
    (out_dir / "ATTRIBUTION.md").write_text(
        _attribution(curves, tracks_by_genre), encoding="utf-8"
    )
    return manifest


def _attribution(curves: dict[str, Any], tracks: dict[str, list[dict[str, str]]]) -> str:
    lines = [
        "# Reference curve attribution",
        "",
        "The tonal-balance reference curves in this directory are per-band "
        "medians of the long-term spectra of the recordings below. No audio "
        "and no single recording's spectrum is distributed. Generated by "
        "`hallucinote.tools.build_reference_curves`; do not edit by hand.",
        "",
    ]
    if not curves:
        lines += ["No curves have been generated.", ""]
    for slug in sorted(curves):
        lines += [f"## {curves[slug]['label']} (`{slug}.json`)", ""]
        for t in tracks[slug]:
            lines.append(
                f"- \"{t['title']}\" by {t['artist']} — {t['licence']} — "
                f"{t['source']} track {t['track_id']}"
            )
        lines.append("")
    return "\n".join(lines)


def build_and_publish(
    rows: Sequence[TrackRow], out_dir: Path, **kwargs: Any,
) -> dict[str, Any]:
    """Build into a staging directory beside ``out_dir`` and publish only a
    COMPLETE run. The shipped curves are read by every analysis of a song with a
    declared genre, so a failed or interrupted run must leave them exactly as
    they were: new curve files land first, stale ones are removed next, and the
    manifest — the index the analysis trusts — is replaced last."""
    staging = Path(tempfile.mkdtemp(prefix=".reference-curves-", dir=out_dir.parent))
    try:
        manifest = build_curves(rows, staging, **kwargs)
        for item in sorted(staging.iterdir()):
            if item.name != MANIFEST_NAME:
                os.replace(item, out_dir / item.name)
        _clear_previous(out_dir, keep={e["file"] for e in manifest["curves"].values()})
        os.replace(staging / MANIFEST_NAME, out_dir / MANIFEST_NAME)
        return manifest
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _clear_previous(
    out_dir: Path, *, keep: set[str] | frozenset[str] = frozenset(),
) -> None:
    """Remove the curve files the previous manifest listed, so a genre that has
    since fallen under the floor does not leave a stale curve behind. Only files
    the manifest names are touched."""
    path = out_dir / MANIFEST_NAME
    if not path.is_file():
        return
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return
    for entry in previous.get("curves", {}).values():
        name = str(entry.get("file", ""))
        if name and "/" not in name and name != MANIFEST_NAME and name not in keep:
            (out_dir / name).unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="build_reference_curves",
        description=(
            "Build per-genre tonal-balance reference curves from a local, "
            "licence-filtered corpus. Only CC0 and CC BY tracks at "
            f">= {MIN_BIT_RATE_BPS // 1000} kbit/s are used; a genre needs "
            f">= {MIN_TRACKS_PER_CURVE} of them."
        ),
    )
    parser.add_argument("--corpus", required=True, type=Path,
                        help="root of the local audio corpus (e.g. fma_large/)")
    parser.add_argument("--metadata", required=True, type=Path,
                        help="FMA's tracks.csv, or a flat CSV (see module docs)")
    parser.add_argument("--out", type=Path, default=CURVES_DIR,
                        help="output directory (default: the shipped reference_curves/)")
    parser.add_argument("--dataset", default="FMA",
                        help="source-dataset name recorded per track (default: FMA)")
    parser.add_argument("--max-per-genre", type=int, default=DEFAULT_MAX_PER_GENRE,
                        help=f"tracks per curve when more survive (default {DEFAULT_MAX_PER_GENRE})")
    args = parser.parse_args(argv)

    if not args.corpus.is_dir():
        print(f"error: --corpus {args.corpus} is not a directory", file=sys.stderr)
        return 2
    if not args.metadata.is_file():
        print(f"error: --metadata {args.metadata} is not a file", file=sys.stderr)
        return 2
    try:
        rows = read_metadata(args.metadata, args.corpus, args.dataset)
        args.out.mkdir(parents=True, exist_ok=True)
        manifest = build_and_publish(rows, args.out, max_per_genre=args.max_per_genre)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"{len(rows)} metadata rows; curves written to {args.out}")
    for slug, entry in sorted(manifest["curves"].items()):
        print(f"  {slug}: {entry['n_tracks']} tracks")
    for slug, n in sorted(manifest["under_populated"].items()):
        print(f"  {slug}: under-populated ({n} < {MIN_TRACKS_PER_CURVE}), no curve")
    for reason, n in manifest["rejected"].items():
        print(f"  rejected {reason}: {n}")
    return 0


if __name__ == "__main__":  # pragma: no cover - console entry
    raise SystemExit(main())
