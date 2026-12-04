"""SQLite connection and forward-only SQL migrations (ADR-005)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("PRAGMA busy_timeout = 30000")
    return con


@contextmanager
def tx(con: sqlite3.Connection, immediate: bool = False) -> Iterator[sqlite3.Connection]:
    """Explicit transaction (the connection runs in autocommit mode otherwise)."""
    con.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield con
    except BaseException:
        con.execute("ROLLBACK")
        raise
    con.execute("COMMIT")


def migrations() -> list[tuple[int, str, str]]:
    out = []
    for f in resources.files("po_server.migrations").iterdir():
        if f.name.endswith(".sql"):
            num, _, name = f.name[:-4].partition("_")
            out.append((int(num), name, f.read_text(encoding="utf-8")))
    return sorted(out)


def migrate(con: sqlite3.Connection) -> list[int]:
    con.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
                "applied_at TEXT NOT NULL)")
    done = {r[0] for r in con.execute("SELECT version FROM schema_migrations")}
    applied = []
    for num, name, sql in migrations():
        if num in done:
            continue
        with tx(con, immediate=True):
            for stmt in _statements(sql):
                con.execute(stmt)
            con.execute("INSERT INTO schema_migrations VALUES (?, ?, ?)", (num, name, now()))
        applied.append(num)
    return applied


def _statements(sql: str) -> list[str]:
    """Split a migration file on semicolons at line ends (migrations contain no triggers or string literals
    with ';\n')."""
    lines = [ln for ln in sql.splitlines() if not ln.strip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";\n") if s.strip().rstrip(";").strip()]
