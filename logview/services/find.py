# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Fast inline Find: the next / previous matching row without hiding any row.

This service is deliberately separate from ``services/session.py``: it only
reads the Log Store through its own short-lived read-only connection, so it
never waits for the loader's writes and never changes the grid's filter.

The rows it searches are exactly the rows the grid shows: the active filter is
compiled by the session itself (``session._compile``), including the
full-text-index pre-filter.  On top of that one find condition is added:

* ``text``  - the message contains the needle (case folding like the
  highlight engine);
* ``regex`` - the message matches the regular expression.

For a plain ASCII needle of 3 or more characters the trigram full-text index
is used as a pre-filter when it is built, exactly like the filter language
does.  It only narrows the candidates: the exact text/regex condition is
always checked too.

No NiceGUI here; the page calls :meth:`FindService.find` through
``run.io_bound``.
"""

import sqlite3
from dataclasses import dataclass

from logview.core.filter.fts import match_query
from logview.core.filter.textmatch import ascii_lower, register_functions
from logview.core.highlight import find_spans, validate_rule_pattern
from logview.core.storage import read_only_uri

TEXT_FUNCTION = "lv_find_text"
REGEX_FUNCTION = "lv_find_regex"


@dataclass
class FindResult:
    """What one seek found.

    ``row_id`` / ``timestamp`` name the row to jump to; ``wrapped`` says the
    search started again at the top (or bottom) of the view; ``note`` is a
    short plain-language status; ``error`` is set only when nothing could be
    searched (bad pattern, bad filter, database trouble).
    """

    row_id: int | None = None
    timestamp: str | None = None
    wrapped: bool = False
    note: str = ""
    error: str | None = None

    @property
    def ok(self):
        return self.error is None and self.row_id is not None

    @property
    def id(self):
        """Alias for ``row_id`` (the same name the grid rows use)."""
        return self.row_id

    @property
    def target(self):
        """Alias for ``timestamp`` (the jump pin's name in the session)."""
        return self.timestamp


def _sql_text_match(text, needle, case_sensitive):
    try:
        return 1 if find_spans(
            text, needle, "text", bool(case_sensitive), 1
        ) else 0
    except Exception:
        return 0


def _sql_regex_match(text, pattern, case_sensitive):
    try:
        return 1 if find_spans(
            text, pattern, "regex", bool(case_sensitive), 1
        ) else 0
    except Exception:
        return 0


class FindService:
    """Seeks the next / previous row that matches a needle, in display order."""

    def __init__(self, session):
        self.session = session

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
            # The URI refused (an old SQLite or odd path): a plain connection
            # with query_only below still cannot write.
            conn = sqlite3.connect(
                path, check_same_thread=False, isolation_level=None
            )

        conn.row_factory = sqlite3.Row
        register_functions(conn)

        for name, function in (
            (TEXT_FUNCTION, _sql_text_match),
            (REGEX_FUNCTION, _sql_regex_match),
        ):
            try:
                conn.create_function(name, 3, function, deterministic=True)
            except TypeError:  # very old Python: no ``deterministic``
                conn.create_function(name, 3, function)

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

    # ---- the seek ---------------------------------------------------------

    def find_next(self, needle, **options):
        """Shortcut for ``find(..., direction="next")``."""
        options["direction"] = "next"
        return self.find(needle, **options)

    def find_previous(self, needle, **options):
        """Shortcut for ``find(..., direction="prev")``."""
        options["direction"] = "prev"
        return self.find(needle, **options)

    def find(
        self,
        needle,
        *,
        mode="text",
        case_sensitive=False,
        order="desc",
        filter_text="",
        anchor=None,
        direction="next",
    ):
        """The next / previous matching row after / before ``anchor``.

        ``anchor`` is ``(timestamp, id)`` of the row the view is on, or None
        to start at the top (``next``) / bottom (``prev``).  Rows are visited
        in the same order the grid shows them: newest first for ``desc``,
        oldest first for ``asc``.  When no row is found the search wraps once
        and ``wrapped`` says so.  Never raises for a bad needle or filter.
        """
        needle = "" if needle is None else str(needle)

        if not needle.strip():
            return FindResult(error="Type something to find.")

        if mode not in ("text", "regex"):
            return FindResult(error="Choose text or regular expression.")

        if order not in ("desc", "asc"):
            return FindResult(error="The row order is not valid.")

        if direction not in ("next", "prev"):
            direction = "next"

        problem = validate_rule_pattern(
            needle, "regex" if mode == "regex" else "text"
        )

        if problem:
            return FindResult(error=problem)

        where, filter_params, error, _detail = self._compile(filter_text)

        if error:
            return FindResult(error=error)

        anchor = self._clean_anchor(anchor)
        condition = "timestamp IS NOT NULL AND timestamp != ''"

        if where:
            condition += f" AND ({where})"

        params = list(filter_params or [])
        fts_query = self._fts_query(needle, mode)

        if mode == "regex":
            condition += f" AND {REGEX_FUNCTION}(message, ?, ?) = 1"
        else:
            condition += f" AND {TEXT_FUNCTION}(message, ?, ?) = 1"

        find_params = [needle, 1 if case_sensitive else 0]

        conn = None

        try:
            conn = self._open()
            fts_ready = fts_query is not None and self._fts_table_exists(conn)
            fts_upto = 0

            if fts_ready:
                fts_upto = int(getattr(self.session.db, "fts_upto", 0) or 0)

                if fts_upto > 0:
                    condition += (
                        " AND (id > ? OR id IN "
                        "(SELECT rowid FROM logs_fts WHERE logs_fts MATCH ?))"
                    )

            row = self._seek(
                conn,
                condition,
                params,
                find_params,
                fts_query if fts_ready else None,
                fts_upto,
                order,
                direction,
                anchor,
            )
            wrapped = False

            if row is None and anchor is not None:
                row = self._seek(
                    conn,
                    condition,
                    params,
                    find_params,
                    fts_query if fts_ready else None,
                    fts_upto,
                    order,
                    direction,
                    None,
                )
                wrapped = True

            if row is None:
                return FindResult(note=f'No matches for "{needle}".')

            note = "Wrapped to top." if direction == "next" else "Wrapped to bottom."

            return FindResult(
                row_id=int(row["id"]),
                timestamp=str(row["timestamp"]),
                wrapped=wrapped,
                note=note if wrapped else "",
            )
        except sqlite3.Error:
            return FindResult(
                error="The find could not be answered. Try again."
            )
        except (OverflowError, ValueError):
            return FindResult(
                error="The find could not be answered. Try again."
            )
        finally:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    # ---- helpers ----------------------------------------------------------

    @staticmethod
    def _clean_anchor(anchor):
        if not isinstance(anchor, (tuple, list)) or len(anchor) < 2:
            return None

        timestamp, row_id = anchor[0], anchor[1]

        if not isinstance(timestamp, str) or not timestamp:
            return None

        try:
            return timestamp, int(row_id)
        except (TypeError, ValueError, OverflowError):
            return None

    @staticmethod
    def _fts_query(needle, mode):
        """The trigram query for a plain ASCII needle of 3+ chars, or None."""
        if mode != "text" or not isinstance(needle, str) or not needle.isascii():
            return None

        if len(needle) < 3 or "\n" in needle or "\r" in needle:
            return None

        return match_query(ascii_lower(needle))

    @staticmethod
    def _fts_table_exists(conn):
        try:
            return conn.execute(
                "SELECT 1 FROM sqlite_master "
                "WHERE type = 'table' AND name = 'logs_fts' LIMIT 1"
            ).fetchone() is not None
        except sqlite3.Error:
            return False

    @staticmethod
    def _anchor_condition(order, direction, anchor):
        """The SQL that limits rows to those after / before the anchor."""
        if anchor is None:
            return "", []

        timestamp, row_id = anchor
        forward = (direction == "next") == (order == "asc")
        operator = ">" if forward else "<"

        return (
            f"(timestamp {operator} ? OR (timestamp = ? AND id {operator} ?))",
            [timestamp, timestamp, row_id],
        )

    def _seek(
        self,
        conn,
        condition,
        params,
        find_params,
        fts_query,
        fts_upto,
        order,
        direction,
        anchor,
    ):
        """One query: the nearest row in the asked direction, or None."""
        sql = f"SELECT id, timestamp FROM logs WHERE {condition}"
        values = [*params, *find_params]

        if fts_query is not None and fts_upto > 0:
            values.extend([fts_upto, fts_query])

        anchor_sql, anchor_params = self._anchor_condition(
            order, direction, anchor
        )

        if anchor_sql:
            sql += f" AND {anchor_sql}"
            values.extend(anchor_params)

        if direction == "next":
            sorting = "ASC, id ASC" if order == "asc" else "DESC, id DESC"
        else:
            sorting = "DESC, id DESC" if order == "asc" else "ASC, id ASC"

        sql += f" ORDER BY timestamp {sorting} LIMIT 1"
        return conn.execute(sql, values).fetchone()
