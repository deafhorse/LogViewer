# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The Global Library: personal settings that survive restarts and Clear all.

The file ``settings.json`` lives in the app data folder (next to
``filters.json`` and the database).  It holds the folders the user opened
recently and a few simple screen preferences.  Layout::

    {"version": 1,
     "recent_folders": ["...", "..."],   # newest first
     "sidebar_visible": true,
     "sort_order": "desc",               # or "asc"
     "last_dialog_dir": "..."}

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
* Limits: ``MAX_RECENT_FOLDERS`` folders (each up to ``MAX_PATH``
  characters) and ``MAX_FILE_BYTES`` for the whole file.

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

MAX_PATH = 4096
"""Longest folder path that is stored (longer ones are ignored)."""

MAX_FILE_BYTES = 256 * 1024
"""A bigger file is not read (the limits above allow about 40 KB)."""

SETTINGS_NAME = "settings.json"

SORT_ORDERS = ("desc", "asc")
"""The only sort orders the grid knows (newest first / oldest first)."""

_RETRIES = 5
_RETRY_WAIT = 0.05
_KNOWN_KEYS = (
    "version",
    "recent_folders",
    "sidebar_visible",
    "sort_order",
    "last_dialog_dir",
)


@dataclass
class SettingsState:
    """What the page reads from the Global Library (a plain copy)."""

    recent_folders: list = field(default_factory=list)  # [str], newest first
    sidebar_visible: bool = True
    sort_order: str = "desc"
    last_dialog_dir: str = ""
    notice: str = ""  # plain-language warning; never stored in the file


def settings_file(app_dir=None):
    """Path of ``settings.json`` inside ``app_dir``."""
    return Path(app_dir if app_dir is not None else paths.default_app_dir()) / SETTINGS_NAME


def _clean_path(value):
    """A folder path as it is stored, or "" when it cannot be used."""
    value = (value if isinstance(value, str) else "").strip()

    if not value or len(value) > MAX_PATH or "\x00" in value:
        return ""

    return value


def _same_path(first, second):
    """Folders that the file system treats as one compare equal on Windows."""
    if sys.platform == "win32":
        return first.casefold() == second.casefold()

    return first == second


def _remember_folder(recent, path):
    """New recent list: ``path`` first, no duplicates, at most the cap."""
    path = _clean_path(path)

    if not path:
        return list(recent)

    kept = [p for p in recent if not _same_path(p, path)]
    return ([path] + kept)[:MAX_RECENT_FOLDERS]


def _clean_recent(entries):
    """The usable entries of a stored list, in order, without duplicates."""
    result = []

    for entry in entries if isinstance(entries, list) else []:
        path = _clean_path(entry)

        if not path or any(_same_path(path, kept) for kept in result):
            continue

        result.append(path)

        if len(result) >= MAX_RECENT_FOLDERS:
            break

    return result


def _copy(state):
    return SettingsState(
        list(state.recent_folders),
        state.sidebar_visible,
        state.sort_order,
        state.last_dialog_dir,
        state.notice,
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

        extras = {k: v for k, v in data.items() if k not in _KNOWN_KEYS}

        return _Read(
            SettingsState(
                _clean_recent(data.get("recent_folders")),
                sidebar_visible,
                sort_order,
                _clean_path(data.get("last_dialog_dir")),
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
