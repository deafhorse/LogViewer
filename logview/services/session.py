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

import json
import os
import re
import sqlite3
import sys
import threading
import time
from array import array
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from logview.core import colors, levels, paths
from logview.core.filter import (
    FIELDS,
    AppFilterEngine,
    FilterEngine,
    FilterParser,
    FilterSyntaxError,
)
from logview.core.filter.timevalue import (  # noqa: F401  (re-exported)
    DATE_GLOB as _DATE_GLOB,
    DATE_START as _DATE_START,
    JUMP_TIME_HELP,
    parse_jump_time,
)
from logview.core.parsers import ParserRegistry
from logview.core.queries import ROW_LIMIT
from logview.core.storage import Database
from logview.core.time_offset import MAX_OFFSET_MS
from logview.services.ingest import DEFAULT_PARSER, Ingest
from logview.services.workspace import (
    MAX_SOURCES,
    STATUS_MISSING,
    WorkspaceSource,
    WorkspaceState,
    WorkspaceStore,
    check_source_status,
    check_sources,
)

FILTER_EXAMPLE = "level=ERROR AND source=*asterisk*"

_NAME_SPLIT = re.compile(r"[\\/]")


def _source_key(path):
    """What makes two spellings of a path the same file (case, slashes)."""
    return os.path.normcase(os.path.abspath(str(path)))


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
    context_capped: bool = False
    context_note: str = ""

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
    context_capped: bool = False
    context_note: str = ""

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


@dataclass
class FacetResult:
    """Outcome of ``LogSession.facets``: what the loaded data holds.

    levels  ``[(level, count)]``, most severe first; ``""`` is the group of
            rows without a level
    files   ``[(source, count)]`` with the full stored path, by file name
    error   None, or a plain-language message
    detail  technical text for a debug log
    """

    levels: list = field(default_factory=list)
    files: list = field(default_factory=list)
    error: str | None = None
    detail: str | None = None

    @property
    def ok(self):
        return self.error is None


ORDERS = ("desc", "asc")
"""The two row orders: newest first (default) and oldest first."""

CONTEXT_CHOICES = (0, 2, 5, 10)
"""Entries of context the screen offers (before and after each match)."""

CONTEXT_MAX = 100
"""Largest context size the session accepts (the screen offers less)."""

CONTEXT_MAX_MATCHES = 10_000
"""Context is built only when the filter has at most this many matches."""

CONTEXT_CACHE_SIZE = 4
"""Match lists (of at most ``CONTEXT_MAX_MATCHES`` ids) kept for reuse."""

CONTEXT_MAX_ROWS = 200_000
"""Context is built only when it adds up to at most this many rows."""

CONTEXT_SET_CACHE_SIZE = 2
"""Finished context sets kept for reuse."""

CONTEXT_CAPPED_NOTE = (
    f"Context is shown only when {CONTEXT_MAX_MATCHES:,} or fewer rows match "
    "- narrow the filter."
)

CONTEXT_TOO_MANY_NOTE = (
    "Context would add too many rows - narrow the filter or pick fewer "
    "context entries."
)


class _ContextSet:
    """The finished rows of a filter with context, in ascending order (time,
    then id; rows without a time first - exactly ``ORDER BY timestamp ASC, id
    ASC``).  Newest first is this list read backwards.

    ids     ``array('q')`` of row ids
    times   the parallel times (None for the first ``nulls`` entries)
    flags   ``bytearray``: 1 for a match, 0 for a context row
    """

    __slots__ = ("ids", "times", "flags", "nulls")

    def __init__(self, found):
        self.ids = array("q", (row[0] for row in found))
        self.times = [row[1] for row in found]
        self.flags = bytearray(1 if row[2] else 0 for row in found)
        self.nulls = 0

        while self.nulls < len(self.times) and self.times[self.nulls] is None:
            self.nulls += 1

    def newest_dated(self):
        """The newest stored time that starts with a date, or None."""
        for i in range(len(self.times) - 1, self.nulls - 1, -1):
            value = self.times[i]

            if isinstance(value, str) and _DATE_START.match(value):
                return value

        return None

    def index_of_time(self, target, order):
        """Position of a time: newest first = rows newer than it; oldest
        first = rows older than it (rows without a time count there)."""
        if order == "desc":
            return len(self.ids) - bisect_right(self.times, target, self.nulls)

        return bisect_left(self.times, target, self.nulls)

    def index_of_row(self, stamp, row_id, order):
        """Rows that come before the row (``stamp``, ``row_id``)."""
        low = bisect_left(self.times, stamp, self.nulls)
        high = bisect_right(self.times, stamp, self.nulls)

        if order == "desc":
            return len(self.ids) - bisect_right(self.ids, row_id, low, high)

        return bisect_left(self.ids, row_id, low, high)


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
    ``logview.db`` and keeps it across restarts by default, so an
    investigation resumes at once; ``clear_on_start=True`` empties it for a
    fresh start.  Emptying is only allowed for ``logview.db``.  App sessions
    also take an exclusive lock (``logview.lock``) that is held until
    ``close()``; if another one holds it, ``AlreadyRunningError`` is raised
    and nothing is deleted.

    ``records=True`` (the app mode) also attaches the auto-saved Workspace
    (``workspace.json``): the open sources, typed filter, chips, time range,
    saved filters in use, context size and row order.  The sources are
    restored at start, so opening an already loaded file is not repeated.
    """

    def __init__(
        self,
        app_dir=None,
        *,
        db_name=None,
        fresh_db=False,
        instance_lock=False,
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

        if fresh_db or instance_lock:
            self._lock = _InstanceLock(self.app_dir / LOCK_NAME)

        self._workspace_lock = threading.Lock()
        self._workspace_stamp = 0  # newest state that was handed to save_workspace
        # Live Tail is owned by the session (one flag for every tab); Ingest
        # only asks it whether to keep polling.
        self._tail_lock = threading.Lock()
        self._tail_enabled = False
        self.workspace = WorkspaceStore(self.app_dir) if records else None

        # The active Workspace is read before the database is opened: a named
        # Workspace (``workspace_id``) keeps its rows in its own ``<id>.db``,
        # so a restart resumes the right Log Store.
        self.workspace_state = (
            self.workspace.load() if self.workspace is not None else WorkspaceState()
        )

        if (
            records
            and name == paths.LOGVIEW_DB_NAME
            and not fresh_db
            and self.workspace_state.workspace_id
        ):
            named_db = (
                paths.workspaces_dir(self.app_dir)
                / f"{self.workspace_state.workspace_id}.db"
            )

            if named_db.is_file():
                db_path = named_db

        self.db_path = db_path

        try:
            if fresh_db:
                _empty_database_file(db_path)

            self.db = Database(db_path, fast=fast, records=records)

            if fresh_db:
                self.db.clear()  # in case a leftover file could not be deleted

                if self.workspace is not None:
                    self.workspace.clear()  # a fresh start has no old sources

            self.parsers = ParserRegistry(paths.parser_dir(self.app_dir))
            # the app (records mode) gets the new filter language; the plain
            # session keeps logp.py's, which the reference tests compare with
            self.filters = AppFilterEngine() if records else FilterEngine()
            self._ctx_cache = OrderedDict()  # see _match_ids
            self._ctx_sets = OrderedDict()  # see _context_set
            self._ctx_lock = threading.Lock()
            self.highlight_rules = []
            callbacks = dict(ingest_callbacks)
            user_source_added = callbacks.get("on_source_added")
            user_sources_cleared = callbacks.get("on_sources_cleared")

            def on_source_added(source, parser_name):
                self._note_source(source, parser_name)

                if user_source_added is not None:
                    user_source_added(source, parser_name)

            def on_sources_cleared():
                if self.workspace is not None:
                    with self._workspace_lock:
                        self.workspace_state.sources = []

                if user_sources_cleared is not None:
                    user_sources_cleared()

            callbacks["on_source_added"] = on_source_added
            callbacks["on_sources_cleared"] = on_sources_cleared
            # The session owns Live Tail: every tab toggles the same flag.
            callbacks["live_tail"] = lambda: self.live_tail_enabled
            self.ingest = Ingest(
                self.db,
                self.parsers,
                records=records,
                source_offset_fn=self.source_offset_ms,
                **callbacks,
            )

            self._restore_known_sources()
        except BaseException:
            if self._lock:
                self._lock.release()
                self._lock = None
            raise

    @classmethod
    def for_app(cls, app_dir=None, *, clear_on_start=False, **ingest_callbacks):
        """Session of the NiceGUI app: own ``logview.db`` (kept across
        restarts unless ``clear_on_start`` is true), the auto-saved Workspace,
        fast storage (WAL, own read connection, paging up to 5000 rows) and
        records (line numbers, extra JSON fields, joined continuation lines)."""
        return cls(
            app_dir,
            db_name=paths.LOGVIEW_DB_NAME,
            fresh_db=clear_on_start,
            instance_lock=True,
            fast=True,
            records=True,
            **ingest_callbacks,
        )

    # ---- the auto-saved Workspace ----------------------------------------

    @property
    def live_tail_enabled(self):
        """True while the session's Live Tail should keep polling files."""
        with self._tail_lock:
            return self._tail_enabled

    def _max_stored_line(self, source):
        """The highest line number the Log Store holds for ``source`` (0 if
        none).  Used to number resumed tail rows on from the saved rows."""
        try:
            _, found = self.db.read_query(
                "SELECT MAX(line) FROM logs WHERE source = ?", [str(source)]
            )
        except sqlite3.Error:
            return 0

        if not found:
            return 0

        try:
            return int(found[0][0] or 0)
        except (TypeError, ValueError, OverflowError):
            return 0

    def set_live_tail(self, enabled):
        """Turn Live Tail on or off; return what happened (plain dict).

        Turning it on first seeds a tail position for every resumed source
        that the Log Store already holds but this process never loaded: the
        saved Workspace snapshot says how many bytes are already in the Log
        Store, so tail reads only what was appended afterwards (no duplicate
        rows).  The highest stored line number seeds ``line_counts`` so records
        mode continues line numbers seamlessly.

        A file that shrank / was rotated, or whose content changed in place
        while the app was closed, cannot be tailed safely: it is named in
        ``stale`` and left without a position so the user can reload it.

        Returns ``{"enabled": bool, "seeded": int, "stale": [paths]}``.
        """
        if not enabled:
            with self._tail_lock:
                self._tail_enabled = False

            return {"enabled": False, "seeded": 0, "stale": []}

        if self.ingest.cancel_event.is_set():
            return {"enabled": False, "seeded": 0, "stale": []}

        with self._workspace_lock:
            snapshots = {
                _source_key(entry.path): entry
                for entry in self.workspace_state.sources
                if isinstance(entry, WorkspaceSource) and entry.path
            }

        with self.ingest._state:
            untracked = [
                source
                for source in self.ingest.sources
                if source not in self.ingest.positions
            ]

        seeded = 0
        stale = []

        for source in untracked:
            if str(source).endswith(paths.COMPRESSED):
                continue  # tail never reads compressed files

            entry = snapshots.get(_source_key(source))
            saved_size = entry.size if entry is not None else None
            saved_mtime = entry.mtime_ns if entry is not None else None

            try:
                info = os.stat(source)
            except (OSError, ValueError, TypeError):
                stale.append(source)
                continue

            size = int(info.st_size)
            mtime = int(info.st_mtime_ns)

            if saved_size is None:
                # The snapshot could not read the file when it was opened:
                # start at the current end instead of re-reading old rows.
                offset = size
            elif size < int(saved_size):
                # Shrank / rotated while closed: its old rows in the Log
                # Store no longer line up with the file.  Let the user reload.
                stale.append(source)
                continue
            else:
                offset = int(saved_size)

                if (
                    size == offset
                    and saved_mtime is not None
                    and mtime != int(saved_mtime)
                ):
                    # Rewritten in place: no new bytes, but the stored rows may
                    # not match the file any more.  Do not tail from 0 (that
                    # would duplicate them); ask the user to reload instead.
                    stale.append(source)

            self.ingest.seed_position(
                source, offset, self._max_stored_line(source)
            )
            seeded += 1

        with self._tail_lock:
            self._tail_enabled = True

        self.ingest.start_tail()

        return {"enabled": True, "seeded": seeded, "stale": stale}

    def _note_source(self, source, parser_name):
        """Remember one source (with its size and mtime) in the Workspace."""
        if self.workspace is None:
            return

        entry = WorkspaceStore.snapshot_source(source, parser_name)
        key = _source_key(entry.path)

        with self._workspace_lock:
            sources = list(self.workspace_state.sources)

            for index, old in enumerate(sources):
                if _source_key(old.path) == key:
                    sources[index] = entry
                    break
            else:
                if len(sources) < MAX_SOURCES:
                    sources.append(entry)

            self.workspace_state.sources = sources

    def _restore_known_sources(self):
        """Put the open sources back into the loader (no re-parsing).

        The Workspace is the first choice; sources the Log Store already
        holds but the Workspace forgot (e.g. after an upgrade) are added with
        a fresh snapshot.  Marking them as seen also makes a later reload
        replace their rows instead of duplicating them.
        """
        if self.workspace is None:
            return

        with self._workspace_lock:
            remembered = list(self.workspace_state.sources)

        entries = []
        seen = set()

        for entry in remembered:
            if not isinstance(entry, WorkspaceSource) or not entry.path:
                continue

            key = _source_key(entry.path)

            if key in seen:
                continue

            seen.add(key)
            entries.append(entry)

        try:
            _, found = self.db.read_query(
                "SELECT source FROM logs "
                "WHERE source IS NOT NULL AND source != '' "
                "GROUP BY source"
            )
        except sqlite3.Error:
            found = []

        for row in found:
            source = str(row[0])
            key = _source_key(source)

            if key in seen:
                continue

            seen.add(key)
            entries.append(self.workspace.snapshot_source(source, DEFAULT_PARSER))

        with self._workspace_lock:
            self.workspace_state.sources = entries
            self.ingest.sources[:] = [entry.path for entry in entries]
            self.ingest.parsers.clear()
            self.ingest.parsers.update(
                {entry.path: entry.parser for entry in entries}
            )
            # A later reload must replace these rows, never add copies of them.
            self.ingest._seen.update(self.ingest.sources)

    def workspace_sources(self):
        """A copy of the source snapshots of the active Workspace."""
        with self._workspace_lock:
            return list(self.workspace_state.sources)

    def check_workspace_sources(self):
        """Ask the disk about every open source of the Workspace (phase #7).

        Returns one ``SourceStatus`` per source - ``"unchanged"``, ``"changed"``
        or ``"missing"`` - in the open order.  Only file metadata is read;
        nothing is loaded, deleted or written, and no problem raises.  Call it
        through ``run.io_bound`` so a slow disk never freezes the page.
        """
        if self.workspace is None:
            return []

        return check_sources(self.workspace_sources())

    def _workspace_entry(self, path):
        """The Workspace snapshot of ``path`` (same file in any spelling)."""
        key = _source_key(path)

        with self._workspace_lock:
            for entry in self.workspace_state.sources:
                if _source_key(entry.path) == key:
                    return entry

        return None

    def _listed_source(self, path):
        """The source list's own spelling of ``path``, or None."""
        key = _source_key(path)

        for source in list(self.ingest.sources):
            if _source_key(source) == key:
                return source

        return None

    # ---- per-file clock offsets (S10) ------------------------------------

    def source_offset_ms(self, source):
        """The clock offset (milliseconds) saved for ``source``, else 0.

        Any spelling of the path matches (case, slashes, relative or
        absolute), like the source list itself.  A value outside one year is
        treated as no offset.
        """
        try:
            key = _source_key(source)
        except (TypeError, ValueError):
            return 0

        offsets = getattr(self.workspace_state, "file_offsets", None)

        if not isinstance(offsets, dict):
            return 0

        for path, value in offsets.items():
            try:
                if _source_key(path) != key:
                    continue
            except (TypeError, ValueError):
                continue

            try:
                offset = int(value)
            except (TypeError, ValueError, OverflowError):
                return 0

            if offset == 0 or abs(offset) > MAX_OFFSET_MS:
                return 0

            return offset

        return 0

    def set_source_offset(
        self, source, offset_ms, cancel_event=None, on_progress=None
    ):
        """Shift every stored row of ``source`` by ``offset_ms`` (0 reverts).

        The rows are changed in one transaction by ``Database``; when a
        large source made it drop the full-text index, a background build is
        started here.  The saved Workspace keeps the offset, so rows loaded
        (or tailed) later are shifted at once.  Returns the dict of
        ``Database.set_source_offset``.  A database problem is raised; a
        cancel comes back as ``cancelled=True`` and changes nothing.
        """
        source = str(source)
        offset_ms = int(offset_ms or 0)
        result = self.db.set_source_offset(
            source,
            offset_ms,
            cancel_event=cancel_event,
            on_progress=on_progress,
        )

        if result.get("cancelled"):
            return result

        key = _source_key(source)

        with self._workspace_lock:
            # An older save that is still in flight must not put the state
            # from before this change back (it would lose the offset).
            self._workspace_stamp = time.monotonic_ns()
            offsets = {
                path: value
                for path, value in getattr(
                    self.workspace_state, "file_offsets", {}
                ).items()
                if _source_key(path) != key
            }

            if offset_ms != 0:
                offsets[source] = offset_ms

            self.workspace_state.file_offsets = offsets

        self._invalidate_context_caches()

        if result.get("needs_fts_rebuild"):
            self.ingest.start_indexing()

        return result

    def _invalidate_context_caches(self):
        """Forget the remembered match lists and context sets (data changed)."""
        with self._ctx_lock:
            self._ctx_cache.clear()
            self._ctx_sets.clear()

    def _notify_refresh(self):
        """Tell every open tab that rows changed (the page marks its counts
        and chip facets dirty; it never touches a widget from here)."""
        on_refresh = getattr(self.ingest, "on_refresh", None)

        if callable(on_refresh):
            try:
                on_refresh()
            except Exception:
                pass  # a broken callback must not lose the change

    def reload_sources(self, paths):
        """Read named open sources again and replace only their rows.

        For every path that is open: the source's old rows are deleted (the
        Log Store keeps its full-text index consistent, see
        ``Database.delete_source``), the file is parsed again with the parser
        remembered in the Workspace, its new end position is saved for tail,
        and its ``size`` / ``mtime_ns`` snapshot is refreshed and written to
        ``workspace.json``.  Rows of every other source are left untouched.

        This runs in the caller's thread (use ``run.io_bound`` from a page);
        it never raises.  A file that cannot be read is skipped and keeps its
        old snapshot, so a later check still offers it.  Nothing is done while
        a load is running (the loader owns the file list then) or after the
        session started closing.  Returns the paths that were reloaded.
        """
        if isinstance(paths, (str, os.PathLike)):
            paths = [paths]

        wanted = {
            _source_key(path)
            for path in (paths or [])
            if isinstance(path, (str, os.PathLike)) and str(path)
        }

        if not wanted or self.ingest.busy or self.ingest.cancel_event.is_set():
            return []

        entries = []

        for entry in self.workspace_sources():
            if _source_key(entry.path) in wanted:
                entries.append(entry)
                wanted.discard(_source_key(entry.path))

        # A plain session (no Workspace file) still knows its sources.
        for source in list(self.ingest.sources):
            key = _source_key(source)

            if key in wanted:
                parser = self.ingest.parsers.get(source, DEFAULT_PARSER)
                entries.append(WorkspaceSource(str(source), parser))
                wanted.discard(key)

        reloaded = []

        for entry in entries:
            source = self._listed_source(entry.path) or entry.path

            if check_source_status(entry).status == STATUS_MISSING:
                continue

            parser = entry.parser or self.ingest.parsers.get(source, DEFAULT_PARSER)
            self.ingest.parsers[source] = parser

            if self._listed_source(source) is None:
                self.ingest.sources.append(source)

            # _load_file deletes the old rows of a source it has seen; make
            # sure rows left by an earlier run are replaced too, never added.
            self.ingest._seen.add(source)
            written = [0, 0, 0]

            try:
                cut = self.ingest._load_file(source, written)
            except Exception:
                continue  # unreadable now: keep the snapshot for a retry

            if cut:
                continue

            self.ingest._cut.discard(source)
            self.ingest.save_position(source)
            self._note_source(source, parser)
            reloaded.append(source)

        if reloaded:
            self.save_workspace()
            self._invalidate_context_caches()
            self._notify_refresh()
            self.ingest.start_indexing()

        return reloaded

    def remove_source(self, path):
        """Forget one open source completely.

        Its rows leave the Log Store (and its full-text index), and its entry
        leaves the loader's source list / parser map / seen set, the tail
        positions and the Workspace; ``workspace.json`` is saved.  Every
        other source and the active filter stay as they are.  Returns True
        when the source was open.  Never raises.

        Nothing is done while a load is running (the loader owns the source
        list then).
        """
        key = _source_key(path)
        entry = self._workspace_entry(path)
        source = entry.path if entry is not None else self._listed_source(path)

        if source is None:
            return False

        if self.ingest.busy or self.ingest.cancel_event.is_set():
            return False

        with self.ingest._io_lock:
            self.db.delete_source(source)

            with self.ingest._state:
                self.ingest.sources[:] = [
                    listed
                    for listed in self.ingest.sources
                    if _source_key(listed) != key
                ]

                for mapping in (
                    self.ingest.parsers,
                    self.ingest.positions,
                    self.ingest.line_counts,
                ):
                    for listed in [
                        name for name in mapping if _source_key(name) == key
                    ]:
                        mapping.pop(listed, None)

                self.ingest._seen = {
                    listed for listed in self.ingest._seen if _source_key(listed) != key
                }
                self.ingest._cut = {
                    listed for listed in self.ingest._cut if _source_key(listed) != key
                }
                self.ingest._loaded_lines.pop(source, None)
                self.ingest._pending.pop(source, None)

            self.ingest.reader_end_forget(source)

        if self.workspace is not None:
            with self._workspace_lock:
                self.workspace_state.sources = [
                    entry
                    for entry in self.workspace_state.sources
                    if _source_key(entry.path) != key
                ]
                self.workspace_state.file_offsets = {
                    path: value
                    for path, value in getattr(
                        self.workspace_state, "file_offsets", {}
                    ).items()
                    if _source_key(path) != key
                }

            self.save_workspace()

        self._invalidate_context_caches()
        self._notify_refresh()

        return True

    def save_workspace(self, state=None, stamp=None):
        """Persist the current (or the given) Workspace state.  Never raises;
        the returned state carries a plain-language notice on a disk problem.

        ``stamp`` orders the calls: a save that was started for an older
        state (a slow background write, or a tab that is closing) is ignored
        once a newer state was handed in, so it can never put an older filter
        or an emptied Workspace back.  Without a stamp the call is taken as
        the newest.
        """
        if self.workspace is None:
            return None

        if stamp is None:
            stamp = time.monotonic_ns()

        with self._workspace_lock:
            if stamp < self._workspace_stamp:
                return self.workspace_state

            self._workspace_stamp = stamp

            if state is not None:
                self.workspace_state = state

            self.workspace_state = self.workspace.save(self.workspace_state)

            return self.workspace_state

    def set_workspace_extras(
        self, *, file_colors=None, lenses=None, name=None, workspace_id=None
    ):
        """Update the per-file colours / lenses / name of the active state.

        The grid reads the colours from this state, so a colour change shows
        on the next block even before the background save has finished.
        """
        with self._workspace_lock:
            if file_colors is not None:
                self.workspace_state.file_colors = dict(file_colors)

            if lenses is not None:
                self.workspace_state.lenses = [dict(lens) for lens in lenses]

            if name is not None:
                self.workspace_state.name = str(name)

            if workspace_id is not None:
                self.workspace_state.workspace_id = str(workspace_id)

    def backup_log_store(self, dest_path):
        """Write a consistent copy of the active Log Store to ``dest_path``.

        SQLite's backup API reads the database (including rows still in the
        WAL file) under the writer lock, so the app keeps loading and the copy
        is never half-written.  Raises only the usual file errors; the caller
        (``NamedWorkspaceStore``) turns them into a plain message.
        """
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)

        with self.db.lock:
            target = sqlite3.connect(str(dest))

            try:
                self.db.db.backup(target)
                target.commit()
            finally:
                target.close()

    def switch_log_store(self, db_path, state=None):
        """Make another Log Store the active one (a saved Named Workspace).

        Running loads and the full-text index build are stopped first, the old
        database connections are closed, and a fresh ``Database`` (fast mode,
        records columns, its own read / count / facet connections) is opened.
        The loader's source list, parser map, tail positions and "seen" set
        are rebuilt from the Workspace state, and the context caches are
        cleared.  The new state is written to ``workspace.json`` so a restart
        resumes the same Named Workspace and its own database.

        Returns True on success, False when the new database could not be
        opened (the old one then stays active).  Safe to call through
        ``run.io_bound``; never called concurrently by the page.
        """
        new_path = Path(db_path)

        # Stop the loader at its next chunk and let the tail/index threads go.
        self.ingest.cancel_load()
        self.ingest.wait_idle()
        self.ingest.cancel_event.set()
        self.ingest.wait_idle()

        try:
            new_db = Database(new_path, fast=True, records=True)
        except (sqlite3.Error, OSError):
            # The old database was not touched: make the loader usable again.
            self.ingest.cancel_event = threading.Event()
            self.ingest._load_cancel = threading.Event()
            return False

        old_db = self.db
        self.db = new_db
        self.ingest.db = new_db
        self.db_path = new_path
        self.ingest.cancel_event = threading.Event()
        self.ingest._load_cancel = threading.Event()

        try:
            old_db.close()
        except (sqlite3.Error, OSError):
            pass

        self._invalidate_context_caches()

        with self._workspace_lock:
            if state is not None:
                self.workspace_state = state

            self._workspace_stamp = time.monotonic_ns()

            if self.workspace is not None:
                self.workspace_state = self.workspace.save(self.workspace_state)

            sources = list(self.workspace_state.sources)

        paths_list = [entry.path for entry in sources]

        with self.ingest._state:
            self.ingest.sources[:] = paths_list
            self.ingest.parsers.clear()
            self.ingest.positions.clear()
            self.ingest.line_counts.clear()
            self.ingest._pending.clear()
            self.ingest._loaded_lines.clear()
            self.ingest._cut.clear()

            for entry in sources:
                self.ingest.parsers[entry.path] = entry.parser

                if entry.size is not None:
                    self.ingest.positions[entry.path] = entry.size

            self.ingest._seen = set(paths_list)

        if self.db.records:
            try:
                _, found = self.db.read_query(
                    "SELECT source, MAX(line) FROM logs "
                    "WHERE line IS NOT NULL GROUP BY source"
                )
            except sqlite3.Error:
                found = []

            with self.ingest._state:
                self.ingest.line_counts.update(
                    {
                        str(source): int(number or 0)
                        for source, number in found
                        if source is not None
                    }
                )

        self._notify_refresh()
        return True

    def clear(self):
        """Start a new Workspace: empty the Log Store and the Workspace file.

        Saved filters and settings (the Global Library) are not touched.
        Returns the empty Workspace state.
        """
        self.db.clear()
        self.ingest.remove_all()

        if self.workspace is None:
            return WorkspaceState()

        with self._workspace_lock:
            # Older background saves must not refill the emptied Workspace.
            self._workspace_stamp = time.monotonic_ns()
            self.workspace_state = self.workspace.clear()

            return self.workspace_state

    @staticmethod
    def _clean_context(context):
        """The context size as an int, or None when it is not valid."""
        if isinstance(context, bool):
            return None

        try:
            context = int(context)
        except (TypeError, ValueError, OverflowError):
            return None

        return context if 0 <= context <= CONTEXT_MAX else None

    def _match_ids(self, where, params, run):
        """The ids of the rows a filter matches, or None when there are more
        than ``CONTEXT_MAX_MATCHES``.  The answer is remembered per filter
        and per state of the data (``Database.version``), so a new context
        size or a page does not search the whole table again; any change of
        the data (a load, a tail, a reload) makes it fresh again."""
        key = (where, tuple(params), self.db.version)

        with self._ctx_lock:
            if key in self._ctx_cache:
                self._ctx_cache.move_to_end(key)
                return self._ctx_cache[key]

        _, found = run(
            f"SELECT id FROM logs WHERE {where} LIMIT ?",
            [*params, CONTEXT_MAX_MATCHES + 1],
        )
        ids = None if len(found) > CONTEXT_MAX_MATCHES else [row[0] for row in found]

        with self._ctx_lock:
            self._ctx_cache[key] = ids
            self._ctx_cache.move_to_end(key)

            while len(self._ctx_cache) > CONTEXT_CACHE_SIZE:
                self._ctx_cache.popitem(last=False)

        return ids

    def _context_set(self, where, params, context, run):
        """``(set, note)`` for a filter with context.

        ``set`` is a ``_ContextSet`` (the finished rows, built once per
        filter, size and state of the data and then remembered), or None when
        the plain filter applies: no context asked for or no filter (note
        ""), or the view is capped (note says why: more than
        ``CONTEXT_MAX_MATCHES`` matches, or more than ``CONTEXT_MAX_ROWS``
        rows with context).  ``run`` is the caller's own connection.

        The window is by row id inside one file: one worker loads one file
        at a time, so a file's ids run on without gaps.  Known limit: tail
        batches of other files that arrive during the first load can leave id
        gaps inside a file, so fewer than N entries may show at such a batch
        boundary.  ``+r.source`` keeps SQLite on the primary key range
        instead of the source index; the ids go in as one bound JSON text
        and the sizes are bound too."""
        if context <= 0 or not where:
            return None, ""

        key = (where, tuple(params), self.db.version, context)

        with self._ctx_lock:
            if key in self._ctx_sets:
                self._ctx_sets.move_to_end(key)
                return self._ctx_sets[key]

        ids = self._match_ids(where, params, run)

        if ids is None:
            answer = (None, CONTEXT_CAPPED_NOTE)
        else:
            # CROSS JOIN keeps SQLite from reordering the loops: the matches
            # are the outer loop, each one reads a small primary-key range
            # (the match's file is looked up by id, per match)
            _, found = run(
                "WITH m(id) AS MATERIALIZED (SELECT value FROM json_each(?)), "
                "ctx(cid, is_match) AS (SELECT r.id, MAX(r.id = m.id) "
                "FROM m CROSS JOIN logs AS ms ON ms.id = m.id "
                "CROSS JOIN logs AS r ON r.id BETWEEN m.id - ? AND m.id + ? "
                "AND +r.source IS ms.source GROUP BY r.id) "
                "SELECT ctx.cid, logs.timestamp, ctx.is_match "
                "FROM ctx CROSS JOIN logs ON logs.id = ctx.cid "
                "ORDER BY timestamp ASC, id ASC LIMIT ?",
                [json.dumps(ids), context, context, CONTEXT_MAX_ROWS + 1],
            )

            if len(found) > CONTEXT_MAX_ROWS:
                answer = (None, CONTEXT_TOO_MANY_NOTE)
            else:
                answer = (_ContextSet(found), "")

        with self._ctx_lock:
            self._ctx_sets[key] = answer
            self._ctx_sets.move_to_end(key)

            while len(self._ctx_sets) > CONTEXT_SET_CACHE_SIZE:
                self._ctx_sets.popitem(last=False)

        return answer

    def _row_item(self, row):
        source = row["source"]
        overrides = getattr(self.workspace_state, "file_colors", None)
        item = {
            "id": row["id"],
            "time": row["timestamp"],
            "level": row["level"],
            "file": _file_name(source),
            "source": source,
            "message": row["message"],
        }

        # The colour tag belongs to the app's grid; a plain session keeps the
        # exact row shape of logp.py (the reference the dual-run tests compare).
        if self.db.records and isinstance(source, str) and source:
            item["file_color"] = colors.file_color(
                source, overrides if isinstance(overrides, dict) else None
            )

        if self.db.records:
            item["line"] = row["line"]
            item["extra"] = row["extra"]

            try:
                raw_time = row["raw_timestamp"]
            except (IndexError, KeyError):
                raw_time = None

            if raw_time:
                item["raw_time"] = raw_time

        return item

    def _context_page(self, cset, offset, limit, order):
        """The rows ``offset..offset+limit`` of a context set in the given
        order, fetched by id in one query (the order is the set's)."""
        total = len(cset.ids)

        if order == "asc":
            picks = range(min(offset, total), min(total, offset + limit))
        else:
            top = total - offset
            picks = range(top - 1, max(0, top - limit) - 1, -1) if top > 0 else range(0)

        wanted = [cset.ids[i] for i in picks]

        if not wanted:
            return []

        columns = "id, timestamp, level, source, message"

        if self.db.records:
            columns += ", line, extra, raw_timestamp"

        _, found = self.db.read_query(
            f"SELECT {columns} FROM logs WHERE id IN (SELECT value FROM json_each(?))",
            [json.dumps(wanted)],
        )
        by_id = {row["id"]: row for row in found}
        rows = []

        for i in picks:
            row = by_id.get(cset.ids[i])  # a row deleted meanwhile is skipped

            if row is not None:
                item = self._row_item(row)
                item["is_match"] = bool(cset.flags[i])
                rows.append(item)

        return rows

    def search(
        self, filter_text="", offset=0, limit=ROW_LIMIT, order="desc", context=0
    ):
        """Rows matching a filter, newest first (``order="desc"``, the
        default, same order and filter language as logp.py) or oldest first
        (``"asc"``).  An empty filter means all rows.

        Never raises: a bad filter, order or paging value gives ``error``
        text.  ``offset`` / ``limit`` are clamped to sane maximums.  Filter
        values are bound as SQL parameters; ``order`` is checked against a
        fixed list and only ever picks one of two fixed SQL texts.

        ``context`` > 0 (with a filter): every match plus that many entries
        before and after it in the same file; each row then has ``is_match``.
        ``context_capped`` / ``context_note`` say when the plain filter was
        used instead because the view would be too big.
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

        context = self._clean_context(context)

        if context is None:
            return SearchResult(error="The context size is not valid.")

        where, params, error, detail = self._compile(filter_text)

        if error:
            return SearchResult(error=error, detail=detail)

        try:
            cset, note = self._context_set(where, params, context, self.db.read_query)

            if cset is not None:
                return SearchResult(rows=self._context_page(cset, offset, limit, order))

            columns = "id, timestamp, level, source, message"

            if self.db.records:
                columns += ", line, extra, raw_timestamp"

            sql = f"SELECT {columns} FROM logs"

            if where:
                sql += f" WHERE {where}"

            if order == "asc":
                sql += " ORDER BY timestamp ASC, id ASC LIMIT ? OFFSET ?"
            else:
                sql += " ORDER BY timestamp DESC, id DESC LIMIT ? OFFSET ?"

            _, found = self.db.read_query(sql, [*params, limit, offset])
        except (sqlite3.Error, OverflowError) as exc:
            return SearchResult(
                error="The database could not answer this search. Try a "
                "simpler filter.",
                detail=repr(exc),
            )

        return SearchResult(
            rows=[self._row_item(row) for row in found],
            context_capped=bool(note),
            context_note=note,
        )

    def count(self, filter_text="", context=0):
        """Number of rows matching a filter (same filter language and WHERE
        as ``search``), with ``context`` entries around each match when asked
        for (same rows as ``search``).  Never raises: a bad filter gives
        ``error`` text.  ``context_capped`` tells that the plain filter was
        counted because the view would be too big."""
        context = self._clean_context(context)

        if context is None:
            return CountResult(error="The context size is not valid.")

        where, params, error, detail = self._compile(filter_text)

        if error:
            return CountResult(error=error, detail=detail)

        try:
            cset, note = self._context_set(where, params, context, self.db.count_query)

            if cset is not None:
                return CountResult(total=len(cset.ids))

            sql = "SELECT COUNT(*) FROM logs"

            if where:
                sql += f" WHERE {where}"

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

        return CountResult(
            total=found[0][0], context_capped=bool(note), context_note=note
        )

    def position_of_time(
        self, filter_text="", time_text="", order="desc", context=0
    ):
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

        context = self._clean_context(context)

        if context is None:
            return PositionResult(error="The context size is not valid.")

        where, params, error, detail = self._compile(filter_text)

        if error:
            return PositionResult(error=error, detail=detail)

        no_date = PositionResult(
            error="There are no rows with a date to jump to. "
            "Type the date too, e.g. 2026-12-02 10:30."
        )

        try:
            cset, _note = self._context_set(where, params, context, self.db.read_query)

            if cset is not None:
                if date is None:
                    newest = cset.newest_dated()

                    if not newest:
                        return no_date

                    date = newest[:10]

                target = f"{date} {last if order == 'desc' else first}"

                return PositionResult(
                    index=cset.index_of_time(target, order), target=target
                )

            base = " WHERE " + where if where else ""

            if date is None:
                glue = " AND " if where else " WHERE "
                _, found = self.db.read_query(
                    "SELECT MAX(timestamp) FROM logs" + base + glue
                    + "timestamp GLOB '" + _DATE_GLOB + "'",
                    params,
                )
                newest = found[0][0] if found else None

                if not newest:
                    return no_date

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

    def position_of_row(
        self, filter_text="", order="desc", timestamp="", row_id=0, context=0
    ):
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

        context = self._clean_context(context)

        if context is None:
            return PositionResult(error="The context size is not valid.")

        where, params, error, detail = self._compile(filter_text)

        if error:
            return PositionResult(error=error, detail=detail)

        if order == "desc":
            cond = "timestamp > ? OR (timestamp = ? AND id > ?)"
        else:
            cond = "timestamp IS NULL OR timestamp < ? OR (timestamp = ? AND id < ?)"

        try:
            cset, _note = self._context_set(where, params, context, self.db.read_query)

            if cset is not None:
                return PositionResult(
                    index=cset.index_of_row(timestamp, row_id, order),
                    target=timestamp,
                )

            glue = " AND (" if where else " WHERE ("
            base = " WHERE " + where if where else ""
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

    def check_filter(self, filter_text):
        """None when the filter text can be read, else the plain-language
        message (no database access)."""
        return self._compile(filter_text)[2]

    def facets(self):
        """How many rows each level and each file has, over ALL loaded rows
        (not narrowed by the current filter, so the chips keep showing what
        exists).  One GROUP BY each, on a read-only connection of its own (a
        page or a count never waits for it, nor it for them).  Never
        raises."""
        try:
            _, level_rows = self.db.facet_query(
                "SELECT level, COUNT(*) FROM logs GROUP BY level"
            )
            _, file_rows = self.db.facet_query(
                "SELECT source, COUNT(*) FROM logs GROUP BY source"
            )
        except (sqlite3.Error, OverflowError) as exc:
            return FacetResult(
                error="The database could not list the levels and files.",
                detail=repr(exc),
            )

        merged = {}

        for value, count in level_rows:  # NULL and "" are one group
            key = value if isinstance(value, str) else ""
            merged[key] = merged.get(key, 0) + count

        by_level = sorted(
            merged.items(), key=lambda item: (-levels.rank_of(item[0]), item[0])
        )
        merged = {}

        for value, count in file_rows:
            key = value if isinstance(value, str) else ""
            merged[key] = merged.get(key, 0) + count

        by_file = sorted(
            merged.items(), key=lambda item: (_file_name(item[0]).casefold(), item[0])
        )

        return FacetResult(levels=by_level, files=by_file)

    def newest_time(self):
        """The time of the newest row that has a date (canonical text), or
        None.  Never raises.  Used for "last 15 min" and for a time typed
        without a date."""
        try:
            # the index answers this at once; times start with a digit
            _, found = self.db.read_query(
                "SELECT MAX(timestamp) FROM logs "
                "WHERE timestamp >= '0' AND timestamp < ':'"
            )
            newest = found[0][0] if found else None

            if isinstance(newest, str) and _DATE_START.match(newest):
                return newest

            # odd times exist (they sort above digits): walk the index down
            # from the top to the first one that starts with a date
            _, found = self.db.read_query(
                "SELECT timestamp FROM logs WHERE timestamp GLOB '"
                + _DATE_GLOB + "' ORDER BY timestamp DESC LIMIT 1"
            )
            newest = found[0][0] if found else None
        except (sqlite3.Error, OverflowError):
            return None

        return newest if isinstance(newest, str) else None

    def row_by_id(self, row_id):
        """One row (``time``, ``level``, ``file``, ``source``, ``message``)
        or None.  Never raises.  The text is the whole stored message.  In
        records mode a shifted row also has ``raw_time`` (the file's own
        time)."""
        columns = "timestamp, level, source, message"

        if self.db.records:
            columns += ", raw_timestamp"

        try:
            _, found = self.db.read_query(
                f"SELECT {columns} FROM logs WHERE id = ?",
                [int(row_id)],
            )
        except (sqlite3.Error, OverflowError, TypeError, ValueError):
            return None

        if not found:
            return None

        row = found[0]
        item = {
            "time": row["timestamp"],
            "level": row["level"],
            "file": _file_name(row["source"]),
            "source": row["source"],
            "message": row["message"],
        }

        if self.db.records:
            raw_time = row["raw_timestamp"]

            if raw_time:
                item["raw_time"] = raw_time

        return item

    def index_progress(self):
        """Percent (0-99) of the full-text index build that is running over a
        big load, else None.  Never raises."""
        try:
            return self.db.fts_progress()
        except Exception:
            return None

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
            if filter_text.strip() and isinstance(self.filters, AppFilterEngine):
                # the full-text index (when built) only narrows the rows
                try:
                    hint = self.db.fts_hint()
                except Exception:
                    hint = None

                where, params = self.filters.compile(filter_text, fts=hint)
            else:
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
        ``CLOSE_TIMEOUT`` seconds), save the Workspace, close the database,
        release the lock."""
        with self._tail_lock:
            self._tail_enabled = False

        self.ingest.cancel()
        self.ingest.wait_idle()
        self.ingest.wait_tail()

        if self.workspace is not None:
            try:
                self.save_workspace()
            except Exception:  # closing must never fail on a workspace file
                pass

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
