# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Persistent bookmarks and fast reload-surviving resolution.

The bookmark list belongs to one Workspace.  The unsaved default Workspace
keeps it in ``app_dir/bookmarks.json``; a named Workspace keeps it in
``workspaces/<id>.bookmarks.json`` next to its own Log Store, so switching
Workspaces switches bookmark lists too.

Rules (the same ones as ``services/settings.py`` and ``workspace.py``)
----------------------------------------------------------------------
* The file is only ever read as data (``json.load``), never executed.
* Writes are atomic: a temp file in the same folder, then ``os.replace``.
* One lock per file path is shared by every store object and held for the
  whole read-change-write.
* A damaged file is not deleted: it is copied to
  ``<name>.damaged-<time>`` and ``load`` starts with an empty list.  A file
  made by a newer version is left untouched.
* Every value is validated on the way in and out; a bad value falls back to
  its safe default and never breaks the page.

``BookmarkResolver`` is deliberately separate from ``services/session.py``:
it opens its own short-lived read-only SQLite connection (``mode=ro``,
``PRAGMA query_only=ON``, no ATTACH), exactly like ``services/find.py`` and
``services/timeline.py``.  The fast path uses the existing
``idx_logs_timestamp_id`` index; the fallback uses ``idx_logs_source`` so a
reloaded file whose timestamps shifted is still found by its line number.
No NiceGUI here; the page calls these methods through ``run.io_bound``.
"""

import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from pathlib import Path

from logview.core import paths
from logview.core.bookmarks import (
    Bookmark,
    DEFAULT_BOOKMARK_COLOR,
    MAX_NOTE,
    MAX_SNIPPET,
    compute_message_hash,
)
from logview.core.storage import read_only_uri

SCHEMA_VERSION = 1
"""The bookmark file format this version writes and reads."""

BOOKMARKS_NAME = "bookmarks.json"
"""File name of the default Workspace's bookmarks inside ``app_dir``."""

MAX_FILE_BYTES = 4 * 1024 * 1024
"""A bigger bookmark file is treated as damaged and left untouched."""

MAX_BOOKMARKS = 5000
MAX_SOURCE = 32767
MAX_TIME = 64
MAX_ID = 64
MAX_CREATED = 64

_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
_HASH = re.compile(r"^[0-9a-f]{12}$")
_SAFE_WORKSPACE = re.compile(r"[^A-Za-z0-9_-]+")
_RETRIES = 5
_RETRY_WAIT = 0.05

_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(path):
    key = os.path.normcase(os.path.abspath(path))

    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


def _safe_workspace_id(workspace_id):
    value = str(workspace_id or "").strip()

    if not value:
        return ""

    cleaned = _SAFE_WORKSPACE.sub("_", value)[:64].strip("._")

    return cleaned if cleaned and cleaned not in (".", "..") else ""


def bookmarks_file(app_dir=None, workspace_id=""):
    """Path of one Workspace's bookmark file (per named Workspace when set)."""
    base = Path(app_dir if app_dir is not None else paths.default_app_dir())
    workspace_id = _safe_workspace_id(workspace_id)

    if workspace_id:
        return paths.workspaces_dir(base) / f"{workspace_id}.bookmarks.json"

    return base / BOOKMARKS_NAME


def _text(value, limit):
    if value is None:
        return ""

    if not isinstance(value, str):
        value = str(value)

    value = value.replace("\x00", "")

    return value[:limit]


def _clean_bookmark(value):
    """One validated ``Bookmark`` from a stored dict, or ``None``."""
    if isinstance(value, Bookmark):
        data = {
            "id": value.id,
            "source": value.source,
            "line": value.line,
            "timestamp_hint": value.timestamp_hint,
            "message_hash": value.message_hash,
            "snippet": value.snippet,
            "note": value.note,
            "color": value.color,
            "created_at": value.created_at,
        }
    elif isinstance(value, dict):
        data = value
    else:
        return None

    source = _text(data.get("source"), MAX_SOURCE).strip()

    if not source:
        return None

    line = data.get("line")

    if isinstance(line, bool) or not isinstance(line, int) or line < 1:
        line = None

    timestamp = data.get("timestamp_hint")

    if not isinstance(timestamp, str) or not timestamp.strip() or len(timestamp) > MAX_TIME:
        timestamp = None
    else:
        timestamp = timestamp.strip()

    snippet = _text(data.get("snippet"), MAX_SNIPPET)
    message_hash = _text(data.get("message_hash"), 64).lower()

    if not _HASH.match(message_hash):
        message_hash = compute_message_hash(snippet)

    note = _text(data.get("note"), MAX_NOTE)
    color = data.get("color")

    if not isinstance(color, str) or not _HEX_COLOR.match(color):
        color = DEFAULT_BOOKMARK_COLOR

    created_at = _text(data.get("created_at"), MAX_CREATED)
    bookmark_id = _text(data.get("id"), MAX_ID).strip()

    if not bookmark_id:
        bookmark_id = os.urandom(8).hex()

    return Bookmark(
        id=bookmark_id,
        source=source,
        line=line,
        timestamp_hint=timestamp,
        message_hash=message_hash,
        snippet=snippet,
        note=note,
        color=color,
        created_at=created_at,
        stale=False,
    )


class BookmarkStore:
    """Read and write the bookmark list of one Workspace.  Never raises."""

    def __init__(self, app_dir=None):
        self.app_dir = Path(app_dir if app_dir is not None else paths.default_app_dir())
        self.path = bookmarks_file(self.app_dir)
        self.last_notice = ""

    def path_for(self, workspace_id=""):
        """The file of ``workspace_id`` (the default Workspace when empty)."""
        return bookmarks_file(self.app_dir, workspace_id)

    # ---- reading --------------------------------------------------------

    def load(self, workspace_id=""):
        """The stored bookmarks, newest list order preserved.  Never raises."""
        path = self.path_for(workspace_id)
        self.last_notice = ""

        with _lock_for(path):
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    self._backup(path)
                    self.last_notice = (
                        f"Bookmarks could not be read ({path.name} is too big) - "
                        "starting with an empty list; the file was left as it is."
                    )
                    return []

                with open(path, "r", encoding="utf-8-sig") as handle:
                    data = json.load(handle)
            except FileNotFoundError:
                return []
            except PermissionError:
                self.last_notice = (
                    f"Bookmarks could not be read right now ({path.name} is in "
                    "use by another program) - try again in a moment."
                )
                return []
            except OSError:
                self.last_notice = (
                    f"Bookmarks could not be read ({path.name}) - starting with "
                    "an empty list; the file was left as it is."
                )
                return []
            except (ValueError, RecursionError):
                self._backup(path)
                self.last_notice = (
                    f"Bookmarks could not be read ({path.name} is damaged) - "
                    "starting with an empty list; the old file was kept as "
                    f"{path.name}.damaged-<time>."
                )
                return []

            if not isinstance(data, dict) or data.get("version") != SCHEMA_VERSION:
                self._backup(path)
                self.last_notice = (
                    f"Bookmarks ({path.name}) have an unknown format - they are "
                    "not used and the file was left as it is."
                )
                return []

            entries = data.get("bookmarks")
            bookmarks = []

            for entry in entries if isinstance(entries, list) else []:
                bookmark = _clean_bookmark(entry)

                if bookmark is not None:
                    bookmarks.append(bookmark)

                if len(bookmarks) >= MAX_BOOKMARKS:
                    break

            return bookmarks

    def _backup(self, path):
        """Keep a damaged file next to itself (never delete it)."""
        try:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            target = path.with_name(f"{path.name}.damaged-{stamp}")
            if not target.exists():
                shutil.copy2(path, target)
        except OSError:
            pass

    # ---- changing -------------------------------------------------------

    def save(self, bookmarks, workspace_id=""):
        """Validate and atomically store ``bookmarks``.  Returns the saved list."""
        cleaned = []
        seen = set()

        for entry in list(bookmarks or []):
            bookmark = _clean_bookmark(entry)

            if bookmark is None:
                continue

            if bookmark.id in seen:
                bookmark.id = os.urandom(8).hex()

            seen.add(bookmark.id)
            cleaned.append(bookmark)

            if len(cleaned) >= MAX_BOOKMARKS:
                break

        path = self.path_for(workspace_id)
        data = {
            "version": SCHEMA_VERSION,
            "bookmarks": [
                {
                    "id": bookmark.id,
                    "source": bookmark.source,
                    "line": bookmark.line,
                    "timestamp_hint": bookmark.timestamp_hint,
                    "message_hash": bookmark.message_hash,
                    "snippet": bookmark.snippet,
                    "note": bookmark.note,
                    "color": bookmark.color,
                    "created_at": bookmark.created_at,
                }
                for bookmark in cleaned
            ],
        }

        with _lock_for(path):
            try:
                self._write(path, data)
                self.last_notice = ""
            except OSError as exc:
                self.last_notice = (
                    f"The bookmarks could not be written to {path} "
                    f"({exc.strerror or exc}). Check that the folder is writable."
                )

        return cleaned

    def clear(self, workspace_id=""):
        """Remove every bookmark of one Workspace.  Returns True when gone."""
        path = self.path_for(workspace_id)

        with _lock_for(path):
            try:
                path.unlink()
            except FileNotFoundError:
                return True
            except OSError as exc:
                self.last_notice = (
                    f"The bookmarks file could not be removed ({exc.strerror or exc})."
                )
                return False

        return True

    def _write(self, path, data):
        folder = path.parent
        temp = None

        try:
            folder.mkdir(parents=True, exist_ok=True)
            handle, temp = tempfile.mkstemp(
                dir=folder, prefix=path.name + ".", suffix=".tmp"
            )

            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump(data, out, ensure_ascii=False, indent=1)
                out.flush()
                os.fsync(out.fileno())

            for attempt in range(_RETRIES):
                try:
                    os.replace(temp, path)
                    break
                except PermissionError:
                    if attempt + 1 == _RETRIES:
                        raise

                    time.sleep(_RETRY_WAIT)

            temp = None
        finally:
            if temp is not None:
                try:
                    os.unlink(temp)
                except OSError:
                    pass


class BookmarkResolver:
    """Find the row of a bookmark in the current Log Store, or call it stale.

    The instance keeps no connection; every call opens and closes one short
    read-only connection, so it is safe from a worker thread and never waits
    for the loader's writes.
    """

    def __init__(self, session):
        self.session = session

    # ---- the read-only connection ---------------------------------------

    def _database_path(self):
        path = getattr(getattr(self.session, "db", None), "path", None)

        if path:
            return str(path)

        try:
            row = self.session.db.db.execute("PRAGMA database_list").fetchone()
        except (sqlite3.Error, AttributeError):
            return None

        return str(row[2]) if row and row[2] else None

    def _open(self):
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
            conn = sqlite3.connect(
                path, check_same_thread=False, isolation_level=None
            )

        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")

        try:
            conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        except (AttributeError, sqlite3.Error):
            pass

        return conn

    # ---- resolving ------------------------------------------------------

    def resolve(self, bookmark):
        """``(row_id, timestamp, is_stale)`` for one bookmark.

        1. timestamp + source + line (the fast existing timestamp index);
        2. source + line (a reloaded file whose timestamps shifted);
        3. source + timestamp and a message hash (a bookmark without a line);
        4. not found -> ``(None, None, True)`` and the bookmark is stale.
        """
        if not isinstance(bookmark, Bookmark):
            return None, None, True

        source = bookmark.source
        line = bookmark.line
        timestamp = bookmark.timestamp_hint

        if not isinstance(source, str) or not source:
            return None, None, True

        if isinstance(line, bool) or not isinstance(line, int) or line < 1:
            line = None

        try:
            conn = self._open()
        except sqlite3.Error:
            return None, None, True

        try:
            if line is not None:
                row = None

                if isinstance(timestamp, str) and timestamp:
                    row = conn.execute(
                        "SELECT id, timestamp FROM logs "
                        "WHERE timestamp = ? AND source = ? AND line = ? LIMIT 1",
                        (timestamp, source, line),
                    ).fetchone()

                if row is None:
                    row = conn.execute(
                        "SELECT id, timestamp FROM logs "
                        "WHERE source = ? AND line = ? LIMIT 1",
                        (source, line),
                    ).fetchone()

                if row is not None:
                    return int(row["id"]), row["timestamp"], False

                return None, None, True

            # A bookmark without a line: the canonical time plus the message
            # hash identifies the row.  Without a time the file is scanned;
            # the hash comparison happens in Python, after SQLite has narrowed
            # the candidates by source (and time when possible).
            if isinstance(timestamp, str) and timestamp:
                rows = conn.execute(
                    "SELECT id, timestamp, message FROM logs "
                    "WHERE timestamp = ? AND source = ?",
                    (timestamp, source),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, timestamp, message FROM logs WHERE source = ?",
                    (source,),
                ).fetchall()

            for row in rows:
                if compute_message_hash(row["message"] or "") == bookmark.message_hash:
                    return int(row["id"]), row["timestamp"], False

            return None, None, True
        except (sqlite3.Error, ValueError, TypeError):
            return None, None, True
        finally:
            try:
                conn.close()
            except sqlite3.Error:
                pass
