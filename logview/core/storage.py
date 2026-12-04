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

from logview.core.filter import fts as fts_mod
from logview.core.filter.textmatch import register_functions
from logview.core.time_offset import shift_canonical_timestamp

log = logging.getLogger(__name__)

FTS_COLUMNS = ", ".join(fts_mod.INDEXED_COLUMNS)

FTS_CREATE_SQL = (
    f"CREATE VIRTUAL TABLE {fts_mod.TABLE} USING fts5({FTS_COLUMNS}, "
    "content='logs', content_rowid='id', tokenize='trigram', detail=none)"
)
"""The full-text table: external content (the text is not stored twice), trigram
tokens (substring search, case-insensitive), no positions (about a third of the
size; the queries are an AND of 3-character terms, see ``filter.fts``)."""

FTS_CHUNK = 50_000
"""Rows indexed per step: one short write transaction each, so searches and
the loader are never held up for long."""

FTS_MAX_UNINDEXED = 50_000
"""The index is used only while at most this many ids are not indexed yet
(they all count as candidates); a bigger gap scans as before."""

FTS_SHOW_MIN = 50_000
"""Progress is reported only for a build of at least this many rows."""

_FTS_SUPPORTED = None


def fts_supported():
    """True if this SQLite has FTS5 with the trigram tokenizer (3.34 or newer
    and compiled in).  Checked once.  Without it the app works as before,
    only slower on big files."""
    global _FTS_SUPPORTED

    if _FTS_SUPPORTED is None:
        try:
            probe = sqlite3.connect(":memory:")

            try:
                probe.execute(
                    "CREATE VIRTUAL TABLE t USING fts5(a, tokenize='trigram', "
                    "detail=none)"
                )
                probe.execute("INSERT INTO t(rowid, a) VALUES (1, 'abcd')")
                _FTS_SUPPORTED = (
                    probe.execute(
                        "SELECT rowid FROM t WHERE t MATCH '\"bcd\"'"
                    ).fetchall()
                    == [(1,)]
                )
            finally:
                probe.close()
        except sqlite3.Error:
            _FTS_SUPPORTED = False

    return _FTS_SUPPORTED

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


FAST_PAGE_SIZE = 16384
"""Fast mode: 16 KB pages on fresh databases avoid overflow pages for multi-KB
log lines and shrink B-tree depth on large files (ignored on existing DBs)."""

FAST_CACHE_SIZE_KB = 65536
"""Fast mode: 64 MB page cache on the writer connection to avoid index cache
thrashing during bulk loads."""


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

INSERT_RECORDS_RAW_SQL = """
    INSERT INTO logs
        (timestamp, level, source, message, line, extra, raw_timestamp)
    VALUES (?, ?, ?, ?, ?, ?, ?)
"""
"""Records mode with a clock offset: the stored ``timestamp`` is shifted and
``raw_timestamp`` keeps the file's own time.  A 6-value row is padded with
NULL, so callers that know nothing about offsets keep using
``INSERT_RECORDS_SQL``."""

RECORD_COLUMNS = (
    ("line", "INTEGER"),
    ("extra", "TEXT"),
    ("raw_timestamp", "TEXT"),
)
"""Records-mode columns added to an existing database by ``ALTER TABLE``."""

_SURROGATES = re.compile("[\ud800-\udfff]")
_INT64 = 2 ** 63


class _OffsetCancelled(Exception):
    """Internal: ``set_source_offset`` was stopped; its transaction rolls
    back, so readers never see a half-shifted source."""


def sanitize_text(text):
    """``text`` that SQLite can store as UTF-8: a lone surrogate (it can
    come from a JSON "\\ud800" escape) becomes the replacement character."""
    if text.isascii():
        return text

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


def sanitize_raw_row(row):
    """Like ``sanitize_row(..., records=True)`` but with the seventh value
    ``raw_timestamp`` (the file's own time, kept while an offset is active).
    Used only on the 7-column insert path; a bad row still becomes a plain
    text row, with no raw time."""
    try:
        raw = row[6]
    except (TypeError, IndexError, KeyError):
        raw = None

    return sanitize_row(row, True) + (
        None if raw is None else sanitize_value(raw),
    )


def _shift_ts_sql(ts, offset_ms):
    """SQLite function ``logview_shift_ts(ts, offset_ms)``: the same pure
    shift as ``time_offset.shift_canonical_timestamp``; a problem leaves the
    timestamp exactly as it was (it is called inside one big UPDATE)."""
    try:
        return shift_canonical_timestamp(ts, offset_ms or 0)
    except Exception:
        return ts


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
        self.use_fts = True
        """Switch: False = never build or use the full-text index (the
        results are the same, only slower; tests run both ways)."""
        self.fts_capable = self.fast and self.records and fts_supported()
        self.fts_upto = 0
        """Every row with an id up to this one is in the full-text index.
        Only raised after the chunk is committed, only lowered by ``clear``."""
        self._fts_created = False
        self._fts_job = None  # (first id, last id) of the build in progress
        self._fts_known = {}  # (query, version) -> few enough candidates?

        self.db = sqlite3.connect(
            path,
            check_same_thread=False,
        )

        self.db.row_factory = sqlite3.Row
        register_functions(self.db)
        # Deterministic so SQLite may call it once per distinct input while a
        # big source is shifted; it is pure wall-clock arithmetic.
        self.db.create_function(
            "logview_shift_ts", 2, _shift_ts_sql, deterministic=True
        )

        if self.fast:
            # 16 KB pages on a fresh DB (safe no-op on an existing DB)
            self.db.execute(f"PRAGMA page_size={FAST_PAGE_SIZE}")
            mode = self.db.execute("PRAGMA journal_mode=WAL").fetchone()

            if not mode or str(mode[0]).lower() != "wal":
                log.warning(
                    "SQLite did not switch to WAL (journal mode %s); "
                    "searches may wait for the loader.",
                    mode[0] if mode else "?",
                )

            page_size_row = self.db.execute("PRAGMA page_size").fetchone()
            page_size = page_size_row[0] if page_size_row and page_size_row[0] else 4096
            checkpoint_pages = max(1000, WAL_SIZE_LIMIT // page_size)

            self.db.execute("PRAGMA synchronous=NORMAL")
            self.db.execute(f"PRAGMA cache_size=-{FAST_CACHE_SIZE_KB}")
            self.db.execute("PRAGMA temp_store=MEMORY")
            self.db.execute(f"PRAGMA journal_size_limit={WAL_SIZE_LIMIT}")
            # fewer, bigger checkpoints: a big load wrote every page twice as
            # often with SQLite's default (every 1000 pages = 4 MB)
            self.db.execute(f"PRAGMA wal_autocheckpoint={checkpoint_pages}")

        try:
            self.create_schema()

            if self.fts_capable:
                try:  # an index left by an earlier run is not trusted
                    self.db.execute(f"DROP TABLE IF EXISTS {fts_mod.TABLE}")
                    self.db.commit()
                except sqlite3.Error:
                    self.fts_capable = False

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
                -- The full-text index (fts_upto / the "id > ?" branch) relies on
                -- AUTOINCREMENT never reusing the ids of deleted rows.
                -- Do not remove AUTOINCREMENT.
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

    @staticmethod
    def _has_raw_rows(rows):
        """True when any row carries the seventh value ``raw_timestamp``."""
        for row in rows:
            try:
                if len(row) == 7:
                    return True
            except TypeError:
                continue

        return False

    @staticmethod
    def _pad_raw_row(row):
        """A 6-value records row gets its NULL ``raw_timestamp``; anything
        else is left for the repair path to handle."""
        try:
            if len(row) == 6:
                return tuple(row) + (None,)
        except TypeError:
            pass

        return row

    def insert(self, rows):
        """Store rows.  One row that SQLite cannot store never loses the
        others: the batch is tried in one go (the fast path); if that fails,
        it is rolled back and stored row by row, and a row that still cannot
        be stored is kept as a sanitized plain-text row (see ``sanitize_row``).

        In records mode a 7-tuple ``(timestamp, level, source, message, line,
        extra, raw_timestamp)`` is accepted next to the usual 6-tuple (a
        6-tuple stores NULL there, meaning "same as ``timestamp``").

        Returns the number of rows that had to be repaired this way (0 for a
        normal batch)."""
        if not rows:
            return 0

        if type(rows) is not list:
            rows = list(rows)  # an iterator would be half used by a failed try

            if not rows:
                return 0

        sql = self._insert_sql
        raw = self.records and self._has_raw_rows(rows)

        if raw:
            rows = [self._pad_raw_row(row) for row in rows]
            sql = INSERT_RECORDS_RAW_SQL

        with self.lock:
            try:
                self.db.executemany(sql, rows)
                self.db.commit()
                self.version += 1
                return 0
            except Exception:
                try:
                    self.db.rollback()
                except sqlite3.Error:
                    pass

            return self._insert_one_by_one(rows, sql, raw)

    def _insert_one_by_one(self, rows, sql=None, raw=False):
        repaired = 0
        sql = self._insert_sql if sql is None else sql

        try:
            for row in rows:
                try:
                    self.db.execute(sql, row)
                except Exception:
                    repaired += 1
                    self.db.execute(
                        sql,
                        sanitize_raw_row(row) if raw else sanitize_row(
                            row, self.records
                        ),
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
            self._fts_forget_source(source)
            cur = self.db.execute(
                "DELETE FROM logs WHERE source = ?", (source,)
            )
            self.db.commit()
            self.version += 1

            if self.fts_upto > 0:
                # ids above the newest row left are gone from the index too;
                # a table that reuses ids must index them again
                left = self.db.execute("SELECT MAX(id) FROM logs").fetchone()[0]
                self.fts_upto = min(self.fts_upto, left or 0)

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

            if self._fts_created and self.fts_capable:
                self._fts_drop_entries()
            else:
                self.fts_upto = 0

            self.db.commit()
            self.version += 1

    # ---- per-file clock offset (S10) ------------------------------------

    def set_source_offset(
        self,
        source,
        offset_ms,
        cancel_event=None,
        on_progress=None,
        fts_threshold=100_000,
    ):
        """Shift (or revert) every stored row of one source by ``offset_ms``.

        The file's own time is kept in ``raw_timestamp`` while a shift is
        active, so applying another offset always starts from the original
        time and an offset of 0 restores it exactly.  The whole source is
        changed in one WAL transaction: a cancel or an error rolls everything
        back and readers never see a half-shifted file.

        With a built full-text index (``logs_fts``, external content, no
        update triggers) a small source (``<= fts_threshold`` rows) keeps the
        index in step chunk by chunk.  A larger source drops the index once
        and returns ``needs_fts_rebuild=True`` so the caller can start a
        background build; searches stay correct meanwhile (rows above
        ``fts_upto`` are always candidates).

        Returns ``{"updated": count, "needs_fts_rebuild": bool,
        "cancelled": bool}``.  ``on_progress(done, total)`` is called after
        each chunk.
        """
        source = "" if source is None else str(source)

        try:
            offset_ms = int(offset_ms or 0)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(
                "The clock offset must be a whole number of milliseconds."
            ) from None

        try:
            fts_threshold = max(0, int(fts_threshold))
        except (TypeError, ValueError, OverflowError):
            fts_threshold = 100_000

        result = {
            "updated": 0,
            "needs_fts_rebuild": False,
            "cancelled": False,
        }
        chunk = FTS_CHUNK

        with self.lock:
            try:
                total = self.db.execute(
                    "SELECT COUNT(*) FROM logs WHERE source = ?", (source,)
                ).fetchone()[0] or 0
            except sqlite3.Error:
                total = 0

            if total <= 0:
                return result

            fts_active = bool(
                self._fts_created and self.fts_capable and self.fts_upto > 0
            )
            fts_large = fts_active and total > fts_threshold
            old_upto = self.fts_upto
            old_job = self._fts_job
            table = fts_mod.TABLE

            if fts_large:
                self._fts_drop_entries()

            done = 0
            last_id = 0

            try:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise _OffsetCancelled()

                    found = self.db.execute(
                        "SELECT id FROM logs WHERE id > ? AND source = ? "
                        "ORDER BY id LIMIT ?",
                        (last_id, source, chunk),
                    ).fetchall()

                    if not found:
                        break

                    low = found[0][0]
                    high = found[-1][0]
                    last_id = high

                    if fts_active and not fts_large:
                        # Delete the chunk's indexed rows first: an external
                        # content index needs their old text for that.
                        self.db.execute(
                            f"INSERT INTO {table}({table}, rowid, {FTS_COLUMNS}) "
                            f"SELECT 'delete', id, {FTS_COLUMNS} FROM logs "
                            "WHERE id >= ? AND id <= ? AND source = ? AND id <= ?",
                            (low, high, source, old_upto),
                        )

                    if offset_ms:
                        self.db.execute(
                            "UPDATE logs SET "
                            "raw_timestamp = COALESCE(raw_timestamp, timestamp), "
                            "timestamp = logview_shift_ts("
                            "COALESCE(raw_timestamp, timestamp), ?) "
                            "WHERE id >= ? AND id <= ? AND source = ?",
                            (offset_ms, low, high, source),
                        )
                    else:
                        self.db.execute(
                            "UPDATE logs SET "
                            "timestamp = COALESCE(raw_timestamp, timestamp), "
                            "raw_timestamp = NULL "
                            "WHERE id >= ? AND id <= ? AND source = ?",
                            (low, high, source),
                        )

                    if fts_active and not fts_large:
                        self.db.execute(
                            f"INSERT INTO {table}(rowid, {FTS_COLUMNS}) "
                            f"SELECT id, {FTS_COLUMNS} FROM logs "
                            "WHERE id >= ? AND id <= ? AND source = ? AND id <= ?",
                            (low, high, source, old_upto),
                        )

                    done += len(found)

                    if on_progress is not None:
                        try:
                            on_progress(done, total)
                        except Exception:
                            pass  # progress is a convenience only

                self.db.commit()
                self.version += 1
                result["updated"] = done
                result["needs_fts_rebuild"] = bool(fts_large and self.fts_capable)
            except _OffsetCancelled:
                self.db.rollback()
                self.fts_upto = old_upto
                self._fts_job = old_job
                result["updated"] = 0
                result["needs_fts_rebuild"] = False
                result["cancelled"] = True
            except BaseException:
                self.db.rollback()
                self.fts_upto = old_upto
                self._fts_job = old_job
                raise

        return result

    # ---- full-text index (step 3.8) ------------------------------------
    #
    # A pre-filter only (see ``core.filter.fts``): the exact filter still
    # decides, so a missing, half-built or switched-off index changes the
    # speed and never the rows.  Built in steps by the loader's helper thread
    # (``fts_build_step``), after a load; ids above ``fts_upto`` are always
    # candidates.

    def fts_active(self):
        """True if an index may be built and used right now."""
        return self.fts_capable and self.use_fts

    def fts_pending(self):
        """True if rows are waiting to be indexed."""
        if not self.fts_active():
            return False

        try:
            with self.lock:
                row = self.db.execute("SELECT MAX(id) FROM logs").fetchone()
        except sqlite3.Error:
            return False

        return bool(row and row[0] and row[0] > self.fts_upto)

    def _fts_fail(self, exc, rollback=False):
        """The index went wrong: stop using it for good (call with the lock
        held).  The searches go on without it."""
        log.warning("The full-text index is switched off: %s", exc)
        self.fts_capable = False
        self._fts_job = None

        if rollback:
            try:
                self.db.rollback()
            except sqlite3.Error:
                pass

    def _fts_drop_entries(self):
        """Empty the index (call with the lock held, inside a transaction)."""
        try:
            self.db.execute(
                f"INSERT INTO {fts_mod.TABLE}({fts_mod.TABLE}) "
                "VALUES ('delete-all')"
            )
        except sqlite3.Error as exc:
            self._fts_fail(exc)

        self.fts_upto = 0
        self._fts_job = None

    def _fts_forget_source(self, source):
        """Take the indexed rows of one source out of the index, before they
        are deleted (an external-content index needs the old text for it).
        Call with the lock held."""
        if not (self._fts_created and self.fts_capable) or self.fts_upto <= 0:
            return

        table = fts_mod.TABLE

        try:
            self.db.execute(
                f"INSERT INTO {table}({table}, rowid, {FTS_COLUMNS}) "
                f"SELECT 'delete', id, {FTS_COLUMNS} FROM logs "
                "WHERE source = ? AND id <= ?",
                (source, self.fts_upto),
            )
        except sqlite3.Error as exc:
            self._fts_fail(exc)

    def fts_build_step(self, chunk=FTS_CHUNK):
        """Index the next ``chunk`` rows.  Returns True while rows are left
        (call again), False when the index is complete (or not wanted).  One
        short transaction under the write lock; never raises."""
        if not self.fts_active():
            return False

        try:
            with self.lock:
                if not self.fts_active():
                    return False

                if not self._fts_created:
                    self.db.execute(FTS_CREATE_SQL)
                    self.db.commit()
                    self._fts_created = True
                    self.fts_upto = 0

                low = self.fts_upto
                last = self.db.execute("SELECT MAX(id) FROM logs").fetchone()[0]

                if last is None or last <= low:
                    self._fts_job = None
                    return False

                if self._fts_job is None:
                    self._fts_job = (low, last)
                else:
                    self._fts_job = (self._fts_job[0], max(self._fts_job[1], last))

                high = self.db.execute(
                    "SELECT MAX(id) FROM (SELECT id FROM logs WHERE id > ? "
                    "ORDER BY id LIMIT ?)",
                    (low, int(chunk)),
                ).fetchone()[0]
                table = fts_mod.TABLE
                self.db.execute(
                    f"INSERT INTO {table}(rowid, {FTS_COLUMNS}) "
                    f"SELECT id, {FTS_COLUMNS} FROM logs "
                    "WHERE id > ? AND id <= ?",
                    (low, high),
                )
                self.db.commit()
                self.fts_upto = high  # only after the commit
                more = high < last

                if not more:
                    self._fts_job = None

                return more
        except sqlite3.Error as exc:
            with self.lock:
                self._fts_fail(exc, rollback=True)

            return False

    def fts_build_all(self, chunk=FTS_CHUNK):
        """Index everything now (the caller waits); for tests and tools."""
        while self.fts_build_step(chunk):
            pass

    def fts_progress(self):
        """Percent (0-99) of a build that is running over a big stretch of
        rows, else None (nothing to show)."""
        job = self._fts_job

        if job is None or job[1] - job[0] < FTS_SHOW_MIN:
            return None

        low, high = job

        return max(0, min(99, int((self.fts_upto - low) * 100 / (high - low))))

    def _fts_selective(self, query):
        """Does the index name few enough rows for this query?  Asked once
        per query and state of the data."""
        key = (query, self.version)
        known = self._fts_known.get(key)

        if known is None:
            limit = fts_mod.MAX_CANDIDATES
            table = fts_mod.TABLE

            try:
                _, found = self.read_query(
                    f"SELECT COUNT(*) FROM (SELECT 1 FROM {table} "
                    f"WHERE {table} MATCH ? LIMIT ?)",
                    (query, limit + 1),
                )
                known = found[0][0] <= limit
            except sqlite3.Error:
                known = False

            if len(self._fts_known) > 64:
                self._fts_known.clear()

            self._fts_known[key] = known

        return known

    def fts_hint(self):
        """An ``FtsHint`` for the filter compiler, or None when the index is
        not there, not wanted, or too far behind to help."""
        if not (self.fts_active() and self._fts_created):
            return None

        upto = self.fts_upto

        try:
            _, found = self.read_query("SELECT MAX(id) FROM logs")
        except sqlite3.Error:
            return None

        last = found[0][0] or 0

        if last - upto > FTS_MAX_UNINDEXED:
            return None

        return fts_mod.FtsHint(upto, self._fts_selective)

    def close(self):
        # First step: a late index step must not log a false "index switched
        # off" warning after close.
        self.use_fts = False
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
