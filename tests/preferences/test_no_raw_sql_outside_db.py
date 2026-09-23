"""SQL runs inside `hallucinote.db`, and nowhere else in `src/hallucinote`.

Writes go through `db.mutations` so that every state change emits its event;
a caller reaching around the mutators makes the event log a lie. Reads go
through `db.queries`, the one read surface the rest of the package imports, so
that a query has one place to be found, fixed, and scoped — two copies of one
JOIN drift, and a copy that forgets a `song_id` filter reads another song's
rows. Both are recorded in `project-preferences.md` (code-level norms) and
`data-model.md` (§ Direction).

The check is an AST walk rather than a grep, so a call split over lines or
named through a different receiver (`cur.execute`, `self._conn.execute`) is
still seen. Any `.execute`, `.executemany` or `.executescript` call outside
`src/hallucinote/db/` fails, unless its enclosing function is listed in
``_EXEMPT`` with the reason it is not a bypass. An exemption that matches no
call fails too, so the list cannot outlive the code it describes.
"""
from __future__ import annotations

import ast
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
_SRC = _REPO / "src" / "hallucinote"
_DB = _SRC / "db"

_SQL_METHODS = frozenset({"execute", "executemany", "executescript"})
_WRITE_VERBS = ("INSERT", "UPDATE", "DELETE")


def _is_projection_write(call: ast.Call) -> bool:
    """The call's SQL is a literal INSERT, UPDATE or DELETE statement."""
    if not call.args:
        return False
    sql = call.args[0]
    if not (isinstance(sql, ast.Constant) and isinstance(sql.value, str)):
        return False
    return sql.value.lstrip().upper().startswith(_WRITE_VERBS)


def _any_call(call: ast.Call) -> bool:
    return True


@dataclass(frozen=True)
class _Exemption:
    allows: Callable[[ast.Call], bool]
    reason: str


_MARKDOWN_REFS_WRITES = _Exemption(
    _is_projection_write,
    "markdown_refs.py rebuilds its own projection (markdown_refs and its FTS "
    "index) from the files on disk: a read-side index, not a domain mutation, "
    "so it emits no event. Writes only — its reads go through db.queries.",
)

_EXEMPT: dict[tuple[str, str], _Exemption] = {
    ("markdown_refs.py", "reindex_corpus"): _MARKDOWN_REFS_WRITES,
    ("markdown_refs.py", "_upsert_markdown_ref"): _MARKDOWN_REFS_WRITES,
    ("markdown_refs.py", "_refresh_fts"): _MARKDOWN_REFS_WRITES,
    ("paths.py", "song_dir_for_conn"): _Exemption(
        _any_call,
        "PRAGMA database_list reads the connection's own file name, not song "
        "data. paths.py holds the anchors push and pull must agree on, and it "
        "must import without the db package, which the purity locks on the "
        "packages that import it (assets, features, spectral, generators) "
        "enforce.",
    ),
    ("tools/sample_lens.py", "constant_meter_rows"): _Exemption(
        _any_call,
        "Reads no database. It opens a throwaway :memory: connection only to "
        "build sqlite3.Row objects, so the --file door hands the meter "
        "helpers the same row type the song door does.",
    ),
}


@dataclass(frozen=True)
class _SqlCall:
    relpath: str
    function: str
    line: int
    call: ast.Call


class _Finder(ast.NodeVisitor):
    def __init__(self, relpath: str) -> None:
        self.relpath = relpath
        self.stack: list[str] = []
        self.found: list[_SqlCall] = []

    def _visit_def(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = _visit_def
    visit_AsyncFunctionDef = _visit_def

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Attribute) and node.func.attr in _SQL_METHODS:
            function = self.stack[-1] if self.stack else "<module>"
            self.found.append(_SqlCall(self.relpath, function, node.lineno, node))
        self.generic_visit(node)


def _sql_calls_outside_db(src: Path = _SRC) -> list[_SqlCall]:
    calls: list[_SqlCall] = []
    for path in sorted(src.rglob("*.py")):
        if (src / "db") in path.parents:
            continue
        relpath = path.relative_to(src).as_posix()
        finder = _Finder(relpath)
        finder.visit(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
        calls.extend(finder.found)
    return calls


def _violations(calls: list[_SqlCall]) -> list[str]:
    out = []
    for c in calls:
        exemption = _EXEMPT.get((c.relpath, c.function))
        if exemption is None or not exemption.allows(c.call):
            out.append(f"src/hallucinote/{c.relpath}:{c.line} in {c.function}()")
    return out


def test_no_sql_runs_outside_the_db_package():
    violations = _violations(_sql_calls_outside_db())
    assert not violations, (
        "SQL outside src/hallucinote/db/ — move the read into db/queries.py "
        "or the write into a db/mutations mutator:\n  " + "\n  ".join(violations)
    )


def test_every_exemption_still_matches_a_call():
    used = {(c.relpath, c.function) for c in _sql_calls_outside_db()}
    stale = sorted(f"{path}:{fn}" for path, fn in _EXEMPT if (path, fn) not in used)
    assert not stale, f"exemptions that no longer match any SQL call: {stale}"


def test_the_walk_sees_a_split_call_on_any_receiver(tmp_path: Path):
    (tmp_path / "db").mkdir()
    (tmp_path / "db" / "queries.py").write_text("conn.execute('SELECT 1')\n")
    (tmp_path / "reader.py").write_text(
        "def rows(cur):\n"
        "    return cur.execute(\n"
        "        'SELECT * FROM tracks',\n"
        "    ).fetchall()\n"
        "\n"
        "script = db.executescript('DELETE FROM tracks')\n"
    )

    calls = _sql_calls_outside_db(tmp_path)

    assert [(c.relpath, c.function, c.line) for c in calls] == [
        ("reader.py", "rows", 2),
        ("reader.py", "<module>", 6),
    ]


def test_the_markdown_refs_exemption_admits_writes_only():
    def call(sql: str) -> ast.Call:
        node = ast.parse(f"conn.execute({sql!r})").body[0]
        assert isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
        return node.value

    assert _MARKDOWN_REFS_WRITES.allows(call("\n  UPDATE markdown_refs SET x = 1"))
    assert _MARKDOWN_REFS_WRITES.allows(call("DELETE FROM markdown_refs_fts"))
    assert not _MARKDOWN_REFS_WRITES.allows(call("SELECT path FROM markdown_refs"))
    dynamic = ast.parse("conn.execute(sql)").body[0]
    assert isinstance(dynamic, ast.Expr) and isinstance(dynamic.value, ast.Call)
    assert not _MARKDOWN_REFS_WRITES.allows(dynamic.value)
