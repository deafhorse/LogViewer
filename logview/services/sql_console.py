# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The read-only execution service of the SQL console.

Every query gets its own short-lived SQLite connection.  Four independent
guards stand between the typed SQL and the log store:

1. ``file:...?mode=ro`` - the file itself is opened read-only (with a plain
   connection as a fallback for file systems that refuse URI mode);
2. ``SQLITE_LIMIT_ATTACHED = 0`` - no ``ATTACH DATABASE`` (``PRAGMA
   query_only`` does not cover that);
3. ``PRAGMA query_only = ON`` - SQLite refuses every write statement;
4. a strict authorizer - only SELECT, reads of the log tables (and CTEs /
   ``json_each`` / ``json_tree``), ordinary functions and recursive CTEs are
   allowed.  ``load_extension``, ``fts5``, every PRAGMA except SQLite's own
   read-only ``data_version`` probe used by the full-text index, and all
   DDL / DML / transaction statements are refused.

A progress handler aborts the query when the user presses Stop or when the
time limit passes, and rows are streamed with a cap so a huge result can
never fill the browser.  Filter values stay bound parameters: the active
filter becomes the ``current_view`` CTE (see ``core/sql_console.py``).
"""

import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from logview.core.filter import AppFilterEngine
from logview.core.sql_console import (
    SqlValidationError,
    inject_current_view,
    validate_user_sql,
)
from logview.core.storage import read_only_uri
from logview.services.session import explain_filter_error

__all__ = [
    "DEFAULT_ROW_CAP",
    "DEFAULT_TIMEOUT_S",
    "MAX_CELL_CHARS",
    "MAX_ROW_CAP",
    "MAX_TIMEOUT_S",
    "SqlConsoleService",
    "SqlQueryResult",
]

DEFAULT_ROW_CAP = 1000
MAX_ROW_CAP = 5000
DEFAULT_TIMEOUT_S = 10.0
MAX_TIMEOUT_S = 30.0
MAX_CELL_CHARS = 4000

_FETCH_SIZE = 200
_PROGRESS_STEPS = 10_000

_BLOCKED_FUNCTIONS = frozenset({"load_extension", "fts5"})
_ALLOWED_READ_TABLES = frozenset({"", "logs", "json_each", "json_tree"})
_FTS_PREFIX = "logs_fts"

_MESSAGE_WRITE_BLOCKED = (
    "This statement was blocked: the SQL console is read-only. Run a SELECT "
    "query; change the stored rows only through the app."
)
_MESSAGE_NOT_AUTHORIZED = (
    "This statement was blocked: only read-only queries over current_view, "
    "logs and the full-text index are allowed here."
)


class SqliteConsoleError(Exception):
    """The console cannot reach the database at all."""


@dataclass
class SqlQueryResult:
    """What one console run produced: rows, a plain error, or a cancellation."""

    columns: list[str] = field(default_factory=list)
    rows: list[list] = field(default_factory=list)
    truncated: bool = False
    elapsed_ms: float = 0.0
    error: str | None = None
    cancelled: bool = False


def _read_only_authorizer(action, arg1, arg2, dbname, trigger):
    """SQLite authorizer: allow reads only, nothing that can change the file."""
    if action == sqlite3.SQLITE_SELECT or action == sqlite3.SQLITE_RECURSIVE:
        return sqlite3.SQLITE_OK

    if action == sqlite3.SQLITE_READ:
        table = (arg1 or "").casefold()

        # A CTE (and some SQLite-internal reads) have no database name; a
        # temp table cannot exist because CREATE TEMP is denied below.
        if dbname is None:
            return sqlite3.SQLITE_OK

        if table in _ALLOWED_READ_TABLES or table.startswith(_FTS_PREFIX):
            return sqlite3.SQLITE_OK

        return sqlite3.SQLITE_DENY

    if action == sqlite3.SQLITE_FUNCTION:
        name = (arg2 or "").casefold()

        if name in _BLOCKED_FUNCTIONS:
            return sqlite3.SQLITE_DENY

        return sqlite3.SQLITE_OK

    if action == sqlite3.SQLITE_PRAGMA:
        # FTS5 itself probes PRAGMA data_version while reading an external
        # content table.  It only returns a counter and cannot change data;
        # every user-visible PRAGMA stays denied.
        if (arg1 or "").casefold() == "data_version" and dbname in (None, "main"):
            return sqlite3.SQLITE_OK

        return sqlite3.SQLITE_DENY

    return sqlite3.SQLITE_DENY


def _database_path(session):
    """The SQLite file behind a session, without touching the session API.

    ``Database`` does not store its path attribute, so the writer connection
    is asked with ``PRAGMA database_list`` (under its own lock) when needed.
    """
    database = getattr(session, "db", None)
    path = getattr(database, "path", None)

    if isinstance(path, (str, Path)) and str(path):
        return Path(path)

    connection = getattr(database, "db", None)

    if connection is not None:
        lock = getattr(database, "lock", None)

        try:
            if lock is not None:
                with lock:
                    rows = connection.execute("PRAGMA database_list").fetchall()
            else:
                rows = connection.execute("PRAGMA database_list").fetchall()
        except sqlite3.Error:
            rows = []

        for row in rows:
            try:
                name, file = row["name"], row["file"]
            except (IndexError, KeyError, TypeError):
                name, file = row[1], row[2]

            if name == "main" and file:
                return Path(file)

    raise SqliteConsoleError(
        "The log database is not open. Reopen the app and try again."
    )


def _plain_error(exc):
    """A user-facing sentence for an SQLite failure."""
    text = str(exc).strip()
    lowered = text.casefold()

    if "not authorized" in lowered or "prohibited" in lowered:
        return _MESSAGE_NOT_AUTHORIZED

    if "readonly" in lowered or "read-only" in lowered:
        return _MESSAGE_WRITE_BLOCKED

    if "no such function" in lowered or "unknown function" in lowered:
        return _MESSAGE_NOT_AUTHORIZED

    if "no such table" in lowered or "no such column" in lowered:
        return (
            f"The query was not understood: {text}. The console offers "
            "current_view with id, timestamp, level, source, line, message "
            "and extra, plus logs and the full-text index."
        )

    if "syntax error" in lowered or "incomplete input" in lowered:
        return f"The query has a syntax error: {text}. Check it and try again."

    return f"The database could not run this query: {text}"


def _cell(value):
    """A cell the browser can show: long text is cut, bytes become text."""
    if isinstance(value, str):
        return value if len(value) <= MAX_CELL_CHARS else value[:MAX_CELL_CHARS]

    if isinstance(value, (bytes, bytearray, memoryview)):
        text = bytes(value).decode("utf-8", "replace")

        return text if len(text) <= MAX_CELL_CHARS else text[:MAX_CELL_CHARS]

    return value


class SqlConsoleService:
    """Runs one user query at a time against a fresh read-only connection."""

    def __init__(self, session):
        self.session = session
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._conn = None

    # ---- stopping -----------------------------------------------------------

    def cancel(self):
        """Ask the running query to stop; safe to call when nothing runs."""
        self._cancel_event.set()

        with self._lock:
            connection = self._conn

        if connection is not None:
            try:
                connection.interrupt()
            except sqlite3.Error:
                pass

    # ---- one run ------------------------------------------------------------

    def execute(
        self,
        user_sql,
        filter_text="",
        row_cap=DEFAULT_ROW_CAP,
        timeout_s=DEFAULT_TIMEOUT_S,
    ):
        """Run one read-only query and return a ``SqlQueryResult``.

        ``filter_text`` is compiled exactly like the grid's filter (same
        ``AppFilterEngine``, same full-text pre-filter) and becomes the
        ``current_view`` CTE.  Never raises for a bad query, a blocked
        statement, a stop or the time limit.
        """
        started = time.monotonic()
        self._cancel_event.clear()
        cap = self._clean_row_cap(row_cap)
        timeout = self._clean_timeout(timeout_s)

        try:
            cleaned = validate_user_sql(user_sql)
        except SqlValidationError as exc:
            return SqlQueryResult(error=str(exc), elapsed_ms=_elapsed_ms(started))

        try:
            where_sql, params = self._compile_filter(filter_text)
        except SqlValidationError as exc:
            return SqlQueryResult(error=str(exc), elapsed_ms=_elapsed_ms(started))

        try:
            database_path = _database_path(self.session)
        except SqliteConsoleError as exc:
            return SqlQueryResult(error=str(exc), elapsed_ms=_elapsed_ms(started))

        final_sql = inject_current_view(
            cleaned,
            where_sql,
            has_records=bool(getattr(self.session.db, "records", False)),
        )
        deadline = started + timeout
        state = {"timed_out": False}
        connection = None

        try:
            connection = self._connect(database_path)
            connection.set_progress_handler(
                lambda: self._progress(state, deadline), _PROGRESS_STEPS
            )

            with self._lock:
                self._conn = connection

            cursor = connection.execute(final_sql, params)
            columns = [item[0] for item in (cursor.description or [])]
            rows = []
            truncated = False

            while len(rows) < cap + 1:
                batch = cursor.fetchmany(min(_FETCH_SIZE, cap + 1 - len(rows)))

                if not batch:
                    break

                rows.extend([_cell(value) for value in row] for row in batch)

            if len(rows) > cap:
                truncated = True
                del rows[cap:]
        except sqlite3.Error as exc:
            if self._cancel_event.is_set():
                return SqlQueryResult(
                    cancelled=True, elapsed_ms=_elapsed_ms(started)
                )

            if state["timed_out"]:
                return SqlQueryResult(
                    error=(
                        f"The query was stopped after {timeout:g} seconds. "
                        "Add a LIMIT or narrow the filter, then try again."
                    ),
                    elapsed_ms=_elapsed_ms(started),
                )

            return SqlQueryResult(
                error=_plain_error(exc), elapsed_ms=_elapsed_ms(started)
            )
        except SqliteConsoleError as exc:
            return SqlQueryResult(error=str(exc), elapsed_ms=_elapsed_ms(started))
        except Exception as exc:  # never show a traceback to the user
            return SqlQueryResult(
                error=(
                    "The query could not run "
                    f"({exc.__class__.__name__}). Check the SQL and try again."
                ),
                elapsed_ms=_elapsed_ms(started),
            )
        finally:
            with self._lock:
                self._conn = None

            if connection is not None:
                try:
                    connection.set_progress_handler(None, 0)
                except sqlite3.Error:
                    pass

                try:
                    connection.close()
                except sqlite3.Error:
                    pass

        # A query may finish just as Stop was pressed: report the stop, then
        # keep only what had been read.
        if self._cancel_event.is_set():
            return SqlQueryResult(cancelled=True, elapsed_ms=_elapsed_ms(started))

        return SqlQueryResult(
            columns=columns,
            rows=rows,
            truncated=truncated,
            elapsed_ms=_elapsed_ms(started),
        )

    # ---- helpers ------------------------------------------------------------

    def _progress(self, state, deadline):
        if self._cancel_event.is_set():
            return 1

        if time.monotonic() > deadline:
            state["timed_out"] = True
            return 1

        return 0

    def _connect(self, path):
        if not Path(path).is_file():
            raise SqliteConsoleError(
                "The log database file is missing. Reopen the app and try "
                "again."
            )

        uri = read_only_uri(path)

        try:
            connection = sqlite3.connect(
                uri,
                uri=True,
                check_same_thread=False,
                isolation_level=None,
            )
        except sqlite3.Error:
            # Some network / permission setups refuse URI file names; the
            # other guards still keep this connection read-only.
            connection = sqlite3.connect(
                str(path),
                check_same_thread=False,
                isolation_level=None,
            )

        try:
            connection.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
            connection.execute("PRAGMA query_only = ON")
        except sqlite3.Error:
            connection.close()
            raise

        # Only logp_fold is registered (the app filter's Unicode matching);
        # no other user-defined function is reachable.
        from logview.core.filter.textmatch import register_functions

        register_functions(connection)
        connection.set_authorizer(_read_only_authorizer)

        return connection

    def _compile_filter(self, filter_text):
        if filter_text is None:
            filter_text = ""
        elif not isinstance(filter_text, str):
            filter_text = str(filter_text)

        engine = getattr(self.session, "filters", None)

        if engine is None:
            raise SqlValidationError(
                "The active filter is not available. Reload the page and try "
                "again."
            )

        try:
            if filter_text.strip() and isinstance(engine, AppFilterEngine):
                try:
                    hint = self.session.db.fts_hint()
                except Exception:
                    hint = None

                where, params = engine.compile(filter_text, fts=hint)
            else:
                where, params = engine.compile(filter_text)
        except Exception as exc:
            raise SqlValidationError(explain_filter_error(exc)) from None

        return where or "", list(params or [])

    @staticmethod
    def _clean_row_cap(row_cap):
        try:
            value = int(row_cap)
        except (TypeError, ValueError, OverflowError):
            return DEFAULT_ROW_CAP

        if value <= 0:
            return DEFAULT_ROW_CAP

        return min(value, MAX_ROW_CAP)

    @staticmethod
    def _clean_timeout(timeout_s):
        try:
            value = float(timeout_s)
        except (TypeError, ValueError, OverflowError):
            return DEFAULT_TIMEOUT_S

        if value <= 0 or value != value:  # zero, negative or NaN
            return DEFAULT_TIMEOUT_S

        return min(value, MAX_TIMEOUT_S)


def _elapsed_ms(started):
    return round((time.monotonic() - started) * 1000.0, 1)
