"""An existing song DB is opened through ``init_db``, never a bare ``connect``.

The additive-column migration runs only inside ``init_db``. A bare ``connect``
on a DB built by an earlier release reads the old schema, and the first query
to name a later column crashes. The norm is `data-model.md` § Direction; the
schema canary compares column sets and never looks at call sites, so this walk
is what does.

Any call to ``hallucinote.db.connection.connect`` or ``sqlite3.connect`` outside
``src/hallucinote/db/`` fails, in the engine or the MCP package, unless its
enclosing function is listed in ``_EXEMPT`` with the reason. An exemption that
matches no call fails too.
"""
from __future__ import annotations

import ast
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
_ROOTS = (_REPO / "src" / "hallucinote", _REPO / "hallucinote_mcp" / "src" / "hallucinote_mcp")
_DB = _REPO / "src" / "hallucinote" / "db"

_EXEMPT: dict[tuple[str, str], str] = {
    ("src/hallucinote/tools/sample_lens.py", "constant_meter_rows"):
        "opens a throwaway :memory: connection to build sqlite3.Row objects; "
        "no song DB is involved",
    ("hallucinote_mcp/src/hallucinote_mcp/server.py", "_attach_render_db_seq"):
        "a best-effort provenance read on the render path, which must not "
        "ALTER the song's schema; it reads no later-added column",
}


def _opens_from(module: str | None) -> bool:
    """Does ``from <module> import connect`` bind a bare database open?"""
    if module is None:
        return False
    return module == "sqlite3" or module.split(".")[-1] in ("db", "connection")


class _Finder(ast.NodeVisitor):
    def __init__(self) -> None:
        self.functions: set[str] = set()   # names bound to a bare connect
        self.modules: set[str] = set()     # names whose .connect is one
        self.stack: list[str] = []
        self.found: list[tuple[str, int]] = []

    def visit_Import(self, node: ast.Import) -> None:
        for a in node.names:
            if a.name == "sqlite3" or a.name.endswith("db.connection"):
                self.modules.add(a.asname or a.name)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for a in node.names:
            if a.name == "connect" and _opens_from(node.module):
                self.functions.add(a.asname or a.name)
            elif a.name in ("connection", "db"):
                self.modules.add(a.asname or a.name)

    def _visit_def(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = _visit_def
    visit_AsyncFunctionDef = _visit_def

    def visit_Call(self, node: ast.Call) -> None:
        f = node.func
        bare = (isinstance(f, ast.Name) and f.id in self.functions) or (
            isinstance(f, ast.Attribute) and f.attr == "connect"
            and ast.unparse(f.value) in self.modules
        )
        if bare:
            self.found.append((self.stack[-1] if self.stack else "<module>", node.lineno))
        self.generic_visit(node)


def _bare_opens(source: str) -> list[tuple[str, int]]:
    finder = _Finder()
    finder.visit(ast.parse(source))
    return finder.found


def _all_bare_opens() -> list[tuple[str, str, int]]:
    out = []
    for root in _ROOTS:
        paths = sorted(root.rglob("*.py"))
        assert paths, f"nothing to scan under {root}"
        for path in paths:
            if _DB in path.parents:
                continue
            rel = path.relative_to(_REPO).as_posix()
            out.extend((rel, fn, line) for fn, line in _bare_opens(path.read_text("utf-8")))
    return out


def test_no_song_db_is_opened_with_a_bare_connect():
    bad = [f"{p}:{line} in {fn}()" for p, fn, line in _all_bare_opens() if (p, fn) not in _EXEMPT]
    assert not bad, (
        "bare connect outside hallucinote/db/ — open the song DB with init_db, "
        "or add an exemption with its reason:\n  " + "\n  ".join(bad)
    )


def test_every_exemption_still_matches_a_call():
    used = {(p, fn) for p, fn, _line in _all_bare_opens()}
    assert not set(_EXEMPT) - used


def test_the_walk_sees_every_spelling_of_a_bare_open_and_no_socket():
    source = (
        "import sqlite3\n"
        "import hallucinote.db.connection\n"
        "from hallucinote.db.connection import connect as open_db, init_db\n"
        "from hallucinote.db import connection\n"
        "def f(sock):\n"
        "    open_db('a.db')\n"
        "    connection.connect('a.db')\n"
        "    hallucinote.db.connection.connect('a.db')\n"
        "    sqlite3.connect('a.db')\n"
        "    init_db('a.db')\n"
        "    sock.connect(('localhost', 1))\n"
        "def g():\n"
        "    from ..db import connect\n"
        "    connect('a.db')\n"
    )
    assert _bare_opens(source) == [("f", 6), ("f", 7), ("f", 8), ("f", 9), ("g", 14)]
