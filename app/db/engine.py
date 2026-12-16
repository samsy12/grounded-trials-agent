"""Connections, transactions, migrations and named queries for SQLite and PostgreSQL.

The SQL is kept in .sql files rather than in Python strings:

    app/db/migrations/<dialect>/NNNN_name.sql   schema changes, each applied once, in order
    app/db/queries/*.sql                        named queries, the same text for both databases

SQLite is the default (one file, no server). Set DATABASE_URL to a postgresql:// address to
use PostgreSQL instead; that needs the psycopg package. There is no ORM: a query is looked up
by name, its parameters are checked, and rows come back as plain dictionaries.
"""

from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
MIGRATIONS_DIR = HERE / "migrations"
QUERIES_DIR = HERE / "queries"

MIN_SQLITE = (3, 37, 0)  # STRICT tables; RETURNING and upserts are older
_MIGRATION_LOCK = 7426001  # any constant; serializes migrations on PostgreSQL
_NAME_LINE = re.compile(r"^--\s*name:\s*([a-z][a-z0-9_]*)\s*$")
_IDENT = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"


class DatabaseError(RuntimeError):
    """A configuration or usage problem in this layer (not an error raised by the database)."""


# --- Reading SQL text -------------------------------------------------------------------


def _scan(sql: str) -> Iterator[tuple[str, str]]:
    """Split SQL into ("code" | "string" | "comment" | "param", text) pieces.

    Knowing where strings and comments are lets the rest of this module find parameters
    (:name) and statement ends (;) without being fooled by text that only looks like them.
    """
    i, n, start = 0, len(sql), 0
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if ch == "-" and nxt == "-":
            end = sql.find("\n", i)
            end = n if end == -1 else end
            kind = "comment"
        elif ch == "/" and nxt == "*":
            end = sql.find("*/", i + 2)
            end = n if end == -1 else end + 2
            kind = "comment"
        elif ch in ("'", '"'):
            end = i + 1
            while end < n:
                if sql[end] == ch:
                    if end + 1 < n and sql[end + 1] == ch:  # a doubled quote is an escaped quote
                        end += 2
                        continue
                    break
                end += 1
            end = min(n, end + 1)
            kind = "string"
        elif ch == ":" and nxt and nxt in _IDENT and not nxt.isdigit() and (i == 0 or sql[i - 1] not in _IDENT + ":"):
            end = i + 1
            while end < n and sql[end] in _IDENT:
                end += 1
            kind = "param"
        else:
            i += 1
            continue
        if start < i:
            yield "code", sql[start:i]
        yield kind, sql[i:end]
        i = start = end
    if start < n:
        yield "code", sql[start:]


def strip_comments(sql: str) -> str:
    return "".join(text for kind, text in _scan(sql) if kind != "comment").strip()


def split_statements(sql: str) -> list[str]:
    """Split a script into statements at the semicolons that are not inside strings or comments."""
    statements: list[str] = []
    current: list[str] = []
    for kind, text in _scan(sql):
        if kind == "comment":
            continue
        if kind != "code":
            current.append(text)
            continue
        parts = text.split(";")
        for part in parts[:-1]:
            current.append(part)
            statements.append("".join(current).strip())
            current = []
        current.append(parts[-1])
    statements.append("".join(current).strip())
    return [s for s in statements if s]


def parameter_names(sql: str) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for kind, text in _scan(sql):
        if kind == "param":
            seen.setdefault(text[1:])
    return tuple(seen)


def to_pyformat(sql: str) -> str:
    """Rewrite :name parameters as %(name)s for psycopg, doubling any literal percent sign."""
    out = []
    for kind, text in _scan(sql):
        out.append(f"%({text[1:]})s" if kind == "param" else text.replace("%", "%%"))
    return "".join(out)


@dataclass(frozen=True)
class Query:
    name: str
    sql: str  # one statement, comments removed, parameters written as :name
    params: tuple[str, ...]
    source: str  # file name, for error messages


def load_queries(directory: Path = QUERIES_DIR) -> dict[str, Query]:
    """Read every .sql file in a directory. A line `-- name: some_name` starts a query."""
    queries: dict[str, Query] = {}
    for path in sorted(directory.glob("*.sql")):
        name: str | None = None
        lines: list[str] = []

        def close() -> None:
            if name is None:
                return
            statements = split_statements("\n".join(lines))
            if len(statements) != 1:
                raise DatabaseError(f"{path.name}: query {name!r} must be exactly one statement")
            if name in queries:
                raise DatabaseError(f"{path.name}: query {name!r} is defined twice")
            queries[name] = Query(name, statements[0], parameter_names(statements[0]), path.name)

        for line in path.read_text(encoding="utf-8").splitlines():
            match = _NAME_LINE.match(line.strip())
            if match:
                close()
                name, lines = match.group(1), []
            elif name is not None:
                lines.append(line)
        close()
    return queries


# --- Values -----------------------------------------------------------------------------


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(moment: datetime) -> str:
    """One timestamp format everywhere (UTC, milliseconds), so stored text sorts by time."""
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def _plain(value: Any) -> Any:
    """Make driver-specific values (PostgreSQL dates, decimals) the same as SQLite's plain ones."""
    if isinstance(value, datetime):
        return iso(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


# --- Engine -----------------------------------------------------------------------------


class Transaction:
    """Runs statements on one connection. Created by Database.transaction()."""

    def __init__(self, database: "Database", connection: Any):
        self._db = database
        self._conn = connection

    def run(self, name: str, /, **params: Any) -> list[dict[str, Any]]:
        """Run a named query from app/db/queries and return its rows."""
        try:
            query = self._db.queries[name]
        except KeyError:
            raise DatabaseError(f"no query named {name!r} in {QUERIES_DIR.name}/") from None
        if set(params) != set(query.params):
            missing = sorted(set(query.params) - set(params))
            extra = sorted(set(params) - set(query.params))
            raise DatabaseError(f"query {name!r} ({query.source}): missing {missing}, unexpected {extra}")
        return self.execute(query.sql, params)

    def one(self, name: str, /, **params: Any) -> dict[str, Any] | None:
        rows = self.run(name, **params)
        return rows[0] if rows else None

    def execute(self, sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Run one statement written with :name parameters."""
        if self._db.dialect == "postgresql":
            cursor = self._conn.execute(to_pyformat(sql), params or {})
        else:
            cursor = self._conn.execute(sql, params or {})
        if cursor.description is None:  # the statement returns no rows
            return []
        return [{key: _plain(value) for key, value in dict(row).items()} for row in cursor.fetchall()]

    def script(self, sql: str) -> None:
        """Run several statements that take no parameters (a migration file)."""
        for statement in split_statements(sql):
            self._conn.execute(statement)


class Database:
    def __init__(self, url: str, queries_dir: Path = QUERIES_DIR, migrations_dir: Path = MIGRATIONS_DIR):
        self.dialect, self._target = self._parse(url)
        self.queries = load_queries(queries_dir)
        self._migrations_dir = migrations_dir / self.dialect

    @staticmethod
    def _parse(url: str) -> tuple[str, str]:
        if url.startswith(("postgresql://", "postgres://")):
            return "postgresql", url
        if url.startswith("sqlite:///"):
            path = url[len("sqlite:///"):]
            if not path or path == ":memory:":
                raise DatabaseError("SQLite needs a file path, for example sqlite:///data/app.db")
            return "sqlite", path
        scheme = url.split(":", 1)[0] if ":" in url else "(none)"
        raise DatabaseError(
            f"unsupported database address (scheme {scheme}); use sqlite:///path/to/file.db or postgresql://..."
        )

    # --- connections ---

    def _connect(self) -> Any:
        if self.dialect == "sqlite":
            if sqlite3.sqlite_version_info < MIN_SQLITE:
                raise DatabaseError(f"SQLite {'.'.join(map(str, MIN_SQLITE))} or newer is needed; "
                                    f"this Python has {sqlite3.sqlite_version}")
            Path(self._target).parent.mkdir(parents=True, exist_ok=True)
            # isolation_level=None: no implicit transactions; BEGIN and COMMIT are issued here.
            conn = sqlite3.connect(self._target, timeout=15, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            return conn
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise DatabaseError("DATABASE_URL points to PostgreSQL, which needs psycopg: "
                                "pip install 'psycopg[binary]'") from exc
        for attempt in (1, 2):
            try:
                # prepare_threshold=None: no server-side prepared statements, so connection poolers
                # in transaction mode (PgBouncer, Neon's pooled address) work.
                return psycopg.connect(self._target, row_factory=dict_row, prepare_threshold=None,
                                       connect_timeout=10)
            except psycopg.OperationalError as exc:
                # A serverless database that was asleep can refuse the first attempt while it wakes.
                if attempt == 2:
                    # Do not chain the driver's error: its text can repeat parts of the address.
                    raise DatabaseError(f"could not connect to PostgreSQL ({type(exc).__name__})") from None
                time.sleep(1.5)
        raise AssertionError("unreachable")

    @contextmanager
    def transaction(self, readonly: bool = False) -> Iterator[Transaction]:
        """One transaction on its own short-lived connection: commit on success, roll back on error.

        A read-only transaction sees one consistent snapshot, so several queries agree with
        each other even while new rows are being written.
        """
        conn = self._connect()
        try:
            if self.dialect == "sqlite":
                conn.execute("BEGIN" if readonly else "BEGIN IMMEDIATE")
            elif readonly:
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            yield Transaction(self, conn)
            if self.dialect == "sqlite":
                conn.execute("COMMIT")
            else:
                conn.commit()
        except BaseException:
            try:
                if self.dialect == "sqlite":
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                else:
                    conn.rollback()
            except Exception:  # the connection is already unusable; the original error matters more
                pass
            raise
        finally:
            conn.close()

    # --- migrations ---

    def migration_files(self) -> list[Path]:
        return sorted(self._migrations_dir.glob("*.sql"))

    def migrate(self) -> list[str]:
        """Apply the migrations that have not run yet. Returns the versions applied now."""
        if self.dialect == "sqlite":
            conn = self._connect()
            try:
                conn.execute("PRAGMA journal_mode = WAL")  # readers do not block the writer
            finally:
                conn.close()
        applied_now: list[str] = []
        with self.transaction() as tx:
            if self.dialect == "postgresql":
                tx.execute(f"SELECT pg_advisory_xact_lock({_MIGRATION_LOCK})")
            stamp = "TIMESTAMPTZ" if self.dialect == "postgresql" else "TEXT"
            tx.execute(
                f"CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY, applied_at {stamp} NOT NULL)"
            )
            done = {row["version"] for row in tx.execute("SELECT version FROM schema_migrations")}
            for path in self.migration_files():
                if path.stem in done:
                    continue
                tx.script(path.read_text(encoding="utf-8"))
                tx.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (:version, :applied_at)",
                    {"version": path.stem, "applied_at": iso(utc_now())},
                )
                applied_now.append(path.stem)
        return applied_now

    def applied_migrations(self) -> list[str]:
        with self.transaction(readonly=True) as tx:
            return [row["version"] for row in tx.execute("SELECT version FROM schema_migrations ORDER BY version")]
