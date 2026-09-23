"""``hallucinote evidence`` — inspect and prune a song's MixReport evidence.

Every mix-review run writes a MixReport to ``songs/<slug>/analysis/``, and the
runs a decision cites live in ``songs/<slug>/measurements/``. Nothing bounded
``analysis/`` before this command: it is the operator surface over
``hallucinote.takes.plan_report_sweep``, which gives each run one of four
dispositions and only ever removes a *working* one:

- **cited** — a ``decisions/*.md`` names the file. Permanent; one still in
  ``analysis/`` belongs in ``measurements/``.
- **reachable** — another retained run names it as its ``compare_to``
  baseline, or it is the newest run for its ``db_seq`` (the one
  ``compare_to=<seq>`` resolves to).
- **pinned** — the operator marked it (``evidence pin``).
- **working** — everything else. The newest ``--keep`` survive.

The written rule is ``docs/song-authoring-conventions.md`` → *Filesystem layout*.

Commands::

    hallucinote evidence list [--song SLUG] [--cite-root PATH ...]
    hallucinote evidence prune (--song SLUG | --all) [--keep N]
                               [--dry-run | --apply] [--force] [--cite-root PATH ...]
    hallucinote evidence pin <run.json>
    hallucinote evidence unpin <run.json>

``prune`` is a dry run unless ``--apply`` is given, and it requires an explicit
``--song`` or ``--all``: deleting evidence should never be what happens when you
forget an argument. When it cannot prove a run is working — an unreadable
report, or an analysis in flight — it refuses and names why, rather than
deleting what it can.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from hallucinote.takes import (
    ANALYSIS_DIRNAME,
    DEFAULT_REPORT_KEEP,
    MEASUREMENTS_DIRNAME,
    ReportRun,
    SweepRefused,
    citing_files,
    execute_sweep,
    find_citations,
    format_bytes,
    plan_song_report_sweep,
    report_pin_path,
    unaccounted_evidence,
)
from hallucinote.workspace import (
    ENV_SONGS_ROOT,
    LAYOUT_SONG,
    find_workspace,
    resolve_song_dir,
    validate_slug,
)


def _song_dir(slug: str) -> Path:
    """The song directory for ``slug``, refusing a slug that isn't path-safe.

    The choke point between a caller-supplied slug and a delete, for the same
    reason as ``takes.captures_root_for_slug``: an absolute slug or a ``..``
    segment would otherwise aim a sweep outside the songs tree.
    """
    validate_slug(slug)
    return resolve_song_dir(slug)


def discover_song_slugs() -> list[str]:
    """Every song with an ``analysis/`` or ``measurements/`` directory.

    Mirrors ``captures_cli.discover_song_slugs``'s root precedence —
    ``$HALLUCINOTE_SONGS_ROOT``, then a ``hallucinote.toml`` marker found above
    or (unambiguously) below, then the legacy ``songs/`` — so that ``--all``
    enumerates the root the per-slug resolver writes to. A sibling songs repo is
    out of an enumeration's reach for the reason that function records; naming
    the song with ``--song`` reaches it.
    """
    env = os.environ.get(ENV_SONGS_ROOT)
    if env:
        root = Path(env)
    else:
        ws = find_workspace(descend=True)
        if ws is not None and ws.layout == LAYOUT_SONG:
            return [ws.slug] if ws.slug else []
        root = (ws.root / ws.songs_root) if ws is not None else Path("songs")
    if not root.is_dir():
        return []
    return sorted(
        p.name for p in root.iterdir()
        if p.is_dir()
        and ((p / ANALYSIS_DIRNAME).is_dir() or (p / MEASUREMENTS_DIRNAME).is_dir())
    )


def _describe(run: ReportRun) -> str:
    return (
        f"  {run.path.name:<28} {format_bytes(run.size_bytes):>10}  "
        f"{run.disposition:<9}  {run.reason}"
    )


def _unknown_song(slug: str) -> bool:
    return not _song_dir(slug).is_dir()


def _list_song(slug: str, keep: int, cite_roots: list[str]) -> None:
    song = _song_dir(slug)
    print(f"{slug}")
    try:
        plan = plan_song_report_sweep(song, keep=keep, citing_roots=cite_roots)
    except SweepRefused as exc:
        print(f"  {ANALYSIS_DIRNAME}/: cannot classify — {exc}")
    else:
        runs = sorted((*plan.kept, *plan.sweep), key=lambda r: r.path.name, reverse=True)
        print(f"  {ANALYSIS_DIRNAME}/ — {len(runs)} run(s)")
        for run in runs:
            print(_describe(run))
        if plan.sweep:
            print(
                f"  {len(plan.sweep)} working run(s) outside a keep window of "
                f"{keep} — `prune --song {slug} --apply` would remove them, "
                f"{format_bytes(plan.reclaimable_bytes)}"
            )

    measured = sorted(
        p for p in (song / MEASUREMENTS_DIRNAME).glob("*") if p.is_file()
    ) if (song / MEASUREMENTS_DIRNAME).is_dir() else []
    cites = find_citations(
        {p.name for p in measured}, citing_files(song, cite_roots), relative_to=song,
    )
    print(f"  {MEASUREMENTS_DIRNAME}/ — {len(measured)} file(s), never swept")
    for path in measured:
        where = f"cited by {cites[path.name]}" if path.name in cites else "UNCITED"
        print(f"  {path.name:<40} {format_bytes(path.stat().st_size):>10}  {where}")

    loose = unaccounted_evidence(song, citing_roots=cite_roots)
    if loose:
        print("  unaccounted (cite it from a decision, or remove it):")
        for item in loose:
            print(f"    {item.path.relative_to(song).as_posix()} — {item.why}")


def _cmd_list(args: argparse.Namespace) -> int:
    if args.song and _unknown_song(args.song):
        print(f"error: no song directory for {args.song!r}", file=sys.stderr)
        return 2
    slugs = [args.song] if args.song else discover_song_slugs()
    if not slugs:
        print("no songs with evidence directories found", file=sys.stderr)
        return 0
    for slug in slugs:
        _list_song(slug, args.keep, args.cite_root)
    return 0


def _cmd_prune(args: argparse.Namespace) -> int:
    if not args.song and not args.all:
        print(
            "error: prune requires --song SLUG or --all (deleting evidence is "
            "not the default for a forgotten argument)",
            file=sys.stderr,
        )
        return 2
    if args.dry_run and args.apply:
        print("error: --dry-run and --apply contradict each other", file=sys.stderr)
        return 2
    if args.song and _unknown_song(args.song):
        print(f"error: no song directory for {args.song!r}", file=sys.stderr)
        return 2
    slugs = [args.song] if args.song else discover_song_slugs()

    failed = False
    removed_names: list[str] = []
    total_freed = 0
    for slug in slugs:
        try:
            plan = plan_song_report_sweep(
                _song_dir(slug), keep=args.keep, force=args.force,
                citing_roots=args.cite_root,
            )
        except SweepRefused as exc:
            failed = True
            print(f"{slug}: REFUSED — {exc}", file=sys.stderr)
            continue
        if not plan.sweep:
            print(f"{slug}: nothing to prune ({len(plan.kept)} run(s) kept)")
            continue
        print(
            f"{slug}: {len(plan.sweep)} working run(s) to remove, "
            f"{format_bytes(plan.reclaimable_bytes)} reclaimable"
        )
        for run in plan.sweep:
            print(_describe(run))
        if not args.apply:
            continue
        result = execute_sweep(plan)
        total_freed += result.freed_bytes
        removed_names.extend(f"{slug}/{p.name}" for p in result.removed)
        for path, err in result.failures:
            failed = True
            print(f"  FAILED to remove {path}: {err}", file=sys.stderr)

    if not args.apply:
        print("\n(dry run — nothing was removed; pass --apply to remove)")
    elif removed_names:
        # Name them, not just count them: once the files are gone this output
        # is the only record they existed.
        print(
            f"\nremoved {len(removed_names)} run(s), freed {format_bytes(total_freed)}: "
            + ", ".join(removed_names)
        )
    return 1 if failed else 0


def _cmd_pin(args: argparse.Namespace) -> int:
    run = Path(args.run)
    if not run.is_file() or run.suffix != ".json":
        print(f"error: not a report file: {run}", file=sys.stderr)
        return 2
    report_pin_path(run).write_text(
        "Pinned: evidence sweeps skip this run. Delete this file to unpin.\n",
        encoding="utf-8",
    )
    print(f"pinned {run}")
    return 0


def _cmd_unpin(args: argparse.Namespace) -> int:
    run = Path(args.run)
    marker = report_pin_path(run)
    if not marker.exists():
        print(f"{run} was not pinned")
        return 0
    marker.unlink()
    print(f"unpinned {run}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hallucinote evidence",
        description=(
            "Inspect and prune a song's MixReport evidence. Only working runs "
            "are ever removed; cited, reachable and pinned runs are kept, and "
            f"{MEASUREMENTS_DIRNAME}/ is never touched."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def cite_root(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--cite-root", action="append", default=[], metavar="PATH",
            help="another Markdown file (or directory of them) whose text counts "
                 "as a citation, beside the song's decisions/ (repeatable)",
        )

    def keep(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--keep", type=int, default=DEFAULT_REPORT_KEEP,
            help="how many working runs to keep, newest first "
                 f"(default {DEFAULT_REPORT_KEEP}); protected runs never count",
        )

    p_list = sub.add_parser("list", help="show each run with its disposition")
    p_list.add_argument("--song", help="song slug (default: every song)")
    keep(p_list)
    cite_root(p_list)
    p_list.set_defaults(func=_cmd_list)

    p_prune = sub.add_parser("prune", help="remove working runs outside the keep window")
    p_prune.add_argument("--song", help="song slug to prune")
    p_prune.add_argument("--all", action="store_true", help="prune every song")
    keep(p_prune)
    p_prune.add_argument(
        "--dry-run", action="store_true",
        help="print what would be removed without deleting (the default)",
    )
    p_prune.add_argument(
        "--apply", action="store_true", help="actually remove the working runs named",
    )
    p_prune.add_argument(
        "--force", action="store_true",
        help="prune even though analysis/status.json reads state=running "
             "(use when an analysis died and left a stale heartbeat)",
    )
    cite_root(p_prune)
    p_prune.set_defaults(func=_cmd_prune)

    p_pin = sub.add_parser("pin", help="mark a run so sweeps never remove it")
    p_pin.add_argument("run", help="path to the report JSON")
    p_pin.set_defaults(func=_cmd_pin)

    p_unpin = sub.add_parser("unpin", help="remove a run's pin marker")
    p_unpin.add_argument("run", help="path to the report JSON")
    p_unpin.set_defaults(func=_cmd_unpin)

    args = parser.parse_args(argv)
    if getattr(args, "keep", None) is not None and args.keep < 0:
        print("error: --keep must be >= 0", file=sys.stderr)
        return 2
    try:
        return int(args.func(args))
    except ValueError as exc:
        # A slug that isn't path-safe is refused before any directory is
        # resolved. Surface it as a usage error rather than a traceback.
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        # An unreadable citing document is an unseen citation: stop, and say
        # which, rather than classify past it.
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover - console entry
    raise SystemExit(main())
