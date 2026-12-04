# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Streaming export of the rows a filter shows (CSV and JSON).

Why this module exists, in plain terms: an export of a big log must not copy
the whole result into memory nor leave a half-written file behind when
something goes wrong.  The rows are read from ``LogSession.search`` in small
bounded chunks and written straight to a temporary file next to the chosen
destination; only when everything succeeded is that file renamed to the real
name (``os.replace``).  On a bad filter, a write error or a cancellation the
temporary file is removed, so the user never ends up with a broken export.

Security note
-------------
Log text is untrusted data.  A spreadsheet (Excel, LibreOffice Calc) treats a
cell that starts with ``=``, ``+``, ``-``, ``@``, a tab or a carriage return as
a formula - even when the file is opened as CSV.  Every text cell therefore
goes through :func:`guard_csv_cell`, which puts a single quote in front of
such a value, exactly as a person would type it to keep it as text.

This module is part of ``logview.services``: no NiceGUI and no tkinter.
"""

import csv
import errno
import json
import os
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path

EXPORT_CHUNK_SIZE = 2000
"""Rows read from the database and written per step (never all at once)."""

FORMATS = ("csv", "json")
"""The export formats this module can write."""

CSV_COLUMNS = ("time", "level", "file", "line", "message")
"""The fixed columns of a CSV export (``extra`` and ``match`` may follow)."""

RISKY_CSV_STARTS = ("=", "+", "-", "@", "\t", "\r", "\n")
"""First characters a spreadsheet may read as the start of a formula."""

_CANCEL_MESSAGE = "The export was cancelled. No file was written."


class ExportError(Exception):
    """An export could not be written.  ``str(error)`` is meant for the user."""


@dataclass(frozen=True)
class ExportResult:
    """A finished export: where it went, how many rows it holds, its format."""

    path: Path
    rows: int
    format: str


def guard_csv_cell(value):
    """Make one CSV cell safe against spreadsheet formulas.

    Strings whose first meaningful character is ``=``, ``+``, ``-``, ``@``,
    ``\\t``, ``\\r`` or ``\\n`` get one leading single quote, which Excel and
    LibreOffice show as text (the quote itself is not displayed).  Leading
    spaces and harmless control characters are skipped for that check, so
    ``"  =1+1"`` is guarded too.  Non-strings (numbers, booleans, None) are
    returned unchanged: they are data this module wrote itself, never log
    text.
    """
    if not isinstance(value, str):
        return value

    for char in value:
        if char in RISKY_CSV_STARTS:
            return "'" + value

        if char.isspace() or unicodedata.category(char).startswith("C"):
            continue  # leading space / invisible control character

        return value  # a normal first character: nothing to guard

    return value  # only spaces / control characters


def _cancelled(cancelled):
    """True when the caller asked to stop (an Event or a callable)."""
    if cancelled is None:
        return False

    if callable(cancelled):
        return bool(cancelled())

    is_set = getattr(cancelled, "is_set", None)

    if callable(is_set):
        return bool(is_set())

    return bool(cancelled)


def _check_cancel(cancelled):
    if _cancelled(cancelled):
        raise ExportError(_CANCEL_MESSAGE)


def _write_error(exc, dest):
    """Plain-language text for a failure while writing ``dest``."""
    if isinstance(exc, PermissionError):
        return (
            f"Cannot write {dest}: the folder or file cannot be written "
            "(permission denied). Pick another folder or check the permissions."
        )

    if isinstance(exc, FileNotFoundError):
        return (
            f"Cannot write {dest}: the folder does not exist. "
            "Pick an existing folder."
        )

    if isinstance(exc, IsADirectoryError):
        return f"Cannot write {dest}: that is a folder. Type a file name."

    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return (
            f"Cannot write {dest}: the disk is full. "
            "Free some space and try again."
        )

    if isinstance(exc, OSError) and exc.strerror:
        return f"Cannot write {dest}: {exc.strerror}. Check the folder and try again."

    return f"Cannot write {dest}: {exc}. Check the folder and try again."


def _search_error(result):
    message = getattr(result, "error", None) or (
        "The database could not answer this search."
    )

    return ExportError(f"The export could not run. {message}")


def _query_context(include_context, context):
    """The context size the export asks the session for (0 = matches only)."""
    if include_context and context and context > 0:
        return int(context)

    return 0


def _fetch(session, filter_text, offset, limit, order, context, cancelled):
    """One bounded page from ``LogSession.search`` (or an ExportError)."""
    _check_cancel(cancelled)
    result = session.search(
        filter_text,
        offset=offset,
        limit=limit,
        order=order,
        context=context,
    )

    if getattr(result, "error", None) is not None:
        raise _search_error(result)

    return list(result.rows or ())


def _extra_column(session, first_rows):
    """True when this export has an ``extra`` field (records mode)."""
    if any("extra" in row for row in first_rows):
        return True

    db = getattr(session, "db", None)

    return bool(getattr(db, "records", False))


def _cell(row, name):
    """A row value by column name (``None`` when the row does not have it)."""
    return row.get(name)


def _csv_row(row, has_extra, include_context, redactor=None):
    if redactor is not None:
        # Redact first: the formula guard must still see (and neutralise) the
        # final text, including a payload that starts with "=".
        row = redactor.redact_row(row)

    values = [
        guard_csv_cell(_cell(row, "time")),
        guard_csv_cell(_cell(row, "level")),
        guard_csv_cell(_cell(row, "file")),
        guard_csv_cell(_cell(row, "line")),
        guard_csv_cell(_cell(row, "message")),
    ]

    if has_extra:
        values.append(guard_csv_cell(_cell(row, "extra")))

    if include_context:
        # real session rows say "is_match"; "match" is accepted as well
        values.append(
            bool(row.get("is_match", row.get("match", True)))
        )

    return values


def _json_entry(row, include_context, redactor=None):
    if redactor is not None:
        row = redactor.redact_row(row)

    entry = {
        "time": _cell(row, "time"),
        "level": _cell(row, "level"),
        "file": _cell(row, "file"),
        "source": _cell(row, "source"),
        "line": _cell(row, "line"),
        "message": _cell(row, "message"),
    }
    extra = _cell(row, "extra")

    if extra is not None:
        if isinstance(extra, str):
            try:
                entry["extra"] = json.loads(extra)
            except (TypeError, ValueError):
                entry["extra"] = extra
        else:
            entry["extra"] = extra

    if include_context:
        entry["match"] = bool(row.get("is_match", row.get("match", True)))

    return entry


def _open_temp(dest):
    """A temporary text file in the destination's folder."""
    return tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        newline="",
        dir=str(dest.parent),
        prefix=f".{dest.name}.",
        suffix=".tmp",
        delete=False,
    )


def _run_temp(dest, body):
    """Write through a temp file in ``dest``'s folder and rename it at the end.

    ``body(handle)`` writes the content and returns the caller's result.  Any
    OSError becomes a plain-language :class:`ExportError`.  The temp file is
    closed and removed on every failure path, so a broken export never leaves
    a half-written destination (nor a stray temp file) behind.
    """
    tmp_name = None

    try:
        try:
            handle = _open_temp(dest)
        except OSError as exc:
            raise ExportError(_write_error(exc, dest)) from exc

        tmp_name = handle.name

        try:
            result = body(handle)
            handle.flush()
            os.fsync(handle.fileno())
        except OSError as exc:
            raise ExportError(_write_error(exc, dest)) from exc
        finally:
            try:
                handle.close()
            except OSError:
                pass

        try:
            os.replace(tmp_name, dest)
        except OSError as exc:
            raise ExportError(_write_error(exc, dest)) from exc

        tmp_name = None  # renamed: nothing to clean up
        return result
    finally:
        if tmp_name is not None:
            try:
                Path(tmp_name).unlink(missing_ok=True)
            except OSError:
                pass


def export_csv(
    session,
    dest,
    filter_text="",
    order="desc",
    context=0,
    include_context=False,
    chunk_size=EXPORT_CHUNK_SIZE,
    on_progress=None,
    cancelled=None,
    redactor=None,
):
    """Write the filtered rows as CSV to ``dest`` (atomically).

    The rows come from ``session.search`` in chunks of ``chunk_size`` and are
    written as they arrive, so the memory use does not grow with the log.
    ``context`` is the context size shown in the app; context rows are only
    included when ``include_context`` is true, and then a ``match`` column
    tells matches (True) and context rows (False) apart.

    ``on_progress(rows_written)`` is called after every chunk;
    ``cancelled`` may be a ``threading.Event`` or a callable returning True.
    A ``redactor`` (``core.redact.Redactor``) replaces sensitive values before
    the CSV formula guard runs; ``None`` leaves the existing output unchanged.
    Raises :class:`ExportError` with a plain-language message on a bad filter,
    a cancellation or a write problem; the destination file is never left
    half written.
    """
    dest = Path(dest)
    query_context = _query_context(include_context, context)
    chunk_size = max(1, int(chunk_size))

    _check_cancel(cancelled)

    try:
        first = _fetch(
            session, filter_text, 0, chunk_size, order, query_context, cancelled
        )
    except OSError as exc:
        raise ExportError(_write_error(exc, dest)) from exc

    has_extra = _extra_column(session, first)

    def body(handle):
        rows_written = 0
        writer = csv.writer(handle, lineterminator="\n")
        header = list(CSV_COLUMNS)

        if has_extra:
            header.append("extra")

        if include_context:
            header.append("match")

        writer.writerow(header)
        chunk = first
        offset = 0

        while chunk:
            for row in chunk:
                writer.writerow(
                    _csv_row(row, has_extra, include_context, redactor)
                )

            offset += len(chunk)
            rows_written = offset

            if on_progress is not None:
                on_progress(rows_written)

            _check_cancel(cancelled)
            chunk = _fetch(
                session,
                filter_text,
                offset,
                chunk_size,
                order,
                query_context,
                cancelled,
            )

        return rows_written

    rows = _run_temp(dest, body)

    return ExportResult(path=dest, rows=rows, format="csv")


def export_json(
    session,
    dest,
    filter_text="",
    order="desc",
    context=0,
    include_context=False,
    chunk_size=EXPORT_CHUNK_SIZE,
    on_progress=None,
    cancelled=None,
    redactor=None,
):
    """Write the filtered rows as one JSON array to ``dest`` (atomically).

    The array is streamed: ``[``, then one object per row, commas between
    them, then ``]``.  Nothing keeps the whole result in memory.  The fields
    are ``time``, ``level``, ``file``, ``source``, ``line``, ``message``; a
    non-empty ``extra`` (the JSON text of a JSON log line's other fields) is
    parsed into an object, and a malformed value stays a string.  With
    ``include_context`` every entry also has a boolean ``match``.

    ``on_progress``, ``cancelled`` and the plain-language
    :class:`ExportError` behave as in :func:`export_csv`.  A ``redactor``
    replaces sensitive values in every entry before it is written.
    """
    dest = Path(dest)
    query_context = _query_context(include_context, context)
    chunk_size = max(1, int(chunk_size))
    _check_cancel(cancelled)

    def body(handle):
        rows_written = 0
        handle.write("[\n")
        first_row = True
        offset = 0

        while True:
            chunk = _fetch(
                session,
                filter_text,
                offset,
                chunk_size,
                order,
                query_context,
                cancelled,
            )

            if not chunk:
                break

            for row in chunk:
                if not first_row:
                    handle.write(",\n")

                handle.write(
                    json.dumps(
                        _json_entry(row, include_context, redactor),
                        ensure_ascii=False,
                    )
                )
                first_row = False

            offset += len(chunk)
            rows_written = offset

            if on_progress is not None:
                on_progress(rows_written)

            _check_cancel(cancelled)

        handle.write("\n]\n" if not first_row else "]\n")

        return rows_written

    rows = _run_temp(dest, body)

    return ExportResult(path=dest, rows=rows, format="json")


def export(
    session,
    dest,
    format="csv",
    filter_text="",
    order="desc",
    context=0,
    include_context=False,
    chunk_size=EXPORT_CHUNK_SIZE,
    on_progress=None,
    cancelled=None,
    redactor=None,
):
    """Call :func:`export_csv` or :func:`export_json` by name."""
    if format == "csv":
        return export_csv(
            session,
            dest,
            filter_text,
            order,
            context,
            include_context,
            chunk_size,
            on_progress,
            cancelled,
            redactor,
        )

    if format == "json":
        return export_json(
            session,
            dest,
            filter_text,
            order,
            context,
            include_context,
            chunk_size,
            on_progress,
            cancelled,
            redactor,
        )

    raise ExportError(
        f"The export format '{format}' is not known. Use CSV or JSON."
    )
