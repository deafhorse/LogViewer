# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""SQLite storage for parsed log rows (faithful copy of logp.py's Database).

Unlike logp.py there is no import-time default: the database path is a
required argument (see logview.core.paths.db_file).
"""

import logging
import re
import sqlite3
import threading
from pathlib import Path
from urllib.parse import quote

from logview.core.filter.textmatch import register_functions

log = logging.getLogger(__name__)

WAL_SIZE_LIMIT = 64 * 1024 * 1024
"""After a checkpoint the -wal file is cut back to at most this size."""


def uri_from_posix_path(posix):
    """``file:`` URI (read-only) for an absolute path written with '/'.

    Handles spaces and ``#``, ``%``, ``?`` in names (percent-encoded), a
    Windows drive (``C:/x`` -> ``file:/C:/x``) and a UNC share
    (``//server/share/x`` -> ``file:////server/share/x``; the empty
    authority keeps the server name inside the path)."""
    if posix.startswith("//"):
        body = "//" + quote(posix, safe="/:")
    elif re.match(r"^[A-Za-z]:", posix):
        body = quote("/" + posix, safe="/:")
    else:
        body = quote(posix, safe="/:")

    return "file:" + body + "?mode=ro"


def read_only_uri(path):
    return uri_from_posix_path(Path(path).resolve().as_posix())


WAL_CHECKPOINT_PAGES = 16384
"""Fast mode: the WAL is folded into the database after this many pages
(16384 x 4 KB = 64 MB, the same size ``WAL_SIZE_LIMIT`` cuts it back to)."""


INSERT_SQL = """
    INSERT INTO logs
        (timestamp, level, source, message)
    VALUES (?, ?, ?, ?)
"""

INSERT_RECORDS_SQL = """
    INSERT INTO logs
        (timestamp, level, source, message, line, extra)
    VALUES (?, ?, ?, ?, ?, ?)
"""
"""Records mode: also the line number and the extra JSON fields."""

RECORD_COLUMNS = (("line", "INTEGER"), ("extra", "TEXT"))

_SURROGATES = re.compile("[\ud800-\udfff]")
_INT64 = 2 ** 63


def sanitize_text(text):
    """``text`` that SQLite can store as UTF-8: a lone surrogate (it can
    come from a JSON "\\ud800" escape) becomes the replacement character."""
    return _SURROGATES.sub("�", text)


def sanitize_value(value):
    """A column value SQLite can store: None, str (made encode-safe), a
    64-bit int or a float stay; anything else (dict, list, huge int, bool,
    bytes ...) becomes its ``str()``."""
    if value is None:
        return None

    if isinstance(value, str):
        return sanitize_text(value)

    if isinstance(value, bool):
        return sanitize_text(str(value))

    if isinstance(value, int):
        if -_INT64 <= value < _INT64:
            return value

        return sanitize_text(str(value))

    if isinstance(value, float):
        return value

    try:
        return sanitize_text(str(value))
    except Exception:
        return None


def sanitize_row(row, records=False):
    """A row that can always be stored (4 columns, or 6 in records mode: the
    line number and the extra fields): every value is made storable; a row of
    the wrong shape becomes a plain INFO row holding its text.  In records mode
    a 4-column row gets an empty line number and no extra fields."""
    try:
        values = tuple(row)

        if records and len(values) == 4:
            values += (None, None)

        if len(values) != (6 if records else 4):
            raise ValueError("wrong number of columns")

        timestamp, level, source, message = values[:4]
    except (TypeError, ValueError):
        text = row if isinstance(row, str) else repr(row)
        source = ""

        if isinstance(row, (tuple, list)) and len(row) > 2 and isinstance(row[2], str):
            source = sanitize_text(row[2])  # keep the file it came from

        plain = (None, "INFO", source, sanitize_text(text))

        return plain + (None, None) if records else plain

    clean = (
        sanitize_value(timestamp),
        sanitize_value(level),
        sanitize_value(source),
        sanitize_value(message),
    )

    if not records:
        return clean

    number = values[4]

    if isinstance(number, bool) or not isinstance(number, int) or not (
        -_INT64 <= number < _INT64
    ):
        number = None

    extra = values[5]

    return clean + (
        number,
        None if extra is None else sanitize_value(str(extra)),
    )


class Database:
    """SQLite storage.

    ``fast=False`` (default) is exactly the logp.py behaviour: one
    connection, one lock.  ``records=True`` (NiceGUI app only) adds the
    columns ``line`` (line number in the file) and ``extra`` (JSON text of the
    other fields of a JSON log line); rows are then 6-tuples.  A database
    made without them gets the columns added (``ALTER TABLE``).
    ``fast=True`` (used by the NiceGUI app only):

    * WAL journal and ``synchronous=NORMAL`` (cheaper commits, readers do
      not block the writer and the writer does not block readers);
    * an index on ``(timestamp, id)`` that serves "newest first" paging
      (it also covers ``timestamp``-only lookups, so the plain timestamp
      index is not created);
    * a second, read-only connection (``read_query``) with its own lock, so
      a search never waits for the loader's inserts and commits, and a
      third one (``count_query``) so a slow count never delays a page and
      can be interrupted (``interrupt_count``).
    """

    def __init__(self, path, *, fast=False, records=False):
        self.lock = threading.RLock()
        self.read_lock = threading.Lock()
        self.fast = bool(fast)
        self.records = bool(records)
        self._insert_sql = INSERT_RECORDS_SQL if self.records else INSERT_SQL
        self.count_lock = threading.Lock()
        self.read_db = None
        self.count_db = None
        self.facet_lock = threading.Lock()
        self.facet_db = None
        self.version = 0
        """Goes up after every change of the rows (insert, delete, clear);
        a result that was computed at an older version may be out of date."""

        self.db = sqlite3.connect(
            path,
            check_same_thread=False,
        )

        self.db.row_factory = sqlite3.Row
        register_functions(self.db)

        if self.fast:
            mode = self.db.execute("PRAGMA journal_mode=WAL").fetchone()

            if not mode or str(mode[0]).lower() != "wal":
                log.warning(
                    "SQLite did not switch to WAL (journal mode %s); "
                    "searches may wait for the loader.",
                    mode[0] if mode else "?",
                )

            self.db.execute("PRAGMA synchronous=NORMAL")
            self.db.execute(f"PRAGMA journal_size_limit={WAL_SIZE_LIMIT}")
            # fewer, bigger checkpoints: a big load wrote every page twice as
            # often with SQLite's default (every 1000 pages = 4 MB)
            self.db.execute(f"PRAGMA wal_autocheckpoint={WAL_CHECKPOINT_PAGES}")

        try:
            self.create_schema()

            if self.fast:
                self.read_db = self._open_read_connection(path)
                self.count_db = self._open_read_connection(path)
                self.facet_db = self._open_read_connection(path)
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _open_read_connection(path):
        conn = sqlite3.connect(
            read_only_uri(path),
            uri=True,
            check_same_thread=False,
            isolation_level=None,  # no implicit BEGIN: never a stuck snapshot
        )
        conn.row_factory = sqlite3.Row
        register_functions(conn)  # the app filter's Unicode text matching
        # second guard besides mode=ro: refuse every write statement
        conn.execute("PRAGMA query_only=ON")
        # no ATTACH / VACUUM INTO: those could create files
        conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        return conn

    @staticmethod
    def _run_read(conn, sql, params):
        try:
            cur = conn.execute(sql, params)
            return cur.description, cur.fetchall()
        finally:
            if conn.in_transaction:  # e.g. an explicit BEGIN or a failed write
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass

    def create_schema(self):
        with self.lock:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT,
                    level TEXT,
                    source TEXT,
                    message TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_logs_level
                    ON logs(level);

                CREATE INDEX IF NOT EXISTS idx_logs_source
                    ON logs(source);
            """)

            if self.fast:
                self.db.execute(
                    "CREATE INDEX IF NOT EXISTS idx_logs_timestamp_id "
                    "ON logs(timestamp, id)"
                )
            else:
                self.db.execute(
                    "CREATE INDEX IF NOT EXISTS idx_logs_timestamp "
                    "ON logs(timestamp)"
                )

            if self.records:
                have = {
                    row[1] for row in self.db.execute("PRAGMA table_info(logs)")
                }

                for name, kind in RECORD_COLUMNS:
                    if name not in have:
                        self.db.execute(
                            f"ALTER TABLE logs ADD COLUMN {name} {kind}"
                        )

            self.db.commit()

    def insert(self, rows):
        """Store rows.  One row that SQLite cannot store never loses the
        others: the batch is tried in one go (the fast path); if that fails,
        it is rolled back and stored row by row, and a row that still cannot
        be stored is kept as a sanitized plain-text row (see ``sanitize_row``).

        Returns the number of rows that had to be repaired this way (0 for a
        normal batch)."""
        rows = list(rows or ())  # an iterator would be half used by a failed try

        if not rows:
            return 0

        with self.lock:
            try:
                self.db.executemany(self._insert_sql, rows)
                self.db.commit()
                self.version += 1
                return 0
            except Exception:
                try:
                    self.db.rollback()
                except sqlite3.Error:
                    pass

            return self._insert_one_by_one(rows)

    def _insert_one_by_one(self, rows):
        repaired = 0

        try:
            for row in rows:
                try:
                    self.db.execute(self._insert_sql, row)
                except Exception:
                    repaired += 1
                    self.db.execute(
                        self._insert_sql, sanitize_row(row, self.records)
                    )

            self.db.commit()
        except BaseException:
            try:
                self.db.rollback()
            except sqlite3.Error:
                pass

            raise
        finally:
            self.version += 1

        return repaired

    def delete_source(self, source):
        """Delete every row of one source file (a file that is read again
        replaces its old rows).  Returns the number of rows deleted."""
        with self.lock:
            cur = self.db.execute(
                "DELETE FROM logs WHERE source = ?", (source,)
            )
            self.db.commit()
            self.version += 1

            return cur.rowcount

    def query(self, sql, params=()):
        with self.lock:
            cur = self.db.execute(sql, params)
            return cur.description, cur.fetchall()

    def read_query(self, sql, params=()):
        """Like ``query`` but on the read-only connection (fast mode): does
        not wait for the writer lock and cannot change data.  Without fast
        mode it falls back to ``query``."""
        if self.read_db is None:
            return self.query(sql, params)

        with self.read_lock:
            return self._run_read(self.read_db, sql, params)

    def count_query(self, sql, params=()):
        """Like ``read_query`` but on its own read-only connection, so a
        slow count never delays a page.  Can be stopped with
        ``interrupt_count`` (the call then raises ``sqlite3.OperationalError``
        "interrupted")."""
        if self.count_db is None:
            return self.read_query(sql, params)

        with self.count_lock:
            return self._run_read(self.count_db, sql, params)

    def facet_query(self, sql, params=()):
        """Like ``read_query`` but on its own read-only connection (the level
        and file counts of the filter bar), so it never delays a page or a
        count and a count that is interrupted does not stop it."""
        if self.facet_db is None:
            return self.read_query(sql, params)

        with self.facet_lock:
            return self._run_read(self.facet_db, sql, params)

    def interrupt_count(self):
        """Stop a count that is running right now (no effect otherwise)."""
        conn = self.count_db

        if conn is not None:
            try:
                conn.interrupt()
            except sqlite3.Error:
                pass

    def checkpoint(self):
        """Fold the WAL file back into the database and cut it down
        (call after a big load).  Does nothing without fast mode; a busy
        database is not an error (the next checkpoint will do it)."""
        if not self.fast:
            return

        with self.lock:
            try:
                self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            except sqlite3.Error:
                pass

    def clear(self):
        with self.lock:
            self.db.execute("DELETE FROM logs")
            self.db.commit()
            self.version += 1

    def close(self):
        if self.count_db is not None:
            self.interrupt_count()

            with self.count_lock:
                self.count_db.close()

        if self.facet_db is not None:
            with self.facet_lock:
                self.facet_db.close()

        if self.read_db is not None:
            with self.read_lock:
                self.read_db.close()

        with self.lock:
            self.db.close()
