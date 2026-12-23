"""Structural check: the install/uninstall skills orchestrate via the CLI.

Every filesystem mutation now runs through tested, atomic CLI subcommands
(``install-remote-script`` / ``install-analyzer`` and their uninstall mirrors); the
skill bodies must *invoke* those, not hand-author
``rsync``/``robocopy``/``rm``/``Move-Item`` or manual JSON edits. The install skill
no longer writes MCP config at all — since INS-7V2D the plugin provides the server
via its bundled uv launch, so there is no ``configure-mcp`` counterpart; uninstall
still mirrors with ``remove-mcp-config`` to clear legacy entries.

This file used to assert the SKILL.md's rsync/robocopy exclude *strings* were
anchored correctly. That contract MOVED — the excludes are now applied in Python
and verified behaviorally in ``test_install_ops.py`` (anchored package-root
``server.py`` out, ``remote_script/server.py`` kept, dirs/globs out, plus
atomicity). Asserting a real behavior beats asserting a doc string, so the old
string-drift tests are consolidated here into "the skill calls the CLI and ships
no hand-authored mutation shell." (Test consolidation, build-plan Chunk 4.)
"""
from __future__ import annotations

import json
import pathlib
import re

import pytest

_SKILLS_ROOT = pathlib.Path(__file__).resolve().parents[3] / "skills"
INSTALL_SKILL = _SKILLS_ROOT / "ableton-mcp-install" / "SKILL.md"
UNINSTALL_SKILL = _SKILLS_ROOT / "ableton-mcp-uninstall" / "SKILL.md"
MODE_SWITCH_SKILL = _SKILLS_ROOT / "ableton-mode-switch" / "SKILL.md"


@pytest.fixture(scope="module")
def install_text() -> str:
    assert INSTALL_SKILL.exists(), f"install SKILL.md missing at {INSTALL_SKILL}"
    return INSTALL_SKILL.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def uninstall_text() -> str:
    assert UNINSTALL_SKILL.exists(), f"uninstall SKILL.md missing at {UNINSTALL_SKILL}"
    return UNINSTALL_SKILL.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def mode_switch_text() -> str:
    assert MODE_SWITCH_SKILL.exists(), f"mode-switch SKILL.md missing at {MODE_SWITCH_SKILL}"
    return MODE_SWITCH_SKILL.read_text(encoding="utf-8")


# Hand-authored mutation shell that must NOT appear in the skills' COMMAND blocks
# — the whole point of the redesign is that none of this lives in the doc anymore.
# (Prose may still *mention* these to explain what the skill deliberately avoids;
# the contract is about fenced command blocks, not the narrative.)
_FORBIDDEN_MUTATION_SHELL = (
    "rsync",
    "robocopy",
    "Copy-Item",
    "--exclude=",
    "/XF",
    "/XD",
    "rm -rf",
    "Remove-Item",
    "Move-Item",
)


def _fenced_blocks(text: str) -> str:
    """Join every fenced code block in `text` (the actual commands, not prose)."""
    blocks: list[str] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        if lines[i].lstrip().startswith("```"):
            start = i + 1
            end = next((j for j in range(start, len(lines)) if lines[j].lstrip().startswith("```")), None)
            if end is None:
                break
            blocks.append("\n".join(lines[start:end]))
            i = end + 1
        else:
            i += 1
    return "\n".join(blocks)


def _assert_no_mutation_shell(text: str, label: str) -> None:
    code = _fenced_blocks(text)
    for token in _FORBIDDEN_MUTATION_SHELL:
        assert token not in code, (
            f"{label} SKILL.md must not hand-author mutation shell ({token!r}) in a "
            "command block — the atomic CLI subcommands own every mutation now"
        )


def test_install_skill_invokes_cli_subcommands(install_text):
    # `set-startup-timeout` raises env.MCP_TIMEOUT so the first-run cold build
    # doesn't blow Claude Code's 30 s MCP startup window (INS-7V2D follow-up).
    for cmd in ("install-remote-script", "install-analyzer", "set-startup-timeout"):
        assert cmd in install_text, f"install SKILL.md must invoke `{cmd}`"


def test_install_skill_does_not_resurrect_configure_mcp(install_text):
    """The plugin provides the server now — the install skill must NOT call a
    config-writing subcommand (the retired PATH-override hack)."""
    assert "configure-mcp" not in install_text, (
        "install SKILL.md must not invoke `configure-mcp` — the plugin provides the "
        "server via uv; the skill writes no MCP config (INS-7V2D)"
    )


def test_install_skill_has_no_handauthored_mutation_shell(install_text):
    _assert_no_mutation_shell(install_text, "install")


def test_uninstall_skill_invokes_cli_subcommands(uninstall_text):
    # `unset-startup-timeout` reverses the install-side env.MCP_TIMEOUT raise.
    for cmd in (
        "uninstall-remote-script",
        "uninstall-analyzer",
        "remove-mcp-config",
        "unset-startup-timeout",
    ):
        assert cmd in uninstall_text, f"uninstall SKILL.md must invoke `{cmd}`"


def test_uninstall_skill_has_no_handauthored_removal_shell(uninstall_text):
    _assert_no_mutation_shell(uninstall_text, "uninstall")


def test_install_skill_documents_analyzer_and_suite(install_text):
    """The analyzer step must still name the device, its Live directory, and the
    Suite/Max-for-Live requirement (the user-facing facts the CLI doesn't surface)."""
    assert "HallucinoteAnalyzer.amxd" in install_text
    assert "Max Audio Effect" in install_text
    assert "max_for_live_available" in install_text
    assert "Live Suite" in install_text


# --- a running Live: warn and proceed on macOS, restart afterwards ---------------


def _bullet(text: str, lead: str) -> str:
    """The Markdown list item starting with ``lead`` (through its last line)."""
    lines = text.splitlines()
    start = next(
        (i for i, line in enumerate(lines) if line.startswith(f"- {lead}")), None,
    )
    assert start is not None, f"no bullet starting {lead!r}"
    end = next(
        (j for j in range(start + 1, len(lines))
         if lines[j].startswith("- ") or not lines[j].strip()),
        len(lines),
    )
    return "\n".join(lines[start:end])


def _section(text: str, heading: str) -> str:
    """The body under a Markdown heading, up to the next heading of any level."""
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip() == heading), None)
    assert start is not None, f"no heading {heading!r}"
    end = next(
        (j for j in range(start + 1, len(lines)) if lines[j].startswith("#")),
        len(lines),
    )
    return "\n".join(lines[start + 1:end])


def test_install_skill_warns_rather_than_refuses_on_running_live(install_text):
    """On macOS a running Live is warned about, never refused: the vendor is an
    atomic swap Live cannot observe, and the requirement that matters is the
    quit-and-reopen AFTER it. The regression this holds: someone "hardens" the
    skill by restoring the refusal, and nothing else notices because it is prose."""
    mac = _bullet(install_text, "**`live.is_running` on macOS")
    assert "refuse" not in mac.lower()
    assert "proceed" in mac
    assert "quit" in mac and "reopen" in mac
    assert "⌘Q" in mac
    # `null` (the probe failed) is treated as running, not as "ask the user".
    assert "`null`" in mac


def test_install_skill_keeps_the_refusal_on_windows(install_text):
    """The evidence is macOS-only. Windows can lock a directory an application
    holds open, so the relaxation must stay platform-conditional."""
    win = _bullet(install_text, "**`live.is_running` on Windows")
    assert "refuse" in win


def test_install_skill_requires_live_restart_when_live_was_running(install_text):
    """A vendor under a running Live is not working until Live restarts: the
    update checklist must fire for it, and its quit-and-reopen line must be the
    user's unchecked step."""
    handoff = _section(install_text, "### 5a — Finish the install (classify fresh vs update)")
    classify = _bullet(handoff, "**Update / reinstall**")
    assert "Live was running" in classify
    assert "must not be reported as working" in handoff
    you_steps = [line for line in handoff.splitlines() if line.startswith("- [ ] **You**")]
    assert any("Quit Ableton Live fully" in s and "⌘Q" in s for s in you_steps), (
        "the update checklist must leave 'quit Live fully and reopen' to the user"
    )
    edge = _bullet(install_text, "**Live is running**")
    assert "refuse" not in edge.split("On Windows")[0].lower()


def test_install_skill_narrows_the_analyzer_caveat_to_renders(install_text):
    step = _section(install_text, "## Step 3d — Install the HallucinoteAnalyzer device")
    assert "render" in step and "Live open?" in step


# --- /ableton-mode-switch: re-vendor to the running server, never a copy of its own ---


def test_mode_switch_skill_uses_switch_status_and_install_cli(mode_switch_text):
    code = _fenced_blocks(mode_switch_text)
    assert "switch-status" in code
    assert "install-remote-script" in code


def test_mode_switch_skill_vendors_only_from_the_running_server(mode_switch_text):
    """Every vendor call must name the server's own copy and version. Vendoring
    from the invoking interpreter re-creates the exact coexistence mismatch the
    skill exists to clear."""
    code = _fenced_blocks(mode_switch_text)
    calls = [line for line in code.splitlines() if "install-remote-script" in line]
    assert calls, "mode-switch must invoke install-remote-script"
    for call in calls:
        assert "--from-package-root" in call and "<SERVER_ROOT>" in call
        assert "--require-server-version" in call and "<SERVER_VERSION>" in call


def test_mode_switch_skill_has_no_handauthored_mutation_shell(mode_switch_text):
    _assert_no_mutation_shell(mode_switch_text, "mode-switch")


def test_mode_switch_skill_hands_over_the_restart(mode_switch_text):
    """The restart and the reconnect are the user's, and the switch is not
    reported done before them."""
    you_steps = [
        line for line in mode_switch_text.splitlines() if line.startswith("- [ ] **You**")
    ]
    assert any("Quit Ableton Live fully" in s and "⌘Q" in s for s in you_steps)
    assert any("/mcp" in s for s in you_steps)
    assert "Do not report the switch as done" in mode_switch_text


def test_mode_switch_skill_never_falls_back_to_the_invoking_copy(mode_switch_text):
    step1 = _section(mode_switch_text, "## Step 1 — Read the running server's identity")
    assert "do **not** substitute" in step1


def test_mode_switch_skill_frontmatter_names_itself(mode_switch_text):
    head = mode_switch_text.split("---", 2)[1]
    assert "name: ableton-mode-switch" in head
    assert "Use when" in head


# --- structural skills auto-load the analyzer (unchanged; unrelated to the rewrite) ---

_SKILLS_WITH_AUTOLOAD_POSTLUDE = (
    "track-new-with-instrument",
    "return-new",
    "song-new",
)


@pytest.mark.parametrize("skill_name", _SKILLS_WITH_AUTOLOAD_POSTLUDE)
def test_structural_skill_has_analyzer_autoload_postlude(skill_name):
    """Every skill that mutates structural surfaces must end with
    ``ableton_render(action='ensure_loaded')`` so analyzer placement keeps up."""
    path = _SKILLS_ROOT / skill_name / "SKILL.md"
    assert path.exists(), f"missing SKILL.md at {path}"
    text = path.read_text(encoding="utf-8")
    assert "ableton_render(action='ensure_loaded')" in text, (
        f"{skill_name} SKILL.md must invoke ableton_render(action='ensure_loaded') "
        "as its postlude — see audio-analysis MVP Chunk 2 spec"
    )


# --- mismatch remediation routes to the mode switch (#312) -------------------

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_REMEDIATION_WORDS = re.compile(
    r"mismatch|re-?vendor|stale|outdated|out of date|re-?run|drift|refresh|restart",
    re.I,
)
# Guidance surfaces: what a user or an agent reads to decide what to do next.
# Records (archives, change-logs, completed operator-verification sittings, the
# legacy backlog) are history and keep the command that was right at the time.
_GUIDANCE = (
    ("", "README.md"), ("", "CONTRIBUTING.md"), ("docs", "**/*.md"),
    ("skills", "*/SKILL.md"), ("hallucinote_mcp/src", "**/*.py"),
    ("hallucinote_mcp/src", "**/*.md"), ("src", "**/*.py"),
    ("tests/integration", "*.md"), (".prawduct/artifacts", "*.md"),
)
# A first install (or a missing Remote Script / analyzer, or deploying the
# analyzer patch) IS /ableton-mcp-install's job, restart and all.
_FIRST_INSTALL_CONTEXT = re.compile(
    r"\bfirst\b|missing|set up|setup|installing|installs|deploy|assign", re.I,
)
# The three skills that legitimately discuss the first install beside the switch.
_OWNS_THE_DISTINCTION = (
    "skills/ableton-mcp-install/", "skills/ableton-mcp-uninstall/",
    "skills/ableton-mode-switch/",
)


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def _stale_sentences(text: str) -> list[tuple[int, str]]:
    """``(line, sentence)`` for each stale pointer in ``text``.

    Judged per SENTENCE, not per line or paragraph: prose here is hard-wrapped,
    so a paragraph's lines are joined first (a blank line ends it), and then
    only the sentence that names the command decides — a neighbouring sentence
    about a first install must not exempt a stale mismatch pointer beside it.
    The reported line is where the command sits.
    """
    found: list[tuple[int, str]] = []
    lines = text.splitlines()
    n = 0
    while n < len(lines):
        if not lines[n].strip():
            n += 1
            continue
        start = n
        while n < len(lines) and lines[n].strip():
            n += 1
        para_lines = lines[start:n]
        para = " ".join(para_lines)
        # char offset of each line's start inside the joined paragraph
        offsets, pos = [], 0
        for line in para_lines:
            offsets.append(pos)
            pos += len(line) + 1
        cursor = 0
        for sentence in _SENTENCE_END.split(para):
            at = para.index(sentence, cursor)
            cursor = at + len(sentence)
            cmd = sentence.find("ableton-mcp-install")
            if (cmd == -1 or "ableton-mode-switch" in sentence
                    or not _REMEDIATION_WORDS.search(sentence)
                    or _FIRST_INSTALL_CONTEXT.search(sentence)):
                continue
            char = at + cmd
            line_idx = max(i for i, off in enumerate(offsets) if off <= char)
            found.append((start + line_idx + 1, sentence.strip()))
    return found


_RELEASE_PLAN = re.compile(r"release-plan-v(\d+)\.(\d+)\.(\d+)\.md")


def _is_shipped_release_plan(root: pathlib.Path, path: pathlib.Path) -> bool:
    m = _RELEASE_PLAN.fullmatch(path.name)
    manifest = root / ".claude-plugin" / "plugin.json"
    if m is None or not manifest.is_file():
        return False
    shipped = tuple(int(x) for x in json.loads(manifest.read_text())["version"].split(".")[:3])
    return tuple(int(x) for x in m.groups()) <= shipped


def stale_install_remediations(root: pathlib.Path) -> list[str]:
    """Every guidance line that sends a version mismatch, a re-vendor or stale
    code to `/ableton-mcp-install` without naming `/ableton-mode-switch`."""
    hits = []
    for base, pattern in _GUIDANCE:
        for path in sorted((root / base).glob(pattern)):
            rel = path.relative_to(root).as_posix()
            if ("/archive/" in rel or "__pycache__" in rel
                    or rel.startswith(_OWNS_THE_DISTINCTION)
                    # a SHIPPED release's plan is a record of that release's
                    # steps; a plan for one not yet shipped is current guidance
                    or _is_shipped_release_plan(root, path)):
                continue
            hits.extend(
                f"{rel}:{n}: {text}"
                for n, text in _stale_sentences(
                    path.read_text(encoding="utf-8", errors="ignore")
                )
            )
    return hits


def test_no_guidance_sends_a_mismatch_to_the_first_install():
    """#312 moved mismatch / re-vendor remediation to /ableton-mode-switch, which
    vendors from the RUNNING server; /ableton-mcp-install is the first install.
    Fixed file by file, this class kept surviving review, so it is locked."""
    assert stale_install_remediations(_REPO_ROOT) == []


def test_the_remediation_lock_catches_a_stale_pointer(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "guide.md").write_text(
        "On a version mismatch, re-run `/ableton-mcp-install` and restart Live.\n"
        "For a first install, run `/ableton-mcp-install`.\n",
        encoding="utf-8",
    )
    assert stale_install_remediations(tmp_path) == [
        "docs/guide.md:1: On a version mismatch, re-run `/ableton-mcp-install` and restart Live."
    ]


def test_a_plan_for_an_unshipped_release_is_guidance_not_a_record(tmp_path):
    (tmp_path / ".claude-plugin").mkdir()
    (tmp_path / ".claude-plugin" / "plugin.json").write_text('{"version": "1.9.0"}')
    art = tmp_path / ".prawduct" / "artifacts"
    art.mkdir(parents=True)
    stale = "On a version mismatch, re-run `/ableton-mcp-install` and restart Live.\n"
    (art / "release-plan-v1.9.0.md").write_text(stale)   # shipped: a record
    (art / "release-plan-v1.10.0.md").write_text(stale)  # not yet: guidance
    assert [h.split(":", 1)[0] for h in stale_install_remediations(tmp_path)] == [
        ".prawduct/artifacts/release-plan-v1.10.0.md"
    ]


def test_the_remediation_lock_reads_across_a_wrapped_line(tmp_path):
    """Hard-wrapped prose puts the remediation word on a neighbouring line; the
    lock must still see the pair."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "guide.md").write_text(
        "After a fingerprint flip, contributors must re-vendor\n"
        "(`/ableton-mcp-install`) and fully restart Live.\n",
        encoding="utf-8",
    )
    assert [h.split(": ", 1)[0] for h in stale_install_remediations(tmp_path)] == [
        "docs/guide.md:2"
    ]
