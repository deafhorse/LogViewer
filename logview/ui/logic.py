# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Small decisions of the screens, kept free of NiceGUI so tests can run them.

Everything here is plain Python: given some text or a list, return an answer.
"""

import socket
import sys
from pathlib import Path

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

_recent_folders = []  # in memory for this app process only (saved in step 3.6)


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


def grid_rows(rows):
    """Rows for the grid: only what the four columns and the row id need."""
    return [
        {
            "id": row["id"],
            "time": row["time"],
            "level": row["level"],
            "file": row["file"],
            "message": row["message"],
        }
        for row in rows
    ]


PAGE_SIZES = (500, 1000, 5000)
"""Page sizes offered under the grid (the session allows at most 5000)."""

DEFAULT_PAGE_SIZE = 1000


def last_page(total, size):
    """Index of the last page (pages count from 0 = newest rows).  0 when
    there are no rows or the total is not known yet."""
    if not total or total <= 0 or size <= 0:
        return 0

    return (total - 1) // size


def clamp_page(page, total, size):
    """``page`` limited to 0 .. last page."""
    return max(0, min(int(page), last_page(total, size)))


def page_offset(page, size):
    """Number of rows to skip for ``page``."""
    return max(0, int(page)) * size


def can_go_older(page, size, shown, total):
    """Is there a page after this one?  With a known total it is exact;
    while the count is still running a full page suggests there is more."""
    if total is None:
        return shown >= size

    return page < last_page(total, size)


def pager_text(page, size, shown, total, counting=True):
    """Text under the grid, e.g. ``rows 1–1,000 of 52,310``.  ``total`` is
    None while the count is still running (or, with ``counting=False``, when it
    failed: the total is then left out)."""
    if total is None:
        of = "counting..." if counting else "?"
    else:
        of = f"{total:,}"

    if shown <= 0:
        if total == 0:
            return "No rows."
        return f"No rows on this page (of {of})."

    first = page_offset(page, size) + 1
    last = first + shown - 1

    if total is not None and total == 1:
        return "1 row."

    return f"rows {first:,}–{last:,} of {of}"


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
    "level=ERROR",
    "error AND source=*asterisk*",
    "(warning OR error) AND source=*sip*",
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


def level_style_js():
    """JavaScript (arrow function text) that gives a cell its level colour."""
    parts = []

    for color, words in LEVEL_COLORS.items():
        test = " || ".join(f"v === '{w}'" for w in words)
        weight = ", fontWeight: 'bold'" if color == "red" else ""
        parts.append(f"if ({test}) return {{ color: '{color}'{weight} }};")

    return "p => { const v = String(p.value).toUpperCase(); " + " ".join(parts) + " return null; }"


def filter_hint():
    return "Filter examples: " + "   |   ".join(FILTER_EXAMPLES) + ". Press Enter to apply."
