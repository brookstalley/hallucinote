"""Detect ``build.py`` prose that names a device the song does not build (#220).

A song's ``build.py`` carries two kinds of text: code, which the build runs, and
prose — docstrings and comments — which nothing runs and every later reader
believes. When prose says a device exists ("the octave drop rides a Shifter
device-parameter envelope") and nothing built one, the claim reads as done
forever. That is exactly how the retired ``angle-of-the-light`` shipped a
phantom Shifter: the docstring described it, the snapshot had none, and every
session after took the docstring's word for it.

Naming a device is the one prose claim a machine can check without judging
taste, so this module checks only that:

- **Absent device** — a browser device name in the prose that appears in
  neither ``captured_session.json`` nor the DB's device rows.
- **Unbacked automation** — a sentence naming a built device together with the
  word *envelope* or *automation*, when that device carries no envelope row;
  and, once per file, prose using those words at all while the song has no
  envelopes.

**The vocabulary is the machine-local browser inventory cache**
(``~/.hallucinote/inventory/cache.json``, see ``docs/browser-cache-schema.md``),
never a committed list of Live device names: a whitelist rots at every Live
release, and a name missing from it makes the check silently blind. The cost is
that the check needs the cache, so a missing cache is its own outcome (exit 2),
never a clean pass — a check that reads as clean when it could not run is the
failure this module exists to prevent.

**It reports; it never rewrites and never judges intent.** There is no attempt
to tell a device that was discussed and rejected from one that was claimed. A
legitimate mention carries a waiver with its reason::

    # hallucinote:allow device-prose -- tried a Shifter here and cut it

on the mention's own line, or alone on the line before it. A marker without a
``-- <reason>`` is reported as an error rather than honoured, so every
suppression is a recorded decision.
"""
from __future__ import annotations

import ast
import io
import json
import logging
import re
import sqlite3
import tokenize
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from hallucinote.db import queries as Q

logger = logging.getLogger(__name__)

# The inventory roots whose entries are Live devices. `plugins`, `packs`,
# `user_library` and `samples` are left out: their entries are mostly preset,
# sample and pack names, and a device vocabulary built from them turns ordinary
# words into "devices" — the noisy gate this check must not become.
#
# `midi_effects` is in by owner ruling (2026-12-22, #220). Some of its devices
# are named with everyday musical words; `COMMON_WORD_DEVICES` handles those.
DEVICE_ROOTS: frozenset[str] = frozenset(
    {"instruments", "audio_effects", "midi_effects", "drums"}
)

# Devices whose whole name is one word composers use for the music itself. A
# sentence opening "Chord roots (MIDI)." or "Velocity stays low" is not naming
# a device, so these count only when `_names_a_device` says the usage does.
# Matched plainly, they were 11 of 21 findings over a real song corpus and none
# was a device claim.
#
# This is not the device whitelist the module docstring rejects: a name missing
# here is matched plainly, so an omission makes the check noisy, never blind.
# Names that do not double as ordinary capitalised prose stay out
# (`Arpeggiator`; `Note Length`, which prose would write "Note length").
COMMON_WORD_DEVICES: frozenset[str] = frozenset(
    {"Chord", "Pitch", "Random", "Scale", "Velocity"}
)

# A preset (`Hard Punch.adv`, `808 Core Kit.adg`) or a sample (`Kick 909.wav`)
# is a FILE in the browser; the device itself (`Saturator`, `Drum Rack`) is not.
# Prose names the device, so file-shaped entries are excluded from the
# vocabulary rather than matched and never hit.
_FILE_SUFFIX = re.compile(r"\.[A-Za-z0-9]{2,5}$")

# The waiver, in the same grammar as the tree's `prawduct:allow <rule> -- <why>`
# rail. The reason is mandatory: a waiver nobody can justify is a finding.
_WAIVER = re.compile(
    r"hallucinote:allow\s+device-prose\b(?P<tail>.*)$"
)
_WAIVER_REASON = re.compile(r"^\s*--\s*(?P<reason>\S.*)$")

# The words whose use asserts automation. Plurals included; `automated` /
# `automate` are not, because "an automated drum fill" names a process, not an
# envelope row.
_AUTOMATION_WORD = re.compile(r"\b(?:envelopes?|automation)\b", re.IGNORECASE)

# Where one sentence ends: terminal punctuation followed by whitespace, or a
# blank line (a docstring paragraph break).
_SENTENCE_END = re.compile(r"[.!?](?=\s)|\n\s*\n")

REFRESH_HINT = '`"$PY" -m hallucinote.cli inventory refresh` (with Live open)'


# --- prose extraction ---------------------------------------------------------


@dataclass(frozen=True)
class ProseLine:
    """One source line of prose: its 1-based line number and its text.

    ``block`` groups lines that read as one passage — a whole docstring, or a
    run of comments on consecutive lines — so a sentence that wraps is judged
    as one sentence.
    """

    lineno: int
    text: str
    block: int


def extract_prose(source: str) -> list[ProseLine]:
    """Docstrings (via ``ast``) and comments (via ``tokenize``), nothing else.

    Code identifiers, string literals used as data, and note arrays never reach
    the scan — a ``kind="Shifter"`` argument is the build, not a claim about it.
    Returns lines in source order.
    """
    lines: list[ProseLine] = []
    block = 0

    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            continue
        body = getattr(node, "body", None)
        if not body:
            continue
        first = body[0]
        if not (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            continue
        block += 1
        for offset, text in enumerate(first.value.value.split("\n")):
            lines.append(ProseLine(first.lineno + offset, text, block))

    previous_comment_line = None
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type != tokenize.COMMENT:
            continue
        lineno = tok.start[0]
        if previous_comment_line is None or lineno != previous_comment_line + 1:
            block += 1
        previous_comment_line = lineno
        lines.append(ProseLine(lineno, tok.string.lstrip("#").strip(), block))

    lines.sort(key=lambda p: (p.lineno, p.block))
    return lines


# --- the vocabulary -----------------------------------------------------------


def device_vocabulary(cache: dict) -> set[str]:
    """Live device names from the inventory cache.

    An entry counts when its root is one of :data:`DEVICE_ROOTS`, it is
    loadable, and its name is not file-shaped (a preset or a sample). The name
    is the entry's ``name``, falling back to the leaf of its ``path``.
    """
    names: set[str] = set()
    for entry in cache.get("entries") or ():
        if not isinstance(entry, dict) or entry.get("root") not in DEVICE_ROOTS:
            continue
        if entry.get("is_loadable") is False:
            continue
        name = entry.get("name")
        if not name:
            path = entry.get("path") or ()
            name = path[-1] if path else None
        if not isinstance(name, str) or not name.strip():
            continue
        if _FILE_SUFFIX.search(name):
            continue
        names.add(name.strip())
    return names


def _mention_pattern(vocabulary: Iterable[str]) -> re.Pattern[str] | None:
    """One alternation, longest name first, so `Auto Filter` wins over `Filter`.

    Word boundaries treat a hyphen as part of a word, so `Pitch` does not match
    inside `Pitch-shift` and `Shaper` does not match inside a longer hyphenated
    name. Words inside a name match across any whitespace, so a name wrapped
    onto the next line of a docstring is still one mention. Case is exact:
    `reverb` in prose is a word, `Reverb` is the device.
    """
    names = sorted(set(vocabulary), key=lambda n: (-len(n), n))
    if not names:
        return None
    return re.compile(
        r"(?<![\w-])(?:" + "|".join(_flexible(n) for n in names) + r")"
        # Not followed by `.attr` or `(`: `Chord.split_chord` and `Scale(...)`
        # are code identifiers written into prose, and code is never scanned.
        r"(?![\w-]|\.\w|\()"
    )


def _flexible(name: str) -> str:
    """``name`` as a regex whose words match across any run of whitespace."""
    return r"\s+".join(re.escape(w) for w in name.split())


# "Scale device", "Random MIDI effect": the prose says outright it is a device.
_DEVICE_NOUN_AFTER = re.compile(
    r"[`'\"]?\s+(?:MIDI\s+)?(?:devices?|effects?|plug-?ins?)\b", re.IGNORECASE,
)
# "the Pitch knob", "a Velocity curve": a control or a note property.
_CONTROL_NOUN_AFTER = re.compile(
    r"[`'\"]?\s+(?:param(?:eter)?s?|knobs?|dials?|macros?|controls?|lanes?|"
    r"values?|curves?|envelopes?|automation)\b",
    re.IGNORECASE,
)
# "Pitch Coarse", "Scale Mode": the first word of a longer proper name.
_CAPITALISED_AFTER = re.compile(r"[ \t]+[A-Z]")
# A signal-chain arrow or plus on either side: "Chord -> Arpeggiator".
_CHAIN_BEFORE = re.compile(r"(?:->|→|\+)\s*[`'\"]?$")
_CHAIN_AFTER = re.compile(r"[`'\"]?\s*(?:->|→|\+)")
# The word (or comma) directly before the name, and the whitespace between.
_LEAD_IN = re.compile(r"(?:(?P<word>[A-Za-z]+)|,)(?P<gap>\s+)[`'\"]?$")
# Words that cannot end a sentence or a heading, so a capital after one is a
# proper name even when the lead-in is itself capitalised ("The Scale snaps")
# or the name wrapped onto the next line.
_LEADS_ON = frozenset(
    "a an the this that another one its our by with via through into from to "
    "after before behind and or of on uses using".split()
)


def _names_a_device(text: str, start: int, end: int) -> bool:
    """Whether the common word at ``text[start:end]`` is used as a device name.

    Yes when a device noun follows it, when it sits in an arrow or plus chain,
    or when its capital has no other explanation: it is mid-sentence, straight
    after a lowercase word, an article or a comma. No when it opens a sentence,
    line, label or parenthesis (where any word is capitalised), belongs to a
    longer capitalised name, or is followed by a control noun.

    The cost, accepted: a bare opener such as "Random on the hats." passes,
    because nothing in it separates the device from the word.
    """
    if _DEVICE_NOUN_AFTER.match(text, end):
        return True
    if _CONTROL_NOUN_AFTER.match(text, end) or _CAPITALISED_AFTER.match(text, end):
        return False
    before = text[:start]
    if _CHAIN_BEFORE.search(before) or _CHAIN_AFTER.match(text, end):
        return True
    lead = _LEAD_IN.search(before)
    if lead is None:
        return False
    word = lead.group("word")
    if word is not None and word.lower() in _LEADS_ON:
        return True
    # A line break may start a new item, so only `_LEADS_ON` reaches across it.
    if "\n" in lead.group("gap"):
        return False
    return word is None or word.islower()


# --- what was built -----------------------------------------------------------


def _snapshot_master(snapshot: dict) -> dict | None:
    """The master host in a ``captured_session.json``. Capture writes it under
    ``song`` (``snapshot["song"]["master"]``); there is no top-level master."""
    master = (snapshot.get("song") or {}).get("master")
    return master if isinstance(master, dict) else None


def snapshot_device_names(snapshot: dict) -> set[str]:
    """Every device class the snapshot declares, through nested rack chains.

    Reads ``class`` (the browser display name, which becomes the DB's
    ``devices.kind``) and ``class_name`` (Live's internal class). The snapshot's
    own ``kind`` key is a category (``"instrument"``) and is not a name.
    """
    names: set[str] = set()

    def walk(devices: object) -> None:
        if not isinstance(devices, list):
            return
        for device in devices:
            if not isinstance(device, dict):
                continue
            for key in ("class", "class_name"):
                value = device.get(key)
                if isinstance(value, str) and value:
                    names.add(value)
            for chain in device.get("chains") or ():
                if isinstance(chain, dict):
                    walk(chain.get("devices"))

    for group in ("tracks", "returns"):
        for host in snapshot.get(group) or ():
            if isinstance(host, dict):
                walk(host.get("devices"))
    master = _snapshot_master(snapshot)
    if master is not None:
        walk(master.get("devices"))
    return names


def built_devices(
    conn: sqlite3.Connection, song_id: str, snapshot: dict | None,
) -> set[str]:
    """Device names the song actually builds: the snapshot's plus the DB's."""
    names = snapshot_device_names(snapshot) if snapshot else set()
    for row in Q.get_devices_for_song(conn, song_id):
        for key in ("kind", "class_name"):
            if row[key]:
                names.add(row[key])
    return names


def built_display_names(
    conn: sqlite3.Connection, song_id: str, snapshot: dict | None,
) -> set[str]:
    """The names built devices carry in the set — preset and rack names such
    as ``Electric Bass Palm`` or ``Drum - Rock Parallel Room``.

    Prose that names a built device by its display name is naming something
    that exists, even when that name happens to contain a device word
    (``Electric``), so these spans are cleared before mentions are read.
    """
    names: set[str] = set()

    def walk(devices: object) -> None:
        if not isinstance(devices, list):
            return
        for device in devices:
            if not isinstance(device, dict):
                continue
            value = device.get("name")
            if isinstance(value, str) and value.strip():
                names.add(value.strip())
            for chain in device.get("chains") or ():
                if isinstance(chain, dict):
                    walk(chain.get("devices"))

    if snapshot:
        for group in ("tracks", "returns"):
            for host in snapshot.get(group) or ():
                if isinstance(host, dict):
                    walk(host.get("devices"))
        master = _snapshot_master(snapshot)
        if master is not None:
            walk(master.get("devices"))
    for row in Q.get_devices_for_song(conn, song_id):
        if row["display_name"]:
            names.add(row["display_name"])
    return names


# --- findings -----------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    """One prose claim the built song does not back.

    ``kind`` is one of ``absent`` (the device is built nowhere),
    ``no-envelope`` (a built device the prose says is automated carries no
    envelope row), ``no-song-envelopes`` (the file speaks of automation and the
    song has none — reported once), or ``bare-waiver`` (a waiver without its
    reason, which suppresses nothing).
    """

    lineno: int
    kind: str
    excerpt: str
    device: str | None = None


@dataclass(frozen=True)
class ProseDrift:
    """The scan's result. Falsey when the prose is backed by what was built.

    ``searched`` names the sources a device was looked up in, so a report never
    claims a lookup that did not happen.
    """

    findings: tuple[Finding, ...] = ()
    searched: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.findings)

    def describe(self, *, file_label: str = "build.py") -> str:
        where = " and ".join(self.searched) or "nothing"
        lines = [
            f"{file_label} prose makes claims the song does not build "
            f"(searched {where}):"
        ]
        for f in self.findings:
            if f.kind == "absent":
                what = f"{f.device} — named in prose, built in neither {where}"
            elif f.kind == "no-envelope":
                what = (
                    f"{f.device} — prose says it is automated, and it carries "
                    f"no envelope in the DB"
                )
            elif f.kind == "no-song-envelopes":
                what = "prose speaks of automation, and the song has no envelopes"
            else:
                what = (
                    "waiver without a reason — write "
                    "`hallucinote:allow device-prose -- <why>`; it suppresses "
                    "nothing until it says why"
                )
            lines.append(f"  {file_label}:{f.lineno}  {what}")
            lines.append(f'      "{f.excerpt}"')
        lines.append(
            "  Build what the prose describes, correct the prose, or waive a "
            "legitimate mention with `# hallucinote:allow device-prose -- <why>`."
        )
        return "\n".join(lines)


def _excerpt(
    text: str, start: int, end: int, focus: int, *, width: int = 140,
) -> str:
    """The sentence ``text[start:end]``, whitespace collapsed, clipped to
    ``width`` around ``focus`` so the word being reported is always shown."""
    head = " ".join(text[start:focus].split())
    tail = " ".join(text[focus:end].split())
    if text[start:focus][-1:].isspace() and head:
        head += " "
    sentence = head + tail
    if len(sentence) <= width:
        return sentence
    at = len(head)
    left = max(0, min(at - width // 3, len(sentence) - width))
    clipped = sentence[left:left + width]
    return ("…" if left else "") + clipped.strip() + (
        "…" if left + width < len(sentence) else ""
    )


def _sentence_bounds(text: str, pos: int) -> tuple[int, int]:
    start = 0
    for m in _SENTENCE_END.finditer(text):
        if m.end() <= pos:
            start = m.end()
        else:
            return start, m.end()
    return start, len(text)


@dataclass
class _Block:
    text: str = ""
    # Offset in `text` where each line starts, paired with its line number.
    starts: list[tuple[int, int]] = field(default_factory=list)

    def lineno_at(self, pos: int) -> int:
        lineno = self.starts[0][1]
        for offset, line in self.starts:
            if offset > pos:
                break
            lineno = line
        return lineno


def _waivers(
    prose: list[ProseLine],
) -> tuple[set[int], list[Finding], dict[int, tuple[int, int]]]:
    """Resolve waiver markers.

    Returns the waived line numbers, a finding per reasonless marker, and, per
    line carrying a marker, the ``(start, end)`` span of the marker inside that
    line's text — blanked before scanning so a reason that names a device is
    not itself read as a mention.
    """
    waived: set[int] = set()
    errors: list[Finding] = []
    spans: dict[int, tuple[int, int]] = {}
    for i, line in enumerate(prose):
        m = _WAIVER.search(line.text)
        if not m:
            continue
        spans[line.lineno] = (m.start(), len(line.text))
        if not _WAIVER_REASON.match(m.group("tail")):
            errors.append(Finding(line.lineno, "bare-waiver", line.text.strip()))
            continue
        waived.add(line.lineno)
        own_line = not line.text[: m.start()].strip()
        # Alone on its line, a marker covers the NEXT source line only — and
        # only if that line is prose. Code in between ends its reach, so a
        # marker above a statement cannot silence a comment further down.
        if own_line and i + 1 < len(prose) and prose[i + 1].lineno == line.lineno + 1:
            waived.add(prose[i + 1].lineno)
    return waived, errors, spans


def scan_prose(
    source: str,
    *,
    vocabulary: Iterable[str],
    built: set[str],
    automated: set[str],
    song_has_envelopes: bool,
    display_names: Iterable[str] = (),
) -> list[Finding]:
    """The pure core: prose against a vocabulary and the built state.

    ``built`` is every device name the song builds; ``automated`` the subset
    carrying at least one envelope row; ``display_names`` the names built
    devices carry in the set (see :func:`built_display_names`).
    """
    vocabulary = set(vocabulary)
    prose = extract_prose(source)
    pattern = _mention_pattern(vocabulary)
    # A display name that IS a device name (`Reverb`) stays a mention, so its
    # automation claims are still checked; only the longer names are cleared.
    shown = sorted(
        {n for n in display_names if n not in vocabulary},
        key=lambda n: (-len(n), n),
    )
    shown_pattern = (
        re.compile(
            r"(?<![\w-])(?:" + "|".join(_flexible(n) for n in shown) + r")(?![\w-])"
        )
        if shown else None
    )
    waived, findings, marker_spans = _waivers(prose)

    blocks: dict[int, _Block] = {}
    for line in prose:
        b = blocks.setdefault(line.block, _Block())
        text = line.text
        if line.lineno in marker_spans:
            s, e = marker_spans[line.lineno]
            text = text[:s] + " " * (e - s)
        if b.starts:
            b.text += "\n"
        b.starts.append((len(b.text), line.lineno))
        b.text += text

    first_automation_word: Finding | None = None
    for b in blocks.values():
        readable = b.text
        if shown_pattern is not None:
            readable = shown_pattern.sub(lambda m: " " * len(m.group(0)), readable)
        mentions = [
            m for m in (pattern.finditer(readable) if pattern else ())
            if m.group(0) not in COMMON_WORD_DEVICES
            or _names_a_device(readable, m.start(), m.end())
        ]
        # A device name that contains the word (`Envelope Follower`) is a
        # device, not a claim about automation.
        masked = readable
        for m in mentions:
            masked = masked[: m.start()] + " " * (m.end() - m.start()) + masked[m.end():]

        # Sentences already reported for a device: their automation words are
        # that finding's evidence, not a second, file-level claim.
        reported: list[tuple[int, int]] = []
        for m in mentions:
            lineno = b.lineno_at(m.start())
            if lineno in waived:
                continue
            name = " ".join(m.group(0).split())
            s, e = _sentence_bounds(b.text, m.start())
            excerpt = _excerpt(b.text, s, e, m.start())
            if name not in built:
                findings.append(Finding(lineno, "absent", excerpt, name))
                reported.append((s, e))
            elif name not in automated and _AUTOMATION_WORD.search(masked[s:e]):
                findings.append(Finding(lineno, "no-envelope", excerpt, name))
                reported.append((s, e))

        if song_has_envelopes or first_automation_word is not None:
            continue
        for w in _AUTOMATION_WORD.finditer(masked):
            lineno = b.lineno_at(w.start())
            if lineno in waived or any(s <= w.start() < e for s, e in reported):
                continue
            s, e = _sentence_bounds(b.text, w.start())
            candidate = Finding(lineno, "no-song-envelopes", _excerpt(b.text, s, e, w.start()))
            first_automation_word = candidate
            break

    if first_automation_word is not None:
        findings.append(first_automation_word)
    findings.sort(key=lambda f: (f.lineno, f.kind, f.device or ""))
    return findings


def detect_prose_drift(
    conn: sqlite3.Connection,
    *,
    song_id: str,
    build_py_path: Path,
    snapshot_path: Path | None,
    vocabulary: Iterable[str],
) -> ProseDrift:
    """Scan ``build_py_path``'s prose against the snapshot and the DB.

    Raises ``OSError`` when ``build.py`` cannot be read and ``SyntaxError``
    when it does not parse — a scan that could not run is not a clean scan. A
    missing snapshot is not an error (the DB is still searched), and the result
    says which sources were searched.
    """
    source = build_py_path.read_text()
    snapshot: dict | None = None
    searched: list[str] = []
    if snapshot_path is not None and snapshot_path.exists():
        snapshot = json.loads(snapshot_path.read_text())
        searched.append(snapshot_path.name)
    searched.append("the DB")

    built = built_devices(conn, song_id, snapshot)
    display_names = built_display_names(conn, song_id, snapshot)
    automated: set[str] = set()
    for row in Q.get_devices_for_song(conn, song_id):
        if Q.get_envelopes_for_device(conn, row["id"]):
            automated.add(row["kind"])
            if row["class_name"]:
                automated.add(row["class_name"])

    findings = scan_prose(
        source,
        vocabulary=vocabulary,
        built=built,
        automated=automated,
        song_has_envelopes=bool(Q.get_envelopes_for_song(conn, song_id)),
        display_names=display_names,
    )
    return ProseDrift(findings=tuple(findings), searched=tuple(searched))


# --- vocabulary loading -------------------------------------------------------


class VocabularyUnavailable(Exception):
    """The browser inventory cache cannot supply a device vocabulary."""


def load_vocabulary(cache_file: Path | None = None) -> set[str]:
    """Read the inventory cache and derive the device vocabulary.

    Raises :class:`VocabularyUnavailable` with a teaching message when the
    cache is missing, unreadable, of an unknown ``schema_version``, or holds no
    device entries — each of which would otherwise read as "no devices named".
    """
    from hallucinote import inventory

    path = cache_file or inventory.cache_path()
    try:
        cache = inventory.read_cache(path)
    except ValueError as exc:
        raise VocabularyUnavailable(str(exc)) from exc
    if cache is None:
        raise VocabularyUnavailable(
            f"no browser inventory cache at {path}. The device vocabulary comes "
            f"from it — without it the check cannot tell a device name from a "
            f"word. Build it once with {REFRESH_HINT}."
        )
    vocabulary = device_vocabulary(cache)
    if not vocabulary:
        raise VocabularyUnavailable(
            f"the browser inventory cache at {path} holds no device entries "
            f"under {sorted(DEVICE_ROOTS)}. Refresh it with {REFRESH_HINT}."
        )
    return vocabulary


# --- entry points -------------------------------------------------------------


def warn_on_prose_drift(
    conn: sqlite3.Connection,
    *,
    song_id: str,
    song_dir: Path,
    cache_file: Path | None = None,
) -> bool:
    """Print a prose-drift report to stderr at build close.

    Scaffolded ``build.py`` calls this at the end of its run, when the DB is
    freshly authoritative and the author is present. Returns True when drift
    was reported. When the vocabulary is unavailable it says so in one line —
    a check that did not run must not look like one that passed.

    Never raises and never rewrites: a bookkeeping check must not be able to
    fail a build.
    """
    import sys

    try:
        vocabulary = load_vocabulary(cache_file)
    except VocabularyUnavailable as exc:
        print(f"prose-drift: not checked — {exc}", file=sys.stderr)
        return False
    try:
        drift = detect_prose_drift(
            conn,
            song_id=song_id,
            build_py_path=song_dir / "build.py",
            snapshot_path=song_dir / "captured_session.json",
            vocabulary=vocabulary,
        )
    except Exception:  # prawduct:allow prawduct/broad-except -- a prose bookkeeping check must never fail the build that ran it; an unchecked docstring is a smaller problem than a build that won't finish
        # Logged, never silent: without this the check becomes a permanent
        # no-op indistinguishable from "the prose is backed".
        logger.warning(
            "prose drift check failed for %s; build.py prose may name devices "
            "that were never built", song_dir, exc_info=True,
        )
        return False
    if not drift:
        return False
    print(drift.describe(), file=sys.stderr)
    return True


def main(argv: list[str] | None = None) -> int:
    """``hallucinote prose-drift <slug>`` — report, never rewrite.

    Exit 0 when the scan ran and found nothing, 1 on any finding, 2 when it
    could not run (no device vocabulary, no DB, no song row, no readable
    ``build.py``). The report goes to stderr; the exit code is the machine half.
    """
    import argparse
    import sys

    from hallucinote.db.connection import init_db, resolve_db_path
    from hallucinote.workspace import resolve_song_dir

    p = argparse.ArgumentParser(
        prog="hallucinote prose-drift",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("slug", help="song slug")
    p.add_argument(
        "--cache", type=Path, default=None,
        help="inventory cache to read (default: ~/.hallucinote/inventory/cache.json)",
    )
    args = p.parse_args(argv)

    try:
        vocabulary = load_vocabulary(args.cache)
    except VocabularyUnavailable as exc:
        print(f"prose-drift: cannot run — {exc}", file=sys.stderr)
        return 2

    db_path = resolve_db_path(args.slug)
    if not db_path.exists():
        print(
            f"prose-drift: no DB at {db_path} — run the song's build.py first; "
            f"the DB is half of what the prose is checked against.",
            file=sys.stderr,
        )
        return 2

    song_dir = resolve_song_dir(args.slug)
    # init_db, never a bare connect: the additive migration lives only there,
    # so an older song DB would otherwise read a stale schema.
    conn = init_db(db_path)
    try:
        song = Q.get_song_by_name(conn, args.slug)
        if song is None:
            print(f"prose-drift: no song row named {args.slug!r}", file=sys.stderr)
            return 2
        try:
            drift = detect_prose_drift(
                conn,
                song_id=song["id"],
                build_py_path=song_dir / "build.py",
                snapshot_path=song_dir / "captured_session.json",
                vocabulary=vocabulary,
            )
        except (OSError, SyntaxError, json.JSONDecodeError) as exc:
            print(
                f"prose-drift: cannot scan {song_dir / 'build.py'}: {exc}",
                file=sys.stderr,
            )
            return 2
    finally:
        conn.close()

    if not drift:
        print(
            f"prose-drift: {args.slug}'s build.py prose is backed "
            f"(searched {' and '.join(drift.searched)}).",
            file=sys.stderr,
        )
        return 0
    print(drift.describe(), file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
