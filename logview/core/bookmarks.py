# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Bookmarks and merged-view elapsed-time helpers (standard library only).

A bookmark points at one log entry: its source file, its 1-based line number
(records mode) and the canonical timestamp.  The line number plus the source
give an O(1) star lookup in the grid (``bookmark_key``); the timestamp lets a
reload find the same row again in the Log Store (``services/bookmarks.py``),
and a message hash is the fallback for rows without a line number.

This module also holds the pure elapsed-time (``Δt``) maths of the merged
grid view.  Nothing here touches SQLite or NiceGUI: the grid asks for one
extra row around the visible block and ``attach_deltas`` compares neighbouring
timestamps, so no database index and no extra query are needed.
"""

import csv
import hashlib
import io
import os
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone

DEFAULT_BOOKMARK_COLOR = "#f59e0b"
"""Amber, the same colour the star uses in the grid."""

MAX_SNIPPET = 120
"""Characters of the message kept for a preview (also shown when the file is gone)."""

MAX_NOTE = 2000
"""Longest bookmark note that is stored."""

_HASH_SIZE = 6
_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
_CANONICAL_TIME = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?$"
)

RISKY_CSV_STARTS = ("=", "+", "-", "@", "\t", "\r", "\n")
"""First characters a spreadsheet may read as the start of a formula."""

CSV_COLUMNS = ("time", "file", "line", "note", "snippet", "color", "created_at")
"""The fixed columns of a bookmark CSV export."""


@dataclass
class Bookmark:
    """One bookmarked log entry.

    ``stale`` is runtime status only (the file was truncated, the row was
    reloaded, ...); it is never written to disk.  Everything else survives a
    restart in the Workspace's ``bookmarks.json``.
    """

    id: str
    source: str
    line: int | None
    timestamp_hint: str | None
    message_hash: str
    snippet: str
    note: str = ""
    color: str = DEFAULT_BOOKMARK_COLOR
    created_at: str = ""
    stale: bool = False


def bookmark_key(source, line):
    """O(1) lookup key of a line-based bookmark: ``(normcase(source), line)``.

    The grid builds one set of these keys per bookmark change; every fetched
    row is tagged by a plain set lookup, with no SQL join.
    """
    try:
        number = int(line)
    except (TypeError, ValueError, OverflowError):
        number = None

    return os.path.normcase(str(source or "")), number


def compute_message_hash(message):
    """A short stable hash of one full message (blake2b, 6 bytes = 24 hex)."""
    text = message if isinstance(message, str) else ("" if message is None else str(message))

    try:
        data = text.encode("utf-8", "surrogatepass")
    except UnicodeEncodeError:  # pragma: no cover - surrogatepass rarely fails
        data = text.encode("utf-8", "replace")

    return hashlib.blake2b(data, digest_size=_HASH_SIZE).hexdigest()


def guard_csv_cell(value):
    """Make one CSV cell safe against spreadsheet formulas.

    A string whose first meaningful character is ``=``, ``+``, ``-``, ``@``,
    a tab, a carriage return or a newline gets one leading single quote, the
    convention Excel and LibreOffice read as plain text.  Leading spaces and
    invisible control characters are skipped for the check.  Non-strings are
    returned unchanged.
    """
    if not isinstance(value, str):
        return value

    for char in value:
        if char in RISKY_CSV_STARTS:
            return "'" + value

        if char.isspace() or unicodedata.category(char).startswith("C"):
            continue

        return value

    return value


def _csv_row(bookmark):
    return [
        guard_csv_cell(bookmark.timestamp_hint or ""),
        guard_csv_cell(str(bookmark.source or "")),
        guard_csv_cell("" if bookmark.line is None else str(bookmark.line)),
        guard_csv_cell(bookmark.note or ""),
        guard_csv_cell(bookmark.snippet or ""),
        guard_csv_cell(bookmark.color or DEFAULT_BOOKMARK_COLOR),
        guard_csv_cell(bookmark.created_at or ""),
    ]


def bookmark_sort_key(bookmark):
    """Chronological order: timestamp, then line, then creation time."""
    stamp = bookmark.timestamp_hint if isinstance(bookmark.timestamp_hint, str) else ""
    line = bookmark.line if isinstance(bookmark.line, int) else 0

    return (stamp, line, bookmark.created_at or "")


def export_bookmarks_csv(bookmarks):
    """All bookmarks as CSV text; every cell passes the formula guard."""
    items = sorted(list(bookmarks or []), key=bookmark_sort_key)
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow([guard_csv_cell(name) for name in CSV_COLUMNS])

    for bookmark in items:
        writer.writerow(_csv_row(bookmark))

    return out.getvalue()


def _markdown_cell(value):
    text = "" if value is None else str(value)
    text = text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ").strip()

    return text.replace("\\", "\\\\").replace("|", "\\|")


def export_bookmarks_markdown(bookmarks):
    """A clean chronological Markdown timeline table, notes included."""
    items = sorted(list(bookmarks or []), key=bookmark_sort_key)
    lines = [
        "# Bookmarks",
        "",
    ]

    if not items:
        lines.append("No bookmarks yet.")
        return "\n".join(lines) + "\n"

    lines.append("| Time | File | Line | Note | Message |")
    lines.append("| --- | --- | --- | --- | --- |")

    for bookmark in items:
        file_name = os.path.basename(str(bookmark.source or ""))
        line = "" if bookmark.line is None else str(bookmark.line)
        lines.append(
            "| "
            + " | ".join(
                _markdown_cell(value)
                for value in (
                    bookmark.timestamp_hint or "",
                    file_name,
                    line,
                    bookmark.note or "",
                    bookmark.snippet or "",
                )
            )
            + " |"
        )

    return "\n".join(lines) + "\n"


# ---- merged-view elapsed time (Δt) -----------------------------------------


def parse_canonical_ms(ts):
    """``YYYY-MM-DD HH:MM:SS.mmm`` (milliseconds optional) as integer ms.

    ``None`` (or any unparseable value) gives ``None``.  The value is built as
    UTC on purpose: only differences are used, so the local time zone and its
    daylight-saving changes can never distort a Δt.
    """
    if not isinstance(ts, str):
        return None

    match = _CANONICAL_TIME.match(ts.strip())

    if not match:
        return None

    year, month, day, hour, minute, second, fraction = match.groups()

    try:
        moment = datetime(
            int(year),
            int(month),
            int(day),
            int(hour),
            int(minute),
            int(second),
            tzinfo=timezone.utc,
        )
    except ValueError:
        return None

    millis = int((fraction or "0").ljust(3, "0")[:3])

    return int(moment.timestamp()) * 1000 + millis


def _seconds_body(ms):
    """``1.25`` / ``15`` / ``0.5`` for a non-negative number of milliseconds."""
    value = f"{ms / 1000:.3f}".rstrip("0").rstrip(".")

    return value or "0"


def format_delta_ms(delta_ms):
    """A compact human Δt: ``"+0ms"``, ``"+42ms"``, ``"+1.25s"``,
    ``"+2m 15s"``, ``"+1h 05m"``.  Negative deltas keep their ``"-"``."""
    if delta_ms is None:
        return ""

    try:
        value = int(delta_ms)
    except (TypeError, ValueError, OverflowError):
        return ""

    sign = "-" if value < 0 else "+"
    size = abs(value)

    if size < 1000:
        return f"{sign}{size}ms"

    if size < 60_000:
        return f"{sign}{_seconds_body(size)}s"

    if size < 3_600_000:
        minutes, rest = divmod(size, 60_000)
        seconds = _seconds_body(rest) if rest else "0"

        return f"{sign}{minutes}m {seconds}s"

    hours, rest = divmod(size, 3_600_000)
    minutes = rest // 60_000

    return f"{sign}{hours}h {minutes:02d}m"


def _row_stamp(row):
    if not isinstance(row, dict):
        return None

    for key in ("time", "timestamp"):
        value = row.get(key)

        if isinstance(value, str) and value:
            return value

    return None


def attach_deltas(rows, neighbor_row, order):
    """Add ``delta_ms`` / ``delta_text`` to every row of one visible block.

    The comparison is always against the chronologically previous row of the
    *active view*:

    * ``asc`` (oldest first): row 0 uses ``neighbor_row`` (the row just above
      the block, or ``None`` at the start), every other row the one before it;
    * ``desc`` (newest first): row i uses the row after it (older), and the
      last row of the block uses ``neighbor_row`` (the row just after the
      block, or ``None`` at the end).

    Rows are modified in place and returned.  Missing timestamps give
    ``delta_ms = None`` and an empty text; out-of-order timestamps give a
    clean ``"-..."`` instead of an exception.
    """
    rows = list(rows or [])
    descending = order != "asc"

    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue

        if descending:
            previous = rows[index + 1] if index + 1 < len(rows) else neighbor_row
        else:
            previous = neighbor_row if index == 0 else rows[index - 1]

        current_ms = parse_canonical_ms(_row_stamp(row))
        previous_ms = parse_canonical_ms(_row_stamp(previous))

        if current_ms is None or previous_ms is None:
            row["delta_ms"] = None
            row["delta_text"] = ""
        else:
            delta = current_ms - previous_ms
            row["delta_ms"] = delta
            row["delta_text"] = format_delta_ms(delta)

    return rows
