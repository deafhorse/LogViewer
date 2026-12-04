# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The auto-saved Workspace: open sources and the filter bar of one investigation.

The file ``workspace.json`` lives in the app data folder, next to the Log Store
(``logview.db``) and the Global Library (``filters.json``).  It remembers what
the user was doing, so closing the app or rebooting the computer never loses an
in-progress investigation.  Layout::

    {"version": 1,
     "sources": [{"path": "...", "parser": "...", "size": 123, "mtime_ns": 456}],
     "filter_text": "...", "from_time": "...", "to_time": "...",
     "level_chips": {"mode": "hide", "items": ["DEBUG"]},
     "file_chips": {"mode": "only", "items": ["c:/logs/a.log"]},
     "extras": ["message=*needle*"],
     "saved_active": {"Errors": false},
     "saved_mode": "all",
     "context": 2,
     "order": "desc"}

Rules
-----
* The file is only ever read as data (``json.load``) - never executed.  Every
  value is a plain string, number, boolean or list of them; the UI shows them
  as plain text.
* Writes are atomic: a temp file in the same folder, then ``os.replace``.  A
  failure leaves the previous file exactly as it was.
* One lock per file path is shared by every store object (every browser tab),
  and held for the whole read-check-write.
* A file that cannot be read is NOT deleted.  The store starts empty and says
  so (``WorkspaceState.notice``).  A save then first copies the damaged file
  to ``workspace.json.damaged-<time>``, so nothing is lost.
* Unknown top-level keys are kept in the file and written back unchanged.
* A file made by a newer version of the program is left untouched (read-only
  here); its notice says so.
* Nothing here raises for a disk problem: the caller always gets a state, with
  a plain-language ``notice`` when the file could not be read or written.
* Limits: at most ``MAX_SOURCES`` sources, ``MAX_EXTRAS`` extra clauses and
  ``MAX_SAVED`` saved-filter names; the larger texts are cut or dropped.
* ``check_sources`` / ``check_source_status`` compare a saved snapshot with
  the disk when a Workspace is resumed (phase #7).  They only read file
  metadata, never the log content, and never raise.

No NiceGUI here: the page turns ``level_chips`` / ``file_chips`` into its own
chip objects and back.
"""

import json
import os
import re
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from logview.core import colors, paths
from logview.core.time_offset import MAX_OFFSET_MS
from logview.services.ingest import DEFAULT_PARSER

SCHEMA_VERSION = 1
WORKSPACE_NAME = "workspace.json"
"""File name of the auto-saved Workspace inside ``app_dir``."""

MAX_FILE_BYTES = 4 * 1024 * 1024
"""A bigger file is not read (the limits below allow far less)."""

MAX_SOURCES = 5000
MAX_TEXT = 4000
MAX_TIME = 200
MAX_PATH = 32767
MAX_EXTRAS = 100
MAX_CHIP_ITEMS = 1000
MAX_SAVED = 1000
MAX_NAME = 80
"""Longest Workspace or lens name the screen stores."""
MAX_LENSES = 8
"""Pinned Investigation Lenses per Workspace."""
MAX_COLUMNS = 64
"""Column layout entries kept per Workspace."""
MAX_COLUMN_WIDTH = 2000
"""Largest stored grid column width in pixels."""
MAX_WORKSPACE_ID = 64
"""Longest named-Workspace id (a safe file name part)."""

CONTEXT_CHOICES = (0, 2, 5, 10)
"""The context sizes the screen offers."""

ORDERS = ("desc", "asc")
"""The two row orders: newest first (default) and oldest first."""

CHIP_MODES = ("hide", "only")
"""A chip row either hides the named groups or shows only the named ones."""

_KNOWN_KEYS = (
    "version",
    "name",
    "workspace_id",
    "sources",
    "filter_text",
    "from_time",
    "to_time",
    "level_chips",
    "file_chips",
    "extras",
    "saved_active",
    "saved_mode",
    "context",
    "order",
    "lenses",
    "file_colors",
    "column_state",
    "file_offsets",
)

_LOCKS = {}
_LOCKS_GUARD = threading.Lock()
_RETRIES = 5
_RETRY_WAIT = 0.05
_SURROGATES = re.compile("[\ud800-\udfff]")  # JSON "\ud800" escapes load as these


def workspace_file(app_dir=None):
    """Path of the Workspace file inside ``app_dir``."""
    base = Path(app_dir if app_dir is not None else paths.default_app_dir())

    return base / WORKSPACE_NAME


@dataclass(frozen=True)
class WorkspaceSource:
    """One open log source and the snapshot taken when it was opened.

    ``size`` / ``mtime_ns`` make stale or missing files easy to spot later
    (phase #7); both are None when the disk could not tell.
    """

    path: str
    parser: str = DEFAULT_PARSER
    size: int | None = None
    mtime_ns: int | None = None


@dataclass
class WorkspaceState:
    """The active Workspace as it is saved and restored."""

    sources: list = field(default_factory=list)  # [WorkspaceSource], in open order
    filter_text: str = ""  # what is typed in the filter box
    from_time: str = ""
    to_time: str = ""
    level_chips: dict = field(
        default_factory=lambda: {"mode": "hide", "items": []}
    )  # {"mode": ..., "items": [...]}
    file_chips: dict = field(
        default_factory=lambda: {"mode": "hide", "items": []}
    )  # {"mode": ..., "items": [...]}
    extras: list = field(default_factory=list)  # [str], right-click clauses
    saved_active: dict = field(default_factory=dict)  # name -> negate (NOT)
    saved_mode: str = "all"  # "all" (AND) or "any" (OR)
    context: int = 0
    order: str = "desc"
    notice: str = ""  # shown to the user; never written to the file
    # S2 additions, kept after ``notice`` so an old positional call still works
    name: str = ""  # "" = the default unnamed active Workspace
    workspace_id: str = ""  # "" = logview.db; else a named Workspace id
    lenses: list = field(default_factory=list)  # pinned filters (max MAX_LENSES)
    file_colors: dict = field(default_factory=dict)  # source -> "#rrggbb"
    column_state: list = field(default_factory=list)  # column layout dicts
    file_offsets: dict = field(default_factory=dict)  # source path -> offset_ms
    """Per-file clock offsets (S10), in milliseconds within +-365 days; an
    absent / 0 entry means the file's own clock is used."""


def snapshot_source(path, parser=DEFAULT_PARSER):
    """``WorkspaceSource`` for a file, with its size and modification time.

    A path the disk cannot read (missing, permission, odd characters) gets
    ``None`` for both numbers; opening it is still remembered.
    """
    source = str(path)
    size = None
    mtime_ns = None

    try:
        info = os.stat(source)
        size = int(info.st_size)
        mtime_ns = int(info.st_mtime_ns)
    except (OSError, ValueError, OverflowError):
        pass

    return WorkspaceSource(source, str(parser or DEFAULT_PARSER), size, mtime_ns)


def _source_key(path):
    """What makes two spellings of a path the same file (case, slashes)."""
    return os.path.normcase(os.path.abspath(str(path)))


# ---- stale / missing files when a Workspace is resumed (phase #7) ----------

STATUS_UNCHANGED = "unchanged"
"""The file on disk still has the size and modification time that were saved."""

STATUS_CHANGED = "changed"
"""The file grew, shrank, rotated (new content, another size) or its
modification time moved since the Workspace was saved."""

STATUS_MISSING = "missing"
"""The file (or a folder on its way) is gone: only the cached rows are left."""

SOURCE_STATUSES = (STATUS_UNCHANGED, STATUS_CHANGED, STATUS_MISSING)


@dataclass(frozen=True)
class SourceStatus:
    """One open source checked against the disk.

    ``status`` is ``"unchanged"``, ``"changed"`` or ``"missing"``; it never
    says which happened for a reason (a changed size covers growth, shrink
    and rotation alike).
    """

    source: WorkspaceSource
    status: str = STATUS_UNCHANGED

    @property
    def path(self):
        return self.source.path

    @property
    def unchanged(self):
        return self.status == STATUS_UNCHANGED

    @property
    def changed(self):
        return self.status == STATUS_CHANGED

    @property
    def missing(self):
        return self.status == STATUS_MISSING


def check_source_status(source):
    """Compare one saved ``WorkspaceSource`` with the file on disk.

    Returns a ``SourceStatus``; never raises.  A path the disk cannot find
    (``FileNotFoundError`` / ``NotADirectoryError``) is ``"missing"``.  A
    file whose size or modification time differs from the snapshot is
    ``"changed"`` - that covers growth, a shrink/rotation and a plain
    modification.  A snapshot without numbers (the disk could not tell when
    it was saved) counts as ``"unchanged"`` while the file exists, so the
    user is not asked to reload what cannot be compared.
    """
    if not isinstance(source, WorkspaceSource):
        return SourceStatus(source, STATUS_UNCHANGED)

    try:
        info = os.stat(source.path)
    except (FileNotFoundError, NotADirectoryError, ValueError, TypeError):
        return SourceStatus(source, STATUS_MISSING)
    except (OSError, OverflowError):
        # A permission or sharing problem says nothing about the content;
        # do not nag the user or offer to remove a file that is still there.
        return SourceStatus(source, STATUS_UNCHANGED)

    if source.size is None or source.mtime_ns is None:
        return SourceStatus(source, STATUS_UNCHANGED)

    if int(info.st_size) != source.size or int(info.st_mtime_ns) != source.mtime_ns:
        return SourceStatus(source, STATUS_CHANGED)

    return SourceStatus(source, STATUS_UNCHANGED)


def check_sources(sources):
    """``[SourceStatus]`` for every source, in the same order.  Never raises."""
    return [
        check_source_status(source)
        for source in sources
        if isinstance(source, WorkspaceSource)
    ]


def _lock_for(path):
    """The one lock of a file (same lock for every store on that path)."""
    key = os.path.normcase(os.path.abspath(path))

    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


def _text(value, limit=MAX_TEXT):
    """A plain string no longer than ``limit`` (anything else -> "").

    Lone surrogates (they can come from a JSON ``\\ud800`` escape) become the
    replacement character, so the text can always be written back as UTF-8.
    """
    if not isinstance(value, str):
        return ""

    return _SURROGATES.sub("\ufffd", value.replace("\x00", "\ufffd"))[:limit]


def _positive_int(value):
    """A non-negative int (bools and anything else -> None)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None

    return value


def _json_safe(value):
    """The same JSON value with lone surrogates replaced (keys included)."""
    if isinstance(value, str):
        return _SURROGATES.sub("\ufffd", value)

    if isinstance(value, list):
        return [_json_safe(item) for item in value]

    if isinstance(value, dict):
        return {_json_safe(key): _json_safe(item) for key, item in value.items()}

    return value


def _clean_sources(value):
    """``[WorkspaceSource]`` from a JSON list; unusable entries are dropped."""
    sources = []
    seen = set()

    for entry in value if isinstance(value, list) else []:
        if isinstance(entry, WorkspaceSource):
            path, parser = entry.path, entry.parser
            size, mtime_ns = entry.size, entry.mtime_ns
        elif isinstance(entry, dict):
            path, parser = entry.get("path"), entry.get("parser")
            size, mtime_ns = entry.get("size"), entry.get("mtime_ns")
        else:
            continue

        path = _text(path, MAX_PATH).strip()

        if not path:
            continue

        key = _source_key(path)

        if key in seen or len(sources) >= MAX_SOURCES:
            continue

        seen.add(key)
        parser = _text(parser, MAX_TEXT).strip() or DEFAULT_PARSER
        sources.append(
            WorkspaceSource(
                path,
                parser,
                _positive_int(size),
                _positive_int(mtime_ns),
            )
        )

    return sources


def _clean_chips(value):
    """A canonical ``{"mode": "hide"|"only", "items": [str, ...]}`` dict.

    Tolerant on read: a plain list is a hide list, and the older shapes
    ``{"hidden": [...]}`` / ``{"only": [...]}`` are understood too.
    """
    mode = "hide"
    items = []

    if isinstance(value, (list, tuple)):
        items = list(value)
    elif isinstance(value, dict):
        raw_mode = value.get("mode")
        items = value.get("items", [])

        if not isinstance(items, list):
            items = []

        if isinstance(raw_mode, str) and raw_mode.strip().lower() in (
            "only",
            "show",
            "include",
        ):
            mode = "only"
        elif "only" in value and value.get("only") is not None:
            mode = "only"
            items = value.get("only") if isinstance(value.get("only"), list) else []
        elif "hidden" in value and not items:
            items = value.get("hidden") if isinstance(value.get("hidden"), list) else []
    else:
        return {"mode": "hide", "items": []}

    clean = []
    seen = set()

    for item in items:
        if not isinstance(item, str):
            continue

        item = _text(item)

        if item in seen or len(clean) >= MAX_CHIP_ITEMS:
            continue

        seen.add(item)
        clean.append(item)

    return {"mode": mode, "items": clean}


def _clean_saved_active(value):
    """``{name: bool}`` from a JSON object, in its order."""
    active = {}

    if not isinstance(value, dict):
        return active

    for name, negate in value.items():
        if not isinstance(name, str):
            continue

        name = _text(name)

        if not name or len(active) >= MAX_SAVED:
            continue

        active[name] = negate if isinstance(negate, bool) else bool(negate)

    return active


def _clean_context(value):
    """A context size the screen offers (anything else -> 0)."""
    if isinstance(value, bool) or not isinstance(value, int):
        return 0

    return value if value in CONTEXT_CHOICES else 0


def _clean_extras(value):
    """The right-click clauses as plain strings, in order."""
    extras = []

    for text in value if isinstance(value, list) else []:
        if not isinstance(text, str):
            continue

        text = _text(text)

        if text and len(extras) < MAX_EXTRAS:
            extras.append(text)

    return extras


def _clean_name(value):
    """A Workspace / lens name: one line, at most ``MAX_NAME`` characters."""
    return " ".join(_text(value, MAX_NAME).split())


def _clean_workspace_id(value):
    """A named-Workspace id that is safe as a file name part, or ""."""
    text = _text(value, MAX_WORKSPACE_ID).strip()

    if not text or not re.fullmatch(r"[0-9A-Za-z_-]+", text):
        return ""

    return text


def _clean_lenses(value):
    """``[{id, name, filter_text}]`` with unique ids, at most ``MAX_LENSES``."""
    lenses = []
    seen = set()

    for entry in value if isinstance(value, list) else []:
        if not isinstance(entry, dict):
            continue

        filter_text = _text(entry.get("filter_text"))

        if not filter_text.strip():
            continue

        lens_id = _clean_workspace_id(entry.get("id"))

        if not lens_id or lens_id in seen:
            number = len(lenses) + 1

            while f"lens-{number}" in seen:
                number += 1

            lens_id = f"lens-{number}"

        name = _clean_name(entry.get("name")) or _clean_name(filter_text)

        if lens_id in seen:
            continue

        seen.add(lens_id)
        lenses.append({"id": lens_id, "name": name, "filter_text": filter_text})

        if len(lenses) >= MAX_LENSES:
            break

    return lenses


def _clean_file_colors(value):
    """``{source path: "#rrggbb"}`` within ``MAX_SOURCES`` entries."""
    cleaned = {}

    for source, color in value.items() if isinstance(value, dict) else ():
        source = _text(source, MAX_PATH).strip()

        if not source or source in cleaned or not colors.is_valid_hex_color(color):
            continue

        cleaned[source] = color.lower()

        if len(cleaned) >= MAX_SOURCES:
            break

    return cleaned


def _clean_file_offsets(value):
    """``{source path: offset_ms}`` within one year of milliseconds.

    Values that are not whole numbers, booleans, 0 (no offset) and offsets
    beyond ``MAX_OFFSET_MS`` are dropped, so a damaged or hand-edited
    Workspace can never move a file by an absurd amount.
    """
    offsets = {}

    for source, offset in value.items() if isinstance(value, dict) else ():
        source = _text(source, MAX_PATH).strip()

        if not source or source in offsets:
            continue

        if isinstance(offset, bool) or not isinstance(offset, int):
            continue

        if offset == 0 or abs(offset) > MAX_OFFSET_MS:
            continue

        offsets[source] = offset

        if len(offsets) >= MAX_SOURCES:
            break

    return offsets


def _clean_column_state(value):
    """Grid column layout dicts (``colId`` / ``width`` / ``hide`` / ``pinned``)."""
    columns = []
    seen = set()

    for entry in value if isinstance(value, list) else []:
        if not isinstance(entry, dict):
            continue

        col_id = _text(entry.get("colId"), MAX_NAME).strip()

        if not col_id or col_id in seen:
            continue

        width = _positive_int(entry.get("width")) or 0
        pinned = entry.get("pinned")

        if pinned not in ("left", "right"):
            pinned = ""

        seen.add(col_id)
        columns.append(
            {
                "colId": col_id,
                "width": min(width, MAX_COLUMN_WIDTH),
                "hide": entry.get("hide") is True,
                "pinned": pinned,
            }
        )

        if len(columns) >= MAX_COLUMNS:
            break

    return columns


def _clean_state(state):
    """A copy of ``state`` with every value usable and inside the limits."""
    if not isinstance(state, WorkspaceState):
        state = WorkspaceState()

    return WorkspaceState(
        name=_clean_name(state.name),
        workspace_id=_clean_workspace_id(state.workspace_id),
        sources=_clean_sources(state.sources),
        filter_text=_text(state.filter_text),
        from_time=_text(state.from_time, MAX_TIME),
        to_time=_text(state.to_time, MAX_TIME),
        level_chips=_clean_chips(state.level_chips),
        file_chips=_clean_chips(state.file_chips),
        extras=_clean_extras(state.extras),
        saved_active=_clean_saved_active(state.saved_active),
        saved_mode=state.saved_mode if state.saved_mode in ("all", "any") else "all",
        context=_clean_context(state.context),
        order=state.order if state.order in ORDERS else "desc",
        lenses=_clean_lenses(state.lenses),
        file_colors=_clean_file_colors(state.file_colors),
        column_state=_clean_column_state(state.column_state),
        file_offsets=_clean_file_offsets(
            getattr(state, "file_offsets", {})
        ),
    )


@dataclass
class _Read:
    state: WorkspaceState
    status: str = "ok"  # "ok", "damaged", "newer" or "unreadable"
    extras: dict = field(default_factory=dict)  # unknown top-level keys


class WorkspaceStore:
    """The file ``workspace.json`` in ``app_dir``.

    Safe to call from several threads and from several store objects on the
    same file; every method may block on the disk (call it through
    ``run.io_bound`` from a page).
    """

    def __init__(self, app_dir=None):
        self.path = workspace_file(app_dir)
        self._lock = _lock_for(self.path)

    # ---- reading --------------------------------------------------------

    def load(self):
        """The current state from disk.  Never raises."""
        with self._lock:
            return self._read().state

    def _read(self):
        data = None

        for attempt in range(_RETRIES):
            try:
                if self.path.stat().st_size > MAX_FILE_BYTES:
                    return _Read(WorkspaceState(notice=self._damaged_notice()), "damaged")

                with open(self.path, "r", encoding="utf-8-sig") as handle:
                    data = json.load(handle)

                break
            except FileNotFoundError:
                return _Read(WorkspaceState())
            except PermissionError:  # often only a short sharing violation
                if attempt + 1 < _RETRIES:
                    time.sleep(_RETRY_WAIT)
                    continue

                return _Read(WorkspaceState(notice=self._busy_notice()), "unreadable")
            except OSError:
                return _Read(WorkspaceState(notice=self._busy_notice()), "unreadable")
            except (ValueError, RecursionError):  # bad JSON or bad UTF-8
                return _Read(WorkspaceState(notice=self._damaged_notice()), "damaged")

        if not isinstance(data, dict) or isinstance(data.get("version"), bool):
            return _Read(WorkspaceState(notice=self._damaged_notice()), "damaged")

        version = data.get("version")

        if isinstance(version, int) and version > SCHEMA_VERSION:
            return _Read(
                WorkspaceState(
                    notice=(
                        f"The workspace ({self.path.name}) was made by a newer "
                        "version of this program - it is not shown and the file "
                        "is read-only here; it was left as it is."
                    )
                ),
                "newer",
            )

        if version != SCHEMA_VERSION:
            return _Read(WorkspaceState(notice=self._damaged_notice()), "damaged")

        if not isinstance(data.get("sources", []), list):
            return _Read(WorkspaceState(notice=self._damaged_notice()), "damaged")

        state = WorkspaceState(
            name=_clean_name(data.get("name")),
            workspace_id=_clean_workspace_id(data.get("workspace_id")),
            sources=_clean_sources(data.get("sources", [])),
            filter_text=_text(data.get("filter_text")),
            from_time=_text(data.get("from_time"), MAX_TIME),
            to_time=_text(data.get("to_time"), MAX_TIME),
            level_chips=_clean_chips(data.get("level_chips")),
            file_chips=_clean_chips(data.get("file_chips")),
            extras=_clean_extras(data.get("extras")),
            saved_active=_clean_saved_active(data.get("saved_active")),
            saved_mode=(
                data.get("saved_mode") if data.get("saved_mode") in ("all", "any") else "all"
            ),
            context=_clean_context(data.get("context")),
            order=data.get("order") if data.get("order") in ORDERS else "desc",
            lenses=_clean_lenses(data.get("lenses")),
            file_colors=_clean_file_colors(data.get("file_colors")),
            column_state=_clean_column_state(data.get("column_state")),
            file_offsets=_clean_file_offsets(data.get("file_offsets")),
        )
        try:
            extras = {
                _json_safe(k): _json_safe(v)
                for k, v in data.items()
                if k not in _KNOWN_KEYS
            }
        except RecursionError:  # absurdly deep unknown data: start clean
            extras = {}

        return _Read(state, "ok", extras)

    def _damaged_notice(self):
        return (
            f"The workspace could not be read ({self.path.name} is damaged) - "
            "starting with an empty workspace; the file was left as it is. "
            "The next time the workspace is saved a new file is started and "
            f"the old one is kept as {self.path.name}.damaged-<time>."
        )

    def _busy_notice(self):
        return (
            f"The workspace could not be read right now ({self.path.name} is "
            "in use by another program) - starting with an empty workspace; "
            "try again in a moment."
        )

    # ---- changing -------------------------------------------------------

    def save(self, state):
        """Write ``state`` atomically.  Never raises: a disk problem comes
        back as a ``notice`` on the returned state, and the old file stays."""
        clean = _clean_state(state)

        with self._lock:
            read = self._read()

            if read.status in ("newer", "unreadable"):
                clean.notice = read.state.notice
                return clean

            try:
                self._write(clean, read.status == "damaged", read.extras)
            except (OSError, ValueError, TypeError) as exc:
                reason = getattr(exc, "strerror", None) or exc
                clean.notice = (
                    f"The workspace could not be saved to {self.path} "
                    f"({reason}). Check that the folder is writable."
                )

            return clean

    def clear(self):
        """Empty the Workspace (the Log Store is emptied by the session).
        Returns the empty state."""
        return self.save(WorkspaceState())

    def _write(self, state, damaged, extras=None):
        folder = self.path.parent
        data = dict(extras or {})
        data["version"] = SCHEMA_VERSION
        data["name"] = state.name
        data["workspace_id"] = state.workspace_id
        data["sources"] = [
            {
                "path": source.path,
                "parser": source.parser,
                "size": source.size,
                "mtime_ns": source.mtime_ns,
            }
            for source in state.sources
        ]
        data["filter_text"] = state.filter_text
        data["from_time"] = state.from_time
        data["to_time"] = state.to_time
        data["level_chips"] = {
            "mode": state.level_chips["mode"],
            "items": list(state.level_chips["items"]),
        }
        data["file_chips"] = {
            "mode": state.file_chips["mode"],
            "items": list(state.file_chips["items"]),
        }
        data["extras"] = list(state.extras)
        data["saved_active"] = dict(state.saved_active)
        data["saved_mode"] = state.saved_mode
        data["context"] = state.context
        data["order"] = state.order
        data["lenses"] = [
            {
                "id": lens["id"],
                "name": lens["name"],
                "filter_text": lens["filter_text"],
            }
            for lens in state.lenses
        ]
        data["file_colors"] = dict(state.file_colors)
        data["column_state"] = [dict(column) for column in state.column_state]
        data["file_offsets"] = dict(state.file_offsets)
        temp = None

        try:
            folder.mkdir(parents=True, exist_ok=True)

            if damaged:
                stamp = time.strftime("%Y%m%d-%H%M%S")
                shutil.copy2(self.path, folder / f"{self.path.name}.damaged-{stamp}")

            handle, temp = tempfile.mkstemp(
                dir=folder, prefix=self.path.name + ".", suffix=".tmp"
            )

            with os.fdopen(handle, "w", encoding="utf-8") as out:  # no BOM
                json.dump(data, out, ensure_ascii=False, indent=1)
                out.flush()
                os.fsync(out.fileno())

            for attempt in range(_RETRIES):
                try:
                    os.replace(temp, self.path)
                    break
                except PermissionError:  # a reader or a virus scanner has it open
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


# The helper is also reachable through the store, where most callers look
# for it first.
WorkspaceStore.snapshot_source = staticmethod(snapshot_source)
