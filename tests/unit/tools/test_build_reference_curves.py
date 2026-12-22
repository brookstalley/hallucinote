"""The reference-curve generator (#261): licence and bit-rate filtering, the
30-track floor, provenance, and byte-identical reproduction.

Synthetic fixtures only. The corpus is a directory of short noise WAVs and the
metadata a flat CSV; no real corpus is downloaded or needed.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from hallucinote.audio.bark import BARK_EDGES_HZ
from hallucinote.audio.reference import LTAS_N_FFT, ltas_settings
from hallucinote.tools import build_reference_curves as B

_SR = 44_100
_N_BANDS = len(BARK_EDGES_HZ) - 1
_FIELDS = ["track_id", "artist", "title", "licence", "bit_rate", "genre", "path"]


def _noise_wav(path: Path, seed: int, *, tilt: float = 0.0, sr: int = _SR) -> None:
    rng = np.random.default_rng(seed)
    n = sr // 2
    x = rng.standard_normal(n)
    if tilt:
        spec = np.fft.rfft(x)
        f = np.maximum(np.fft.rfftfreq(n, 1.0 / sr), 20.0)
        x = np.fft.irfft(spec * (f / 1000.0) ** (tilt / 6.02), n=n)
    x = 0.2 * x / np.max(np.abs(x))
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), np.stack([x, x], axis=1), sr, subtype="FLOAT")


def _row(tid: int, genre: str, *, licence: str = "CC BY 4.0",
         bit_rate: str = "320000", path: str | None = None) -> dict[str, str]:
    return {
        "track_id": str(tid),
        "artist": f"Artist {tid}",
        "title": f"Title {tid}",
        "licence": licence,
        "bit_rate": bit_rate,
        "genre": genre,
        "path": path if path is not None else f"audio/{tid}.wav",
    }


def _write_csv(path: Path, rows: list[dict[str, str]]) -> Path:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=_FIELDS)
        w.writeheader()
        w.writerows(rows)
    return path


@pytest.fixture(scope="module")
def corpus(tmp_path_factory) -> Path:
    """Audio for track ids 1..80: 1..40 lightly tilted one way, 41..80 the
    other, so two genres give two distinct curves."""
    root = tmp_path_factory.mktemp("corpus")
    for tid in range(1, 81):
        _noise_wav(root / "audio" / f"{tid}.wav", seed=tid,
                   tilt=-3.0 if tid <= 40 else 1.5)
    return root


# Every rejection the filter owes, one row each, all in a genre that would
# otherwise make a curve — so a leak shows up as a contributing track.
_REJECTS = [
    (_row(901, "Rock", licence="Attribution-NonCommercial 4.0 International"), "licence_nc"),
    (_row(902, "Rock", licence="Attribution-NoDerivatives 4.0 International"), "licence_nd"),
    (_row(903, "Rock", licence="Attribution-ShareAlike 3.0 Unported"), "licence_sa"),
    (_row(904, "Rock", licence="Free Art License 1.3"), "licence_unrecognised"),
    (_row(905, "Rock", licence=""), "licence_unrecognised"),
    (_row(906, "Rock", bit_rate="128000"), "bit_rate_below_floor"),
    (_row(907, "Rock", bit_rate="unknown"), "bit_rate_unparseable"),
    (_row(908, ""), "no_genre"),
]


def _fixture_rows() -> list[dict[str, str]]:
    rows = []
    # 30 Rock survivors, alternating the two admitted tiers.
    for tid in range(1, 31):
        rows.append(_row(tid, "Rock", licence="CC0 1.0 Universal" if tid % 2 else "CC BY 4.0"))
    # 29 Jazz survivors: one short of the floor.
    for tid in range(41, 70):
        rows.append(_row(tid, "Jazz", licence="Attribution 3.0 International"))
    rows += [r for r, _reason in _REJECTS]
    return rows


def _run(corpus: Path, tmp: Path, name: str, rows: list[dict[str, str]], *extra: str) -> Path:
    out = tmp / name
    meta = _write_csv(tmp / f"{name}.csv", rows)
    assert B.main(["--corpus", str(corpus), "--metadata", str(meta),
                   "--out", str(out), *extra]) == 0
    return out


@pytest.mark.parametrize(("text", "tier", "reason"), [
    ("CC0 1.0 Universal", "CC0", None),
    ("https://creativecommons.org/publicdomain/zero/1.0/", "CC0", None),
    ("Creative Commons Attribution 4.0 International", "CC BY", None),
    ("Attribution 3.0 United States", "CC BY", None),
    ("CC BY 2.0", "CC BY", None),
    ("http://creativecommons.org/licenses/by/4.0/", "CC BY", None),
    ("Attribution-NonCommercial-ShareAlike 3.0 International", None, "licence_nc"),
    ("Attribution-Noncommercial-Share Alike 3.0 United States", None, "licence_nc"),
    ("CC BY-NC-ND 4.0", None, "licence_nc"),
    ("Attribution-NoDerivatives 4.0 International", None, "licence_nd"),
    ("http://creativecommons.org/licenses/by-nd/3.0/", None, "licence_nd"),
    ("Attribution-ShareAlike 4.0 International", None, "licence_sa"),
    ("CC BY-SA 3.0", None, "licence_sa"),
    ("Free Art License 1.3", None, "licence_unrecognised"),
    ("Public Domain Mark 1.0", None, "licence_unrecognised"),
    ("FMA-Limited: Download Only", None, "licence_unrecognised"),
    ("Attribution 3.0 Germany", None, "licence_unrecognised"),
    ("http://creativecommons.org/publicdomain/mark/1.0/", None, "licence_unrecognised"),
    ("", None, "licence_unrecognised"),
    (None, None, "licence_unrecognised"),
])
def test_licences_pass_only_on_the_allow_list(text, tier, reason):
    assert B.classify_licence(text) == (tier, reason)


@pytest.mark.parametrize(("raw", "expected"), [
    ("320000", (320000, None)),
    ("192000", (192000, None)),
    ("191999", (None, "bit_rate_below_floor")),
    ("128000", (None, "bit_rate_below_floor")),
    ("", (None, "bit_rate_unparseable")),
    ("n/a", (None, "bit_rate_unparseable")),
])
def test_bit_rate_floor(raw, expected):
    assert B.parse_bit_rate(raw) == expected


def test_a_genre_at_the_floor_ships_and_one_below_it_is_named_not_shipped(corpus, tmp_path):
    out = _run(corpus, tmp_path, "run", _fixture_rows())
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))

    assert sorted(manifest["curves"]) == ["rock"]
    assert (out / "rock.json").is_file()
    assert not (out / "jazz.json").exists()
    assert manifest["under_populated"] == {"jazz": 29}

    contributing = {t["track_id"] for t in manifest["tracks"]["rock"]}
    assert contributing == {str(t) for t in range(1, 31)}
    assert {t["licence_tier"] for t in manifest["tracks"]["rock"]} == {"CC0", "CC BY"}


def test_every_rejection_is_dropped_and_counted(corpus, tmp_path):
    out = _run(corpus, tmp_path, "run", _fixture_rows())
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    expected: dict[str, int] = {}
    for _row_, reason in _REJECTS:
        expected[reason] = expected.get(reason, 0) + 1
    assert manifest["rejected"] == expected
    assert manifest["unrecognised_licences"] == {"": 1, "Free Art License 1.3": 1}
    shipped_ids = {t["track_id"] for ts in manifest["tracks"].values() for t in ts}
    assert not shipped_ids & {r["track_id"] for r, _ in _REJECTS}
    attribution = (out / "ATTRIBUTION.md").read_text(encoding="utf-8")
    for r, _ in _REJECTS:
        assert f"track {r['track_id']}" not in attribution


def test_the_curve_is_an_aggregate_bounded_at_the_ceiling(corpus, tmp_path):
    """R3 + R4: only per-band statistics ship, the bound is stated, and the
    manifest carries the provenance R5 asks for."""
    out = _run(corpus, tmp_path, "run", _fixture_rows())
    curve = json.loads((out / "rock.json").read_text(encoding="utf-8"))
    assert set(curve) == {
        "format_version", "genre", "label", "n_tracks", "ceiling_hz",
        "band_edges_hz", "normalisation", "median_db", "p25_db", "p75_db",
        "code_version",
    }
    assert curve["n_tracks"] == 30
    assert curve["ceiling_hz"] == 15500.0 == curve["band_edges_hz"][-1]
    for key in ("median_db", "p25_db", "p75_db"):
        assert len(curve[key]) == _N_BANDS
    # Re-normalised to its own total: the median's shares sum to 1.
    assert sum(10 ** (v / 10) for v in curve["median_db"]) == pytest.approx(1.0, abs=1e-3)
    assert all(lo <= mid <= hi for lo, mid, hi in
               zip(curve["p25_db"], curve["median_db"], curve["p75_db"], strict=True))

    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    for key in ("code_version", "window", "normalisation", "ceiling_hz"):
        assert manifest[key], key
    assert manifest["window"] == ltas_settings()
    assert manifest["window"]["n_fft"] == LTAS_N_FFT
    track = manifest["tracks"]["rock"][0]
    assert set(track) == {"track_id", "artist", "title", "licence", "licence_tier", "source"}
    assert track["source"] == "FMA"


def test_two_runs_over_the_same_corpus_are_byte_identical(corpus, tmp_path):
    a = _run(corpus, tmp_path, "a", _fixture_rows())
    b = _run(corpus, tmp_path, "b", _fixture_rows())
    names = sorted(p.name for p in a.iterdir())
    assert names == sorted(p.name for p in b.iterdir())
    assert names == ["ATTRIBUTION.md", "manifest.json", "rock.json"]
    for name in names:
        assert (a / name).read_bytes() == (b / name).read_bytes(), name


def test_a_capped_genre_takes_the_cap(corpus, tmp_path):
    rows = [_row(tid, "Rock") for tid in range(1, 41)]
    out = _run(corpus, tmp_path, "cap", rows, "--max-per-genre", "30")
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["curves"]["rock"]["n_tracks"] == 30
    assert manifest["candidates_per_genre"] == {"rock": 40}


def test_missing_or_unreadable_audio_does_not_count_toward_the_floor(corpus, tmp_path):
    (corpus / "audio" / "broken.wav").write_bytes(b"not a wav")
    rows = [_row(tid, "Rock") for tid in range(1, 30)]
    rows.append(_row(500, "Rock", path="audio/absent.wav"))
    rows.append(_row(501, "Rock", path="audio/broken.wav"))
    out = _run(corpus, tmp_path, "gaps", rows)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["curves"] == {}
    assert manifest["under_populated"] == {"rock": 29}
    assert manifest["rejected"] == {"audio_missing": 1, "audio_unreadable": 1}


def test_a_source_below_the_ceiling_sample_rate_is_rejected(corpus, tmp_path):
    _noise_wav(corpus / "audio" / "lowsr.wav", seed=7, sr=22_050)
    rows = [_row(tid, "Rock") for tid in range(1, 31)]
    rows.append(_row(600, "Rock", path="audio/lowsr.wav"))
    out = _run(corpus, tmp_path, "lowsr", rows)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["rejected"] == {"sample_rate_below_ceiling": 1}
    assert manifest["curves"]["rock"]["n_tracks"] == 30


def test_a_genre_that_falls_under_the_floor_loses_its_old_curve(corpus, tmp_path):
    out = _run(corpus, tmp_path, "regen", _fixture_rows())
    assert (out / "rock.json").is_file()
    fewer = [_row(tid, "Rock") for tid in range(1, 30)]
    meta = _write_csv(tmp_path / "fewer.csv", fewer)
    assert B.main(["--corpus", str(corpus), "--metadata", str(meta), "--out", str(out)]) == 0
    assert not (out / "rock.json").exists()
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["curves"] == {}
    assert manifest["under_populated"] == {"rock": 29}


def test_a_failed_run_leaves_the_published_curves_untouched(corpus, tmp_path):
    """The shipped curves are read by every analysis with a declared genre, so a
    run that fails after reading its input (here a cap below the floor) must not
    have deleted them, and must leave no staging directory behind."""
    out = _run(corpus, tmp_path, "keep", _fixture_rows())
    before = {p.name: p.read_bytes() for p in out.iterdir()}
    meta = _write_csv(tmp_path / "again.csv", _fixture_rows())
    assert B.main(["--corpus", str(corpus), "--metadata", str(meta), "--out", str(out),
                   "--max-per-genre", "20"]) == 2
    assert {p.name: p.read_bytes() for p in out.iterdir()} == before
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".reference-curves-")]


def test_the_floor_cannot_be_lowered(tmp_path):
    with pytest.raises(ValueError, match="30-track floor"):
        B.build_curves([], tmp_path, min_tracks=29)


def test_fma_tracks_csv_is_read_with_its_two_level_header(tmp_path):
    meta = tmp_path / "tracks.csv"
    meta.write_text(
        ",artist,set,track,track,track,track\n"
        ",name,subset,bit_rate,genre_top,license,title\n"
        "track_id,,,,,,\n"
        "2,AWOL,small,256000,Hip-Hop,Attribution-NonCommercial-ShareAlike 3.0 International,Food\n"
        "140,Alec K. Redfearn,large,320000,Folk,Attribution 3.0 International,Queen Of The Wires\n",
        encoding="utf-8",
    )
    rows = B.read_metadata(meta, tmp_path / "fma_large", "FMA")
    assert [(r.track_id, r.artist, r.title, r.genre, r.bit_rate) for r in rows] == [
        ("2", "AWOL", "Food", "Hip-Hop", "256000"),
        ("140", "Alec K. Redfearn", "Queen Of The Wires", "Folk", "320000"),
    ]
    assert rows[0].licence.startswith("Attribution-NonCommercial")
    assert rows[1].path == tmp_path / "fma_large" / "000" / "000140.mp3"


def test_a_flat_csv_missing_a_required_column_is_refused(tmp_path, capsys):
    meta = tmp_path / "bad.csv"
    meta.write_text("track_id,genre,bit_rate\n1,Rock,320000\n", encoding="utf-8")
    assert B.main(["--corpus", str(tmp_path), "--metadata", str(meta),
                   "--out", str(tmp_path / "out")]) == 2
    assert "licence" in capsys.readouterr().err
