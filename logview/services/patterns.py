# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Pattern scans and baseline comparisons for the Patterns inspector tab.

The service reads the Log Store through its own short-lived read-only
connection, exactly like ``services/timeline.py``: it never waits for the
loader's writes and never changes anything.  Rows are streamed in fixed chunks
so a whole 250,000-row scan never becomes a list in memory, and a running scan
can be stopped with :meth:`PatternsService.cancel`.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from dataclasses import dataclass, field

from logview.core.filter.textmatch import register_functions
from logview.core.patterns import (
    DEFAULT_SCAN_LIMIT,
    PatternAggregator,
    PatternDiff,
    PatternGroup,
    compare_patterns,
)
from logview.core.storage import read_only_uri

CHUNK_ROWS = 2_000
"""Rows read from SQLite in one ``fetchmany`` call."""

_FULL_SPLIT = re.compile(
    r"^(\d{4}-\d{2}-\d{2})"
    r"(?:[ T](\d{1,2}):(\d{2})(?::(\d{2})(?:\.(\d{1,6}))?)?)?$"
)
_TIME_ONLY = re.compile(
    r"^(\d{1,2}):(\d{2})(?::(\d{2})(?:\.(\d{1,6}))?)?$"
)
_SPLIT_HELP = (
    "Type the split time as 10:30 (the newest row's date is used) or as a "
    "full time such as 2026-12-02 10:30."
)


class _ScanCancelled(Exception):
    """Internal: the running scan was stopped on purpose."""


@dataclass
class PatternsResult:
    """What one pattern scan found."""

    groups: list[PatternGroup] = field(default_factory=list)
    scanned_rows: int = 0
    total_matching: int | None = None
    capped: bool = False
    overflow_count: int = 0
    error: str | None = None
    cancelled: bool = False

    @property
    def ok(self):
        return self.error is None and not self.cancelled


def _clean_limit(scan_limit):
    """``None`` = all rows, a positive int, or the default for bad input."""
    if scan_limit is None:
        return None

    try:
        value = int(scan_limit)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_SCAN_LIMIT

    return value if value > 0 else DEFAULT_SCAN_LIMIT


def _combine(where, params, condition, condition_params):
    """Join the grid filter with one extra condition (both may be empty)."""
    if where:
        return (
            f"({where}) AND ({condition})",
            [*params, *condition_params],
        )

    return condition, list(condition_params)


class PatternsService:
    """Streams the current filter into templates and compares two windows."""

    def __init__(self, session):
        self.session = session
        self._lock = threading.Lock()
        self._query_lock = threading.Lock()
        self._conn = None
        self._cancelled = False

    # ---- stopping a running read -----------------------------------------

    def cancel(self):
        """Stop the scan that is running now, if any (safe at any time)."""
        with self._lock:
            self._cancelled = True
            conn = self._conn

        if conn is not None:
            try:
                conn.interrupt()
            except sqlite3.Error:
                pass

    # ---- the read-only connection ----------------------------------------

    def _database_path(self):
        """The file behind the session's database, or None."""
        path = getattr(self.session.db, "path", None)

        if path:
            return str(path)

        try:
            row = self.session.db.db.execute("PRAGMA database_list").fetchone()
        except (sqlite3.Error, AttributeError):
            return None

        return str(row[2]) if row and row[2] else None

    def _open(self):
        """A new short-lived read-only connection (query_only, no ATTACH)."""
        path = self._database_path()

        if not path:
            raise sqlite3.OperationalError("the database path is not known")

        try:
            conn = sqlite3.connect(
                read_only_uri(path),
                uri=True,
                check_same_thread=False,
                isolation_level=None,
            )
        except sqlite3.Error:
            # An old SQLite or an odd path: a plain connection with
            # query_only below still cannot write.
            conn = sqlite3.connect(
                path, check_same_thread=False, isolation_level=None
            )

        conn.row_factory = sqlite3.Row
        register_functions(conn)
        conn.execute("PRAGMA query_only = ON")

        try:
            conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        except (AttributeError, sqlite3.Error):
            pass

        return conn

    # ---- compiling the filter like the grid ------------------------------

    def _compile(self, filter_text):
        """``(where, params, error, detail)`` exactly as the grid gets it."""
        compile_filter = getattr(self.session, "_compile", None)

        if callable(compile_filter):
            return compile_filter(filter_text)

        text = "" if filter_text is None else str(filter_text)

        try:
            try:
                hint = self.session.db.fts_hint()
            except Exception:
                hint = None

            try:
                where, params = self.session.filters.compile(text, fts=hint)
            except TypeError:
                where, params = self.session.filters.compile(text)
        except (ValueError, TypeError) as exc:
            return None, [], str(exc), repr(exc)

        return where, params, None, None

    # ---- streaming -------------------------------------------------------

    def _check_cancelled(self):
        with self._lock:
            if self._cancelled:
                raise _ScanCancelled()

    def _scan(self, conn, where, params, scan_limit):
        """``(aggregator, scanned, capped)`` from one ordered streaming read."""
        sql = "SELECT id, timestamp, level, message FROM logs"

        if where:
            sql += f" WHERE {where}"

        sql += " ORDER BY timestamp DESC, id DESC"

        aggregator = PatternAggregator()
        cursor = conn.execute(sql, params)
        scanned = 0
        capped = False

        while True:
            self._check_cancelled()

            if scan_limit is None:
                want = CHUNK_ROWS
            else:
                want = min(CHUNK_ROWS, scan_limit - scanned)

                if want <= 0:
                    capped = cursor.fetchone() is not None
                    break

            rows = cursor.fetchmany(want)

            if not rows:
                break

            for row in rows:
                aggregator.add(row[0], row[1], row[2], row[3])

            scanned += len(rows)

            if scan_limit is not None and scanned >= scan_limit:
                capped = cursor.fetchone() is not None
                break

        return aggregator, scanned, capped

    # ---- one window ------------------------------------------------------

    def analyze(self, filter_text="", scan_limit=DEFAULT_SCAN_LIMIT):
        """Scan the rows of ``filter_text`` into templates; never raises."""
        with self._query_lock:
            with self._lock:
                self._cancelled = False

            where, params, error, _detail = self._compile(filter_text)

            if error:
                return PatternsResult(error=error)

            limit = _clean_limit(scan_limit)
            conn = None

            try:
                conn = self._open()

                with self._lock:
                    self._conn = conn

                    if self._cancelled:
                        return PatternsResult(cancelled=True)

                aggregator, scanned, capped = self._scan(
                    conn, where, params, limit
                )

                return PatternsResult(
                    groups=aggregator.groups(),
                    scanned_rows=scanned,
                    total_matching=None if capped else scanned,
                    capped=capped,
                    overflow_count=aggregator.overflow_count,
                )
            except _ScanCancelled:
                return PatternsResult(cancelled=True)
            except sqlite3.OperationalError as exc:
                if "interrupt" in str(exc).lower():
                    return PatternsResult(cancelled=True)

                return PatternsResult(
                    error="The patterns could not be read. Try again."
                )
            except (sqlite3.Error, OverflowError):
                return PatternsResult(
                    error="The patterns could not be read. Try again."
                )
            finally:
                if conn is not None:
                    with self._lock:
                        if self._conn is conn:
                            self._conn = None

                    try:
                        conn.close()
                    except sqlite3.Error:
                        pass

    # ---- before / after comparison ---------------------------------------

    def _normalize_split(self, split_time):
        """``(canonical timestamp, None)`` or ``(None, plain error)``."""
        text = "" if split_time is None else str(split_time).strip()

        if not text:
            return None, "Type the time where the incident starts. " + _SPLIT_HELP

        full = _FULL_SPLIT.fullmatch(text.replace("T", " "))

        if full:
            date, hour, minute, second, fraction = full.groups()
            hour = int(hour or 0)
            minute = int(minute or 0)
            second = int(second or 0)
        else:
            time_only = _TIME_ONLY.fullmatch(text)

            if not time_only:
                return None, "The split time is not a time. " + _SPLIT_HELP

            newest = self.session.newest_time()

            if not newest:
                return None, (
                    "There are no dated rows yet, so a time without a date "
                    "cannot be placed. Type a full time such as 2026-12-02 10:30."
                )

            date = str(newest)[:10]
            hour, minute, second, fraction = time_only.groups()
            hour = int(hour)
            minute = int(minute)
            second = int(second or 0)

        if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
            return None, "The split time is not a real time. " + _SPLIT_HELP

        milliseconds = int((fraction or "0")[:3].ljust(3, "0"))

        return (
            f"{date} {hour:02d}:{minute:02d}:{second:02d}.{milliseconds:03d}",
            None,
        )

    def compare_windows(
        self,
        filter_text="",
        split_time="",
        source_a="",
        source_b="",
        scan_limit=DEFAULT_SCAN_LIMIT,
    ):
        """Compare a baseline window with the incident window.

        Mode 1 (``split_time``): rows before the split vs rows at / after it.
        Mode 2 (``source_a`` + ``source_b``): File A vs File B.  Returns
        ``(PatternDiff, None)`` or ``(None, plain error)``; never raises.
        """
        with self._query_lock:
            with self._lock:
                self._cancelled = False

            where, params, error, _detail = self._compile(filter_text)

            if error:
                return None, error

            split_time = "" if split_time is None else str(split_time).strip()
            source_a = "" if source_a is None else str(source_a).strip()
            source_b = "" if source_b is None else str(source_b).strip()
            limit = _clean_limit(scan_limit)

            if split_time:
                split, problem = self._normalize_split(split_time)

                if problem:
                    return None, problem

                baseline_condition = (
                    "timestamp IS NOT NULL AND timestamp != '' AND timestamp < ?"
                )
                target_condition = (
                    "timestamp IS NOT NULL AND timestamp != '' AND timestamp >= ?"
                )
                baseline_params = [split]
                target_params = [split]
            elif source_a and source_b:
                baseline_condition = "source = ?"
                target_condition = "source = ?"
                baseline_params = [source_a]
                target_params = [source_b]
            else:
                return None, (
                    "Choose a before time, or File A and File B, then compare."
                )

            baseline_where, baseline_values = _combine(
                where, params, baseline_condition, baseline_params
            )
            target_where, target_values = _combine(
                where, params, target_condition, target_params
            )
            conn = None

            try:
                conn = self._open()

                with self._lock:
                    self._conn = conn

                    if self._cancelled:
                        return None, "The comparison was cancelled."

                baseline, baseline_total, _baseline_capped = self._scan(
                    conn, baseline_where, baseline_values, limit
                )
                target, target_total, _target_capped = self._scan(
                    conn, target_where, target_values, limit
                )

                return (
                    compare_patterns(
                        baseline.groups(top_n=None),
                        target.groups(top_n=None),
                        baseline_total,
                        target_total,
                    ),
                    None,
                )
            except _ScanCancelled:
                return None, "The comparison was cancelled."
            except sqlite3.OperationalError as exc:
                if "interrupt" in str(exc).lower():
                    return None, "The comparison was cancelled."

                return None, "The comparison could not be read. Try again."
            except (sqlite3.Error, OverflowError):
                return None, "The comparison could not be read. Try again."
            finally:
                if conn is not None:
                    with self._lock:
                        if self._conn is conn:
                            self._conn = None

                    try:
                        conn.close()
                    except sqlite3.Error:
                        pass


__all__ = ["PatternsResult", "PatternsService"]
