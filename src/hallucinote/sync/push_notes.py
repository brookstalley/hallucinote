"""Scoped note push — materialize only targeted / content-changed clips to Live.

Single-model bulk authoring (build-plan B1). Notes are authored as code in a
song's ``build.py``, materialized to the DB through mutators, and pushed to Live
by this module **without the notes ever entering the agent's context** — the
agent runs one command; the bytes flow DB → TCP → Live (the "code execution with
MCP" pattern). This is the incremental compose loop's materialize step: push one
clip (or only the clips whose note content changed) instead of the gated
fourteen-phase :func:`push_execute.execute_push`.

Why a separate path, not a flag on ``execute``: ``execute`` runs all fourteen phases
behind a coherence gate and writes ``.last-push-state.json``. The compose loop
wants a cheap, repeatable "re-materialize these clips" step with its own
content-change tracking — conflating the two schemas/contracts would muddy both.

**Change detection is content-based, not event-watermark based.** A whole-DB
rebuild re-emits ``CLIP_NOTES_REPLACED`` for every clip even when content is
identical, so an event watermark would over-push. Instead each clip carries a
fingerprint — a hash of the **MCP wire shape** (exactly what gets sent to Live).
Move, delete, and total-replace all change the fingerprint; a rebuilt-identical
clip (or a DB change that doesn't alter the wire shape, e.g. tags-only) is
skipped. Fingerprints are recorded in ``.last-notes-push.json`` and compared on
the next ``changed_only`` run.

**The ledger is scoped to the state dir, and it records what WE last sent — not
what Live currently holds.** ``.last-notes-push.json`` is a fixed filename
under ``state_dir`` (the DB's parent by default), so every per-branch DB of one
song shares ONE ledger; clip ids are per-DB, so the entries stay disjoint and a
push from one DB can never mark another DB's clip "unchanged". What no
content-based ledger can see is a change to Live that this path did not make —
a full ``execute``, a hand edit, or a push driven from a sibling DB. So a
``changed_only`` run reporting ``pushed: 0`` is a true statement about the DB it
was handed, and reads as a discrepancy only when the DB it was handed is not
the one that was rebuilt (SYN-4T7B; the two-DB split behind that report was
WSP-8Q4M in ``resolve_db_path``, since fixed). ``tests/unit/sync/
test_push_notes.py`` pins both halves.

The summary returned to the caller carries **note counts, never note arrays**
(reference-style result, per MCP large-payload guidance).
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..db import queries as Q
from ..paths import SONG_DIR_IGNORED_FILES, self_ignore_files
from . import push

logger = logging.getLogger(__name__)

# Lives next to the DB (or an explicit --state-dir), beside .last-push-state.json
# but with a distinct name so the full-push and notes-push schemas never collide.
NOTES_PUSH_STATE = ".last-notes-push.json"


def clip_fingerprint(notes: list[dict[str, Any]]) -> str:
    """Content hash of what this clip would materialize to Live.

    Fingerprints the **MCP wire shape** (:func:`push._notes_for_mcp`), so the
    fingerprint answers exactly "does Live need updating?": a DB change that
    doesn't alter the wire shape (tags-only) won't force a push, and a move /
    delete / total-replace will. Sorted on the full note tuple so a
    reordered-but-identical set hashes the same.
    """
    wire = push._notes_for_mcp(notes)
    tuples = sorted(
        (n["pitch"], n["start_time"], n["duration"], n["velocity"], n["mute"])
        for n in wire
    )
    blob = json.dumps(tuples, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


@dataclass
class ScopedPushResult:
    """Outcome of a scoped note push. Counts only — never note arrays."""

    pushed: list[dict[str, Any]] = field(default_factory=list)   # {clip_id, name, note_count}
    skipped: list[dict[str, Any]] = field(default_factory=list)  # {clip_id, name, reason}
    errors: list[dict[str, Any]] = field(default_factory=list)   # {clip_id, name, error}
    connection_lost: bool = False

    def to_summary(self) -> dict[str, Any]:
        return {
            "pushed": self.pushed,
            "skipped": self.skipped,
            "errors": self.errors,
            "connection_lost": self.connection_lost,
            "counts": {
                "pushed": len(self.pushed),
                "skipped": len(self.skipped),
                "errors": len(self.errors),
            },
        }


def format_summary(result: ScopedPushResult) -> str:
    """One-page stdout summary for the CLI — counts + a JSON block, never notes."""
    c = result.to_summary()["counts"]
    head = (
        f"scoped notes push: {c['pushed']} pushed, {c['skipped']} skipped, "
        f"{c['errors']} error(s)"
        + (" — CONNECTION LOST" if result.connection_lost else "")
        + "\n"
    )
    return head + json.dumps(result.to_summary(), indent=2) + "\n"


def _load_fingerprints(state_path: Path) -> dict[str, str]:
    """Last-pushed fingerprints, or {} if absent/unreadable.

    A missing or corrupt state file is treated as "nothing pushed yet" — the
    safe direction (``changed_only`` then pushes everything; ``set_notes`` is
    idempotent). Corruption is logged, not swallowed.
    """
    if not state_path.exists():
        return {}
    try:
        data = json.loads(state_path.read_text())
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning(
            "notes-push state %s unreadable (%s); treating as empty",
            state_path, exc,
        )
        return {}
    fps = data.get("fingerprints")
    return fps if isinstance(fps, dict) else {}


def _resolve_candidates(
    conn: sqlite3.Connection,
    *,
    song_id: str,
    clip_ids: list[str] | None,
    result: ScopedPushResult,
) -> list[sqlite3.Row]:
    """Explicit clip_ids (in order), else every clip on the song.

    An explicit clip_id that doesn't exist is surfaced as an error rather than
    silently dropped — the caller named it on purpose.
    """
    if clip_ids:
        rows: list[sqlite3.Row] = []
        for cid in clip_ids:
            row = Q.get_clip(conn, cid)
            if row is None:
                result.errors.append(
                    {"clip_id": cid, "name": None, "error": f"clip {cid} not found"}
                )
            else:
                rows.append(row)
        return rows
    return list(Q.get_clips_for_song(conn, song_id))


def push_notes(
    conn: sqlite3.Connection,
    *,
    song_id: str,
    session_id: str,
    state_dir: Path,
    clip_ids: list[str] | None = None,
    changed_only: bool = False,
    send_fn: Callable[..., Any] | None = None,
    actor: str = "sync",
    reason: str | None = None,
) -> ScopedPushResult:
    """Materialize the targeted clips' notes to Live; record fingerprints.

    Scope: ``clip_ids`` (explicit) else the whole song. With ``changed_only``,
    a clip whose fingerprint matches the last push is skipped. Each in-scope
    clip is planned via :func:`push.plan_push_clip` (which chooses create vs
    replace_notes) and dispatched via ``send_fn`` (defaults to the MCP TCP
    client). Successful pushes update ``.last-notes-push.json``.

    Aborts on a connection-class failure (Live unreachable) — there's no point
    continuing — and records every successfully-pushed clip's fingerprint up to
    that point so a re-run skips them.
    """
    if send_fn is None:
        # Escalation-aware: a call that outruns Live's ceiling returns ok=True
        # with a job handle, and reading that as a result books work that has
        # not landed. See sync/live_escalation.
        from hallucinote.sync.live_escalation import (
            resolve_client_send,
            stderr_progress,
        )

        send_fn = resolve_client_send(progress_fn=stderr_progress)
    from hallucinote_mcp.wire import Request  # type: ignore[import-not-found]
    try:
        from hallucinote_mcp.client import (  # type: ignore[import-not-found]
            LiveConnectionError as _LiveConnectionError,
        )
        _CONNECTION_EXCS: tuple[type[BaseException], ...] = (_LiveConnectionError, OSError)
    except ImportError:
        _CONNECTION_EXCS = (OSError,)

    state_path = state_dir / NOTES_PUSH_STATE
    prior_fps = _load_fingerprints(state_path)
    new_fps = dict(prior_fps)

    result = ScopedPushResult()
    candidates = _resolve_candidates(
        conn, song_id=song_id, clip_ids=clip_ids, result=result,
    )

    for row in candidates:
        cid = row["id"]
        name = row["name"]
        if row["kind"] == "audio":
            # An audio clip hosts no notes — this is a PERMANENT skip, not a
            # pending one. The clip itself is pushed by the clips phase; there
            # is simply nothing for a NOTE push to do with it.
            result.skipped.append({
                "clip_id": cid, "name": name,
                "reason": "kind='audio': an audio clip has no notes — the clip "
                          "itself is materialized by the clips phase",
            })
            continue
        notes = Q.get_notes_for_clip(conn, cid)
        fp = clip_fingerprint(notes)

        if changed_only and prior_fps.get(cid) == fp:
            result.skipped.append({"clip_id": cid, "name": name, "reason": "unchanged"})
            continue

        try:
            plan = push.plan_push_clip(conn, clip_id=cid, session_id=session_id)
        except ValueError as exc:
            # e.g. the clip's track isn't linked yet — run a full push first.
            result.errors.append({"clip_id": cid, "name": name, "error": str(exc)})
            continue

        # PSH-6W2J: a note edit to a session clip must also reach its
        # arrangement copies (distinct Live clips made by duplicate_to_arrangement).
        # Append a replace_notes(location='arrangement') refresh per LINKED
        # placement so the scoped compose loop propagates to the arrangement,
        # not just the session clip. Unlinked placements (first push, before the
        # arrangement phase materialized them) and audio sources emit nothing.
        arr_plan = push.plan_push_arrangement_clip_notes(
            conn, clip_id=cid, session_id=session_id
        )
        plan.calls.extend(arr_plan.calls)

        results_payload: list[dict[str, Any]] = []
        clip_ok = True
        for call in plan.calls:
            action = call.args.get("action")
            params = {k: v for k, v in call.args.items() if k != "action"}
            req = Request(tool=call.tool, action=action or "", params=params)
            try:
                resp = send_fn(req)
            except _CONNECTION_EXCS as exc:
                result.errors.append(
                    {"clip_id": cid, "name": name,
                     "error": f"{type(exc).__name__}: {exc}"}
                )
                result.connection_lost = True
                clip_ok = False
                break

            ok = bool(getattr(resp, "ok", False))
            results_payload.append({
                "key": call.key,
                "tool": call.tool,
                "ok": ok,
                "result": getattr(resp, "result", None) if ok else None,
                "error": getattr(resp, "error", None) if not ok else None,
            })
            if not ok:
                clip_ok = False
                result.errors.append(
                    {"clip_id": cid, "name": name,
                     "error": getattr(resp, "error", None)}
                )

        # Record any successful create-links (replace_notes records nothing).
        if results_payload:
            apply_warnings = push.apply_push_results(
                conn, results_payload, session_id=session_id,
                actor=actor, reason=reason or f"scoped notes push clip={cid}",
            )
            # Notes pushes emit no perform_batch: keys, so this is empty today
            # — surfaced anyway so a future key kind can't be silently eaten.
            for w in apply_warnings:
                result.errors.append({"clip_id": cid, "name": name, "error": w})

        if clip_ok:
            new_fps[cid] = fp
            result.pushed.append({"clip_id": cid, "name": name, "note_count": len(notes)})

        if result.connection_lost:
            break

    # Persist fingerprints (best-effort, even after a connection abort, so a
    # re-run skips the clips that did land).
    state_dir.mkdir(parents=True, exist_ok=True)
    # WSP-3R7K: these state caches are regenerable push bookkeeping that sits
    # in the song dir beside authored work, so they self-ignore by NAME (a
    # blanket ignore here would swallow build.py and the snapshot). Written
    # where they are generated, so a workspace that predates
    # `init-workspace`'s managed root block stops surfacing them.
    self_ignore_files(state_dir, SONG_DIR_IGNORED_FILES)
    state_path.write_text(
        json.dumps(
            {"song_id": song_id, "session_id": session_id, "fingerprints": new_fps},
            indent=2,
        )
        + "\n"
    )
    return result
