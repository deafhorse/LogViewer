# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Small decisions of the screens, kept free of NiceGUI so tests can run them.

Everything here is plain Python: given some text or a list, return an answer.
"""

import socket
import sys
from pathlib import Path

from logview.core import colors

CONFIRM_FILE_COUNT = 2000
"""A folder with more files than this needs a confirmation from the user."""

MAX_FILE_COUNT = 20000
"""A folder with more files than this is refused outright."""

MAX_LISTED_ENTRIES = 500
"""The folder browser shows at most this many entries of one folder."""

LISTEN_HOST = "127.0.0.1"
"""The app only ever listens on this address (this PC only)."""


def classify_path(text):
    """What did the user type?  Returns ``(kind, path)`` where kind is
    ``"empty"``, ``"file"``, ``"folder"`` or ``"missing"``.  Surrounding
    spaces and quote marks (as copied from Explorer) are removed."""
    cleaned = (text or "").strip().strip('"').strip()

    if not cleaned:
        return "empty", ""

    try:
        path = Path(cleaned).expanduser()

        if path.is_file():
            return "file", str(path)

        if path.is_dir():
            return "folder", str(path)
    except (OSError, ValueError, RuntimeError):
        pass

    return "missing", cleaned


def is_root_path(path):
    """True for a whole drive (``C:\\``) or the top of the file system (``/``),
    which is far too big to load as a log folder."""
    try:
        resolved = Path(path).expanduser().resolve()
    except (OSError, ValueError, RuntimeError):
        return False

    return resolved == Path(resolved.anchor)


def folder_file_decision(count):
    """What to do with a folder that holds ``count`` files:
    ``"empty"``, ``"ok"``, ``"confirm"`` (ask first) or ``"refuse"``."""
    if count <= 0:
        return "empty"

    if count > MAX_FILE_COUNT:
        return "refuse"

    if count > CONFIRM_FILE_COUNT:
        return "confirm"

    return "ok"


def parent_of(path):
    """Folder above ``path``, or None when ``path`` is already a top
    (drive root / ``/``) or empty."""
    if not path:
        return None

    current = Path(path)
    parent = current.parent

    if parent == current:
        return None

    return str(parent)


def limit_entries(entries, cap=MAX_LISTED_ENTRIES):
    """``(shown, hidden_count)`` for a long folder listing."""
    entries = list(entries)

    return entries[:cap], max(0, len(entries) - cap)


MAX_RECENT_FOLDERS = 8
"""How many recently opened folders the browse dialog remembers."""

# In memory for this app process (the page also keeps the persistent list in
# the Global Library, logview.services.settings); kept for older callers.
_recent_folders = []


def remember_folder(recent, path, cap=MAX_RECENT_FOLDERS):
    """New "recent" list: ``path`` first, no duplicates, at most ``cap``."""
    path = (path or "").strip()

    if not path:
        return list(recent)

    key = path.casefold() if sys.platform == "win32" else path
    kept = [
        p for p in recent
        if (p.casefold() if sys.platform == "win32" else p) != key
    ]

    return ([path] + kept)[:cap]


def add_recent_folder(path):
    """Remember a folder opened by the user (shared by all tabs)."""
    _recent_folders[:] = remember_folder(_recent_folders, path)


def recent_folders():
    """The remembered folders, newest first (a copy)."""
    return list(_recent_folders)


def start_folder(typed_folder, recent, home):
    """Where the browse dialog opens: the folder of the typed path if it
    exists, else the newest recent folder that still exists, else Home, else
    "" (nothing)."""
    for candidate in [typed_folder, *recent, home]:
        if not candidate:
            continue

        try:
            if Path(candidate).is_dir():
                return str(candidate)
        except (OSError, ValueError):
            continue

    return ""


MAX_MESSAGE_CHARS = 2000
"""Longest message text sent to the browser; the database keeps the full text."""


def cap_text(text, limit=MAX_MESSAGE_CHARS):
    """``text`` cut to ``limit`` characters with a trailing "…" when cut."""
    if text is None or len(text) <= limit:
        return text

    return text[:limit] + "…"


TOOLTIP_JS = "(p) => (p.data ? (p.data.tip || p.data.message) : undefined)"
"""Tooltip of the message column (evaluated in the browser): the whole text of
a multi-line message, else the message."""


def message_summary(message):
    """``(shown, whole)`` for a message in the grid.  A one-line message is
    shown as it is (``whole`` is None).  A message of several lines (a joined
    stack trace or SIP dump) shows its first line plus ``" (+N lines)"`` (N =
    the lines that are left out); ``whole`` is then the full text, capped like
    any message, for the tooltip."""
    if not isinstance(message, str) or (
        "\n" not in message and "\r" not in message
    ):
        return cap_text(message), None

    # any line ending ("\r\n", "\r", "\n"); empty lines at the start and at the
    # end are not counted, so the shown first line is never empty
    pieces = message.replace("\r\n", "\n").replace("\r", "\n").split("\n")

    while pieces and not pieces[-1].strip():
        pieces.pop()

    start = 0

    while start < len(pieces) and not pieces[start].strip():
        start += 1

    pieces = pieces[start:]

    if not pieces:
        return "", None

    if len(pieces) == 1:
        return cap_text(pieces[0]), None

    more = len(pieces) - 1
    noun = "line" if more == 1 else "lines"

    return f"{cap_text(pieces[0])} (+{more} {noun})", cap_text(message)


def grid_rows(rows, file_colors=None):
    """Rows for the grid: only what the columns and the row id need (the
    message is capped, see ``MAX_MESSAGE_CHARS``).  A row that has a ``line``
    (records mode) also gets it, and a message of several lines is cut to its
    first line (``message_summary``); its whole text goes along as ``tip``.

    A row with a source gets its deterministic ``file_color`` (a strict
    ``#rrggbb`` only, so it is safe to put into a style).  The session already
    computes it from the Workspace overrides; when ``file_colors`` is given
    here, it is computed from those too, so a caller without a session gets
    the same colours.  A row without a source has no colour key.
    """
    result = []

    for row in rows:
        item = {
            "id": row["id"],
            "time": row["time"],
            "level": row["level"],
            "file": row["file"],
            "message": cap_text(row["message"]),
        }

        color = row.get("file_color")

        if not colors.is_valid_hex_color(color):
            source = row.get("source")
            color = (
                colors.file_color(source, file_colors)
                if isinstance(source, str) and source
                else None
            )

        if color is not None:
            item["file_color"] = color

        if row.get("is_match") is False:  # a context row (grey in the grid)
            item["dim"] = True

        if "line" in row:
            item["line"] = row["line"]
            item["message"], whole = message_summary(row["message"])

            if whole is not None:
                item["tip"] = whole

        # S5 extras: the merged-view Δt, the bookmark star and promoted JSON
        # columns travel with the row (plain data, already validated above).
        for key in ("delta_ms", "delta_text", "bookmarked"):
            if key in row:
                item[key] = row[key]

        for key, value in row.items():
            if isinstance(key, str) and key.startswith("json_"):
                item[key] = value

        result.append(item)

    return result


BLOCK_SIZE = 300
"""Rows the grid asks for at once while scrolling (it keeps about 10 blocks)."""

MAX_CACHED_BLOCKS = 10


def rows_text(total, filtered=False, counting=True):
    """Text next to the grid: ``52,310 rows`` / ``12 matching rows``.
    ``total`` is None while the count is still running (or, with
    ``counting=False``, when it failed)."""
    word = "matching rows" if filtered else "rows"

    if total is None:
        return "counting..." if counting else "The row count is not available."

    if total == 0:
        return "No matching rows." if filtered else "No rows."

    if total == 1:
        return "1 matching row" if filtered else "1 row"

    return f"{total:,} {word}"


def loaded_text(total, error_count, file_count=None):
    """Status text when a load has finished."""
    text = f"Done: {total:,} rows loaded."

    if file_count is not None:
        word = "file" if file_count == 1 else "files"
        text += f" {file_count:,} {word} open."

    if error_count:
        word = "file" if error_count == 1 else "files"
        text += f" {error_count} {word} could not be read (see the message)."

    return text


def with_notices(text, notices, limit=3):
    """``text`` plus the per-file notices of the load (at most ``limit`` are
    spelled out; the rest is counted)."""
    shown = list(notices[:limit])

    if len(notices) > limit:
        shown.append(f"{len(notices) - limit} more files had unreadable lines.")

    return " ".join([text, *shown])


def progress_text(source, files_done, files_total, rows):
    """Status text while loading: ``Loading app.log (2 of 5) - 312,000 rows...``.
    ``source`` is the path of the file being read (only its name is shown)."""
    name = Path(str(source or "")).name
    total = max(int(files_total), 1)
    number = min(int(files_done) + 1, total)
    where = f" {name}" if name else ""

    return f"Loading{where} ({number} of {total}) - {int(rows):,} rows..."


def cancelled_text(cut_source, cut_rows, total, not_started):
    """Status text after Cancel: what is loaded, which file was cut short."""
    text = f"Cancelled. {total:,} rows were loaded."

    if cut_source:
        name = Path(str(cut_source)).name

        if cut_rows:
            text += (
                f" {name} was cut short ({cut_rows:,} of its rows are loaded). "
                "Open it again to load it completely."
            )
        else:
            text += (
                f" {name} was cut short before any row was loaded; "
                "open it again to retry."
            )

    if not_started:
        word = "file was" if not_started == 1 else "files were"
        text += f" {not_started:,} {word} never started and not opened."

    return text


def port_is_free(port, host=LISTEN_HOST):
    """True if nothing is listening on ``host:port`` yet."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)

    try:
        if sys.platform != "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

        sock.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


FILTER_EXAMPLES = (
    "level>=WARNING",
    "error NOT timeout",
    "192.0.2.10:5060 AND NOT source=*test*",
    "(warning OR error) source=*sip*",
)
"""Filter examples shown as a hint; a test checks each one is accepted."""

LEVEL_COLORS = {
    "red": ("FATAL", "CRITICAL", "ERROR", "EMERG", "ALERT"),
    "#d97706": ("WARNING", "WARN"),
    "#2563eb": ("NOTICE",),
}
"""Text colour per level word (plain mid-tone colours, readable on light and
dark backgrounds).  Other levels keep the normal text colour."""

LEVEL_COLUMN_WIDTH = 120
"""Wide enough for the longest level word (CRITICAL, WARNING, VERBOSE, SECURITY)."""


def file_style_js():
    """JavaScript (arrow function text) for the File cell's colour tag.

    The colour comes from the row (already validated as ``#rrggbb`` on the
    server), so nothing from a log file is used as code or CSS.
    """
    return (
        "p => (p.data && /^#[0-9a-fA-F]{6}$/.test(p.data.file_color || '')) "
        "? { borderLeft: '4px solid ' + p.data.file_color } : {}"
    )


def level_style_js():
    """JavaScript (arrow function text) that gives a cell its level colour."""
    parts = []

    for color, words in LEVEL_COLORS.items():
        test = " || ".join(f"v === '{w}'" for w in words)
        weight = f", fontWeight: '{'bold' if color == 'red' else 'normal'}'"
        parts.append(f"if ({test}) return {{ color: '{color}'{weight} }};")

    # every other level gets an explicit default: the grid recycles cells, and
    # a cell that is given null keeps the style of the row it showed before
    default = "return { color: 'inherit', fontWeight: 'normal' };"

    return "p => { const v = String(p.value).toUpperCase(); " + " ".join(parts) + " " + default + " }"


def filter_hint():
    return "Filter examples: " + "   |   ".join(FILTER_EXAMPLES) + ". Press Enter to apply."
