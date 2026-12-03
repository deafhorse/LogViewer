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
from dataclasses import dataclass, field
from pathlib import Path

from logview.core import paths
from logview.core.filter import FIELDS, FilterEngine, FilterParser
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
           path), message - newest first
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


def explain_filter_error(exc):
    """Turn an exception from the filter parser into a plain-language text."""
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

            self.db = Database(db_path)

            if fresh_db:
                self.db.clear()  # in case a leftover file could not be deleted

            self.parsers = ParserRegistry(paths.parser_dir(self.app_dir))
            self.filters = FilterEngine()
            self.highlight_rules = []
            self.ingest = Ingest(
                self.db,
                self.parsers,
                **ingest_callbacks,
            )
        except BaseException:
            if self._lock:
                self._lock.release()
            raise

    @classmethod
    def for_app(cls, app_dir=None, **ingest_callbacks):
        """Session of the NiceGUI app: own ``logview.db``, emptied at start."""
        return cls(
            app_dir,
            db_name=paths.LOGVIEW_DB_NAME,
            fresh_db=True,
            **ingest_callbacks,
        )

    def search(self, filter_text="", offset=0, limit=ROW_LIMIT):
        """Rows matching a filter, newest first (same order and filter
        language as logp.py).  An empty filter means all rows.

        Never raises: a bad filter or paging value gives ``error`` text.
        ``offset`` / ``limit`` are clamped to sane maximums.  Filter values
        are bound as SQL parameters.
        """
        try:
            offset = min(max(0, int(offset)), MAX_OFFSET)
            limit = min(max(0, int(limit)), MAX_LIMIT)
        except (TypeError, ValueError, OverflowError):
            return SearchResult(
                error="The page position is not valid. Reload the list."
            )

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

            return SearchResult(error=message, detail=repr(exc))
        except RecursionError:
            return SearchResult(
                error="The filter could not be read: too many conditions or "
                f"brackets. Simplify it. Example: {FILTER_EXAMPLE}",
                detail="RecursionError",
            )
        except Exception as exc:
            return SearchResult(
                error="The filter could not be read. Check it and try again. "
                f"Example: {FILTER_EXAMPLE}",
                detail=repr(exc),
            )

        sql = "SELECT id, timestamp, level, source, message FROM logs"

        if where:
            sql += f" WHERE {where}"

        sql += " ORDER BY timestamp DESC, id DESC LIMIT ? OFFSET ?"

        try:
            _, found = self.db.query(sql, [*params, limit, offset])
        except (sqlite3.Error, OverflowError) as exc:
            return SearchResult(
                error="The database could not answer this search. Try a "
                "simpler filter.",
                detail=repr(exc),
            )

        return SearchResult(
            rows=[
                {
                    "id": row["id"],
                    "time": row["timestamp"],
                    "level": row["level"],
                    "file": _file_name(row["source"]),
                    "source": row["source"],
                    "message": row["message"],
                }
                for row in found
            ]
        )

    def close(self):
        """Stop background jobs, close the database, release the lock."""
        self.ingest.cancel()
        self.db.close()

        if self._lock:
            self._lock.release()
            self._lock = None


def _empty_database_file(db_path):
    """Delete a database file (and its journal files) so a fresh one is made.
    Only called while holding the instance lock.  A file that cannot be
    deleted is left; the caller then empties the table instead."""
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)
        except OSError:
            pass
