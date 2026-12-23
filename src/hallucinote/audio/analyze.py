"""``analyze_mix`` — the audio-analysis MVP's single entry point.

Reads a captures directory + a song's DB intent, runs the analyses
(per-stem loudness, master-bus contribution attribution, declared-send
reverb verification, and per-section loudness windowing) and returns a
populated ``MixReport``.

The MCP handler (``hallucinote_mcp.server_side.analysis``) is a thin
wrapper that resolves the song DB connection, calls this function,
serializes the report to JSON at
``songs/<slug>/analysis/<iso-ts>.json``, and returns the path.

Declared intent arrives as ARGUMENTS, never by reaching into the DB —
this module is DB-agnostic and does the work on the lists it is given.
The MCP handler resolves each from the song DB and passes it in:
``declared_reverb_sends`` (``sends.intended_rt60_s``),
``declared_envelopes`` (automation to verify), ``declared_image_controls``
(dialled stereo width and pan params), ``sections``, ``declared_energy`` and
``declared_speech`` (the dialogue track and its turns). The join is always
on capture ``surface_id``, which is why no DB import belongs here.

When a declared analysis has no intent to work from, it is emitted as a
structured ``skipped_analyses`` entry rather than silently absent — per
CLAUDE.md "Never silently drop a requirement."
"""
from __future__ import annotations

import dataclasses
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # Type-only: this module stays numpy-free at runtime (arrays arrive
    # pre-loaded from .io), but its "np.ndarray" annotations need the name.
    import numpy as np

from ..features.types import Segment
from ..paths import portable_path
from .alignment import CaptureSpan, measure_capture_span, trim_to_common_length
from .attribution import (
    band_attribution,
    find_master_overshoots,
    master_bus_attribution,
)
from .automation import DeclaredEnvelope, verify_envelope_realization
from .compare import diff_reports, ensure_comparable, resolve_baseline
from .cross_rhythm import (
    analyze_cross_rhythm_window,
    analyze_phasing_window,
    analyze_polymeter_window,
)
from .density import section_onset_density
from .energy import LOUDNESS, ONSET_DENSITY, SPECTRAL_CENTROID, realize_energy
from .imaging import measure_imaging
from .integrity import SurfaceIntegrity, measure_integrity
from .intelligibility import measure_intelligibility, sum_bed
from .io import CaptureSet, Surface, load_capture
from .levels import apply_stem_gains, live_fader_db
from .loudness import MIN_LOUDNESS_DURATION_S, measure_loudness
from .masking import analyze_masking_window
from .onsets import detect_onset_samples, to_mono
from .phase import PhaseRelation, measure_phase_relations
from .reconcile import (
    SumReconciliation,
    master_is_not_stem_sum,
    reconcile_stem_sum,
)
from .reference import (
    available_genres,
    compare_to_reference,
    genre_slug,
    load_reference_curve,
    long_term_average_spectrum,
)
from .report import (
    _MEASUREMENT_BASIS,
    IMAGE_AXES,
    SCHEMA_VERSION,
    EnergyRealization,
    EnvelopeVerification,
    Finding,
    ImageAxis,
    ImageControlRealization,
    MasterOvershoot,
    MixReport,
    PartCrossRhythm,
    PartTiming,
    Phasing,
    Polymeter,
    ReferenceCurveDelta,
    ReverbVerification,
    SectionEnergy,
    SectionMetrics,
    StemMetrics,
    TurnIntelligibility,
)
from .reverb import find_decay_onset, measure_return_rt60
from .section import (
    BeatSampleMap,
    SectionWindow,
    TempoSegment,
    WindowSlice,
    intersect_window,
    slice_audio,
)
from .stereo import measure_stereo
from .timbre import measure_timbre
from .timing import analyze_timing_window
from .transients import analyze_transients_window

# Product reporting floor for masking — pairs/bed below this masked fraction are
# noise, not signal, and are dropped from the report (the DSP itself returns the
# raw value; this is the integration-level "don't surface trivia" gate). The
# holistic interpreter still grades what survives against intent.
_MASKING_REPORTING_FLOOR = 0.15

# Product reporting floor for timing — parts whose onset-vs-grid confidence is
# below this are too transient-poor (pads, washes) to trust a feel reading on,
# so they're dropped from the report. Same integration-level "don't surface
# untrustworthy numbers" gate as the masking floor; the DSP returns every part
# with onsets and the interpreter grades what survives against intent.
_TIMING_MIN_CONFIDENCE = 0.25

# Product reporting floor for cross-rhythm. Mirrors the timing gate: a part
# whose pulse read is below this confidence (too sparse, or no clean pulse) is
# dropped from the report. Unlike timing, the LOW-confidence verdicts here
# (roll / rubato / low-confidence) are themselves informative — but they're the
# DSP's honest "I can't name this", not section-level evidence the interpreter
# acts on, so the same don't-surface-untrustworthy-numbers gate applies.
_CROSS_RHYTHM_MIN_CONFIDENCE = 0.25

# Product reporting floors for phasing (the two-part cross-rhythm pass). A pair
# only surfaces as phasing when its relative offset drifts both fast enough to
# matter (``DRIFT_FLOOR``, beats/cycle — locked or constant-offset pairs sit
# below it) AND cleanly enough to trust (``MIN_CONFIDENCE`` — a strong monotonic
# trend, not jittered noise). Both gates are needed: a constant phase offset can
# read a high trend correlation off detection jitter yet near-zero drift, so the
# drift floor is what rejects locked-but-offset parts.
_PHASING_DRIFT_FLOOR_BEATS = 0.02
_PHASING_MIN_CONFIDENCE = 0.6

# Product reporting floor for polymeter (two parts looping different cell
# lengths). A pair surfaces only when both cells resolved cleanly enough to
# trust — the confidence is the weaker part's accent-autocorrelation peak.
_POLYMETER_MIN_CONFIDENCE = 0.5

# DR-5 (ARR-7M3D) — the "notable inversion" surfacing gate for the
# energy-realization lens. How big a measured inversion (the magnitude of a
# wrong-direction rank flip) before /mix-review treats it as worth a producer
# question (vs DSP noise) is a PERCEPTUAL judgment, calibrated like
# _MASKING_REPORTING_FLOOR / _TIMING_MIN_CONFIDENCE — NOT guessed.
#
# PENDING CALIBRATION: Live was unattended this run, so the final value awaits a
# human-ear pass against the measured inversion distribution from a real
# sun-zone-done render (declared 0.25→1.0 across 9 sections). Until then this is
# the CONSERVATIVE SURFACE-EVERYTHING default (0.0): the lens records EVERY
# measured inversion as neutral evidence and /mix-review's intent gate (not a
# magnitude floor) decides what becomes a question. Surfacing-everything can
# never hide a real inversion; it only risks surfacing trivia, which the
# intent gate already filters. See .prawduct/operator-verification.md for the
# queued render-based calibration. The lens itself (energy.realize_energy)
# reports all inversions; this floor is the integration-level surfacing gate.
_ENERGY_INVERSION_SURFACING_FLOOR = 0.0


@dataclass(frozen=True)
class DeclaredReverbSend:
    """One declared dry→wet send with target RT60.

    The MCP handler builds these from ``sends.intended_rt60_s`` rows
    (``get_reverb_send_intents_for_song``). Callers invoking ``analyze_mix``
    directly can construct them by hand for synthetic-fixture work.
    """
    dry_track_id: str
    wet_return_track_id: str
    declared_rt60_s: float


@dataclass(frozen=True)
class RecognisedImageControl:
    """What one recognised parameter name sets, and where it is recognised.

    ``device_kinds`` lists the devices (``devices.kind``, Live's class display
    name) the name counts on; ``None`` means any device. It has no default: an
    entry that says nothing about where it applies would match everywhere,
    which is the reading that fabricates declarations (see
    :data:`IMAGE_CONTROLS`), so it must be written out.
    """
    axis: ImageAxis
    device_kinds: frozenset[str] | None


# Device parameters recognised as stereo-image controls, by exact name. The
# single home for recognition: the MCP handler collects by it and the report's
# scope note quotes it, so the two cannot disagree about what "recognised" means.
#
# A closed set of exact names, never a substring match: "Spread" on a
# Phaser-Flanger spreads notch frequencies WITHIN a channel and is no image
# control at all — mistaking it for one is the confusion that made a wet flanger
# read as stereo when the stem was bit-exact mono. Add a name only after
# confirming the parameter moves the L/R image.
#
# The position names are read off the parameter banks Live 12.4.5 itself ships
# for Push 2 (`MIDI Remote Scripts/Push2/custom_bank_definitions`), not off a
# probe of a running set:
#   ``Balance``   Utility's pan. The same bank's "Mid/Side Balance" is NOT
#                 recognised: it trades mid against side, which is neither a
#                 pan nor a width on the percentage scale the report quotes.
#   ``Pan``       Simpler's and Sampler's output pan.
#   ``Panorama``  Operator's output pan.
# Per-oscillator and per-engine pans ("Osc 1 Pan", "AMP1 Pan", Meld's engine
# pans) are deliberately absent: each places one voice inside the instrument,
# not the instrument in the field.
#
# The pan names are keyed on the devices their evidence covers because a bare
# "Pan" or "Balance" also appears on third-party plugins, whose centre may
# display as "0.00" or "50 %" and whose "Balance" may be a wet/dry mix: matched
# by name alone, every untouched instance would become a fabricated position
# declaration. Width applies to any device; its name has no such collision in
# the evidence.
IMAGE_CONTROLS: Mapping[str, RecognisedImageControl] = MappingProxyType({
    "Stereo Width": RecognisedImageControl("width", None),
    "Balance": RecognisedImageControl("position", frozenset({"Utility"})),
    "Pan": RecognisedImageControl("position", frozenset({"Simpler", "Sampler"})),
    "Panorama": RecognisedImageControl("position", frozenset({"Operator"})),
})

# Name -> axis, derived from the table above for callers that need only that.
IMAGE_CONTROL_PARAMETERS: Mapping[str, ImageAxis] = MappingProxyType(
    {name: control.axis for name, control in IMAGE_CONTROLS.items()}
)


def image_control_axis(device_kind: str | None, parameter_name: str) -> ImageAxis | None:
    """The axis a device parameter declares, or ``None`` when it is not a
    recognised image control on THAT device. The one recognition rule: the
    collector and the scope note both read it."""
    control = IMAGE_CONTROLS.get(parameter_name)
    if control is None:
        return None
    if control.device_kinds is not None and device_kind not in control.device_kinds:
        return None
    return control.axis


@dataclass(frozen=True)
class DeclaredImageControl:
    """One authored stereo-image control, to be read beside what the audio did.

    The MCP handler builds these from the song's dialled device parameters; this
    module stays DB-agnostic and joins on ``surface_id`` alone. ``declared_display``
    is carried verbatim rather than parsed to a number on purpose — the report
    quotes what the author wrote ("165 %", "50L"), and the *measurement* beside it
    is what carries the argument, so nothing depends on parsing a unit string.
    ``axis`` says which measurement that is: ``width`` for a width control,
    ``position`` for a pan.
    """
    surface_id: str
    device_name: str
    parameter_name: str
    declared_display: str
    axis: ImageAxis

    def __post_init__(self) -> None:
        if self.axis not in IMAGE_AXES:
            raise ValueError(
                f"DeclaredImageControl.axis={self.axis!r} must be one of "
                f"{IMAGE_AXES}"
            )


@dataclass(frozen=True)
class DeclaredSpeech:
    """The dialogue track, and where its lines are.

    ``surface_id`` is the capture surface (``track:N``) that carries the
    speech; ``turns_beats`` is one half-open ``(start_beat, end_beat)`` span
    per spoken line in song-absolute beats, in arrangement order. The MCP
    handler builds this from the named track's audio placements; a direct
    caller constructs it by hand. Every other stem in the capture is the bed.
    """
    surface_id: str
    turns_beats: tuple[tuple[float, float], ...]

    def __post_init__(self) -> None:
        if not self.surface_id:
            raise ValueError("DeclaredSpeech.surface_id must name a capture surface")
        for start, end in self.turns_beats:
            if end <= start:
                raise ValueError(
                    f"DeclaredSpeech turn ({start}, {end}) must end after it "
                    "starts — turns are half-open beat spans"
                )


def analyze_mix(
    captures_dir: Path | str,
    *,
    declared_reverb_sends: Sequence[DeclaredReverbSend] = (),
    declared_envelopes: Sequence[DeclaredEnvelope] = (),
    declared_image_controls: Sequence[DeclaredImageControl] = (),
    sections: Sequence[SectionWindow] = (),
    declared_energy: Sequence[SectionEnergy] = (),
    declared_speech: DeclaredSpeech | None = None,
    tempo_map: Sequence[TempoSegment] = (),
    analyze_masking: bool = False,
    analyze_timing: bool = False,
    analyze_cross_rhythm: bool = False,
    analyze_transients: bool = False,
    analyze_imaging: bool = False,
    analyze_integrity: bool = False,
    stem_gains: Mapping[str, float] | None = None,
    master_fader_volume: float | None = None,
    master_fader_source: str | None = None,
    master_fader_verified: bool = False,
    compare_to: int | Path | str | None = None,
    analysis_dir: Path | str | None = None,
    genre: str | None = None,
    reference_curves_dir: Path | str | None = None,
) -> MixReport:
    """Run the audio-analysis MVP pipeline against a captures directory.

    The MVP passes, which the optional lenses below have since been added
    alongside rather than folded into — so this is the spine, not an inventory
    (a count here restales every time a lens lands, and has):

      * Per-surface loudness — master, every stem, every return.
      * Master-bus overshoot detection + per-stem contribution
        attribution.
      * Per return with a declared send: measure RT60 from the return's
        own captured ring-out (Schroeder decay-tail, dry-source-free),
        compare to declared. If none declared, emit a
        ``skipped_analyses`` entry.
      * Per-section loudness — the metrics above scoped to each named
        section window. If no sections are declared, emit a
        ``skipped_analyses`` entry.

    Every ``analyze_*`` flag in the signature is one further lens, each one
    emitting a ``skipped_analyses`` entry when it is off or cannot run — that
    convention, not this list, is what tells a reader what did and did not
    happen for a given report.

    ``declared_speech`` turns on the one lens keyed to a track rather than a
    flag: with a dialogue track and its turns declared, every section carries
    the speech band over the bed per spoken line (``intelligibility``). It is
    per-section like masking, so it needs ``sections``; without a declaration
    the field is ``None`` and a skip entry says how to declare one.

    DB intent extraction is the handler's job: it walks
    ``sends.intended_rt60_s`` rows (for ``declared_reverb_sends``) and the
    ``sections`` table converted to beats (for ``sections``), then passes
    populated lists. This function stays DB-agnostic so synthetic-fixture
    tests can drive it without a song DB.

    ``analysis_dir`` does double duty: it is the pool a ``compare_to`` seq
    resolves against, and its parent is the **song directory** every path the
    report records is written relative to (``captures_dir``,
    ``compare_to.baseline.ref``) — see ``hallucinote.paths.portable_path`` and
    the ``MixReport`` docstring for why a persisted absolute path is a defect.

    ``compare_to`` selects a baseline for a before/after diff: an ``int`` is
    a song audit-log seq, resolved against ``analysis_dir`` (the directory
    of previously-written analysis JSONs — required for the seq form) via
    ``compare.resolve_baseline``; a path names a baseline JSON directly.
    The finished report is diffed against it (per-surface loudness deltas +
    significance flags, see ``compare.diff_reports``) and the result lands
    in ``MixReport.compare_to``. Deltas are neutral evidence graded against
    intent by the consumer — no findings are derived from them.

    ``genre`` is the song's DECLARED genre (``songs.genre``). When a reference
    curve ships for it, the master's long-term Bark spectrum is compared to that
    curve and ``MixReport.reference_curve_delta`` carries the per-band delta;
    otherwise the field is ``None`` and a ``reference_curve`` skip entry names
    the declared genre and the genres that do have curves. The genre is never
    inferred from the audio. ``reference_curves_dir`` overrides where curves are
    read from (the shipped ``reference_curves/`` when ``None``).
    """
    captures_dir = Path(captures_dir)
    manifest_path = captures_dir / "manifest.json"
    capture = load_capture(manifest_path)

    # Anchor for every path this report WRITES DOWN. The report JSON is
    # git-tracked (see .gitignore: the heavy captures/ WAVs are ignored, the
    # small analysis/ reports are kept), so an absolute path in it commits the
    # authoring machine's home directory — non-portable, undiffable across
    # machines, and refused outright by tools/tour_transcript.py's publish gate.
    # The song dir is the anchor because it is the one the reader can rediscover
    # from the artifact alone: the report lives at <song_dir>/analysis/<ts>.json,
    # so song_dir == report_path.parent.parent. None when the caller passed no
    # analysis_dir (a direct/synthetic-fixture call, which writes nothing);
    # portable_path then falls back to ~-collapsed or absolute — never an
    # account-bearing path. See hallucinote.paths.portable_path.
    song_dir = Path(analysis_dir).parent if analysis_dir is not None else None

    # Resolve + load + validate the baseline up front so a bad seq / path /
    # song fails fast, before the expensive DSP passes — the diff itself
    # runs at the end. diff_reports re-checks via the same shared
    # ensure_comparable; this earlier call just moves the refusal ahead of
    # the analysis cost.
    baseline: dict | None = None
    baseline_ref: str | None = None
    if compare_to is not None:
        if isinstance(compare_to, bool):
            raise TypeError("compare_to must be a seq int or a path, not a bool")
        if isinstance(compare_to, int):
            if analysis_dir is None:
                raise ValueError(
                    "compare_to=<seq> requires analysis_dir — the directory "
                    "of previous analysis JSONs to resolve the seq against"
                )
            baseline_path = resolve_baseline(analysis_dir, compare_to)
        else:
            baseline_path = Path(compare_to)
        # Portable for the same reason captures_dir is: baseline_ref is recorded
        # in the report's compare_to.baseline block (and quoted in the
        # comparability refusals below).
        baseline_ref = portable_path(baseline_path, base=song_dir)
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        ensure_comparable(
            SCHEMA_VERSION, capture.song_slug, baseline, baseline_ref=baseline_ref
        )

    # Trim every surface to the common length (AUD-1C7K). Per-surface sfrecord~
    # instances finalize at staggered times, so the raw WAVs differ in length;
    # their starts are sample-aligned (calibration-verified), so trimming the
    # tails to the shortest surface yields equal-length, phase-aligned stems —
    # the invariant the cross-surface passes (attribution, masking) depend on.
    # No-op on already-equal-length synthetic fixtures.
    capture, alignment_report = trim_to_common_length(capture)

    # Does the capture cover the span it CLAIMS to? The trim above reconciles the
    # surfaces against each other; this reconciles the set against the manifest.
    # It must run before BeatSampleMap, because the map's rescale is precisely
    # what makes a length defect invisible (see its docstring: the rescale exists
    # so a global tempo offset can't shift boundaries, and it cannot tell that
    # apart from audio of the wrong length). Needs real tempo evidence, so it can
    # decline — the caller names the decline rather than staying quiet.
    capture_span, capture_span_skip = measure_capture_span(capture, tempo_map)
    # Recorded on the PASSING path too: a check that only speaks when it fails is
    # indistinguishable from one that never ran. AlignmentReport owns the whole
    # `alignment` wire block, so it carries the result rather than the call site
    # splicing it in.
    alignment_report = dataclasses.replace(
        alignment_report, capture_span=capture_span
    )

    # One beat↔sample map for the whole capture, shared by overshoot rebeat-ing
    # and section windowing. Variable-tempo accurate when a tempo_map is
    # supplied; degenerates to the constant-tempo linear map otherwise.
    #
    # The recorded audio spans [start_at_beat, stop_at_beat + ring_out_beats]:
    # the dry arrangement plays through stop_at_beat, then the render keeps
    # recording the reverb ring-out for ring_out_beats more (0 for pre-ring-out
    # captures). The map must cover the FULL recording so beat→sample stays
    # correct — section windows live in [start, stop] (the leading portion) and
    # the ring-out region [stop, stop+ring_out] maps to the trailing samples,
    # where reverb RT60 is measured.
    beat_map = BeatSampleMap(
        capture.start_at_beat,
        capture.stop_at_beat + capture.ring_out_beats,
        capture.master.audio.shape[0],
        tempo_map,
    )

    master_metrics = _measure_surface(capture.master, imaging=analyze_imaging)
    stem_metrics = [
        _measure_surface(s, imaging=analyze_imaging) for s in capture.stems
    ]
    return_metrics = [
        _measure_surface(r, imaging=analyze_imaging) for r in capture.returns
    ]

    # Render integrity runs FIRST among the render-level passes and its results
    # sit beside the others rather than gating them. It is upstream in meaning,
    # not in control flow: a click reads as an onset to the timing lens and a
    # dropout reads as a dynamics move, so a reader who sees damage here knows
    # to distrust the musical numbers — but suppressing those numbers would
    # remove the evidence that makes the damage legible.
    # Off by default, like every other analysis flag here: the pass runs onset
    # detection on each surface and compares every stem pair, which is the most
    # expensive thing in this function, and `analyze_mix` stays DB-agnostic while
    # the handler decides what a given render is worth.
    integrity_rows: list = []
    phase_relations: list = []
    sum_reconciliation = None
    # An empty list IS silently absent unless something names it — this module's
    # own convention, and the one thing these lenses exist to avoid. Collected
    # here and merged into `skipped` once the reverb pass has created it.
    integrity_skips: list[dict] = []
    if not analyze_integrity:
        integrity_skips.append({
            "kind": "render_integrity",
            "reason": "analyze_integrity=False — no defect, phase or "
                      "reconciliation pass was run for this capture",
        })
    if not analyze_imaging:
        integrity_skips.append({
            "kind": "imaging",
            "reason": "analyze_imaging=False — no per-surface or per-section "
                      "soundstage reading was measured",
        })
    if analyze_integrity:
        all_surfaces = [capture.master, *capture.stems, *capture.returns]
        # Onsets are threaded in so a musical attack is not reported as a click.
        # Without them every note lands in `discontinuities` — the detector says
        # so itself via `checks_skipped`, but a report nobody can read is worse
        # than the omission it warns about.
        for surface in all_surfaces:
            integrity_rows.append(
                measure_integrity(
                    surface.audio,
                    sample_rate=surface.sample_rate,
                    onset_samples=detect_onset_samples(
                        to_mono(surface.audio), surface.sample_rate
                    ),
                    track_id=surface.track_id,
                )
            )
        phase_relations = measure_phase_relations(
            [(s.track_id, s.audio) for s in capture.stems],
            sample_rate=capture.sample_rate,
        )
        # Returns are part of what reaches the master — a send is audible in the
        # bus and absent from the dry stems — so excluding them would guarantee a
        # residual that says nothing about whether the capture set is complete.
        sum_reconciliation = reconcile_stem_sum(
            [(s.track_id, s.audio) for s in (*capture.stems, *capture.returns)],
            capture.master.audio,
            sample_rate=capture.sample_rate,
            stem_gains=stem_gains,
        )

    # The master metrics are PRE master-fader — the HallucinoteAnalyzer taps the
    # master DEVICE CHAIN, before the master mixer volume. When the caller supplies
    # the master fader volume, surface the post-fader DELIVERED true-peak (bus TP +
    # the calibrated fader gain) so the report answers "is the delivered output
    # clipping?" — the master fader is a linear gain after the captured chain.
    master_fader_db: float | None = None
    delivered_true_peak_dbtp: float | None = None
    master_fader_note: str | None = None
    if master_fader_volume is not None:
        master_fader_db = live_fader_db(float(master_fader_volume))
        delivered_true_peak_dbtp = (
            master_metrics.loudness.true_peak_dbtp + master_fader_db
        )
        if not master_fader_verified:
            # The delivered number rides this fader, so an unconfirmed fader
            # makes it unconfirmed too — say so beside it rather than letting
            # a stale value read as a measurement. An agent that trims the
            # fader and re-analyzes otherwise sees the same delivered peak and
            # trims again.
            if master_fader_source == "song_db":
                origin = "the value the song's DB declares"
            elif master_fader_source:
                origin = f"the value {master_fader_source} supplied"
            else:
                origin = "an unattributed declared value"
            master_fader_note = (
                f"master fader {float(master_fader_volume):.3f} is {origin}"
                ", NOT a reading of the set that produced this render — "
                "analysis runs server-side and never talks to Live, so a "
                "fader moved in Live and not pulled back leaves "
                "master_fader_db and delivered_true_peak_dbtp wrong by "
                "exactly that drift. Confirm with ableton_session("
                "action='info') before trusting the delivered peak; judge a "
                "level move on the master-bus true peak + overshoot delta, "
                "which is measured."
            )

    measurement_basis = dict(_MEASUREMENT_BASIS)
    if stem_gains:
        # Masking reconstructs mix balance by scaling each pre-fader stem by
        # its DECLARED static fader gain (F1) — still pre-fader audio, and
        # still blind to a fader move that never reached the DB.
        measurement_basis["section_masking"] = (
            "pre_fader_scaled_by_declared_static_fader_gains"
        )

    overshoot_windows = find_master_overshoots(
        capture.master.audio,
        capture.sample_rate,
    )
    attributed = master_bus_attribution(
        capture.master.audio,
        capture.stems,
        capture.sample_rate,
        overshoot_windows,
    )
    overshoots = [_rebeat_overshoot(o, capture, beat_map) for o in attributed]

    reverb_verifications, skipped = _run_reverb_verifications(
        capture=capture,
        declared_sends=declared_reverb_sends,
        beat_map=beat_map,
    )
    skipped.extend(integrity_skips)

    automation_verifications, automation_skips = _run_automation_verifications(
        capture=capture,
        declared_envelopes=declared_envelopes,
        beat_map=beat_map,
        stem_gains=stem_gains or {},
    )
    skipped.extend(automation_skips)

    per_section, section_skips = _measure_sections(
        capture=capture,
        sections=sections,
        beat_map=beat_map,
        analyze_masking=analyze_masking,
        analyze_timing=analyze_timing,
        analyze_cross_rhythm=analyze_cross_rhythm,
        analyze_transients=analyze_transients,
        analyze_imaging=analyze_imaging,
        stem_gains=stem_gains or {},
        declared_speech=declared_speech,
    )
    skipped.extend(section_skips)

    energy_realization, energy_skips = _realize_energy(declared_energy, per_section)
    skipped.extend(energy_skips)

    image_realizations, image_skips = _realize_image_controls(
        declared_image_controls, [*stem_metrics, *return_metrics]
    )
    skipped.extend(image_skips)

    reference_curve_delta, reference_skip = _compare_master_to_reference(
        capture.master, genre, reference_curves_dir
    )
    if reference_skip is not None:
        skipped.append(reference_skip)

    if capture_span_skip is not None:
        # An empty list IS silently absent unless something names it — this
        # module's convention, and exactly the silence #491 was: the capture was
        # a beat long and the report said nothing at all.
        skipped.append({
            "kind": "capture_span",
            "reason": capture_span_skip,
        })

    findings = _derive_findings(
        integrity=integrity_rows,
        phase_relations=phase_relations,
        master=master_metrics,
        stems=stem_metrics,
        overshoots=overshoots,
        reverbs=reverb_verifications,
        automation=automation_verifications,
        sections=sections,
        capture_span=capture_span,
        sum_reconciliation=sum_reconciliation,
    )

    report = MixReport(
        song_slug=capture.song_slug,
        captures_dir=portable_path(capture.captures_dir, base=song_dir),
        captured_at=capture.captured_at,
        analyzer_signature=capture.analyzer_signature,
        master=master_metrics,
        stems=stem_metrics,
        returns=return_metrics,
        overshoots=overshoots,
        reverb_verifications=reverb_verifications,
        automation_verifications=automation_verifications,
        image_realizations=image_realizations,
        per_section=per_section,
        findings=findings,
        skipped_analyses=skipped,
        energy_realization=energy_realization,
        reference_curve_delta=reference_curve_delta,
        alignment=alignment_report.to_json_dict(),
        integrity=integrity_rows,
        phase_relations=phase_relations,
        sum_reconciliation=sum_reconciliation,
        db_seq=capture.db_seq,
        master_fader_volume=master_fader_volume,
        master_fader_db=master_fader_db,
        delivered_true_peak_dbtp=delivered_true_peak_dbtp,
        master_fader_source=master_fader_source,
        master_fader_verified=master_fader_verified,
        master_fader_note=master_fader_note,
        measurement_basis=measurement_basis,
    )

    if baseline is not None:
        report.compare_to = diff_reports(
            report.to_json_dict(), baseline, baseline_ref=baseline_ref
        )

    return report


def _compare_master_to_reference(
    master: Surface,
    genre: str | None,
    curves_dir: Path | str | None,
) -> tuple[ReferenceCurveDelta | None, dict | None]:
    """The master's tonal balance against the declared genre's curve, or the
    skip entry saying why there is none.

    Every decline names the declared genre and the genres that have curves, so
    a reader can tell "declare one" from "none ships for yours" from "no curves
    have been generated at all" without a second lookup.
    """
    # A bad curves directory (an unreadable manifest, or a manifest naming a
    # file that is gone) costs this ONE lens a skip, never the whole report:
    # every other lens's evidence is independent of it.
    try:
        available = available_genres(curves_dir)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return None, {
            "kind": "reference_curve",
            "reason": (
                "the reference-curve manifest could not be read "
                f"({type(exc).__name__}: {exc}); re-run the generator"
            ),
            "declared_genre": genre,
            "available_genres": [],
        }

    def _skip(reason: str) -> tuple[None, dict]:
        return None, {
            "kind": "reference_curve",
            "reason": reason,
            "declared_genre": genre,
            "available_genres": available,
        }

    if not available:
        having = (
            "no reference curves have been generated yet — "
            "tools/build_reference_curves.py builds them from a licensed local "
            "corpus"
        )
    else:
        having = f"curves ship for: {', '.join(available)}"
    if genre is None or not genre.strip():
        return _skip(
            "the song declares no genre, so there is nothing to compare the "
            f"master's tonal balance against ({having}); declare one with "
            "set_song_genre"
        )
    try:
        curve = load_reference_curve(genre, curves_dir)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return _skip(
            f"the reference curve for {genre!r} is listed but could not be read "
            f"({type(exc).__name__}: {exc}); re-run the generator"
        )
    if curve is None:
        return _skip(
            f"no reference curve ships for the declared genre {genre!r} "
            f"(looked up as {genre_slug(genre)!r}; {having}) — a nearer genre "
            "is never substituted"
        )
    try:
        measured = long_term_average_spectrum(
            to_mono(master.audio), master.sample_rate
        )
        return (
            compare_to_reference(measured, curve, sample_rate=master.sample_rate),
            None,
        )
    except ValueError as exc:
        return _skip(
            f"the master could not be compared to the {curve.genre!r} curve: {exc}"
        )


def _measure_surface(surface, *, imaging: bool = False) -> StemMetrics:
    loudness = measure_loudness(surface.audio, sr=surface.sample_rate)
    return StemMetrics(
        track_id=surface.track_id,
        surface_kind=surface.surface_kind,
        surface_name=surface.surface_name,
        loudness=loudness,
        timbre=measure_timbre(surface.audio, surface.sample_rate),
        stereo=measure_stereo(surface.audio),
        imaging=(
            measure_imaging(surface.audio, sample_rate=surface.sample_rate)
            if imaging
            else None
        ),
    )


def _recognised_names(axis: ImageAxis) -> str:
    def _label(name: str, kinds: frozenset[str] | None) -> str:
        return name if kinds is None else f"{name} ({', '.join(sorted(kinds))})"

    return ", ".join(
        _label(name, control.device_kinds)
        for name, control in IMAGE_CONTROLS.items() if control.axis == axis
    )


def _realize_image_controls(
    declared: Sequence[DeclaredImageControl],
    surfaces: Sequence[StemMetrics],
) -> tuple[list[ImageControlRealization], list[dict]]:
    """Pair each declared image control with the measured image on its surface.

    ``surfaces`` is tracks AND returns — a width control on a reverb bus is an
    ordinary move, and a join that saw only tracks would report such a control as
    unmeasurable when the audio for it was captured all along.

    Neutral evidence only: the declared value beside what the audio did. No
    threshold, no severity, no verdict — a control doing nothing may be an
    oversight or may be a part with no side content to widen, and a surface
    sitting off-centre may be a bug or the point. Only the reader knows which.
    ``/mix-review`` grades it against declared intent.

    Each axis needs its own reading to be checked at all: a width control needs
    the surface's ``stereo`` (the mono-sum loss is its evidence), a position
    control needs its ``imaging`` (``position`` is its evidence). Without that
    reading the control is skipped with a reason; the other axis's reading rides
    along when it exists and is ``None`` when it does not.

    Catching this needs BOTH halves — the declaration and the rendered audio —
    which is why no DAW reports it and why the join lives here.
    """
    # The recognition scope is disclosed on EVERY analysis, not only when nothing
    # was recognised. The partial case is the dangerous one and the common one:
    # one control recognised and three missed produces a non-empty list that a
    # reader takes for the complete set of declared image controls, and concludes
    # an unlisted one is absent or fine — which is the "declared but silently
    # doing nothing" failure this lens exists to end, one layer up.
    scope_note = {
        "kind": "image_realization_scope",
        "reason": (
            f"`image_realizations` lists the {len(declared)} image control(s) "
            "RECOGNISED, which is not necessarily every one AUTHORED. Recognition "
            "is a closed set of exact parameter names per axis — width: "
            f"{_recognised_names('width')}; position: "
            f"{_recognised_names('position')} — each set away from its identity "
            "value (unity width, centre pan), on top-level track and return "
            "devices. A "
            "control under another name, inside a rack's nested chain, or left "
            "at unity width or centre pan is not listed, and neither is a track's "
            "MIXER pan, which is post-fader and so absent from the pre-fader stem "
            "(its moves are verified on the master as `mixer_pan` automation). "
            "Read an absence as 'not recognised', never as 'not authored'"
        ),
    }
    if not declared:
        return [], [scope_note]

    by_surface = {s.track_id: s for s in surfaces}
    realizations: list[ImageControlRealization] = []
    skipped: list[dict] = [scope_note]
    for control in declared:
        stem = by_surface.get(control.surface_id)
        subject = (
            f"declared {control.axis} control {control.parameter_name!r} on "
            f"{control.device_name!r} targets surface {control.surface_id!r}"
        )
        if stem is None:
            skipped.append({
                "kind": "image_realization",
                "reason": (
                    f"{subject}, which this capture has no measurement for — the "
                    f"control cannot be checked against audio that wasn't "
                    f"captured"
                ),
            })
            continue
        # The reading this axis is checked against. Missing it is a skip, never
        # a row with a null where the evidence should be.
        needed, reading = (
            ("stereo", stem.stereo) if control.axis == "width"
            else ("imaging", stem.imaging)
        )
        if reading is None:
            skipped.append({
                "kind": "image_realization",
                "reason": (
                    f"{subject}, whose `{needed}` reading was not measured "
                    f"(for `imaging`, the analysis ran with analyze_imaging "
                    f"off) — a {control.axis} control cannot be checked "
                    f"without it"
                ),
            })
            continue
        realizations.append(ImageControlRealization(
            surface_id=control.surface_id,
            surface_name=stem.surface_name,
            device_name=control.device_name,
            parameter_name=control.parameter_name,
            axis=control.axis,
            declared_display=control.declared_display,
            correlation=(
                stem.stereo.correlation if stem.stereo is not None else None
            ),
            mono_sum_loss_db=(
                stem.stereo.mono_sum_loss_db if stem.stereo is not None else None
            ),
            position=stem.imaging.position if stem.imaging is not None else None,
            width=stem.imaging.width if stem.imaging is not None else None,
        ))
    return realizations, skipped


def _rebeat_overshoot(
    o: MasterOvershoot, capture: CaptureSet, beat_map: BeatSampleMap,
) -> MasterOvershoot:
    """Convert the seconds-domain start/end from ``master_bus_attribution``
    into song-absolute beats via the capture's :class:`BeatSampleMap`.

    The overshoot positions arrive in seconds (``o.start_beat`` is a seconds
    placeholder); ``seconds * sample_rate`` gives the sample index, which the
    map turns into a beat. Variable-tempo accurate when a tempo_map was
    supplied; identical to the old constant-tempo linear map otherwise. A
    degenerate capture leaves the seconds-domain values in place rather than
    dividing by zero — the agent can detect the absurd start==end case.
    """
    if beat_map.degenerate:
        return o
    sr = capture.sample_rate
    return MasterOvershoot(
        start_beat=beat_map.sample_to_beat(o.start_beat * sr),
        end_beat=beat_map.sample_to_beat(o.end_beat * sr),
        peak_dbtp=o.peak_dbtp,
        dominant_band=o.dominant_band,
        attribution=list(o.attribution),
    )


def _modal_rt60(values: Sequence[float]) -> float:
    """Most frequently-declared RT60; ties resolve to the smallest for
    determinism. Picks the value to measure against when sends into one return
    declare different RT60s (the disagreement is surfaced separately)."""
    counts = Counter(values)
    top = max(counts.values())
    return min(v for v, c in counts.items() if c == top)


def _run_reverb_verifications(
    *,
    capture: CaptureSet,
    declared_sends: Sequence[DeclaredReverbSend],
    beat_map: BeatSampleMap,
) -> tuple[list[ReverbVerification], list[dict]]:
    """Measure RT60 once per RETURN from its captured ring-out.

    RT60 is a property of a return's reverb *device*, so declared sends are
    GROUPED by target return (a return fed by N sends declares RT60 N times,
    redundantly). Each return is measured once, dry-source-free, from its own
    decay tail — sidestepping the multi-source ill-posedness of the old
    single-dry deconvolution. Sends into one return that declare DIFFERENT
    RT60s are a contradiction (one device, one decay time) surfaced via
    ``conflicting_declarations``.

    The decay region is the captured ring-out after the arrangement's dry input
    stops (``capture.stop_at_beat`` → end). A capture made without ring-out
    capture has no such region, so ``measure_return_rt60`` returns an honest
    ``sufficient_tail=False`` verdict (NaN RT60) — never a fabricated number.

    Empty ``declared_sends`` produces a structured skip record so the report
    explains *why* the section is empty (rather than ambiguously "no reverbs
    verified — analyzed OK or no intent declared?").
    """
    if not declared_sends:
        skipped: list[dict] = [{
            "kind": "reverb_verification",
            "reason": (
                "no declared RT60 sends — call "
                "set_send_intended_rt60(from_track_id, to_return_id, "
                "intended_rt60_s=<seconds>) on each reverb-bus send to "
                "declare composer intent the analyzer can verify"
            ),
        }]
        return [], skipped

    returns_by_id = {r.track_id: r for r in capture.returns}

    # Group declared sends by target return, preserving first-seen order.
    by_return: dict[str, list[DeclaredReverbSend]] = {}
    for send in declared_sends:
        by_return.setdefault(send.wet_return_track_id, []).append(send)

    verifications: list[ReverbVerification] = []
    skipped = []
    # The dry input stops at the arrangement end; the ring-out follows.
    stop_sample = beat_map.beat_to_sample(capture.stop_at_beat)

    for return_id, sends in by_return.items():
        ret = returns_by_id.get(return_id)
        if ret is None:
            skipped.append({
                "kind": "reverb_verification",
                "reason": (
                    f"declared return {return_id} not in capture "
                    f"(returns present: {sorted(returns_by_id)})"
                ),
            })
            continue

        declared_values = [s.declared_rt60_s for s in sends]
        distinct = sorted(set(declared_values))
        conflicting = tuple(distinct) if len(distinct) > 1 else ()

        onset = find_decay_onset(
            ret.audio,
            search_start_sample=stop_sample,
            sample_rate=capture.sample_rate,
        )
        verification = measure_return_rt60(
            ret.audio,
            sample_rate=capture.sample_rate,
            decay_onset_sample=onset,
            declared_rt60_s=_modal_rt60(declared_values),
            return_track_id=return_id,
        )
        verifications.append(replace(
            verification,
            contributing_track_ids=tuple(s.dry_track_id for s in sends),
            conflicting_declarations=conflicting,
        ))
    return verifications, skipped


def _run_automation_verifications(
    *,
    capture: CaptureSet,
    declared_envelopes: Sequence[DeclaredEnvelope],
    beat_map: BeatSampleMap,
    stem_gains: Mapping[str, float],
) -> tuple[list[EnvelopeVerification], list[dict]]:
    """Verify each declared automation envelope was realized in the audio.

    Looks each envelope's target surface up in the capture, windows it around
    every value-changing breakpoint, and confirms the expected change (timbre
    shift for device_parameter, level step for send_level, master-bus level /
    L−R balance step for mixer_volume / mixer_pan — AUD-3F8M; pan's
    prediction uses the stem's static fader gain from ``stem_gains``, unity
    when unknown).

    Empty ``declared_envelopes`` produces a structured skip teaching the caller
    to author automation — symmetric with the reverb and section skips.
    """
    if not declared_envelopes:
        return [], [{
            "kind": "automation_verification",
            "reason": (
                "no declared automation envelopes — author time-varying intent "
                "(create_enum_envelope for a device-parameter flip, "
                "generators.envelopes.volume_swell / a dynamic send) so the "
                "analyzer can confirm it was realized in the render"
            ),
        }]

    surfaces = {s.track_id: s for s in (*capture.stems, *capture.returns)}
    verifications: list[EnvelopeVerification] = []
    skipped: list[dict] = []
    for env in declared_envelopes:
        surface = surfaces.get(env.target_surface_id)
        if surface is None:
            skipped.append({
                "kind": "automation_verification",
                "reason": (
                    f"declared envelope target {env.target_surface_id} "
                    f"({env.target_kind}) not in capture (surfaces present: "
                    f"{sorted(surfaces)})"
                ),
            })
            continue
        verifications.extend(verify_envelope_realization(
            env, surface.audio,
            sample_rate=capture.sample_rate,
            beat_map=beat_map,
            master_audio=capture.master.audio,
            stem_gain=stem_gains.get(env.target_surface_id, 1.0),
        ))
    return verifications, skipped


def _measure_sections(
    *,
    capture: CaptureSet,
    sections: Sequence[SectionWindow],
    beat_map: BeatSampleMap,
    analyze_masking: bool = False,
    analyze_timing: bool = False,
    analyze_cross_rhythm: bool = False,
    analyze_transients: bool = False,
    analyze_imaging: bool = False,
    stem_gains: Mapping[str, float] = {},
    declared_speech: DeclaredSpeech | None = None,
) -> tuple[list[SectionMetrics], list[dict]]:
    """Measure per-surface loudness scoped to each named section window.

    Each section's beat window is intersected with the captured transport
    span and measured over only the overlapping audio. A section that
    falls entirely outside the captured window is recorded as a skip
    (rather than emitted with empty/−inf metrics) so the report explains
    *why* it's absent — per CLAUDE.md "Never silently drop a requirement."

    Empty ``sections`` produces one structured skip teaching the caller to
    declare sectional structure via ``create_section`` — symmetric with the
    reverb-verification skip.

    ``declared_speech`` adds the intelligibility rows to every section: the
    speech surface against the summed, mix-level bed of every other stem, per
    turn that falls in the window. Its own skips name why it did not run.
    """
    if not sections:
        skips: list[dict] = [{
            "kind": "section_windowed",
            "reason": (
                "no sections declared — call create_section(name, "
                "start_bar, end_bar) on the song to define verse / chorus "
                "/ bridge spans the analyzer can scope loudness to"
            ),
        }]
        if declared_speech is None:
            skips.append(_no_speech_declared_skip())
        else:
            skips.append({
                "kind": "intelligibility",
                "reason": (
                    "intelligibility is measured per section and no sections "
                    "are declared — call create_section(name, start_bar, "
                    "end_bar) so each spoken turn is reported under the "
                    "section it falls in"
                ),
            })
        return [], skips

    n_samples = capture.master.audio.shape[0]
    per_section: list[SectionMetrics] = []
    skipped: list[dict] = []

    speech_surfaces, speech_skips = _prepare_speech(
        capture, declared_speech, stem_gains,
    )
    skipped.extend(speech_skips)

    for window in sections:
        sl = intersect_window(
            window,
            n_samples=n_samples,
            capture_start_beat=capture.start_at_beat,
            capture_stop_beat=capture.stop_at_beat,
            beat_map=beat_map,
        )
        if not sl.covered:
            skipped.append({
                "kind": "section_windowed",
                "reason": (
                    f"section {window.name!r} "
                    f"(beats {window.start_beat:.2f}..{window.end_beat:.2f}) "
                    f"falls outside the captured window "
                    f"(beats {capture.start_at_beat:.2f}.."
                    f"{capture.stop_at_beat:.2f}) — render the arrangement "
                    f"span that includes this section to analyze it"
                ),
            })
            continue
        # A covered-but-tiny overlap (a section overhanging the capture by a
        # few hundred samples, or a genuinely short section at fast tempo)
        # would make measure_loudness raise — which would discard the whole
        # report. Record a skip instead, same discipline as the no-overlap
        # case. The threshold is loudness.py's BS.1770 400 ms block minimum.
        overlap_s = (sl.end_sample - sl.start_sample) / capture.sample_rate
        if overlap_s < MIN_LOUDNESS_DURATION_S:
            skipped.append({
                "kind": "section_windowed",
                "reason": (
                    f"section {window.name!r} overlaps the captured window "
                    f"by only {overlap_s * 1000:.0f} ms — shorter than the "
                    f"{MIN_LOUDNESS_DURATION_S * 1000:.0f} ms BS.1770 block "
                    f"minimum, so LUFS can't be measured for it. Capture the "
                    f"full section span or merge it with an adjacent section"
                ),
            })
            continue
        sliced_stems = [
            (s.track_id, slice_audio(s.audio, sl)) for s in capture.stems
        ]
        masking_pairs = []
        bed_masking = []
        masking_ceiling_hz = None
        if analyze_masking:
            # Reconstruct mix-level before masking (captures are pre-fader, F1).
            # Empty stem_gains is a no-op, so synthetic fixtures are unaffected.
            mres = analyze_masking_window(
                apply_stem_gains(sliced_stems, stem_gains),
                capture.sample_rate,
                reporting_floor=_MASKING_REPORTING_FLOOR,
            )
            masking_pairs = mres.pairs
            bed_masking = mres.bed
            masking_ceiling_hz = mres.ceiling_hz
        # Timing and cross-rhythm share the window's grid geometry and C7's
        # swing read, so compute the geometry once and thread it to both. The
        # swing ratios feed cross-rhythm's swing-deference (its one cross-module
        # input) — so even when the timing report is off, an enabled
        # cross-rhythm pass still gets the swing context it needs.
        timing = []
        cross_rhythm = []
        phasing = []
        polymeter = []
        onset_density = None
        # Low-band hit shape (thud vs punch). Level-blind in its differences
        # and times, so it reads the raw pre-fader slices like timing; it needs
        # no grid geometry (hits are picked on the envelope, not the grid).
        transients = []
        transient_skips = []
        if analyze_transients:
            tres = analyze_transients_window(sliced_stems, capture.sample_rate)
            transients = tres.parts
            transient_skips = tres.skipped
        if analyze_timing or analyze_cross_rhythm:
            geom = _window_grid_geometry(sl, capture, beat_map)
            if geom is not None:
                start_beat, bpm = geom
                # Onset density (ARR-7M3D's second energy correlate) shares the
                # window's grid geometry. window_beats = the covered slice length
                # in beats at the window's effective tempo. Level-blind, so it
                # reads the raw sliced stems (no stem_gains), like the timing pass.
                window_beats = (
                    (sl.end_sample - sl.start_sample) / capture.sample_rate
                    * bpm / 60.0
                )
                onset_density = section_onset_density(
                    sliced_stems, capture.sample_rate, window_beats=window_beats,
                )
                timing_parts = _all_window_timing(
                    sliced_stems, capture, start_beat, bpm,
                )
                if analyze_timing:
                    timing = [
                        p for p in timing_parts
                        if p.confidence >= _TIMING_MIN_CONFIDENCE
                    ]
                if analyze_cross_rhythm:
                    swing_ratios = {p.track_id: p.swing_ratio for p in timing_parts}
                    cross_rhythm = _measure_window_cross_rhythm(
                        sliced_stems, capture, start_beat, bpm, swing_ratios,
                    )
                    phasing = _measure_window_phasing(
                        sliced_stems, capture, start_beat, bpm,
                    )
                    polymeter = _measure_window_polymeter(
                        sliced_stems, capture, start_beat, bpm,
                    )
        intelligibility: list[TurnIntelligibility] | None = None
        if speech_surfaces is not None and declared_speech is not None:
            intelligibility = _measure_window_intelligibility(
                speech_surfaces, declared_speech, window, capture, beat_map,
            )
        per_section.append(SectionMetrics(
            section_name=window.name,
            section_id=window.section_id,
            start_beat=window.start_beat,
            end_beat=window.end_beat,
            master=_measure_window(capture.master, sl, imaging=analyze_imaging),
            stems=[
                _measure_window(s, sl, imaging=analyze_imaging)
                for s in capture.stems
            ],
            returns=[
                _measure_window(r, sl, imaging=analyze_imaging)
                for r in capture.returns
            ],
            attribution=band_attribution(sliced_stems, capture.sample_rate),
            masking=masking_pairs,
            bed_masking=bed_masking,
            masking_ceiling_hz=masking_ceiling_hz,
            timing=timing,
            cross_rhythm=cross_rhythm,
            phasing=phasing,
            polymeter=polymeter,
            transients=transients,
            transient_skips=transient_skips,
            onset_density=onset_density,
            intelligibility=intelligibility,
        ))

    return per_section, skipped


def _no_speech_declared_skip() -> dict:
    return {
        "kind": "intelligibility",
        "reason": (
            "no speech track declared — pass speech_track=<track name> to "
            "ableton_analysis(action='analyze' | 'start') to measure each "
            "spoken turn's speech band (300-3400 Hz) over the bed, per section"
        ),
    }


def _prepare_speech(
    capture: CaptureSet,
    declared_speech: DeclaredSpeech | None,
    stem_gains: Mapping[str, float],
) -> tuple[tuple[Surface, Surface] | None, list[dict]]:
    """The speech surface and its bed, or ``None`` with the skip that says why.

    The bed is every OTHER stem summed at mix level — the same F1 fader
    reconstruction masking applies, because intelligibility is a relative
    level read and a pre-fader bed would compare the voice against a balance
    nobody mixed. Returns are not in the bed: the speech's own reverb send
    would count against the line it belongs to. Built once per analysis; the
    measurement slices per turn itself.
    """
    if declared_speech is None:
        return None, [_no_speech_declared_skip()]
    stems_by_id = {s.track_id: s for s in capture.stems}
    speech = stems_by_id.get(declared_speech.surface_id)
    if speech is None:
        return None, [{
            "kind": "intelligibility",
            "reason": (
                f"declared speech surface {declared_speech.surface_id!r} is "
                f"not in this capture (stems present: {sorted(stems_by_id)}) "
                "— render with the dialogue track captured, or name the "
                "track that was"
            ),
        }]
    if not declared_speech.turns_beats:
        return None, [{
            "kind": "intelligibility",
            "reason": (
                f"speech surface {declared_speech.surface_id!r} declares no "
                "turns — place the line clips on the dialogue track's "
                "arrangement (each audio placement is one turn) and analyze "
                "again"
            ),
        }]
    gained = apply_stem_gains(
        [(s.track_id, s.audio) for s in capture.stems], stem_gains,
    )
    gained_by_id = dict(gained)
    speech_gained = Surface(
        track_id=speech.track_id,
        surface_kind=speech.surface_kind,
        surface_name=speech.surface_name,
        audio=gained_by_id[speech.track_id],
        sample_rate=speech.sample_rate,
    )
    bed = sum_bed(
        [(tid, audio) for tid, audio in gained if tid != speech.track_id],
        sample_rate=capture.sample_rate,
        like=speech_gained.audio,
    )
    return (speech_gained, bed), []


def _measure_window_intelligibility(
    speech_surfaces: tuple[Surface, Surface],
    declared_speech: DeclaredSpeech,
    window: SectionWindow,
    capture: CaptureSet,
    beat_map: BeatSampleMap,
) -> list[TurnIntelligibility]:
    """The turns that fall in one section, measured and re-beated.

    A turn is clipped to the section window and the captured span, so a line
    that straddles a boundary is reported under both sections, each with the
    part of it that is theirs; a turn with no overlap is not this section's.
    ``turn_index`` keeps the DECLARED position so the same line can be
    followed across sections, and the beats recorded are the clipped span.
    """
    speech, bed = speech_surfaces
    sr = capture.sample_rate
    lo_bound = max(window.start_beat, capture.start_at_beat)
    hi_bound = min(window.end_beat, capture.stop_at_beat)
    segments: list[Segment] = []
    declared_index: list[int] = []
    spans: list[tuple[float, float]] = []
    for i, (start_beat, end_beat) in enumerate(declared_speech.turns_beats):
        lo = max(start_beat, lo_bound)
        hi = min(end_beat, hi_bound)
        if hi <= lo:
            continue
        segments.append(Segment(
            start_s=beat_map.beat_to_sample(lo) / sr,
            end_s=beat_map.beat_to_sample(hi) / sr,
            kind="turn",
        ))
        declared_index.append(i)
        spans.append((lo, hi))
    rows = measure_intelligibility(speech, bed, sr, turns=segments)
    return [
        replace(row, turn_index=idx, start_beat=lo, end_beat=hi)
        for row, idx, (lo, hi) in zip(rows, declared_index, spans)
    ]


def _realize_energy(
    declared_energy: Sequence[SectionEnergy],
    per_section: Sequence[SectionMetrics],
) -> tuple[EnergyRealization | None, list[dict]]:
    """Build the energy-realization read from the declared curve + measured
    per-section correlates (ARR-7M3D).

    The measured correlates are lifted from ``per_section``, keyed by
    ``start_beat`` (the lens join key — NOT name): LUFS-S median loudness and
    onset density. The lens itself (``energy.realize_energy``) is pure and
    DB-agnostic; this orchestrator only assembles its inputs and turns the
    "no energy declared / too few sections" case into a structured
    ``skipped_analyses`` entry — never a fabricated ρ.
    """
    declared = list(declared_energy)
    if not declared:
        return None, [{
            "kind": "energy_realization",
            "reason": (
                "no per-section energy declared — author energy via "
                "Arrangement.section(energy=) (or create_section(energy=)) so "
                "the lens can rank declared intensity intent against the "
                "rendered per-section intensity (LUFS-S + onset density)"
            ),
        }]

    loudness_by_beat: dict[float, float | None] = {}
    density_by_beat: dict[float, float | None] = {}
    centroid_by_beat: dict[float, float | None] = {}
    for sm in per_section:
        loudness_by_beat[sm.start_beat] = sm.master.loudness.lufs_s_median
        density_by_beat[sm.start_beat] = sm.onset_density
        # Section brightness (AUD-8T3K, DR-3): the section MASTER's spectral
        # centroid. None when no timbre was measured (silent window) — the lens
        # excludes + names it like any unavailable correlate (W2).
        centroid_by_beat[sm.start_beat] = (
            sm.master.timbre.spectral_centroid_hz
            if sm.master.timbre is not None
            else None
        )

    measured = {
        LOUDNESS: loudness_by_beat,
        ONSET_DENSITY: density_by_beat,
        SPECTRAL_CENTROID: centroid_by_beat,
    }
    realization = realize_energy(
        declared, measured,
        surfacing_floor=_ENERGY_INVERSION_SURFACING_FLOOR,
    )
    if realization is None:
        return None, [{
            "kind": "energy_realization",
            "reason": (
                f"only {len(declared)} energy-declared section(s) — Spearman "
                f"rank-correlation needs at least 2 to rank declared intensity "
                f"against measured intensity"
            ),
        }]
    return realization, []


def _window_grid_geometry(
    sl: WindowSlice,
    capture: CaptureSet,
    beat_map: BeatSampleMap,
) -> tuple[float, float] | None:
    """The window's ``(start_beat, bpm)`` grid geometry, or ``None`` if unusable.

    Derives the song-absolute beat at the window's first sample and the
    effective (constant) tempo across the window's covered samples from the
    shared :class:`BeatSampleMap`. A degenerate map or a zero-length window
    yields ``None`` rather than a divide-by-zero — the onset analyzers then skip
    the window and the section still reports its other metrics. Shared by the
    timing and cross-rhythm passes so they measure on the same grid.
    """
    if beat_map.degenerate:
        return None
    start_beat = beat_map.sample_to_beat(sl.start_sample)
    end_beat = beat_map.sample_to_beat(sl.end_sample)
    span_beats = end_beat - start_beat
    span_s = (sl.end_sample - sl.start_sample) / capture.sample_rate
    if span_beats <= 0 or span_s <= 0:
        return None
    return start_beat, span_beats / span_s * 60.0


def _all_window_timing(
    sliced_stems: list[tuple[str, np.ndarray]],
    capture: CaptureSet,
    start_beat: float,
    bpm: float,
) -> list[PartTiming]:
    """Every part's onset-vs-grid timing over one window (no confidence floor).

    Returns the raw per-part timing — the caller applies the reporting floor for
    the timing field, and reads ``swing_ratio`` off every part (floor-free) to
    feed cross-rhythm's swing-deference. Onset timing is level-blind (gain
    doesn't move onsets), so this runs on the raw pre-fader slices — no
    ``stem_gains`` reconstruction, unlike masking.
    """
    return analyze_timing_window(
        sliced_stems,
        capture.sample_rate,
        window_start_beat=start_beat,
        bpm=bpm,
    ).parts


def _measure_window_cross_rhythm(
    sliced_stems: list[tuple[str, np.ndarray]],
    capture: CaptureSet,
    start_beat: float,
    bpm: float,
    swing_ratios: Mapping[str, float | None],
) -> list[PartCrossRhythm]:
    """Per-part cross-rhythm read over one section window.

    Level-blind like timing (gain doesn't move onsets — no ``stem_gains``).
    ``swing_ratios`` is C7's per-part swing read, threaded through for the
    swing-deference step. Parts below the confidence floor (sparse, or no clean
    pulse) are dropped — same integration-level gate as the timing floor; the
    interpreter grades what survives against intent.
    """
    cres = analyze_cross_rhythm_window(
        sliced_stems,
        capture.sample_rate,
        window_start_beat=start_beat,
        bpm=bpm,
        swing_ratios=swing_ratios,
    )
    return [
        p for p in cres.parts if p.confidence >= _CROSS_RHYTHM_MIN_CONFIDENCE
    ]


def _measure_window_phasing(
    sliced_stems: list[tuple[str, np.ndarray]],
    capture: CaptureSet,
    start_beat: float,
    bpm: float,
) -> list[Phasing]:
    """Two-part phasing over one section window (the cross-rhythm two-part pass).

    Level-blind like timing/cross-rhythm (gain doesn't move onsets). Surfaces
    only pairs whose relative offset drifts both fast enough (above the drift
    floor — locked or constant-offset pairs sit below) and cleanly enough (above
    the confidence floor). Both gates are required; see the floor constants.
    """
    pres = analyze_phasing_window(
        sliced_stems,
        capture.sample_rate,
        window_start_beat=start_beat,
        bpm=bpm,
    )
    return [
        p for p in pres.pairs
        if abs(p.drift_beats_per_cycle) >= _PHASING_DRIFT_FLOOR_BEATS
        and p.confidence >= _PHASING_MIN_CONFIDENCE
    ]


def _measure_window_polymeter(
    sliced_stems: list[tuple[str, np.ndarray]],
    capture: CaptureSet,
    start_beat: float,
    bpm: float,
) -> list[Polymeter]:
    """Two-part polymeter over one section window (different cell lengths).

    Level-blind like the other rhythm passes. Surfaces only pairs whose two
    cells both resolved above the confidence floor (the weaker part's accent-
    autocorrelation peak). Equal-velocity parts surface no cell, so no pair.
    """
    pres = analyze_polymeter_window(
        sliced_stems,
        capture.sample_rate,
        window_start_beat=start_beat,
        bpm=bpm,
    )
    return [
        p for p in pres.pairs if p.confidence >= _POLYMETER_MIN_CONFIDENCE
    ]


def _measure_window(
    surface: Surface, window_slice: WindowSlice, *, imaging: bool = False
) -> StemMetrics:
    """Loudness of one surface over a clamped section window."""
    sliced = slice_audio(surface.audio, window_slice)
    loudness = measure_loudness(sliced, sr=surface.sample_rate)
    return StemMetrics(
        track_id=surface.track_id,
        surface_kind=surface.surface_kind,
        surface_name=surface.surface_name,
        loudness=loudness,
        timbre=measure_timbre(sliced, surface.sample_rate),
        stereo=measure_stereo(sliced),
        # Per-section too, like the two above: "the chorus goes wide and the
        # verse is narrow" is the soundstage question people actually ask, and a
        # whole-capture average is exactly the reading that cannot answer it.
        imaging=(
            measure_imaging(sliced, sample_rate=surface.sample_rate)
            if imaging
            else None
        ),
    )


def _section_name_for_beat(
    beat: float,
    sections: Sequence[SectionWindow],
) -> str | None:
    """The name of the section whose half-open window contains ``beat``.

    First match wins (sections shouldn't overlap, but if they do the
    earliest-starting one in iteration order is reported). ``None`` when
    no section covers the beat or none were declared."""
    for window in sections:
        if window.start_beat <= beat < window.end_beat:
            return window.name
    return None


def _derive_findings(
    *,
    master: StemMetrics,
    stems: list[StemMetrics],
    overshoots: list[MasterOvershoot],
    reverbs: list[ReverbVerification],
    automation: Sequence[EnvelopeVerification] = (),
    sections: Sequence[SectionWindow] = (),
    integrity: Sequence[SurfaceIntegrity] = (),
    phase_relations: Sequence[PhaseRelation] = (),
    capture_span: CaptureSpan | None = None,
    sum_reconciliation: SumReconciliation | None = None,
) -> list[Finding]:
    """Translate raw metrics into structured findings.

    The MVP populates three kinds:

      - ``master_overshoot`` (warning) — one per detected overshoot
        window where peak_dbtp > 0.
      - ``reverb_out_of_tolerance`` (warning) — one per declared send
        whose measured RT60 falls outside tolerance.
      - ``master_clipping_risk`` (info) — when master true-peak ≥ -0.1 dBTP
        but no overshoots crossed 0.
      - ``capture_span_mismatch`` (warning) — the captured audio does not
        cover the beat span the manifest declares, so every beat this report
        cites is computed on a stretched map.

    When ``sections`` are declared, each ``master_overshoot`` finding's
    ``db_reference`` names the section the overshoot lands in
    (``"section:chorus1 (beat:...)"``) — the read-side tie between the
    headline attribution and the song's sectional structure. Falls back to
    the bare beat range when no section covers the overshoot.

    Findings are intentionally narrow in MVP — the LLM ranks/filters by
    ``kind`` + ``severity`` rather than parsing prose. Candidate
    mutation proposals (the "fix" side) are P2 backlog.
    """
    findings: list[Finding] = []

    # First, because it conditions how every other finding below should be read:
    # if the capture does not cover the span it claims, the beat references those
    # findings carry are offset by the excess.
    if capture_span is not None and not capture_span.within_tolerance:
        findings.append(Finding(
            kind="capture_span_mismatch",
            severity="warning",
            subject="capture",
            metric="span_beats",
            observed=capture_span.declared_beats + capture_span.excess_beats,
            expected=capture_span.declared_beats,
            db_reference=capture_span.human_summary,
        ))

    # Before any master finding below, because it decides whether they mean
    # anything: a master that is not the sum of its stems is not the mix, and
    # every master number in this report describes something else. The 2026-09-10
    # `alien` renders are the case — a soloed track put one stem on the bus, and
    # the loudness, sharpness and imaging findings that followed all described
    # that stem while naming the song.
    disqualified = master_is_not_stem_sum(sum_reconciliation)
    if disqualified is not None:
        metric, observed, expected = disqualified
        findings.append(Finding(
            kind="master_not_stem_sum",
            severity="blocking",
            subject="master",
            metric=metric,
            observed=observed,
            expected=expected,
            db_reference=(
                "the captured master is not the sum of the captured stems, so "
                "every master measurement in this report describes something "
                "other than the mix. Check for a soloed or muted track, a "
                "track routed away from Main, or a missing stem, then re-render."
            ),
        ))

    for o in overshoots:
        section_name = _section_name_for_beat(o.start_beat, sections)
        beat_ref = f"beat:{o.start_beat:.2f}-{o.end_beat:.2f}"
        db_reference = (
            f"section:{section_name} ({beat_ref})"
            if section_name is not None
            else beat_ref
        )
        findings.append(Finding(
            kind="master_overshoot",
            severity="warning",
            subject="master",
            metric="peak_dbtp",
            observed=o.peak_dbtp,
            expected=0.0,
            db_reference=db_reference,
        ))

    if not overshoots and master.loudness.true_peak_dbtp >= -0.1:
        findings.append(Finding(
            kind="master_clipping_risk",
            severity="info",
            subject="master",
            metric="true_peak_dbtp",
            observed=master.loudness.true_peak_dbtp,
            expected=-1.0,  # canonical "safe" headroom target
            db_reference=None,
        ))

    for r in reverbs:
        if r.conflicting_declarations:
            findings.append(Finding(
                kind="reverb_conflicting_declaration",
                severity="warning",
                subject=r.return_track_id,
                metric="rt60_s",
                observed=r.declared_rt60_s,
                expected=r.declared_rt60_s,
                db_reference=(
                    "sends into this return declare different RT60s "
                    f"{list(r.conflicting_declarations)} — one reverb device "
                    "has one decay time; measured against the most-declared "
                    f"value ({r.declared_rt60_s})"
                ),
            ))
        if not r.sufficient_tail:
            # Two distinct failure modes need two distinct remedies — the old
            # one-size message ("re-render with a larger ring_out_beats") is
            # wrong for the second. tail_span_db tells them apart:
            #   • ~0 dB  → no decaying tail captured at all: the ring-out was
            #     too short, OR the dry-stop landed in trailing dead-air where
            #     the reverb had already decayed (the render now anchors the
            #     dry-stop to content end, so the latter should be rare). More
            #     ring_out_beats is the right fix.
            #   • >0 dB but too shallow to fit → a tail WAS captured, but the
            #     return's wet path is too quiet to decay measurably above the
            #     capture's noise floor. A longer ring-out adds TIME, not LEVEL
            #     — it won't help. Raise the send into the return, or verify the
            #     return in isolation (solo'd).
            if r.tail_span_db <= 0.0:
                reason = (
                    "no reverb ring-out captured (clean decay span "
                    f"{r.tail_span_db:.1f} dB) — re-render with a larger "
                    "ring_out_beats; if the ring-out is already long, the "
                    "dry-stop may have landed past the song's content"
                )
            else:
                reason = (
                    f"the captured ring-out affords only {r.tail_span_db:.1f} dB "
                    "of clean decay above the noise floor — too little to fit a "
                    "reliable RT60. The return's wet path is too quiet; raise its "
                    "send level or verify the return in isolation. A longer "
                    "ring_out_beats won't help (it adds time, not level)"
                )
            findings.append(Finding(
                kind="reverb_insufficient_tail",
                severity="warning",
                subject=r.return_track_id,
                metric="tail_span_db",
                observed=r.tail_span_db,
                expected=r.declared_rt60_s,
                db_reference=reason,
            ))
            continue
        if not r.within_tolerance:
            findings.append(Finding(
                kind="reverb_out_of_tolerance",
                severity="warning",
                subject=r.return_track_id,
                metric="rt60_s",
                observed=r.measured_rt60_s,
                expected=r.declared_rt60_s,
                db_reference=None,
            ))

    for e in automation:
        if e.measurable and not e.realized:
            findings.append(Finding(
                kind="automation_not_realized",
                severity="warning",
                subject=f"{e.target_surface_id} {e.parameter_path or e.target_kind}",
                metric=e.metric,
                observed=e.after,
                expected=e.before,
                db_reference=e.note,
            ))

    # Render integrity. These describe DAMAGE, not intent, so unlike every other
    # finding here they are not read against a declared value — `expected` is the
    # clean reading. Severity stays at `warning`: the detectors are validated
    # against two real renders plus a synthetic corpus, which is enough to report
    # a defect and not enough to halt on one. `blocking` is deliberately unused
    # until they have been through a broader corpus, because a wrong `blocking`
    # on a healthy render is a worse failure than a missed defect — this family
    # spent its first real-capture pass fixing exactly that class of error.
    for row in integrity:
        if row.clip_events:
            findings.append(Finding(
                kind="stem_clipping",
                severity="warning",
                subject=row.track_id,
                metric="worst_clip_run_samples",
                observed=float(row.worst_clip_run_samples),
                expected=0.0,
                db_reference=row.track_id,
            ))
        cuts = [d for d in row.dropouts if d.kind == "zero_run"]
        if cuts:
            findings.append(Finding(
                kind="capture_dropout",
                severity="warning",
                subject=row.track_id,
                metric="dropouts",
                observed=float(len(cuts)),
                expected=0.0,
                db_reference=row.track_id,
            ))
        if row.discontinuities:
            findings.append(Finding(
                kind="discontinuity",
                severity="warning",
                subject=row.track_id,
                metric="discontinuities",
                observed=float(len(row.discontinuities)),
                expected=0.0,
                db_reference=row.track_id,
            ))
    for pair in phase_relations:
        if pair.polarity_inverted:
            findings.append(Finding(
                kind="polarity_inversion",
                severity="warning",
                subject=f"{pair.track_id_a} x {pair.track_id_b}",
                metric="correlation",
                observed=pair.correlation,
                expected=0.0,
                db_reference=pair.track_id_a,
            ))
    return findings


__all__ = [
    "DeclaredEnvelope",
    "DeclaredReverbSend",
    "DeclaredSpeech",
    "SectionWindow",
    "analyze_mix",
]
