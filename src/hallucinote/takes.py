"""Evidence retention — the rolling window over ``captures/``, and the
reachability sweep over ``analysis/``.

A **take** is one render's output directory, ``songs/<slug>/captures/<utc-ts>/``:
N+R+1 WAVs plus ``manifest.json``. At 48 kHz / stereo / 32-bit float a take costs
~23 MB per surface-minute, so a 24-surface five-minute song is ~2.8 GB — and
renders accumulate. This module is the rolling window that bounds them.

**Why deleting an old take is safe.** Captures are write-once, read-once: the
render writes them, ``ableton_analysis`` reads them once and emits a
self-contained MixReport to ``songs/<slug>/analysis/<ts>.json``. Baseline
comparison resolves against those JSONs (``audio.compare.resolve_baseline`` keys
on ``db_seq``) and never re-opens a WAV. What a take sweep costs is the ability
to re-analyze that specific take with different parameters; the durable
measurement survives.

**Which reports are never swept.** The MixReports are durable, but not all of
them are load-bearing: a report is referenced by a decision that CITES it (it
lives in ``measurements/``) or by a retained report that names it as its
``compare_to`` baseline. :func:`plan_report_sweep` gives every run under
``analysis/`` one of four dispositions — **cited**, **reachable**, **pinned**,
**working** — and only a *working* run is ever removed. Reachability, not
recency, protects a run, because reports are cross-referenced: a recency window
alone would delete the baseline a delta report's provenance points at.
``measurements/`` is never a sweep target at all. The written rule is
``docs/song-authoring-conventions.md`` → *Filesystem layout*.

**Decision: being the newest run for a ``db_seq`` is not a protection.**
Protecting it would keep ``compare_to=<seq>`` resolving for every DB state
forever, but in the mix-review loop every run follows a build, so every run
carries its own ``db_seq`` and is the newest for it. The rule would protect
every run, the window would bound only re-analyses of one DB state, and
``analysis/`` would grow by a run a session (the growth this sweep exists to
bound) while the sweep reported "nothing to prune". So the keep window is what
holds a DB state. ``compare_to=<seq>`` keeps resolving to the same file for
every state with a run inside the window: the window takes working runs newest
first, so that state's newest run is inside it too, or is protected. An older
state falls to the window. Once its runs are swept, ``compare_to=<seq>``
refuses and names the seqs that remain; if an older run of that state survives
for another reason (cited, pinned, a kept run's baseline), it resolves to that
one. Pin a run to hold a state past the window, or compare against an explicit
path.

**Plan then execute**, mirroring the sync layer's discipline: :func:`plan_sweep`
(and :func:`plan_report_sweep`) resolves and classifies EVERY take or run while
writing nothing, and :func:`execute_sweep` removes what the plan named. A caller
can therefore show the user exactly what would go (``--dry-run``) with no risk of
a half-applied sweep, and a mid-run failure can't leave classification and
deletion disagreeing.

**Two kinds of take are never swept.** A take carrying :data:`PIN_FILENAME` is pinned by
the operator and outlives the window entirely (it also does NOT consume a keep
slot — pinning a reference take must not silently evict a working one). A take
whose ``status.json`` still reads ``state="running"`` is mid-render and is left
alone. Everything outside ``captures/`` is out of reach of a take sweep by
construction: it is always scoped to one captures root and only ever removes its
immediate subdirectories, so a song's durable files (``captured_session.json``,
``build.py``, ``analysis/``, ``measurements/``) can never be its target. A report
sweep is scoped the same way, to one ``analysis/`` directory's immediate files.
"""
from __future__ import annotations

import json
import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from hallucinote.workspace import resolve_song_dir, validate_slug

# Written by the render handler into each take dir; also the completion
# heartbeat. ``state`` is "running" mid-render and "done"/"error" at the end.
STATUS_FILENAME = "status.json"

# Every complete take carries one. A subdirectory of a captures root WITHOUT a
# manifest is not a take (a stray dir, or a render that died before writing it)
# and is never swept — this module removes renders, not whatever else a user
# parked in the directory.
MANIFEST_FILENAME = "manifest.json"

# Operator pin marker. Contents are ignored; presence is the signal.
PIN_FILENAME = ".pinned"

ENV_KEEP = "HALLUCINOTE_CAPTURE_KEEP"
ENV_SWEEP = "HALLUCINOTE_CAPTURE_SWEEP"

# How many takes survive a sweep by default. Two, because the only reason to
# hold raw audio after analysis is a by-ear A/B against the previous mix pass —
# that needs the current take and the one before it, and nothing more.
DEFAULT_KEEP = 2


@dataclass(frozen=True)
class Take:
    """One render's output directory, with the facts a sweep decides on."""

    path: Path
    # The manifest's recorded capture time; "" when unreadable or absent.
    captured_at: str
    # Manifest mtime — the recency tiebreaker when captured_at is missing.
    mtime: float
    size_bytes: int
    pinned: bool
    # status.json still reads state="running": a render is writing here.
    in_flight: bool


@dataclass(frozen=True)
class SweepPlan:
    """What a sweep WOULD do. Produced without writing anything."""

    captures_root: Path
    keep: int
    # Survivors, newest first: the keep-window plus every pinned take.
    kept: tuple[Take, ...]
    # Takes this sweep would remove, newest first.
    sweep: tuple[Take, ...]

    @property
    def reclaimable_bytes(self) -> int:
        return sum(t.size_bytes for t in self.sweep)


@dataclass(frozen=True)
class SweepResult:
    """What a sweep actually did."""

    removed: tuple[Path, ...]
    freed_bytes: int
    # (take path, error message) for takes that could not be removed. Collected
    # rather than raised so one locked directory can't abandon the rest.
    failures: tuple[tuple[Path, str], ...]


def captures_root_for_slug(slug: str) -> Path:
    """The captures root for ``slug``, refusing a slug that isn't path-safe.

    THE choke point between a caller-supplied song slug and a recursive delete.
    ``resolve_song_dir`` joins the slug straight onto a songs root, and
    ``pathlib`` join semantics let an absolute slug replace that root outright
    (``Path("songs") / "/etc"`` is ``/etc``) while ``..`` segments walk out of
    the songs tree — either would aim a sweep at a directory that has nothing to
    do with the song. Every slug-taking entry point (the render path and the
    CLI) resolves through here, so validation cannot be forgotten at one of
    them.

    Raises ``ValueError`` (via :func:`workspace.validate_slug`) on a bad slug.
    """
    validate_slug(slug)
    return resolve_song_dir(slug) / "captures"


def recency_key(take_dir: Path) -> tuple[str, float, str]:
    """Recency sort key for a take directory, robust to non-ISO dir names.

    Renders name their dirs ISO-8601 (``20260527T200614Z``), but a dir may also
    be hand-named for a focused capture (e.g. ``v4-seam-verse2-chorus2``), and
    keying on the NAME lets such a dir shadow the newest render — ``'v'`` (0x76)
    sorts above every ``2026…`` timestamp (0x32). So key on the manifest's
    recorded ``captured_at``: the true capture time, naming-independent, and
    itself ISO-8601 so it still sorts chronologically. Fall back to the manifest
    mtime, then the dir name, when ``captured_at`` is absent (an old or partial
    manifest).

    This is the single definition of "newest take" in the tree — the analysis
    handler's captures selector reads it from here too. The two MUST agree: a
    sweep that ordered takes differently from the selector could remove the very
    take the next analysis would have chosen.
    """
    manifest = take_dir / MANIFEST_FILENAME
    captured_at = ""
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        captured_at = str(data.get("captured_at") or "")
    except (OSError, ValueError):
        pass
    try:
        mtime = manifest.stat().st_mtime
    except OSError:
        mtime = 0.0
    return (captured_at, mtime, take_dir.name)


def keep_from_env(default: int = DEFAULT_KEEP) -> int:
    """Retention window from :data:`ENV_KEEP`, falling back to ``default``.

    A malformed or negative value falls back rather than raising: this is read
    on the render path, where a typo'd env var must not break a capture. It
    cannot silently delete MORE than intended — the fallback is the default
    window, never zero.
    """
    raw = os.environ.get(ENV_KEEP)
    if raw is None:
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return value if value >= 0 else default


def sweep_enabled() -> bool:
    """False when :data:`ENV_SWEEP` is set to a falsey value — the operator
    opt-out from automatic retention. Any other value (including unset) leaves
    the sweep on, so the disk bound is the default rather than something you
    have to remember to switch on."""
    raw = os.environ.get(ENV_SWEEP)
    if raw is None:
        return True
    return raw.strip().lower() not in {"0", "false", "no", "off", ""}


def _dir_size_bytes(path: Path) -> int:
    total = 0
    for entry in path.rglob("*"):
        try:
            if entry.is_file():
                total += entry.stat().st_size
        except OSError:
            continue  # vanished or unreadable mid-walk; it contributes nothing
    return total


def _is_in_flight(take_dir: Path) -> bool:
    """True when ``status.json`` still reads ``state="running"``.

    A terminal state ("done"/"error") and an absent status file both mean the
    render is over — pre-heartbeat takes have no status.json at all, and they
    must stay sweepable.
    """
    try:
        data = json.loads((take_dir / STATUS_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return str(data.get("state") or "") == "running"


def list_takes(captures_root: Path | str) -> list[Take]:
    """Every take under ``captures_root``, newest first.

    A subdirectory without a :data:`MANIFEST_FILENAME` is not a take and is
    omitted — so it can never be swept. Returns ``[]`` for a missing or empty
    root rather than raising; "nothing to retain" is not an error.
    """
    root = Path(captures_root)
    if not root.is_dir():
        return []
    takes: list[Take] = []
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or not (entry / MANIFEST_FILENAME).exists():
            continue
        captured_at, mtime, _ = recency_key(entry)
        takes.append(
            Take(
                path=entry,
                captured_at=captured_at,
                mtime=mtime,
                size_bytes=_dir_size_bytes(entry),
                pinned=(entry / PIN_FILENAME).exists(),
                in_flight=_is_in_flight(entry),
            )
        )
    # Sort on the fields already read above rather than re-reading each
    # manifest: one read per take, and the ordering provably matches the
    # `captured_at` / `mtime` a caller sees on the Take.
    takes.sort(key=lambda t: (t.captured_at, t.mtime, t.path.name), reverse=True)
    return takes


def plan_sweep(
    captures_root: Path | str,
    *,
    keep: int,
    protect: tuple[Path, ...] | list[Path] = (),
    force: bool = False,
) -> SweepPlan:
    """Classify every take into kept vs swept. Writes nothing.

    ``keep`` is how many UNPINNED takes survive, newest first. Pinned takes
    always survive and are excluded from the count, so pinning a reference take
    never costs you a working one. ``protect`` names directories to keep
    regardless — the render path passes the dir it is about to write, so a sweep
    can never target the capture in progress. ``force`` overrides the in-flight
    guard, for an operator clearing a take whose render died leaving a stale
    ``state="running"`` marker behind.

    Raises ``ValueError`` for a negative ``keep`` — a caller asking to keep -1
    takes has a bug, and guessing on a destructive operation is worse than
    refusing.
    """
    if keep < 0:
        raise ValueError(f"keep must be >= 0, got {keep}")
    root = Path(captures_root)
    protected = {Path(p).resolve() for p in protect}

    kept: list[Take] = []
    sweep: list[Take] = []
    budget = keep
    for take in list_takes(root):
        if take.pinned:
            kept.append(take)
            continue
        if take.path.resolve() in protected:
            kept.append(take)
            continue
        if take.in_flight and not force:
            kept.append(take)
            continue
        if budget > 0:
            budget -= 1
            kept.append(take)
            continue
        sweep.append(take)

    return SweepPlan(
        captures_root=root,
        keep=keep,
        kept=tuple(kept),
        sweep=tuple(sweep),
    )


def execute_sweep(plan: SweepPlan | ReportSweepPlan) -> SweepResult:
    """Remove every take or run the plan named. Per-item failures are collected.

    A take is a directory and a report run is a file; each is removed as what it
    is. An item that can't be removed (permissions, an open file handle, a
    vanished path) records its error and the sweep continues — one stuck take
    must not strand the rest of the reclaimable space. The caller decides
    whether a non-empty ``failures`` is worth surfacing.
    """
    removed: list[Path] = []
    freed = 0
    failures: list[tuple[Path, str]] = []
    for take in plan.sweep:
        try:
            if isinstance(take, ReportRun):
                take.path.unlink()
            else:
                shutil.rmtree(take.path)
        except OSError as exc:
            failures.append((take.path, str(exc)))
            continue
        removed.append(take.path)
        freed += take.size_bytes
    return SweepResult(
        removed=tuple(removed),
        freed_bytes=freed,
        failures=tuple(failures),
    )


# --------------------------------------------------------------------------
# Report retention — the reachability sweep over ``analysis/``.
# --------------------------------------------------------------------------

# The song-relative directories the evidence rule speaks about. ``analysis/`` is
# the log of every mix-review run; ``measurements/`` holds the runs a decision
# cites; ``decisions/`` is where a citation is written.
ANALYSIS_DIRNAME = "analysis"
MEASUREMENTS_DIRNAME = "measurements"
DECISIONS_DIRNAME = "decisions"

# The four dispositions of ``docs/song-authoring-conventions.md``'s retention
# rule. Only WORKING is ever swept.
CITED = "cited"
REACHABLE = "reachable"
PINNED = "pinned"
WORKING = "working"

# How many unprotected (working) runs survive a report sweep by default — the
# same window as captures, so the two retention surfaces share one default.
# Every protected run survives on top of it and does not consume a slot.
DEFAULT_REPORT_KEEP = DEFAULT_KEEP


def report_pin_path(run: Path) -> Path:
    """The pin marker for one report run: ``<name>.json.pinned`` beside it.

    A take is a directory and carries :data:`PIN_FILENAME` inside it; a report
    is a file, so its marker is a sidecar with the same suffix. The sidecar does
    not end in ``.json``, so neither this sweep nor
    ``audio.compare.resolve_baseline`` ever mistakes it for a report.
    """
    return run.with_name(run.name + PIN_FILENAME)


@dataclass(frozen=True)
class ReportRun:
    """One MixReport file under ``analysis/``, with its disposition."""

    path: Path
    size_bytes: int
    # The report's ``db_seq`` per :func:`report_db_seq`; None for pre-tagging
    # or malformed values. Shown to the operator, never a protection.
    db_seq: int | None
    # Every ``compare_to.baseline.ref`` the report carries, verbatim.
    baseline_refs: tuple[str, ...]
    disposition: str
    # Why it has that disposition, in words an operator can act on.
    reason: str


@dataclass(frozen=True)
class ReportSweepPlan:
    """What a report sweep WOULD do. Produced without writing anything."""

    analysis_dir: Path
    keep: int
    # Survivors in filename (chronological) order, newest first.
    kept: tuple[ReportRun, ...]
    # Working runs this sweep would remove, newest first.
    sweep: tuple[ReportRun, ...]

    @property
    def reclaimable_bytes(self) -> int:
        return sum(r.size_bytes for r in self.sweep)


class SweepRefused(ValueError):
    """A report sweep that cannot prove every run it would remove is working.

    Raised rather than degrading to a partial sweep: deleting evidence on a
    best-effort basis is the failure the retention rule exists to prevent. The
    message names every run that caused the refusal.
    """


def baseline_refs_of(report: object) -> tuple[str, ...]:
    """Every ``compare_to.baseline.ref`` a parsed MixReport carries.

    Tolerant of shape: a report with no ``compare_to``, a null one, or a
    baseline without a string ``ref`` names no baseline.
    """
    if not isinstance(report, dict):
        return ()
    compare_to = report.get("compare_to")
    if not isinstance(compare_to, dict):
        return ()
    baseline = compare_to.get("baseline")
    if not isinstance(baseline, dict):
        return ()
    ref = baseline.get("ref")
    return (ref,) if isinstance(ref, str) and ref else ()


def ref_basename(ref: str) -> str:
    """The file a ``baseline.ref`` names, as a basename.

    Refs are written by ``paths.portable_path`` — song-relative POSIX
    (``analysis/<ts>.json``) when the baseline sat under the song, ``~``-collapsed
    or absolute otherwise. Matching on the basename alone is the CONSERVATIVE
    reading: a ref that happens to share a name with a local run protects that
    run too, and over-protecting only ever keeps a file.
    """
    return ref.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def report_db_seq(report: object) -> int | None:
    """The ``db_seq`` a parsed MixReport is keyed on, or None.

    Only an int that is not a bool is a key: a pre-tagging report's null, a
    hand-edited string, and ``true`` (which Python would otherwise let match
    seq 1) all name no DB state. The single definition —
    ``audio.compare.resolve_baseline`` selects baselines with it and a report
    sweep labels runs with it.
    """
    if not isinstance(report, dict):
        return None
    seq = report.get("db_seq")
    if isinstance(seq, int) and not isinstance(seq, bool):
        return seq
    return None


def report_files(directory: Path | str) -> list[Path]:
    """The report files in ``directory``, oldest first; ``[]`` when it is absent.

    The single definition of "a report in this directory" — every ``*.json``
    file except ``status.json``, the analyze handler's heartbeat.
    ``audio.compare.resolve_baseline`` draws its candidates from here and a
    report sweep its runs, so the resolver can never select a file the sweep
    did not classify. Filenames are ISO-8601 UTC, so name order is
    chronological, which is what lets the resolver's "latest wins" scan in
    this order. Lives here rather than beside the resolver because this module
    is imported on the render path and must stay stdlib-only, and
    ``hallucinote.audio`` loads numpy.
    """
    root = Path(directory)
    if not root.is_dir():
        return []
    return sorted(
        p for p in root.glob("*.json")
        if p.is_file() and p.name != STATUS_FILENAME
    )


def plan_report_sweep(
    analysis_dir: Path | str,
    *,
    keep: int,
    cited: dict[str, str],
    reachable: dict[str, str] | None = None,
    force: bool = False,
) -> ReportSweepPlan:
    """Classify every run under ``analysis_dir`` and name the ones to sweep.

    Writes nothing. Dispositions, in precedence order:

    - **cited** — the run's basename is a key of ``cited`` (value: where it is
      cited). A cited run belongs in ``measurements/``; the reason says whether
      a copy is already there.
    - **pinned** — :func:`report_pin_path` exists beside it.
    - **reachable** — a basename in ``reachable`` (the caller's external
      references, e.g. the baselines of ``measurements/`` runs), or the
      ``compare_to`` baseline of any run this plan keeps. The latter is a
      closure: a working run kept by the window protects its baseline too, so
      no kept delta report is left pointing at a deleted file.
    - **working** — everything else. The newest ``keep`` of them survive; the
      rest are swept. Protected runs do not consume a keep slot.

    Being the newest run for a ``db_seq`` protects nothing on its own — the
    window holds recent DB states, and the module docstring records why.

    Refuses (:class:`SweepRefused`) rather than guess when it cannot see every
    reference: a ``*.json`` that does not parse might name a baseline, so its
    presence stops the sweep and names it. An analysis in flight (the heartbeat
    reads ``running``) is about to resolve a baseline from this directory, so it
    stops the sweep too unless ``force`` — the operator clearing a heartbeat a
    crashed analysis left behind.

    Raises ``ValueError`` for a negative ``keep``.
    """
    if keep < 0:
        raise ValueError(f"keep must be >= 0, got {keep}")
    root = Path(analysis_dir)
    external = dict(reachable or {})

    # The analyze handler writes the same heartbeat shape a render writes into
    # a take, so the take guard reads it.
    if _is_in_flight(root) and not force:
        raise SweepRefused(
            f"an analysis is in flight in {root} ({STATUS_FILENAME} reads "
            "state=running) — it may be resolving a baseline from this "
            "directory. Re-run when it finishes, or pass force if the "
            "heartbeat is stale."
        )

    files = report_files(root)
    parsed: dict[str, dict] = {}
    unreadable: list[str] = []
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            unreadable.append(path.name)
            continue
        parsed[path.name] = data if isinstance(data, dict) else {}
    if unreadable:
        raise SweepRefused(
            f"cannot read {', '.join(unreadable)} in {root} — an unreadable "
            "report may name a baseline this sweep would otherwise remove. "
            "Repair or move it, then re-run."
        )

    names = [p.name for p in files]
    by_name = {p.name: p for p in files}
    status: dict[str, tuple[str, str]] = {}

    for name in names:
        if name in cited:
            promoted = (root.parent / MEASUREMENTS_DIRNAME / name).is_file()
            status[name] = (
                CITED,
                f"cited by {cited[name]}; "
                + (
                    f"its copy in {MEASUREMENTS_DIRNAME}/ is the durable one"
                    if promoted
                    else f"copy it into {MEASUREMENTS_DIRNAME}/"
                ),
            )
        elif report_pin_path(by_name[name]).exists():
            status[name] = (PINNED, "operator pin")
        elif name in external:
            status[name] = (REACHABLE, external[name])

    def close_over_baselines(frontier: list[str]) -> None:
        # Every kept run's baseline is kept, transitively.
        while frontier:
            holder = frontier.pop()
            for ref in baseline_refs_of(parsed[holder]):
                target = ref_basename(ref)
                if target in by_name and target not in status:
                    status[target] = (REACHABLE, f"compare_to baseline of {holder}")
                    frontier.append(target)

    # Protected runs' baselines first, then each window run's baselines as the
    # window admits it. A baseline is older than the run naming it, so walking
    # newest first marks it reachable before the window reaches it: a reachable
    # run is never mistaken for a working one and never spends a keep slot.
    close_over_baselines(list(status))
    budget = keep
    for name in reversed(names):  # newest first
        if budget == 0:
            break
        if name in status:
            continue
        budget -= 1
        status[name] = (WORKING, "within the keep window")
        close_over_baselines([name])

    kept: list[ReportRun] = []
    sweep: list[ReportRun] = []
    for name in reversed(names):
        path = by_name[name]
        disposition, reason = status.get(
            name, (WORKING, "not cited, pinned or reachable, and outside the keep window"),
        )
        run = ReportRun(
            path=path,
            size_bytes=path.stat().st_size,
            db_seq=report_db_seq(parsed[name]),
            baseline_refs=baseline_refs_of(parsed[name]),
            disposition=disposition,
            reason=reason,
        )
        (kept if name in status else sweep).append(run)

    return ReportSweepPlan(
        analysis_dir=root, keep=keep, kept=tuple(kept), sweep=tuple(sweep),
    )


def citing_files(
    song_dir: Path | str, extra_roots: Sequence[Path | str] = (),
) -> list[Path]:
    """The documents a citation can be written in: the song's
    ``decisions/*.md``, plus ``extra_roots``.

    The default is decisions only — the convention is that a decision cites the
    run it acted on. ``extra_roots`` widens the surface for a caller that knows
    of another published document quoting a song's figures; each entry is a
    Markdown file, or a directory whose ``*.md`` files are read.
    """
    song = Path(song_dir)
    files = sorted((song / DECISIONS_DIRNAME).glob("*.md"))
    for root in extra_roots:
        path = Path(root)
        files.extend(sorted(path.glob("*.md")) if path.is_dir() else [path])
    return files


def find_citations(
    names: set[str] | list[str] | tuple[str, ...],
    documents: list[Path],
    *,
    relative_to: Path | None = None,
) -> dict[str, str]:
    """Which of ``names`` (basenames) appear in which of ``documents``.

    A citation is the file's basename written in the document's text — the
    grep the convention describes, mechanized. Returns ``{name: "doc, doc"}``
    for every cited name, the documents shown relative to ``relative_to`` when
    they sit under it. Raises ``OSError`` when a document cannot be read: an
    unread decision is an unseen citation, and a sweep must not guess past it.
    """
    wanted = set(names)
    cites: dict[str, list[str]] = {}
    for doc in documents:
        text = doc.read_text(encoding="utf-8")
        shown = str(doc)
        if relative_to is not None:
            try:
                shown = doc.relative_to(relative_to).as_posix()
            except ValueError:
                pass
        for name in wanted:
            if name in text:
                cites.setdefault(name, []).append(shown)
    return {name: ", ".join(docs) for name, docs in cites.items()}


def measurement_baselines(song_dir: Path | str) -> dict[str, str]:
    """Basenames that ``measurements/`` runs name as their ``compare_to``
    baseline, each mapped to the run that names it.

    A cited run is permanent, so its baseline is reachable for as long as it
    exists — whether or not anything under ``analysis/`` still names it. Raises
    :class:`SweepRefused` for a ``*.json`` there that does not parse, for the
    same reason :func:`plan_report_sweep` does.
    """
    out: dict[str, str] = {}
    unreadable: list[str] = []
    for path in report_files(Path(song_dir) / MEASUREMENTS_DIRNAME):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            unreadable.append(path.name)
            continue
        for ref in baseline_refs_of(data):
            out.setdefault(
                ref_basename(ref),
                f"compare_to baseline of {MEASUREMENTS_DIRNAME}/{path.name}",
            )
    if unreadable:
        raise SweepRefused(
            f"cannot read {', '.join(unreadable)} in {MEASUREMENTS_DIRNAME}/ — "
            "an unreadable measurement may name a baseline this sweep would "
            "otherwise remove"
        )
    return out


def plan_song_report_sweep(
    song_dir: Path | str,
    *,
    keep: int,
    force: bool = False,
    citing_roots: Sequence[Path | str] = (),
) -> ReportSweepPlan:
    """:func:`plan_report_sweep` for one song, with its references resolved.

    Citations come from :func:`citing_files` (``decisions/*.md`` plus
    ``citing_roots``); external reachability from :func:`measurement_baselines`.
    """
    song = Path(song_dir)
    analysis = song / ANALYSIS_DIRNAME
    names = {p.name for p in report_files(analysis)}
    cited = find_citations(names, citing_files(song, citing_roots), relative_to=song)
    return plan_report_sweep(
        analysis,
        keep=keep,
        cited=cited,
        reachable=measurement_baselines(song),
        force=force,
    )


@dataclass(frozen=True)
class Unaccounted:
    """An evidence file nothing accounts for."""

    path: Path
    why: str


def _evidence_files(directory: Path) -> list[Path]:
    """Every evidence file under ``directory`` — heartbeats and pin markers
    are bookkeeping, not evidence."""
    if not directory.is_dir():
        return []
    return sorted(
        p for p in directory.rglob("*")
        if p.is_file()
        and p.name != STATUS_FILENAME
        and not p.name.endswith(PIN_FILENAME)
    )


def unaccounted_evidence(
    song_dir: Path | str,
    *,
    citing_roots: Sequence[Path | str] = (),
) -> list[Unaccounted]:
    """Evidence files the retention rule cannot account for.

    - A file under ``measurements/`` is accounted for when its basename is
      cited (:func:`citing_files` — ``decisions/*.md`` plus ``citing_roots``).
    - A file under ``analysis/`` is accounted for when it is cited, or when a
      report under ``analysis/`` or ``measurements/`` names it as its
      ``compare_to`` baseline.

    The rule is deliberately stricter than the sweep's keep-set: pins and the
    keep window keep a working run on disk, but they do not make it something a
    published tree should carry. Reads files by path only.
    """
    song = Path(song_dir)
    measurements = _evidence_files(song / MEASUREMENTS_DIRNAME)
    analysis = _evidence_files(song / ANALYSIS_DIRNAME)
    names = {p.name for p in (*measurements, *analysis)}
    cited = find_citations(names, citing_files(song, citing_roots))

    baselines: set[str] = set()
    for path in (*measurements, *analysis):
        if path.suffix != ".json":
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue  # its own accounting is checked below; it names nothing
        baselines.update(ref_basename(r) for r in baseline_refs_of(data))

    out: list[Unaccounted] = []
    for path in measurements:
        if path.name not in cited:
            out.append(Unaccounted(path, "no citing document names it"))
    for path in analysis:
        if path.name not in cited and path.name not in baselines:
            out.append(Unaccounted(
                path,
                "not cited, and no retained report names it as a compare_to baseline",
            ))
    return out


def format_bytes(n: int) -> str:
    """Human-readable size for CLI and log output."""
    step = 1024.0
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < step or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= step
    return f"{size:.1f} GB"  # pragma: no cover - loop always returns at GB


__all__ = [
    "ANALYSIS_DIRNAME",
    "CITED",
    "DECISIONS_DIRNAME",
    "DEFAULT_KEEP",
    "DEFAULT_REPORT_KEEP",
    "ENV_KEEP",
    "ENV_SWEEP",
    "MANIFEST_FILENAME",
    "MEASUREMENTS_DIRNAME",
    "PINNED",
    "PIN_FILENAME",
    "REACHABLE",
    "STATUS_FILENAME",
    "WORKING",
    "ReportRun",
    "ReportSweepPlan",
    "SweepPlan",
    "SweepRefused",
    "SweepResult",
    "Take",
    "Unaccounted",
    "baseline_refs_of",
    "captures_root_for_slug",
    "citing_files",
    "execute_sweep",
    "find_citations",
    "format_bytes",
    "keep_from_env",
    "list_takes",
    "measurement_baselines",
    "plan_report_sweep",
    "plan_song_report_sweep",
    "plan_sweep",
    "recency_key",
    "ref_basename",
    "report_db_seq",
    "report_files",
    "report_pin_path",
    "sweep_enabled",
    "unaccounted_evidence",
]
