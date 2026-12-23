"""Load a :class:`~hallucinote.generators.kit.Kit` from the database.

This module exists to keep ``generators/`` pure. The purity norm
(`project-preferences.md`, "Generators stay pure") earns its keep by making
musical primitives constructible and testable with no DB and no Live — and a
DB import under ``generators/`` is exactly what takes that away. ``Kit`` itself
is a frozen value object with no persistence knowledge; the query that fills it
lives here, one layer out, where reaching for ``db`` is unremarkable.

The split was made 2026-09-08 (JANITOR-2026-09 R2) after the first Norm Health
sweep measured the purity norm at one violation site: ``kit.py`` imported
``hallucinote.db.queries`` for a single call. Note the shape of the fix — the
dependency was **inverted**, not deferred. ``Kit.from_rows`` takes rows, so the
DB is the caller's problem rather than a lazily-imported secret.

``load_kit`` IS the documented authoring entry point. ``Kit.from_device``
survives as a one-major-version alias for it and is slated for removal in
2.0; nothing new should teach it.

``load_kit(..., seed_from_library=True)`` also consults the machine-local kit
library (:mod:`hallucinote.kit_library`). The song's own rows always win: the
library only fills a device that has none, and where the two disagree the
song's mapping is kept and a warning says so. A seed is written through
``replace_drum_pad_mappings`` like any other mapping, so it carries an event
and survives the build sweep; it lasts until the song's own capture replaces
it, which is what makes the song reproducible on a machine without the
library.
"""
from __future__ import annotations

import sqlite3
import warnings
from pathlib import Path

from hallucinote import kit_library
from hallucinote.db import mutations as M, queries as Q
from hallucinote.generators.kit import Kit


def load_kit(
    conn: sqlite3.Connection,
    device_id: str,
    *,
    name: str | None = None,
    seed_from_library: bool = False,
    library_path: Path | None = None,
) -> Kit:
    """Build a :class:`Kit` from the DB's ``drum_pad_mappings`` for ``device_id``.

    ``name`` defaults to a stub derived from the device_id — pass the device's
    display_name explicitly when you want warning text to be informative.

    ``seed_from_library=True`` consults the machine-local kit library first
    (``library_path`` overrides its location, for tests):

    - the device has no mappings and the library knows its kit → the library's
      pads are written into this song (one ``drum_pad_mappings_replaced``
      event) and a ``UserWarning`` names where they came from;
    - the device has mappings → they are never touched; if the library holds a
      different layout for the same kit, a ``UserWarning`` says so;
    - no library, no entry, or a device with no usable identity → exactly the
      unseeded path, silently; an unreadable library → the same path, with a
      ``UserWarning``. The library never blocks a build.
    """
    rows = Q.get_drum_pad_mappings(conn, device_id)
    if seed_from_library:
        rows = _consult_library(
            conn, device_id, rows, name=name, path=library_path,
        )
    return Kit.from_rows(rows, name=name, device_id=device_id)


def _pads(rows: list[sqlite3.Row]) -> list[dict]:
    return kit_library.normalize_mappings(
        {"chain_name": r["chain_name"], "midi_note": r["midi_note"]} for r in rows
    )


def _consult_library(
    conn: sqlite3.Connection,
    device_id: str,
    rows: list[sqlite3.Row],
    *,
    name: str | None,
    path: Path | None,
) -> list[sqlite3.Row]:
    device = Q.get_device(conn, device_id)
    if device is None:
        return rows
    identity = kit_library.kit_identity(dict(device))
    if identity is None:
        return rows
    label = name or device["display_name"] or identity
    try:
        entry = kit_library.lookup(identity, path=path)
    except ValueError as exc:
        warnings.warn(
            f"load_kit({label!r}): kit library not consulted — {exc}. Using "
            "this song's own pad mappings.",
            UserWarning,
            stacklevel=3,
        )
        return rows
    if entry is None:
        return rows
    origin = (
        f"captured in song {entry.get('source_song') or '?'} at "
        f"{entry.get('captured_at') or '?'}"
    )
    weak = (
        " This identity is the kit's name only, and a different rack with the "
        "same name would collide — check the pads before trusting them."
        if kit_library.is_weak(identity) else ""
    )
    if rows:
        if _pads(rows) != kit_library.normalize_mappings(entry["mappings"]):
            warnings.warn(
                f"load_kit({label!r}): this song's pad mapping differs from the "
                f"kit library's entry {identity} ({origin}). The song's own "
                "mapping is kept; re-capture this song if its kit changed."
                f"{weak}",
                UserWarning,
                stacklevel=3,
            )
        return rows
    M.replace_drum_pad_mappings(
        conn,
        device_id=device_id,
        mappings=entry["mappings"],
        reason=f"seeded from kit library entry {identity} ({origin})",
    )
    warnings.warn(
        f"load_kit({label!r}): seeded {len(entry['mappings'])} pad mappings from "
        f"the kit library entry {identity} ({origin}). They come from this "
        f"machine; capture this song to make them part of it.{weak}",
        UserWarning,
        stacklevel=3,
    )
    return Q.get_drum_pad_mappings(conn, device_id)
