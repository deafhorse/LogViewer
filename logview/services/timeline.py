# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Timeline data: rows matching the grid filter, counted into time buckets.

This service is deliberately separate from ``services/session.py``: it only
reads the Log Store through its own short-lived read-only connection, so it
never waits for the loader's writes and never changes anything.  A running
query can be stopped with ``cancel()`` (the page calls that before starting a
new one, e.g. while the user drags another filter).

The filter is compiled by the session itself (``session._compile``), so the
rows counted here are exactly the rows the grid shows - including the
full-text-index pre-filter.
"""

import sqlite3
import threading
from dataclasses import dataclass, field

from logview.core import levels
from logview.core.chartdata import (
    bucket_sql_expr,
    choose_bucket_seconds,
)
from logview.core.filter.textmatch import register_functions
from logview.core.storage import read_only_uri


@dataclass
class TimelineResult:
    """What one timeline read found.

    buckets        sorted bucket labels (the x-axis)
    series         level -> one count per bucket, in severity order
    total_timed    rows counted in the buckets (rows with a time only)
    bucket_seconds size of one bucket in seconds
    min_ts/max_ts  the first and last stored time that was counted
    error          None, or a plain-language message for the user
    cancelled      True when the read was stopped on purpose, not an error
    """

    buckets: list[str] = field(default_factory=list)
    series: dict[str, list[int]] = field(default_factory=dict)
    total_timed: int = 0
    bucket_seconds: int = 60
    min_ts: str | None = None
    max_ts: str | None = None
    error: str | None = None
    cancelled: bool = False

    @property
    def ok(self):
        return self.error is None and not self.cancelled


def _ordered_series(series):
    """The level series, least severe first (the same order the chart draws)."""
    return {
        name: series[name]
        for name in sorted(series, key=lambda item: (levels.rank_of(item), item))
    }


def _pivot(rows):
    """``(buckets, series)`` from ``(bucket, level, count)`` query rows."""
    buckets = []
    positions = {}
    series = {}

    for bucket_value, level_value, count in rows:
        bucket = "" if bucket_value is None else str(bucket_value)
        level = "INFO" if level_value is None else str(level_value)
        position = positions.get(bucket)

        if position is None:
            position = len(buckets)
            positions[bucket] = position
            buckets.append(bucket)

            for values in series.values():
                values.append(0)

        values = series.get(level)

        if values is None:
            values = [0] * len(buckets)
            series[level] = values

        values[position] += int(count or 0)

    return buckets, _ordered_series(series)


class TimelineService:
    """Counts the rows of one filter into time buckets.

    Every ``query`` opens its own read-only connection and closes it again;
    ``cancel`` interrupts the query that is running at that moment.  The
    service is safe to call from a worker thread (the page uses
    ``run.io_bound``).
    """

    def __init__(self, session):
        self.session = session
        self._lock = threading.Lock()
        self._query_lock = threading.Lock()
        self._conn = None
        self._cancelled = False

    # ---- stopping a running read -----------------------------------------

    def cancel(self):
        """Stop the timeline read that is running now, if any.

        Safe to call at any time: without a running read it only remembers
        the request, and the next ``query`` starts fresh.
        """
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
        """The file behind the session's database, or None.

        ``Database`` keeps its path only in the live SQLite connection, so the
        path is asked of SQLite itself (``PRAGMA database_list``); the
        ``path`` attribute is used first when a future Database has one.
        """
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
            # The URI refused (an old SQLite or odd path): a plain connection
            # with query_only below still cannot write.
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

        # A session-like object without ``_compile``: use its public filter
        # engine (the full-text hint is optional and only speeds things up).
        text = "" if filter_text is None else str(filter_text)

        try:
            hint = self.session.db.fts_hint()
        except Exception:
            hint = None

        try:
            try:
                where, params = self.session.filters.compile(text, fts=hint)
            except TypeError:
                where, params = self.session.filters.compile(text)
        except (ValueError, TypeError) as exc:
            return None, [], str(exc), repr(exc)

        return where, params, None, None

    # ---- the query --------------------------------------------------------

    def query(self, filter_text=""):
        """Count the rows of ``filter_text`` into buckets; never raises."""
        with self._query_lock:
            with self._lock:
                self._cancelled = False

            where, params, error, _detail = self._compile(filter_text)

            if error:
                return TimelineResult(error=error)

            condition = "timestamp IS NOT NULL AND timestamp != ''"

            if where:
                condition += f" AND ({where})"

            conn = None

            try:
                conn = self._open()

                with self._lock:
                    self._conn = conn

                    if self._cancelled:
                        return TimelineResult(cancelled=True)

                meta = conn.execute(
                    "SELECT MIN(timestamp), MAX(timestamp) FROM logs "
                    f"WHERE {condition}",
                    params,
                ).fetchone()
                min_ts = meta[0] if meta else None
                max_ts = meta[1] if meta else None

                if not min_ts or not max_ts:
                    return TimelineResult(
                        min_ts=min_ts or None,
                        max_ts=max_ts or None,
                    )

                bucket_seconds = choose_bucket_seconds(min_ts, max_ts)
                expression = bucket_sql_expr(bucket_seconds)

                rows = conn.execute(
                    f"SELECT {expression} AS bucket, "
                    "UPPER(COALESCE(NULLIF(level, ''), 'INFO')) AS lvl, "
                    "COUNT(*) FROM logs "
                    f"WHERE {condition} "
                    "GROUP BY bucket, lvl ORDER BY bucket",
                    params,
                ).fetchall()
                buckets, series = _pivot(rows)

                return TimelineResult(
                    buckets=buckets,
                    series=series,
                    total_timed=sum(sum(values) for values in series.values()),
                    bucket_seconds=bucket_seconds,
                    min_ts=min_ts,
                    max_ts=max_ts,
                )
            except sqlite3.OperationalError as exc:
                if "interrupt" in str(exc).lower():
                    return TimelineResult(cancelled=True)

                return TimelineResult(
                    error="The timeline could not be read. Try again."
                )
            except (sqlite3.Error, OverflowError):
                return TimelineResult(
                    error="The timeline could not be read. Try again."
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
