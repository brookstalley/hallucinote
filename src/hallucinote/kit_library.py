"""Machine-local drum-kit library: pad mappings captured once, reused by every song.

A Drum Rack preset has the same pad layout wherever it is loaded — chain names
and MIDI notes belong to the preset, not to the song. Without this module every
new song that loads a kit the author has already mapped pays a second
``pad_info`` capture before ``load_kit(...).kick`` means anything.

This is a *cache that seeds*, not a store that owns. A song's own
``drum_pad_mappings`` rows (durable in git through ``captured_session.json``)
stay the only authority over that song. The library's job is to make the
second song free: :func:`hallucinote.kits.load_kit` writes a library entry into
a song that has no mapping for a device, and never over one it already has.

Design constraints, shared with :mod:`hallucinote.inventory` because a kit's
pad layout is the same kind of fact about the same kind of thing:

- **Machine-specific, user-global, never shared.** The cache lives at
  ``~/.hallucinote/kits/cache.json``, outside every repo tree, so sharing a
  repo carries no assumption about anyone else's installed Live library.
  Share-safety is structural; there is nothing to gitignore.

- **Never blocking.** An absent cache is a fresh machine, not an error. A
  corrupt or wrong-version cache raises :class:`ValueError` from
  :func:`read_cache` — loudly, so it never reads as "no kits" — and every
  caller catches that, warns, and falls back to the song's own mappings.

- **Filled by accepted captures only.** There is no refresh walk: every
  mapping that reaches the library came from a ``captured_session.json`` the
  author accepted, through :func:`record_snapshot` (``hallucinote kits record``,
  which ``/song-snapshot`` runs once the canonical file is written). A capture
  is only a candidate until then: one recorded before the author sees its diff
  would seed other songs from a layout they went on to reject.

Kit identity (:func:`kit_identity`) is one derivation over three ranked tiers,
never ``preset_uri`` (it carries a per-machine Live ``FileId``, so the same kit
would miss on every other machine). The tier is part of the identity string, so
a mapping keyed on the weak name tier says so wherever it is reused.

Pure: stdlib plus :mod:`hallucinote.preset_query`, no database import. The DB
is the caller's problem, as it is for :mod:`hallucinote.kits`.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import warnings
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from hallucinote.preset_query import normalize as _normalize_preset_query

# Cache format version — bump when the on-disk shape changes so a stale-shape
# cache is detected rather than mis-read.
SCHEMA_VERSION = 1

# Identity tiers, strongest first. `kit_identity` uses the first one the device
# carries.
TIER_PRESET_QUERY = "preset_query"
TIER_BROWSER_PATH = "browser_path"
TIER_NAME = "name"
TIERS: tuple[str, ...] = (TIER_PRESET_QUERY, TIER_BROWSER_PATH, TIER_NAME)

# (class_name, display_name) can collide across genuinely different racks that
# share a name, so a mapping keyed on it is never reused without a warning.
WEAK_TIERS: frozenset[str] = frozenset({TIER_NAME})

# How many superseded values an entry keeps. A disagreement between two
# captures must stay visible after the later one wins; an unbounded history of
# a kit re-captured every session would only grow.
MAX_PREVIOUS = 10

# Resolver defaults for a preset_query, mirrored from
# `hallucinote.preset_query.resolve_query` so a query spelled with and without
# its defaults names the same kit (and the same identity).
_PQ_DEFAULTS: dict[str, Any] = {
    "root": "instruments",
    "mode": "substring",
    "case_sensitive": False,
}

# Names Live gives a Drum Rack nobody has named. As a tier-(c) identity they
# would make every unnamed rack on the machine one "kit".
_GENERIC_RACK_NAMES: frozenset[str] = frozenset({"drum rack", "drumgroupdevice"})

_CLI = '"<python>" -m hallucinote.cli kits'


def cache_path() -> Path:
    """Absolute path to the kit-library cache file for this machine."""
    return Path.home() / ".hallucinote" / "kits" / "cache.json"


def empty_cache() -> dict:
    """A cache with no kits, in the current schema."""
    return {"schema_version": SCHEMA_VERSION, "kits": {}}


# --- mappings ----------------------------------------------------------------


def normalize_mappings(mappings: Iterable[Mapping[str, Any]]) -> list[dict]:
    """Canonical pad-mapping list: ``[{chain_name, midi_note}]`` sorted by note.

    Accepts the ``note`` alias the ``pad_info`` handler emits. Raises
    ``ValueError`` on an empty chain name, a note outside MIDI range, or two
    pads on one note — the same rules ``replace_drum_pad_mappings`` enforces,
    checked here so a bad entry never reaches the cache or a song.
    """
    out: dict[int, str] = {}
    for m in mappings:
        if not isinstance(m, Mapping):
            raise ValueError(f"pad mapping must be an object, got {m!r}")
        raw_note = m["midi_note"] if "midi_note" in m else m.get("note")
        if isinstance(raw_note, bool) or not isinstance(raw_note, int):
            raise ValueError(f"pad mapping midi_note must be an int, got {m!r}")
        chain = m.get("chain_name")
        if not isinstance(chain, str) or not chain:
            raise ValueError(f"pad mapping chain_name must be non-empty, got {m!r}")
        if not 0 <= raw_note <= 127:
            raise ValueError(f"pad mapping midi_note {raw_note} outside [0, 127]")
        if raw_note in out:
            raise ValueError(f"two pad mappings on midi_note {raw_note}")
        out[raw_note] = chain
    return [{"chain_name": out[n], "midi_note": n} for n in sorted(out)]


# --- identity ----------------------------------------------------------------


def _canonical_preset_query(raw: Any) -> dict | None:
    """The preset_query in canonical form, or ``None`` when absent.

    A device row stores it as JSON text; a snapshot entry carries a dict or a
    path-shape string (``"Drums/Kit-Core 909"``). A path-shape string can never
    start with ``{`` because its first segment must be a browser root.
    """
    if raw is None or raw == "":
        return None
    if isinstance(raw, str) and raw.lstrip().startswith("{"):
        raw = json.loads(raw)
    q = _normalize_preset_query(raw)
    if not q or not q.get("pattern"):
        return None
    return {
        "root": q.get("root", _PQ_DEFAULTS["root"]),
        "pattern": q["pattern"],
        "path_prefix": list(q.get("path_prefix") or []),
        "mode": q.get("mode", _PQ_DEFAULTS["mode"]),
        "case_sensitive": bool(q.get("case_sensitive", _PQ_DEFAULTS["case_sensitive"])),
    }


def _browser_path(device: Mapping[str, Any]) -> list[str] | None:
    raw = device.get("browser_path")
    if raw is None:
        raw = device.get("browser_path_json")
    if isinstance(raw, str):
        raw = json.loads(raw) if raw else None
    if isinstance(raw, list) and raw and all(isinstance(s, str) and s for s in raw):
        return list(raw)
    return None


def _field(device: Mapping[str, Any], key: str) -> Any:
    # sqlite3.Row supports `in` over its keys only via .keys().
    keys = device.keys() if hasattr(device, "keys") else ()
    return device[key] if key in keys else None


def identity_basis(device: Mapping[str, Any]) -> tuple[str, Any] | None:
    """``(tier, basis)`` for a device, or ``None`` when it has no usable identity.

    ``device`` is either a ``devices`` row (``preset_query`` JSON text,
    ``browser_path_json``, ``display_name``) or a snapshot device entry
    (``preset_query`` dict or path string, ``browser_path`` list, ``name``) —
    the two shapes must derive the same identity for the same kit, because
    capture writes the library from the second and ``load_kit`` reads it from
    the first.
    """
    d = {k: _field(device, k) for k in (
        "preset_query", "browser_path", "browser_path_json", "class_name",
        "display_name", "name", "class", "kind",
    )}
    pq = _canonical_preset_query(d["preset_query"])
    if pq is not None:
        return TIER_PRESET_QUERY, pq
    bp = _browser_path(d)
    if bp is not None:
        return TIER_BROWSER_PATH, bp
    name = d["display_name"] if d["display_name"] is not None else d["name"]
    if not isinstance(name, str) or not name.strip():
        return None
    generic = _GENERIC_RACK_NAMES | {
        str(v).lower() for v in (d["class"], d["kind"], d["class_name"]) if v
    }
    if name.strip().lower() in generic:
        return None
    return TIER_NAME, [d["class_name"] or "", name]


def kit_identity(device: Mapping[str, Any]) -> str | None:
    """Portable identity for the kit a device loads: ``"<tier>:<hash>"``.

    First available of the device's ``preset_query``, its ``browser_path``,
    then its ``(class_name, display_name)``. ``None`` when none is usable — no
    name, or only the name Live gives an unnamed rack.
    """
    basis = identity_basis(device)
    if basis is None:
        return None
    tier, payload = basis
    blob = json.dumps([tier, payload], sort_keys=True, separators=(",", ":"))
    return f"{tier}:{hashlib.sha256(blob.encode()).hexdigest()[:16]}"


def identity_tier(identity: str) -> str:
    """The tier an identity string was derived from."""
    tier = identity.split(":", 1)[0]
    if tier not in TIERS:
        raise ValueError(f"not a kit identity: {identity!r}")
    return tier


def is_weak(identity: str) -> bool:
    """True when the identity came from the collision-prone name tier."""
    return identity_tier(identity) in WEAK_TIERS


# --- read / write --------------------------------------------------------------


def _validate(data: Any, p: Path) -> dict:
    def bad(why: str) -> ValueError:
        return ValueError(
            f"kit library at {p} {why}; delete it to start over "
            f"(`{_CLI} forget --all`) — the next capture refills it"
        )

    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        found = data.get("schema_version") if isinstance(data, dict) else "?"
        raise bad(f"has schema_version {found} (expected {SCHEMA_VERSION})")
    kits = data.get("kits")
    if not isinstance(kits, dict):
        raise bad("has no `kits` object")
    for identity, entry in kits.items():
        try:
            identity_tier(identity)
            if not isinstance(entry, dict):
                raise ValueError("entry is not an object")
            normalize_mappings(entry.get("mappings") or [])
            if not entry.get("mappings"):
                raise ValueError("entry has no mappings")
            if not isinstance(entry.get("previous", []), list):
                raise ValueError("`previous` is not a list")
        except (ValueError, KeyError) as exc:
            raise bad(f"has a malformed entry {identity!r} ({exc})") from exc
    return data


def read_cache(path: Path | None = None) -> dict | None:
    """Load the kit library, or ``None`` if it doesn't exist yet.

    Raises ``ValueError`` on a corrupt, wrong-version or wrong-shape file — a
    loud failure rather than an empty result that would read as "no kits".
    """
    p = path or cache_path()
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text())
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
        raise ValueError(
            f"kit library at {p} is unreadable ({exc}); delete it to start "
            f"over (`{_CLI} forget --all`) — the next capture refills it"
        ) from exc
    return _validate(data, p)


def write_cache(cache: dict, path: Path | None = None) -> None:
    """Write the library atomically: a crash mid-write leaves the old file."""
    p = path or cache_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".cache.", suffix=".json")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(cache, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def lookup(identity: str, *, path: Path | None = None) -> dict | None:
    """The library entry for ``identity``, or ``None`` if absent (or no cache).

    Raises ``ValueError`` when the cache is unreadable — see :func:`read_cache`.
    """
    cache = read_cache(path)
    if cache is None:
        return None
    entry = cache["kits"].get(identity)
    return dict(entry) if entry is not None else None


def record(
    identity: str,
    mappings: Iterable[Mapping[str, Any]],
    *,
    source_song: str | None,
    captured_at: str | None,
    label: str | None = None,
    path: Path | None = None,
) -> str:
    """Record a captured mapping for ``identity``. Returns what happened:

    - ``"new"`` — the library had no entry for this kit.
    - ``"unchanged"`` — the entry already holds these exact pads; nothing is
      written, so the entry keeps the song that first captured them.
    - ``"replaced"`` — a different mapping was there. The later capture wins,
      the prior value moves to the entry's ``previous`` list (newest first,
      capped at :data:`MAX_PREVIOUS`) with its song and time, and a
      ``UserWarning`` names both captures. Songs already carrying their own
      mapping are unaffected: the library seeds, it never overwrites.

    Raises ``ValueError`` when the existing cache is unreadable (it is not
    silently replaced) or the mappings are invalid.
    """
    identity_tier(identity)
    pads = normalize_mappings(mappings)
    if not pads:
        raise ValueError("record: a kit entry needs at least one pad mapping")
    p = path or cache_path()
    cache = read_cache(p) or empty_cache()
    kits = cache["kits"]
    prior = kits.get(identity)
    if prior is not None and normalize_mappings(prior["mappings"]) == pads:
        return "unchanged"
    entry: dict[str, Any] = {
        "tier": identity_tier(identity),
        "label": label if label is not None else (prior or {}).get("label"),
        "mappings": pads,
        "source_song": source_song,
        "captured_at": captured_at,
        "previous": [],
    }
    status = "new"
    if prior is not None:
        status = "replaced"
        superseded = {
            "mappings": prior["mappings"],
            "source_song": prior.get("source_song"),
            "captured_at": prior.get("captured_at"),
        }
        entry["previous"] = [superseded, *(prior.get("previous") or [])][:MAX_PREVIOUS]
        warnings.warn(
            f"kit library: {entry['label'] or identity} ({identity}) was "
            f"captured with different pads in song "
            f"{superseded['source_song'] or '?'} ({superseded['captured_at'] or '?'})"
            f" than in song {source_song or '?'} now. The newer capture is now "
            "the shared entry and the older one is kept under `previous`. Songs "
            "that already carry their own mapping keep it; `load_kit` warns "
            "where one disagrees.",
            UserWarning,
            stacklevel=2,
        )
    kits[identity] = entry
    write_cache(cache, p)
    return status


def forget(identity: str | None, *, path: Path | None = None) -> bool:
    """Drop one entry (or, with ``identity=None``, the whole cache file).

    Returns whether anything was removed. Forgetting the whole cache works on a
    corrupt file too — that is how a corrupt cache is reset.
    """
    p = path or cache_path()
    if identity is None:
        if p.exists():
            p.unlink()
            return True
        return False
    cache = read_cache(p)
    if cache is None or identity not in cache["kits"]:
        return False
    del cache["kits"][identity]
    write_cache(cache, p)
    return True


def _snapshot_drum_racks(snapshot: Mapping[str, Any]) -> Iterable[Mapping[str, Any]]:
    """Every device in a snapshot that carries captured ``drum_pads``."""
    parents = list(snapshot.get("tracks") or []) + list(snapshot.get("returns") or [])
    master = (snapshot.get("song") or {}).get("master")
    if master:
        parents.append(master)
    for parent in parents:
        for d in parent.get("devices") or []:
            if d.get("drum_pads"):
                yield d


def record_snapshot(
    snapshot: Mapping[str, Any],
    *,
    source_song: str | None,
    path: Path | None = None,
) -> list[dict[str, Any]]:
    """Record every captured Drum Rack of an ACCEPTED snapshot in the library.

    Call this only once the snapshot is the song's canonical
    ``captured_session.json``: the library seeds other songs, so a capture the
    author has not accepted must never reach it. The identity is read from the
    snapshot itself, which carries ``preset_query`` / ``browser_path`` forward
    from the song's prior snapshot — the live walk alone only sees the weak
    name tier.

    Returns one ``{"identity", "label", "status"}`` per rack that carries pads:
    ``status`` is :func:`record`'s result, ``"no identity"`` for a rack with no
    usable identity (unnamed, no preset selector — the name Live gives every
    unnamed rack would make them all one kit), or ``"invalid: <why>"`` for pads
    that fail :func:`normalize_mappings`; neither of those is written.

    Raises ``ValueError`` when the existing library is unreadable, before
    anything is written, and ``OSError`` when it cannot be written.
    """
    p = path or cache_path()
    read_cache(p)  # an unreadable library fails here, not halfway through
    results: list[dict[str, Any]] = []
    for d in _snapshot_drum_racks(snapshot):
        label = d.get("name") or None
        identity = kit_identity(d)
        if identity is None:
            results.append({"identity": None, "label": label, "status": "no identity"})
            continue
        try:
            normalize_mappings(d["drum_pads"])
        except ValueError as exc:
            results.append(
                {"identity": identity, "label": label, "status": f"invalid: {exc}"}
            )
            continue
        status = record(
            identity, d["drum_pads"],
            source_song=source_song,
            captured_at=snapshot.get("captured_at"),
            label=label,
            path=p,
        )
        results.append({"identity": identity, "label": label, "status": status})
    return results


# --- CLI -------------------------------------------------------------------------

# The one filename whose directory is a song: `songs/<slug>/captured_session.json`.
_CANONICAL_SNAPSHOT = "captured_session.json"


def _usage() -> int:
    print(
        f"usage: {_CLI} list\n"
        f"       {_CLI} record <captured_session.json> [--song <name>]\n"
        f"       {_CLI} forget <identity>|--all"
    )
    return 2


def _cmd_record(rest: list[str]) -> int:
    """``kits record <snapshot> [--song <name>]``: record an accepted snapshot.

    The source song is ``--song``, else the directory of a canonical
    ``captured_session.json``; any other file records no song rather than a
    guessed one. A pending ``.refresh.json`` is refused: it is exactly the
    not-yet-accepted capture the library must not see.
    """
    song: str | None = None
    args = list(rest)
    if "--song" in args:
        i = args.index("--song")
        if i + 1 >= len(args) or not args[i + 1]:
            return _usage()
        song = args[i + 1]
        del args[i:i + 2]
    if len(args) != 1 or args[0].startswith("-"):
        return _usage()
    snap_path = Path(args[0])
    if snap_path.name.endswith(".refresh.json"):
        print(
            f"kits record: {snap_path} is a pending refresh, not an accepted "
            "snapshot. Record the song's captured_session.json once the "
            "refresh has been merged over it.",
            file=sys.stderr,
        )
        return 2
    try:
        snapshot = json.loads(snap_path.read_text())
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        print(f"kits record: cannot read snapshot {snap_path} ({exc})", file=sys.stderr)
        return 2
    if not isinstance(snapshot, dict):
        print(f"kits record: {snap_path} is not a snapshot object", file=sys.stderr)
        return 2
    if song is None and snap_path.name == _CANONICAL_SNAPSHOT:
        song = snap_path.resolve().parent.name
    try:
        results = record_snapshot(snapshot, source_song=song)
    except (ValueError, OSError) as exc:
        print(
            f"kits record: nothing recorded ({exc}). The snapshot itself is "
            "unaffected; only reuse by other songs on this machine is.",
            file=sys.stderr,
        )
        return 1
    if not results:
        print(f"kits record: {snap_path} carries no captured drum-pad layouts")
        return 0
    print(f"kits record: {snap_path} (song {song or '?'}) -> {cache_path()}")
    for r in results:
        print(f"  {r['status']:<10} {r['identity'] or '-'}  {r['label'] or '?'}")
    return 0


def _main(argv: list[str]) -> int:
    if not argv:
        return _usage()
    cmd, rest = argv[0], argv[1:]
    if cmd == "list" and not rest:
        try:
            cache = read_cache()
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        kits = (cache or empty_cache())["kits"]
        if not kits:
            print(f"kit library {cache_path()}: no kits yet (accepted captures fill it)")
            return 0
        print(f"kit library {cache_path()}: {len(kits)} kit(s)")
        for identity in sorted(kits, key=lambda i: (kits[i].get("label") or "", i)):
            e = kits[identity]
            weak = "  [weak identity: name only]" if is_weak(identity) else ""
            prev = e.get("previous") or []
            superseded = f", {len(prev)} superseded" if prev else ""
            print(
                f"  {identity}  {e.get('label') or '?'} — {len(e['mappings'])} pads, "
                f"from {e.get('source_song') or '?'} at {e.get('captured_at') or '?'}"
                f"{superseded}{weak}"
            )
        return 0
    if cmd == "record":
        return _cmd_record(rest)
    if cmd == "forget" and len(rest) == 1:
        target = None if rest[0] == "--all" else rest[0]
        try:
            removed = forget(target)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        what = "kit library" if target is None else target
        print(f"forgot {what}" if removed else f"nothing to forget: {what}")
        return 0
    return _usage()


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
