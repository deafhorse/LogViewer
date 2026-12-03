# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""LogSession: the attach point that wires core pieces and ingest together.

Wiring plus ``search()`` (filter -> grid rows).  The NiceGUI screens hold
one LogSession and pass their callbacks in through ``ingest_callbacks``
(``on_source_added``, ``on_status``, ``on_error``, ``on_loaded``,
``on_refresh``, ``on_sources_cleared``, ``schedule``, ``live_tail``).

Creating a session creates the application folders (``ensure_dirs``) inside
``app_dir`` and opens the database there; nothing outside ``app_dir`` is
touched.
"""

import os
import re
import sqlite3
import sys
from datetime import datetime
from dataclasses import dataclass, field
from pathlib import Path

from logview.core import paths
from logview.core.filter import (
    FIELDS,
    AppFilterEngine,
    FilterEngine,
    FilterParser,
    FilterSyntaxError,
)
from logview.core.parsers import ParserRegistry
from logview.core.queries import ROW_LIMIT
from logview.core.storage import Database
from logview.services.ingest import Ingest

FILTER_EXAMPLE = "level=ERROR AND source=*asterisk*"

_NAME_SPLIT = re.compile(r"[\\/]")


@dataclass
class SearchResult:
    """Outcome of ``LogSession.search``.

    rows   list of dicts: id, time, level, file (name only), source (full
           path), message - newest first; in records mode also line (line
           number in its file, or None) and extra (JSON text of the other
           fields of a JSON line, or None)
    error  None, or a plain-language message (then rows is empty)
    detail technical text for a debug log (e.g. the raw SQLite message); not
           meant for the user
    """

    rows: list = field(default_factory=list)
    error: str | None = None
    detail: str | None = None

    @property
    def ok(self):
        return self.error is None


@dataclass
class CountResult:
    """Outcome of ``LogSession.count``: number of rows matching a filter.

    total     number of rows (0 when there is an error or it was cancelled)
    error     None, or a plain-language message
    detail    technical text for a debug log
    cancelled True when the count was stopped on purpose (``interrupt_count``);
              that is not an error and has no message
    """

    total: int = 0
    error: str | None = None
    detail: str | None = None
    cancelled: bool = False

    @property
    def ok(self):
        return self.error is None and not self.cancelled


@dataclass
class PositionResult:
    """Outcome of ``LogSession.position_of_time``.

    index   0-based row position in the current filter and order (None on
            error); it can equal the number of rows when the time lies beyond
            the last row, so callers clamp it
    target  the full time that was looked for (``YYYY-MM-DD HH:MM:SS.mmm``)
    error   None, or a plain-language message
    detail  technical text for a debug log
    """

    index: int | None = None
    target: str | None = None
    error: str | None = None
    detail: str | None = None

    @property
    def ok(self):
        return self.error is None


_DATE_GLOB = "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*"
"""Fixed text (no user input) for rows whose time starts with a date."""

ORDERS = ("desc", "asc")
"""The two row orders: newest first (default) and oldest first."""

_JUMP_TIME = re.compile(
    r"^(?:([0-9]{4})-([0-9]{2})-([0-9]{2})(?:[ T]+([0-9]{1,2}):([0-9]{2})(?::([0-9]{2})(?:[.,]([0-9]{1,3}))?)?)?"
    r"|([0-9]{1,2}):([0-9]{2})(?::([0-9]{2})(?:[.,]([0-9]{1,3}))?)?)$",
    re.ASCII,
)

JUMP_TIME_HELP = (
    "Type a time like 10:30, 10:30:15 or 2026-12-02 10:30[:15]. "
    "With only a time, the date of the newest row is used."
)


def parse_jump_time(text):
    """Read what the user typed for "jump to time".

    Returns ``(date, first, last)``: ``date`` is ``YYYY-MM-DD`` or None (only
    a time was typed); ``first`` / ``last`` are ``HH:MM:SS.mmm`` - the
    start and the end of the typed precision ("10:30" = 10:30:00.000 to
    10:30:59.999).  Raises ``ValueError`` (with a plain message) when the text
    is not a valid time."""
    match = _JUMP_TIME.match(str(text or "").strip())

    if not match:
        raise ValueError("That is not a time I understand. " + JUMP_TIME_HELP)

    g = match.groups()

    if g[0] is not None:
        date = f"{g[0]}-{g[1]}-{g[2]}"
        hh, mm, ss, ms = g[3], g[4], g[5], g[6]
    else:
        date = None
        hh, mm, ss, ms = g[7], g[8], g[9], g[10]

    if hh is None:  # a date alone: the whole day
        hh, mm = "0", "00"
        last_hh, last_mm = "23", "59"
        whole_day = True
    else:
        last_hh, last_mm = hh, mm
        whole_day = False

    try:
        if date:
            datetime.strptime(date, "%Y-%m-%d")

        h, m = int(hh), int(mm)
        s_ = int(ss) if ss is not None else None

        if h > 23 or m > 59 or (s_ is not None and s_ > 59):
            raise ValueError
    except ValueError:
        raise ValueError(
            "That is not a real time or date. " + JUMP_TIME_HELP
        ) from None

    if ss is None:
        first = f"{h:02d}:{m:02d}:00.000"
        last = f"{int(last_hh):02d}:{int(last_mm):02d}:59.999"

        if whole_day:
            last = "23:59:59.999"
    elif ms is None:
        first = f"{h:02d}:{m:02d}:{s_:02d}.000"
        last = f"{h:02d}:{m:02d}:{s_:02d}.999"
    else:
        first = last = f"{h:02d}:{m:02d}:{s_:02d}.{ms.ljust(3, '0')}"

    return date, first, last


def explain_filter_error(exc):
    """Turn an exception from the filter parser into a plain-language text."""
    if isinstance(exc, FilterSyntaxError):
        return str(exc)  # the app's filter language already speaks plainly

    text = str(exc)
    example = f" Example: {FILTER_EXAMPLE}"

    if isinstance(exc, TypeError):
        return (
            "The filter could not be read: something is missing at the end "
            "(after AND/OR or an opening bracket)." + example
        )

    if text.startswith("Missing closing"):
        return (
            "The filter could not be read: a bracket '(' is never closed. "
            "Add the missing ')'." + example
        )

    if text.startswith("Missing value after"):
        return (
            "The filter could not be read: there is no value after "
            f"'{text[len('Missing value after '):]}'." + example
        )

    if text.startswith("Unknown filter field"):
        names = ", ".join(sorted(FIELDS))
        return (
            f"The filter could not be read: '{text.partition(': ')[2]}' is "
            f"not a known field. Known fields: {names}."
        )

    if text.startswith("Unexpected token"):
        return (
            "The filter could not be read: "
            f"'{text.rpartition(': ')[2]}' is in the wrong place. "
            "Join conditions with AND / OR and balance the brackets." + example
        )

    if text.startswith("Invalid filter near"):
        return (
            "The filter could not be read: it contains a character it cannot "
            f"use near '{text.partition(': ')[2]}'. Put values that contain "
            "special characters in quotes." + example
        )

    return "The filter could not be read. Check it and try again." + example


MAX_OFFSET = 2**62
MAX_LIMIT = 1_000_000
MAX_PAGE_SIZE = 5000
"""Largest page of the app (fast mode); the page size comes from the UI."""
LOCK_NAME = "logview.lock"


class AlreadyRunningError(Exception):
    """Another logview session holds the lock; nothing was changed."""


def _file_name(source, windows=None):
    """Name part of a stored path.  On Windows both '/' and the backslash
    separate folders; elsewhere only '/' does (a backslash can be part of a
    Linux file name)."""
    if windows is None:
        windows = sys.platform == "win32"

    source = str(source or "")

    if windows:
        return _NAME_SPLIT.split(source)[-1]

    return source.split("/")[-1]


def _doubled_operator(text):
    """True if the filter has AND/OR directly followed by AND/OR."""
    try:
        tokens = FilterParser.tokenize(text.strip())
    except Exception:
        return False

    words = [t.upper() for t in tokens]

    return any(
        a in ("AND", "OR") and b in ("AND", "OR")
        for a, b in zip(words, words[1:])
    )


class _InstanceLock:
    """Exclusive OS lock on a small file; held until ``release()``."""

    def __init__(self, path):
        self.path = path
        self.handle = open(path, "a+b")

        try:
            self.handle.seek(0, os.SEEK_END)

            if self.handle.tell() == 0:
                self.handle.write(b"x")
                self.handle.flush()

            self.handle.seek(0)

            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.handle.close()
            raise AlreadyRunningError(
                "logview is already running. Use its open browser tab, or "
                "close it and start again."
            ) from None

    def release(self):
        if self.handle is None:
            return

        try:
            self.handle.seek(0)

            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass

        self.handle.close()
        self.handle = None


class LogSession:
    """Everything one running app needs: database, parsers, filter, ingest.

    ``db_name`` picks the database file inside ``app_dir`` (default
    ``logp.db``, the file of the old Tk app); it must be a bare file name.
    The NiceGUI app uses ``LogSession.for_app()``, which takes its own
    ``logview.db`` and empties it at start (``fresh_db=True``).  Emptying is
    only allowed for ``logview.db``, and only after taking an exclusive lock
    (``logview.lock``) that is held until ``close()``; if another session
    holds it, ``AlreadyRunningError`` is raised and nothing is deleted.
    """

    def __init__(
        self,
        app_dir=None,
        *,
        db_name=None,
        fresh_db=False,
        fast=False,
        records=False,
        **ingest_callbacks,
    ):
        name = db_name or "logp.db"

        if (
            not isinstance(name, str)
            or Path(name).name != name
            or name in (".", "..")
        ):
            raise ValueError(
                f"The database name {name!r} must be a plain file name "
                "without folders."
            )

        if fresh_db and name != paths.LOGVIEW_DB_NAME:
            raise ValueError(
                "Emptying the database at start is only allowed for "
                f"{paths.LOGVIEW_DB_NAME}, not {name}."
            )

        self.app_dir = paths.ensure_dirs(app_dir)
        db_path = self.app_dir / name
        self._lock = None

        if fresh_db:
            self._lock = _InstanceLock(self.app_dir / LOCK_NAME)

        try:
            if fresh_db:
                _empty_database_file(db_path)

            self.db = Database(db_path, fast=fast, records=records)

            if fresh_db:
                self.db.clear()  # in case a leftover file could not be deleted

            self.parsers = ParserRegistry(paths.parser_dir(self.app_dir))
            # the app (records mode) gets the new filter language; the plain
            # session keeps logp.py's, which the reference tests compare with
            self.filters = AppFilterEngine() if records else FilterEngine()
            self.highlight_rules = []
            self.ingest = Ingest(
                self.db,
                self.parsers,
                records=records,
                **ingest_callbacks,
            )
        except BaseException:
            if self._lock:
                self._lock.release()
            raise

    @classmethod
    def for_app(cls, app_dir=None, **ingest_callbacks):
        """Session of the NiceGUI app: own ``logview.db``, emptied at start,
        fast storage (WAL, own read connection, paging up to 5000 rows) and
        records (line numbers, extra JSON fields, joined continuation lines)."""
        return cls(
            app_dir,
            db_name=paths.LOGVIEW_DB_NAME,
            fresh_db=True,
            fast=True,
            records=True,
            **ingest_callbacks,
        )

    def search(self, filter_text="", offset=0, limit=ROW_LIMIT, order="desc"):
        """Rows matching a filter, newest first (``order="desc"``, the
        default, same order and filter language as logp.py) or oldest first
        (``"asc"``).  An empty filter means all rows.

        Never raises: a bad filter, order or paging value gives ``error``
        text.  ``offset`` / ``limit`` are clamped to sane maximums.  Filter
        values are bound as SQL parameters; ``order`` is checked against a
        fixed list and only ever picks one of two fixed SQL texts.
        """
        if order not in ORDERS:
            return SearchResult(
                error="The row order is not valid. Use newest first or "
                "oldest first."
            )

        max_limit = MAX_PAGE_SIZE if self.db.fast else MAX_LIMIT

        try:
            offset = min(max(0, int(offset)), MAX_OFFSET)
            limit = min(max(0, int(limit)), max_limit)
        except (TypeError, ValueError, OverflowError):
            return SearchResult(
                error="The page position is not valid. Reload the list."
            )

        where, params, error, detail = self._compile(filter_text)

        if error:
            return SearchResult(error=error, detail=detail)

        columns = "id, timestamp, level, source, message"

        if self.db.records:
            columns += ", line, extra"

        sql = f"SELECT {columns} FROM logs"

        if where:
            sql += f" WHERE {where}"

        if order == "asc":
            sql += " ORDER BY timestamp ASC, id ASC LIMIT ? OFFSET ?"
        else:
            sql += " ORDER BY timestamp DESC, id DESC LIMIT ? OFFSET ?"

        try:
            _, found = self.db.read_query(sql, [*params, limit, offset])
        except (sqlite3.Error, OverflowError) as exc:
            return SearchResult(
                error="The database could not answer this search. Try a "
                "simpler filter.",
                detail=repr(exc),
            )

        records = self.db.records
        rows = []

        for row in found:
            item = {
                "id": row["id"],
                "time": row["timestamp"],
                "level": row["level"],
                "file": _file_name(row["source"]),
                "source": row["source"],
                "message": row["message"],
            }

            if records:
                item["line"] = row["line"]
                item["extra"] = row["extra"]

            rows.append(item)

        return SearchResult(rows=rows)

    def count(self, filter_text=""):
        """Number of rows matching a filter (same filter language and WHERE
        as ``search``).  Never raises: a bad filter gives ``error`` text."""
        where, params, error, detail = self._compile(filter_text)

        if error:
            return CountResult(error=error, detail=detail)

        sql = "SELECT COUNT(*) FROM logs"

        if where:
            sql += f" WHERE {where}"

        try:
            _, found = self.db.count_query(sql, params)
        except sqlite3.OperationalError as exc:
            if "interrupted" in str(exc).lower():
                return CountResult(cancelled=True, detail=repr(exc))

            return CountResult(
                error="The database could not count the rows. Try a "
                "simpler filter.",
                detail=repr(exc),
            )
        except (sqlite3.Error, OverflowError) as exc:
            return CountResult(
                error="The database could not count the rows. Try a "
                "simpler filter.",
                detail=repr(exc),
            )

        return CountResult(total=found[0][0])

    def position_of_time(self, filter_text="", time_text="", order="desc"):
        """Row position (0-based) where a time lies in the rows of a filter,
        in the given order, so the screen can scroll there.

        Newest first: the first row at or before the time (the position is
        the number of matching rows that are newer).  Oldest first: the first
        row at or after the time.  A time typed with less precision covers its
        whole span ("10:30" = the minute: newest first lands on the newest row
        of that minute, oldest first on the oldest).  With only a time (no
        date) the date of the newest matching row is used.

        Never raises; errors are plain-language ``error`` text.  The time is
        bound as an SQL parameter.
        """
        if order not in ORDERS:
            return PositionResult(
                error="The row order is not valid. Use newest first or "
                "oldest first."
            )

        try:
            date, first, last = parse_jump_time(time_text)
        except ValueError as exc:
            return PositionResult(error=str(exc))

        where, params, error, detail = self._compile(filter_text)

        if error:
            return PositionResult(error=error, detail=detail)

        base = " WHERE " + where if where else ""

        try:
            if date is None:
                glue = " AND " if where else " WHERE "
                _, found = self.db.read_query(
                    "SELECT MAX(timestamp) FROM logs" + base + glue
                    + "timestamp GLOB '" + _DATE_GLOB + "'",
                    params,
                )
                newest = found[0][0] if found else None

                if not newest:
                    return PositionResult(
                        error="There are no rows with a date to jump to. "
                        "Type the date too, e.g. 2026-12-02 10:30."
                    )

                date = str(newest)[:10]

            target = f"{date} {last if order == 'desc' else first}"
            glue = " AND " if where else " WHERE "

            if order == "desc":
                # newest first: rows without a time come last, not counted
                sql = "SELECT COUNT(*) FROM logs" + base + glue + "timestamp > ?"
            else:
                # oldest first: rows without a time come first, counted
                sql = (
                    "SELECT COUNT(*) FROM logs" + base + glue
                    + "(timestamp IS NULL OR timestamp < ?)"
                )

            _, found = self.db.read_query(sql, [*params, target])
        except sqlite3.OperationalError as exc:
            if "interrupted" in str(exc).lower():
                return PositionResult(
                    error="The jump was stopped. Try again.", detail=repr(exc)
                )

            return PositionResult(
                error="The database could not find that time. Try again.",
                detail=repr(exc),
            )
        except (sqlite3.Error, OverflowError) as exc:
            return PositionResult(
                error="The database could not find that time. Try again.",
                detail=repr(exc),
            )

        return PositionResult(index=int(found[0][0]), target=target)

    def position_of_row(self, filter_text="", order="desc", timestamp="", row_id=0):
        """Row position (0-based) of one known row in the rows of a filter,
        in the given order: the number of matching rows that come before it
        (same sort as ``search``: time, then id).  Used to keep the same row
        on screen when rows were added.  Never raises; ``error`` text
        otherwise.  Rows without a time cannot be located (error)."""
        if order not in ORDERS:
            return PositionResult(error="The row order is not valid.")

        try:
            row_id = int(row_id)
        except (TypeError, ValueError, OverflowError):
            return PositionResult(error="The row is not valid.")

        if not isinstance(timestamp, str) or not timestamp:
            return PositionResult(error="That row has no time to locate it by.")

        where, params, error, detail = self._compile(filter_text)

        if error:
            return PositionResult(error=error, detail=detail)

        glue = " AND (" if where else " WHERE ("
        base = " WHERE " + where if where else ""

        if order == "desc":
            cond = "timestamp > ? OR (timestamp = ? AND id > ?)"
        else:
            cond = "timestamp IS NULL OR timestamp < ? OR (timestamp = ? AND id < ?)"

        try:
            _, found = self.db.read_query(
                "SELECT COUNT(*) FROM logs" + base + glue + cond + ")",
                [*params, timestamp, timestamp, row_id],
            )
        except (sqlite3.Error, OverflowError) as exc:
            return PositionResult(
                error="The database could not find that row. Try again.",
                detail=repr(exc),
            )

        return PositionResult(index=int(found[0][0]), target=timestamp)

    def interrupt_count(self):
        """Stop a count that is running (its result is ``cancelled``)."""
        self.db.interrupt_count()

    def _compile(self, filter_text):
        """``(where, params, error, detail)``; error is None when the
        filter is fine."""
        if filter_text is None:
            filter_text = ""
        elif not isinstance(filter_text, str):
            filter_text = str(filter_text)

        try:
            where, params = self.filters.compile(filter_text)
        except (ValueError, TypeError) as exc:
            message = explain_filter_error(exc)

            if (
                str(exc).startswith("Unexpected token")
                and _doubled_operator(filter_text)
            ):
                message = (
                    "The filter could not be read: AND / OR cannot follow "
                    "each other; put a condition between them. "
                    f"Example: {FILTER_EXAMPLE}"
                )

            return None, None, message, repr(exc)
        except RecursionError:
            return None, None, (
                "The filter could not be read: too many conditions or "
                f"brackets. Simplify it. Example: {FILTER_EXAMPLE}"
            ), "RecursionError"
        except Exception as exc:
            return None, None, (
                "The filter could not be read. Check it and try again. "
                f"Example: {FILTER_EXAMPLE}"
            ), repr(exc)

        for value in params:
            if isinstance(value, str):
                try:
                    value.encode("utf-8")
                except UnicodeEncodeError:
                    return None, None, (
                        "The filter contains a character that cannot be "
                        "searched. Remove it."
                    ), "UnicodeEncodeError"

        return where, params, None, None

    def close(self):
        """Stop background jobs, wait for the loader to stop (up to
        ``CLOSE_TIMEOUT`` seconds), close the database, release the lock."""
        self.ingest.cancel()
        self.ingest.wait_idle()
        self.db.close()

        if self._lock:
            self._lock.release()
            self._lock = None


def _empty_database_file(db_path):
    """Delete a database file (and its journal files) so a fresh one is made.
    Only called while holding the instance lock.  The journal files go
    first; the main file is deleted only if all of them are gone (a stale
    ``-wal`` next to a new main file could be replayed into it).  Otherwise
    the main file stays and the caller empties the table instead."""
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)
        except OSError:
            return

    try:
        db_path.unlink(missing_ok=True)
    except OSError:
        pass
