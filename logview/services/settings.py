# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The Global Library: personal settings that survive restarts and Clear all.

The file ``settings.json`` lives in the app data folder (next to
``filters.json`` and the database).  It holds the folders the user opened
recently and a few simple screen preferences.  Layout::

    {"version": 1,
     "recent_folders": ["...", "..."],   # newest first
     "recent_files": ["...", "..."],     # newest first
     "sidebar_visible": true,
     "sort_order": "desc",               # or "asc"
     "last_dialog_dir": "...",
     "theme": "system",                  # or "light" / "dark"
     "sidebar_width": 280,               # 180..520 pixels
     "drawer_height": 260,               # 140..600 pixels
     "drawer_tab": "detail",             # detail / chart / patterns / sql
     "density": "normal",                # compact / normal / preview
     "show_delta": false}                # merged-view Δt column

Rules (the same ones as ``saved_filters.py``)
---------------------------------------------
* The file is only ever read as data (``json.load``) - never executed.
* Writes are atomic: a temp file in the same folder, then ``os.replace``.
* Every change reads the file again first, so two browser tabs (or two
  threads) do not overwrite each other's changes.  One lock per file path is
  shared by every store object and held for the whole read-change-write.
* A file that cannot be read is NOT deleted and does not stop the program:
  ``load`` returns the defaults with a plain-language ``notice``.  Only an
  explicit change replaces a damaged file, and it first copies it to
  ``settings.json.damaged-<time>``, so nothing is lost.  A file that is in
  use by another program, or that was made by a newer version of the
  program, is never written over; the change is skipped and the state says
  why in ``notice``.
* Unknown top-level keys are kept and written back unchanged, so a future
  version can add fields without this one dropping them.
* Every field is validated on the way in: a bad value falls back to its
  default (or is left out of the list), it never breaks the page.
* Limits: ``MAX_RECENT_FOLDERS`` folders and ``MAX_RECENT_FILES`` files
  (each path up to ``MAX_PATH`` characters) and ``MAX_FILE_BYTES`` for the
  whole file.

No NiceGUI here; the page only calls these methods through ``run.io_bound``.
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from logview.core import paths

SCHEMA_VERSION = 1
MAX_RECENT_FOLDERS = 8
"""How many recently opened folders are kept (newest first)."""

MAX_RECENT_FILES = 12
"""How many recently opened files are kept (newest first)."""

MAX_PATH = 4096
"""Longest folder path that is stored (longer ones are ignored)."""

MAX_FILE_BYTES = 256 * 1024
"""A bigger file is not read (the limits above allow about 40 KB)."""

SETTINGS_NAME = "settings.json"

SORT_ORDERS = ("desc", "asc")
"""The only sort orders the grid knows (newest first / oldest first)."""

THEMES = ("system", "light", "dark")
"""The colour modes of the shell (system follows the desktop setting)."""

DENSITIES = ("compact", "normal", "preview")
"""The three fixed grid row heights (24 / 30 / 62 px)."""

DEFAULT_DENSITY = "normal"

SIDEBAR_MIN_WIDTH = 180
SIDEBAR_MAX_WIDTH = 520
DEFAULT_SIDEBAR_WIDTH = 280
"""The left rail + panel width in pixels (including the 44 px activity rail)."""

DRAWER_MIN_HEIGHT = 140
DRAWER_MAX_HEIGHT = 600
DEFAULT_DRAWER_HEIGHT = 260
"""The inspector drawer height in pixels."""

DRAWER_TABS = ("detail", "chart", "patterns", "sql")
"""The four inspector tabs; the active one is remembered."""

DEFAULT_DRAWER_TAB = "detail"

_RETRIES = 5
_RETRY_WAIT = 0.05
_KNOWN_KEYS = (
    "version",
    "recent_folders",
    "sidebar_visible",
    "sort_order",
    "last_dialog_dir",
    "theme",
    "sidebar_width",
    "drawer_height",
    "drawer_tab",
    "recent_files",
    "density",
    "show_delta",
)


@dataclass
class SettingsState:
    """What the page reads from the Global Library (a plain copy)."""

    recent_folders: list = field(default_factory=list)  # [str], newest first
    sidebar_visible: bool = True
    sort_order: str = "desc"
    last_dialog_dir: str = ""
    theme: str = "system"
    sidebar_width: int = DEFAULT_SIDEBAR_WIDTH
    drawer_height: int = DEFAULT_DRAWER_HEIGHT
    drawer_tab: str = DEFAULT_DRAWER_TAB
    recent_files: list = field(default_factory=list)  # [str], newest first
    density: str = DEFAULT_DENSITY  # compact / normal / preview
    show_delta: bool = False  # merged-view Δt column
    notice: str = ""  # plain-language warning; never stored in the file


def settings_file(app_dir=None):
    """Path of ``settings.json`` inside ``app_dir``."""
    return Path(app_dir if app_dir is not None else paths.default_app_dir()) / SETTINGS_NAME


def _clean_path(value):
    """A path as it is stored, or "" when it cannot be used."""
    value = (value if isinstance(value, str) else "").strip()

    if not value or len(value) > MAX_PATH or "\x00" in value:
        return ""

    return value


def _same_path(first, second):
    """Paths that the file system treats as one compare equal on Windows."""
    if sys.platform == "win32":
        return first.casefold() == second.casefold()

    return first == second


def _clamped_int(value, default, low, high):
    """A stored whole number inside ``low..high``, or ``default``."""
    if isinstance(value, bool) or not isinstance(value, int):
        return default

    return max(low, min(high, value))


def remember_path(recent, path, cap):
    """New recent list: ``path`` first, no duplicates, at most ``cap``."""
    path = _clean_path(path)

    if not path:
        return list(recent)

    kept = [p for p in recent if not _same_path(p, path)]
    return ([path] + kept)[:cap]


def clean_recent(entries, cap):
    """The usable entries of a stored list, in order, without duplicates."""
    result = []

    for entry in entries if isinstance(entries, list) else []:
        path = _clean_path(entry)

        if not path or any(_same_path(path, kept) for kept in result):
            continue

        result.append(path)

        if len(result) >= cap:
            break

    return result


def _remember_folder(recent, path):
    return remember_path(recent, path, MAX_RECENT_FOLDERS)


def _clean_recent(entries):
    return clean_recent(entries, MAX_RECENT_FOLDERS)


def _copy(state):
    return SettingsState(
        recent_folders=list(state.recent_folders),
        sidebar_visible=state.sidebar_visible,
        sort_order=state.sort_order,
        last_dialog_dir=state.last_dialog_dir,
        theme=state.theme,
        sidebar_width=state.sidebar_width,
        drawer_height=state.drawer_height,
        drawer_tab=state.drawer_tab,
        recent_files=list(state.recent_files),
        density=state.density,
        show_delta=state.show_delta,
        notice=state.notice,
    )


_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(path):
    """The one lock of a file (same lock for every store on that path)."""
    key = os.path.normcase(os.path.abspath(path))

    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


@dataclass
class _Read:
    state: SettingsState
    status: str = "ok"  # "ok", "damaged", "newer" or "unreadable"
    extras: dict = field(default_factory=dict)  # unknown top-level keys


class _WriteError(Exception):
    """A plain-language message for the user (kept inside this module)."""

    def __init__(self, notice):
        super().__init__(notice)
        self.notice = notice


class SettingsStore:
    """The file ``settings.json`` in ``app_dir``.  Safe to call from several
    threads and from several store objects on the same file; every method
    may block on the disk (call it through ``run.io_bound`` from a page).
    Changes never raise: a state with a ``notice`` says what went wrong."""

    def __init__(self, app_dir=None):
        self.path = settings_file(app_dir)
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
                    return _Read(SettingsState(notice=self._damaged_notice()), "damaged")

                with open(self.path, "r", encoding="utf-8-sig") as handle:
                    data = json.load(handle)

                break
            except FileNotFoundError:
                return _Read(SettingsState())
            except PermissionError:  # often only a short sharing violation
                if attempt + 1 < _RETRIES:
                    time.sleep(_RETRY_WAIT)
                    continue

                return _Read(SettingsState(notice=self._busy_notice()), "unreadable")
            except OSError:
                return _Read(SettingsState(notice=self._busy_notice()), "unreadable")
            except (ValueError, RecursionError):  # bad JSON or bad UTF-8
                return _Read(SettingsState(notice=self._damaged_notice()), "damaged")

        if not isinstance(data, dict) or isinstance(data.get("version"), bool):
            return _Read(SettingsState(notice=self._damaged_notice()), "damaged")

        version = data.get("version")

        if isinstance(version, int) and version > SCHEMA_VERSION:
            return _Read(SettingsState(notice=self._newer_notice()), "newer")

        if version != SCHEMA_VERSION:
            return _Read(SettingsState(notice=self._damaged_notice()), "damaged")

        # every field is optional and validated on its own: one bad value
        # falls back to its default without marking the whole file damaged
        sidebar_visible = data.get("sidebar_visible")

        if not isinstance(sidebar_visible, bool):
            sidebar_visible = True

        sort_order = data.get("sort_order")

        if sort_order not in SORT_ORDERS:
            sort_order = "desc"

        theme = data.get("theme")

        if theme not in THEMES:
            theme = "system"

        drawer_tab = data.get("drawer_tab")

        if drawer_tab not in DRAWER_TABS:
            drawer_tab = DEFAULT_DRAWER_TAB

        density = data.get("density")

        if density not in DENSITIES:
            density = DEFAULT_DENSITY

        show_delta = data.get("show_delta")

        if not isinstance(show_delta, bool):
            show_delta = False

        extras = {k: v for k, v in data.items() if k not in _KNOWN_KEYS}

        return _Read(
            SettingsState(
                recent_folders=_clean_recent(data.get("recent_folders")),
                sidebar_visible=sidebar_visible,
                sort_order=sort_order,
                last_dialog_dir=_clean_path(data.get("last_dialog_dir")),
                theme=theme,
                sidebar_width=_clamped_int(
                    data.get("sidebar_width"),
                    DEFAULT_SIDEBAR_WIDTH,
                    SIDEBAR_MIN_WIDTH,
                    SIDEBAR_MAX_WIDTH,
                ),
                drawer_height=_clamped_int(
                    data.get("drawer_height"),
                    DEFAULT_DRAWER_HEIGHT,
                    DRAWER_MIN_HEIGHT,
                    DRAWER_MAX_HEIGHT,
                ),
                drawer_tab=drawer_tab,
                recent_files=clean_recent(data.get("recent_files"), MAX_RECENT_FILES),
                density=density,
                show_delta=show_delta,
            ),
            "ok",
            extras,
        )

    def _damaged_notice(self):
        return (
            f"Settings could not be read ({self.path.name} is damaged) - "
            "starting with the defaults; the file was left as it is. The next "
            "time a setting changes a new file is started and the old one is "
            f"kept as {self.path.name}.damaged-<time>."
        )

    def _busy_notice(self):
        return (
            f"Settings could not be read right now ({self.path.name} is in "
            "use by another program) - try again in a moment."
        )

    def _newer_notice(self):
        return (
            f"Settings ({self.path.name}) were made by a newer version of "
            "this program - they are not used and the file is read-only here; "
            "it was left as it is."
        )

    # ---- changing -------------------------------------------------------

    def add_recent_folder(self, path):
        """Put ``path`` first in the recent folders (no duplicates, capped).
        Nothing is written when it is already first.  Returns the state."""
        path = _clean_path(path)

        if not path:
            return self.load()

        def change(state):
            recent = _remember_folder(state.recent_folders, path)

            if recent == state.recent_folders:
                return False

            state.recent_folders = recent

        return self._change(change)

    def add_recent_file(self, path):
        """Put ``path`` first in the recent files (no duplicates, capped).
        Nothing is written when it is already first.  Returns the state."""
        path = _clean_path(path)

        if not path:
            return self.load()

        def change(state):
            recent = remember_path(state.recent_files, path, MAX_RECENT_FILES)

            if recent == state.recent_files:
                return False

            state.recent_files = recent

        return self._change(change)

    def set_theme(self, theme):
        """Store ``"system"``, ``"light"`` or ``"dark"``."""
        if theme not in THEMES:
            return self.load()

        def change(state):
            if state.theme == theme:
                return False

            state.theme = theme

        return self._change(change)

    def set_sidebar_width(self, width):
        """Store the sidebar width, clamped to the usable range."""
        if isinstance(width, bool) or not isinstance(width, int):
            return self.load()

        width = max(SIDEBAR_MIN_WIDTH, min(SIDEBAR_MAX_WIDTH, width))

        def change(state):
            if state.sidebar_width == width:
                return False

            state.sidebar_width = width

        return self._change(change)

    def set_drawer_height(self, height):
        """Store the inspector drawer height, clamped to the usable range."""
        if isinstance(height, bool) or not isinstance(height, int):
            return self.load()

        height = max(DRAWER_MIN_HEIGHT, min(DRAWER_MAX_HEIGHT, height))

        def change(state):
            if state.drawer_height == height:
                return False

            state.drawer_height = height

        return self._change(change)

    def set_drawer_tab(self, tab):
        """Store the active inspector tab."""
        if tab not in DRAWER_TABS:
            return self.load()

        def change(state):
            if state.drawer_tab == tab:
                return False

            state.drawer_tab = tab

        return self._change(change)

    def set_density(self, density):
        """Store ``"compact"``, ``"normal"`` or ``"preview"``."""
        if density not in DENSITIES:
            return self.load()

        def change(state):
            if state.density == density:
                return False

            state.density = density

        return self._change(change)

    def set_show_delta(self, enabled):
        """Store whether the merged-view Δt column is shown."""
        enabled = bool(enabled)

        def change(state):
            if state.show_delta == enabled:
                return False

            state.show_delta = enabled

        return self._change(change)

    def set_sidebar_visible(self, visible):
        """Store whether the sidebar is open.  Returns the state."""
        visible = bool(visible)

        def change(state):
            if state.sidebar_visible == visible:
                return False

            state.sidebar_visible = visible

        return self._change(change)

    def set_sort_order(self, order):
        """Store ``"desc"`` or ``"asc"``; anything else is ignored."""
        if order not in SORT_ORDERS:
            return self.load()

        def change(state):
            if state.sort_order == order:
                return False

            state.sort_order = order

        return self._change(change)

    def set_last_dialog_dir(self, path):
        """Store the folder the browse dialog was in ("" clears it)."""
        path = _clean_path(path)

        def change(state):
            if state.last_dialog_dir == path:
                return False

            state.last_dialog_dir = path

        return self._change(change)

    def _change(self, update):
        with self._lock:
            read = self._read()
            state = _copy(read.state)

            if read.status in ("newer", "unreadable"):
                return state  # never touch such a file

            # a damaged file is replaced by a fresh one - but the old one is
            # copied to settings.json.damaged-<time> first (see _write)
            if update(state) is False:
                return state

            try:
                self._write(state, damaged=read.status == "damaged", extras=read.extras)
            except _WriteError as exc:
                state.notice = exc.notice
                return state

            state.notice = ""
            return state

    def _write(self, state, damaged=False, extras=None):
        folder = self.path.parent
        data = dict(extras or {})
        data["version"] = SCHEMA_VERSION
        data["recent_folders"] = list(state.recent_folders)
        data["sidebar_visible"] = state.sidebar_visible
        data["sort_order"] = state.sort_order
        data["last_dialog_dir"] = state.last_dialog_dir
        data["theme"] = state.theme
        data["sidebar_width"] = state.sidebar_width
        data["drawer_height"] = state.drawer_height
        data["drawer_tab"] = state.drawer_tab
        data["recent_files"] = list(state.recent_files)
        data["density"] = state.density
        data["show_delta"] = state.show_delta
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
        except PermissionError:
            raise _WriteError(
                f"The settings file ({self.path.name}) is in use by another "
                "program, so it could not be written - try again in a moment."
            ) from None
        except OSError as exc:
            raise _WriteError(
                f"The settings could not be written to {self.path} "
                f"({exc.strerror or exc}). Check that the folder is writable."
            ) from None
        finally:
            if temp is not None:
                try:
                    os.unlink(temp)
                except OSError:
                    pass
