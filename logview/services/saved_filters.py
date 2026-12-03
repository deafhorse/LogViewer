# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Saved filters and the filter history, kept in one small JSON file.

The file ``filters.json`` lives in the app data folder (next to the database).
It holds two lists: the filters the user saved by name, and the last applied
filter texts (the history).  Layout::

    {"version": 1,
     "filters": [{"name": "...", "text": "..."}],
     "history": ["...", {"text": "...", "label": "Errors"}]}

A history entry is a plain string for a typed filter (as in older files) or an
object with ``text`` and ``label`` when it was applied through a saved filter;
the label is the saved filter's name (or the names combined, e.g.
``"Errors + Warn"``).  Older files with only strings keep working.

Rules
-----
* The file is only ever read as data (``json.load``) - never executed.  Names
  and texts are plain strings; the UI shows them as plain text.
* Writes are atomic: a temp file in the same folder, then ``os.replace``.
* Every change reads the file again first, so two browser tabs (or two
  threads) do not overwrite each other's additions.  For the same entry the
  last write wins.
* A file that cannot be read is NOT deleted.  The store starts empty and says
  so (``StoreState.notice``).  Only an explicit user action (save, rename,
  delete) replaces a damaged file, and it first copies it to
  ``filters.json.damaged-<time>``, so nothing is lost.  History writes never
  touch a damaged, unreadable or newer-version file.
* Entries that cannot be used (too long, same name twice, over the cap) and
  unknown top-level keys are kept in the file and written back unchanged.
* One lock per file path is shared by every store object (every tab), and
  held for the whole read-change-write.
* Limits: ``MAX_FILTERS`` saved filters, names up to ``MAX_NAME`` characters,
  texts up to ``MAX_TEXT`` characters, ``MAX_HISTORY`` history entries.

No NiceGUI here; whether a saved text still compiles is checked by the page
with the session's filter engine.
"""

import json
import os
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field

from logview.core import paths

SCHEMA_VERSION = 1
MAX_FILTERS = 200
MAX_NAME = 80
MAX_TEXT = 4000
MAX_HISTORY = 20
MAX_FILE_BYTES = 4 * 1024 * 1024
"""A bigger file is not read (the limits above allow about 1 MB)."""


class SavedFilterError(Exception):
    """A plain-language message for the user (name taken, limit reached, ...)."""


class NameExistsError(SavedFilterError):
    """The name is already used by another saved filter."""


@dataclass(frozen=True)
class SavedFilter:
    name: str
    text: str


@dataclass
class StoreState:
    filters: list = field(default_factory=list)  # [SavedFilter], in saved order
    history: list = field(default_factory=list)  # [str], newest first
    notice: str = ""  # shown to the user when the file could not be read fully
    history_labels: dict = field(default_factory=dict)  # filter text -> saved name


def clean_name(name):
    """The name as it will be stored; raises ``SavedFilterError``."""
    name = (name if isinstance(name, str) else "").strip()

    if not name:
        raise SavedFilterError("Type a name for the filter.")

    if len(name) > MAX_NAME:
        raise SavedFilterError(f"The name is too long (at most {MAX_NAME} characters).")

    if not name.isprintable():
        raise SavedFilterError("The name may not contain control characters or line breaks.")

    return name


def clean_text(text):
    """The filter text as it will be stored; raises ``SavedFilterError``."""
    text = (text if isinstance(text, str) else "").strip()

    if not text:
        raise SavedFilterError("There is no filter to save - the filter is empty.")

    if len(text) > MAX_TEXT:
        raise SavedFilterError(
            f"The filter is too long to save (at most {MAX_TEXT:,} characters)."
        )

    if "\x00" in text:
        raise SavedFilterError("The filter may not contain NUL characters.")

    return text


def clean_label(label):
    """A history label as it will be stored; "" when there is none.  A label
    is optional (a typed filter has none), so a bad value is dropped instead
    of raising; it is cut to ``MAX_NAME`` characters."""
    label = (label if isinstance(label, str) else "").strip()

    if not label or not label.isprintable():
        return ""

    return label[:MAX_NAME]


_LOCKS = {}
_LOCKS_GUARD = threading.Lock()
_RETRIES = 5
_RETRY_WAIT = 0.05
_KNOWN_KEYS = ("version", "filters", "history")


def _lock_for(path):
    """The one lock of a file (same lock for every store on that path)."""
    key = os.path.normcase(os.path.abspath(path))

    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


def _same(a, b):
    return a.casefold() == b.casefold()


@dataclass
class _Read:
    state: StoreState
    status: str = "ok"  # "ok", "damaged", "newer" or "unreadable"
    raw_bad: list = field(default_factory=list)  # entries not shown, kept as they are
    extras: dict = field(default_factory=dict)  # unknown top-level keys


class SavedFilterStore:
    """The file ``filters.json`` in ``app_dir``.  Safe to call from several
    threads and from several store objects on the same file; every method
    may block on the disk (call it through ``run.io_bound`` from a page)."""

    def __init__(self, app_dir=None):
        self.path = paths.filters_file(app_dir)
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
                    return _Read(StoreState(notice=self._damaged_notice()), "damaged")

                with open(self.path, "r", encoding="utf-8-sig") as handle:
                    data = json.load(handle)

                break
            except FileNotFoundError:
                return _Read(StoreState())
            except PermissionError:  # often only a short sharing violation
                if attempt + 1 < _RETRIES:
                    time.sleep(_RETRY_WAIT)
                    continue

                return _Read(StoreState(notice=self._busy_notice()), "unreadable")
            except OSError:
                return _Read(StoreState(notice=self._busy_notice()), "unreadable")
            except (ValueError, RecursionError):  # bad JSON or bad UTF-8
                return _Read(StoreState(notice=self._damaged_notice()), "damaged")

        if not isinstance(data, dict) or isinstance(data.get("version"), bool):
            return _Read(StoreState(notice=self._damaged_notice()), "damaged")

        version = data.get("version")

        if isinstance(version, int) and version > SCHEMA_VERSION:
            return _Read(
                StoreState(
                    notice=(
                        f"Saved filters ({self.path.name}) were made by a newer version "
                        "of this program - they are not shown and the file is read-only "
                        "here; it was left as it is."
                    )
                ),
                "newer",
            )

        if (
            version != SCHEMA_VERSION
            or not isinstance(data.get("filters", []), list)
            or not isinstance(data.get("history", []), list)
        ):
            return _Read(StoreState(notice=self._damaged_notice()), "damaged")

        filters = []
        raw_bad = []

        for entry in data.get("filters", []):
            try:
                name = clean_name(entry.get("name") if isinstance(entry, dict) else None)
                text = clean_text(entry.get("text"))
            except SavedFilterError:
                raw_bad.append(entry)
                continue

            if any(_same(name, f.name) for f in filters) or len(filters) >= MAX_FILTERS:
                raw_bad.append(entry)
                continue

            filters.append(SavedFilter(name, text))

        history = []
        history_labels = {}

        for entry in data.get("history", []):
            if isinstance(entry, str):
                text, label = entry, ""
            elif isinstance(entry, dict):
                text = entry.get("text")
                label = clean_label(entry.get("label"))
                text = text.strip() if isinstance(text, str) else ""
            else:
                continue

            if (
                isinstance(text, str)
                and text.strip()
                and len(text) <= MAX_TEXT
                and "\x00" not in text
                and text not in history
                and len(history) < MAX_HISTORY
            ):
                history.append(text)

                if label:
                    history_labels[text] = label

        notice = ""

        if raw_bad:
            notice = (
                f"{len(raw_bad)} saved filter(s) in {self.path.name} cannot be used "
                "(name or text too long, a name used twice, or over the limit). "
                "They are kept in the file but not shown."
            )

        extras = {k: v for k, v in data.items() if k not in _KNOWN_KEYS}

        return _Read(StoreState(filters, history, notice, history_labels), "ok", raw_bad, extras)

    def _damaged_notice(self):
        return (
            f"Saved filters could not be read ({self.path.name} is damaged) - "
            "starting with none; the file was left as it is. The next time you "
            f"save, rename or delete a filter a new file is started and the old "
            f"one is kept as {self.path.name}.damaged-<time>."
        )

    def _busy_notice(self):
        return (
            f"Saved filters could not be read right now ({self.path.name} is "
            "in use by another program) - try again in a moment."
        )

    # ---- changing -------------------------------------------------------

    def save(self, name, text, replace=False):
        """Add a saved filter (or, with ``replace``, change the text of the
        one with this name).  Raises ``NameExistsError`` when the name is
        taken and ``replace`` is false.  Returns the new state."""
        name = clean_name(name)
        text = clean_text(text)

        def change(filters, history, labels):
            for i, entry in enumerate(filters):
                if _same(entry.name, name):
                    if not replace:
                        raise NameExistsError(
                            f'A saved filter called "{entry.name}" already exists.'
                        )

                    filters[i] = SavedFilter(entry.name, text)
                    return

            if len(filters) >= MAX_FILTERS:
                raise SavedFilterError(
                    f"There are already {MAX_FILTERS} saved filters (the most "
                    "allowed). Delete one first."
                )

            filters.append(SavedFilter(name, text))

        return self._change(change)

    def rename(self, old, new):
        new = clean_name(new)

        def change(filters, history, labels):
            for i, entry in enumerate(filters):
                if _same(entry.name, old):
                    index = i
                    break
            else:
                raise SavedFilterError(
                    f'The saved filter "{old}" no longer exists (it was changed in another window).'
                )

            if any(j != index and _same(f.name, new) for j, f in enumerate(filters)):
                raise NameExistsError(f'A saved filter called "{new}" already exists.')

            filters[index] = SavedFilter(new, filters[index].text)

        return self._change(change)

    def delete(self, name):
        def change(filters, history, labels):
            filters[:] = [f for f in filters if not _same(f.name, name)]

        return self._change(change)

    def remember(self, text, label=""):
        """Put an applied filter text first in the history, with an optional
        label (the saved filter's name, or the names in use).  No empty text,
        no duplicates (the newest label wins), at most ``MAX_HISTORY``;
        nothing is written when it is already first with the same label.
        Never writes over a damaged, unreadable or newer-version file: it then
        skips quietly.  Returns the state."""
        text = (text if isinstance(text, str) else "").strip()
        label = clean_label(label)

        if not text or len(text) > MAX_TEXT or "\x00" in text:
            return self.load()

        def change(filters, history, labels):
            if history[:1] == [text] and labels.get(text, "") == label:
                return False

            history[:] = ([text] + [h for h in history if h != text])[:MAX_HISTORY]
            labels.pop(text, None)

            if label:
                labels[text] = label

            for stale in [t for t in labels if t not in history]:
                del labels[stale]

        return self._change(change, explicit=False)

    def _change(self, apply, explicit=True):
        with self._lock:
            read = self._read()

            if read.status != "ok":
                if not explicit:
                    return read.state  # history never touches such a file

                if read.status != "damaged":
                    raise SavedFilterError(read.state.notice)

            damaged = read.status == "damaged"
            filters = list(read.state.filters)
            history = list(read.state.history)
            labels = dict(read.state.history_labels)

            if apply(filters, history, labels) is False:
                return StoreState(filters, history, read.state.notice, labels)

            self._write(filters, history, labels, damaged, read.raw_bad, read.extras)

            return StoreState(filters, history, "", labels)

    def _write(self, filters, history, labels, damaged, raw_bad=(), extras=None):
        folder = self.path.parent
        data = dict(extras or {})
        data["version"] = SCHEMA_VERSION
        data["filters"] = [{"name": f.name, "text": f.text} for f in filters] + list(raw_bad)
        data["history"] = [
            {"text": text, "label": labels[text]} if labels.get(text) else text
            for text in history
        ]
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
            raise SavedFilterError(
                f"The saved filters file ({self.path.name}) is in use by another "
                "program, so it could not be written - try again in a moment."
            ) from None
        except OSError as exc:
            raise SavedFilterError(
                f"The saved filters could not be written to {self.path} "
                f"({exc.strerror or exc}). Check that the folder is writable."
            ) from None
        finally:
            if temp is not None:
                try:
                    os.unlink(temp)
                except OSError:
                    pass
