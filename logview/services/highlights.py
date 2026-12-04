# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The Global Library of highlight presets, kept in one small JSON file.

The file ``highlights.json`` lives in the app data folder (next to
``settings.json`` and ``filters.json``).  It holds the reusable highlight
rules: colour, pattern, mode and scope.  The Workspace's own ad-hoc rules are
kept in memory on the page; the one-click "Save to Global Library" promotes a
copy here.

Rules (the same ones as ``settings.py`` and ``saved_filters.py``)
-----------------------------------------------------------------
* The file is only ever read as data (``json.load``) - never executed.
* Writes are atomic: a temp file in the same folder, then ``os.replace``.
* Every change reads the file again first, so two browser tabs (or two
  threads) do not overwrite each other.  One lock per file path is shared by
  every store object and held for the whole read-change-write.
* A damaged file is NOT deleted and does not stop the program: ``load``
  returns no rules with a plain-language ``notice``.  Only an explicit change
  replaces it, and that first copies it to ``highlights.json.damaged-<time>``.
  A file in use by another program, or made by a newer version, is never
  written over.
* Unknown top-level keys are kept and written back unchanged.
* Every rule is validated on the way in: an unusable entry is left out (the
  file itself is not rewritten just for that).

No NiceGUI here; the page calls these methods through ``run.io_bound``.
"""

import json
import os
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from logview.core import paths
from logview.core.highlight import (
    AppHighlightRule,
    MAX_REGEX_CHARS,
    is_valid_hex,
)

SCHEMA_VERSION = 1
HIGHLIGHTS_NAME = "highlights.json"
MAX_RULES = 500
"""How many Global Library presets are kept (older extra entries are ignored)."""
MAX_FILE_BYTES = 1024 * 1024
"""A bigger file is not read (the limits above allow well under this)."""

_RETRIES = 5
_RETRY_WAIT = 0.05
_KNOWN_KEYS = ("version", "rules")
_MUTABLE_FIELDS = (
    "pattern",
    "mode",
    "color",
    "scope",
    "case_sensitive",
    "enabled",
    "is_global",
)


class HighlightError(Exception):
    """A plain-language message for the user (duplicate id, ...)."""


@dataclass
class HighlightLibraryState:
    """What the page reads from the Global Library (a plain copy)."""

    rules: list = field(default_factory=list)  # [AppHighlightRule], in saved order
    notice: str = ""  # plain-language warning; never stored in the file


def highlights_file(app_dir=None):
    """Path of ``highlights.json`` inside ``app_dir``."""
    return (
        Path(app_dir if app_dir is not None else paths.default_app_dir())
        / HIGHLIGHTS_NAME
    )


def rule_to_dict(rule):
    """One rule as the JSON object that is written."""
    return {
        "id": rule.id,
        "pattern": rule.pattern,
        "mode": rule.mode,
        "color": rule.color,
        "scope": rule.scope,
        "case_sensitive": rule.case_sensitive,
        "enabled": rule.enabled,
        "is_global": rule.is_global,
    }


def rule_from_dict(entry):
    """A validated ``AppHighlightRule`` from stored data, or None."""
    if not isinstance(entry, dict):
        return None

    rule_id = entry.get("id")
    pattern = entry.get("pattern")

    if not isinstance(rule_id, str) or not rule_id.strip():
        return None

    if not isinstance(pattern, str) or not pattern.strip():
        return None

    if len(pattern) > MAX_REGEX_CHARS:
        return None

    color = entry.get("color", "#f59e0b")

    if not is_valid_hex(color):
        return None

    mode = entry.get("mode", "text")
    scope = entry.get("scope", "span")

    try:
        return AppHighlightRule(
            id=rule_id,
            pattern=pattern,
            mode=mode,
            color=color,
            scope=scope,
            case_sensitive=bool(entry.get("case_sensitive", False)),
            enabled=bool(entry.get("enabled", True)),
            is_global=bool(entry.get("is_global", True)),
        )
    except (TypeError, ValueError):
        return None


_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(path):
    """The one lock of a file (same lock for every store on that path)."""
    key = os.path.normcase(os.path.abspath(path))

    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


@dataclass
class _Read:
    state: HighlightLibraryState
    status: str = "ok"  # "ok", "damaged", "newer" or "unreadable"
    extras: dict = field(default_factory=dict)  # unknown top-level keys


class _WriteError(Exception):
    """A plain-language message for the user (kept inside this module)."""

    def __init__(self, notice):
        super().__init__(notice)
        self.notice = notice


class HighlightStore:
    """The file ``highlights.json`` in ``app_dir``.  Safe to call from several
    threads and from several store objects on the same file; every method may
    block on the disk (call it through ``run.io_bound`` from a page)."""

    def __init__(self, app_dir=None):
        self.path = highlights_file(app_dir)
        self._lock = _lock_for(self.path)

    # ---- reading --------------------------------------------------------

    def load(self):
        """The current Global Library state from disk.  Never raises."""
        with self._lock:
            return self._read().state

    def _read(self):
        data = None

        for attempt in range(_RETRIES):
            try:
                if self.path.stat().st_size > MAX_FILE_BYTES:
                    return _Read(
                        HighlightLibraryState(notice=self._damaged_notice()),
                        "damaged",
                    )

                with open(self.path, "r", encoding="utf-8-sig") as handle:
                    data = json.load(handle)

                break
            except FileNotFoundError:
                return _Read(HighlightLibraryState())
            except PermissionError:  # often only a short sharing violation
                if attempt + 1 < _RETRIES:
                    time.sleep(_RETRY_WAIT)
                    continue

                return _Read(
                    HighlightLibraryState(notice=self._busy_notice()),
                    "unreadable",
                )
            except OSError:
                return _Read(
                    HighlightLibraryState(notice=self._busy_notice()),
                    "unreadable",
                )
            except (ValueError, RecursionError):  # bad JSON or bad UTF-8
                return _Read(
                    HighlightLibraryState(notice=self._damaged_notice()),
                    "damaged",
                )

        if not isinstance(data, dict) or isinstance(data.get("version"), bool):
            return _Read(
                HighlightLibraryState(notice=self._damaged_notice()),
                "damaged",
            )

        version = data.get("version")

        if isinstance(version, int) and version > SCHEMA_VERSION:
            return _Read(
                HighlightLibraryState(notice=self._newer_notice()), "newer"
            )

        if version != SCHEMA_VERSION:
            return _Read(
                HighlightLibraryState(notice=self._damaged_notice()),
                "damaged",
            )

        entries = data.get("rules", [])

        if not isinstance(entries, list):
            return _Read(
                HighlightLibraryState(notice=self._damaged_notice()),
                "damaged",
            )

        rules = []
        seen = set()

        for entry in entries:
            rule = rule_from_dict(entry)

            if rule is None or rule.id in seen:
                continue

            seen.add(rule.id)
            rules.append(rule)

            if len(rules) >= MAX_RULES:
                break

        extras = {key: value for key, value in data.items() if key not in _KNOWN_KEYS}

        return _Read(HighlightLibraryState(rules=rules), "ok", extras)

    def _damaged_notice(self):
        return (
            f"Highlights could not be read ({self.path.name} is damaged) - "
            "starting without presets; the file was left as it is. The next "
            "time a highlight changes a new file is started and the old one "
            f"is kept as {self.path.name}.damaged-<time>."
        )

    def _busy_notice(self):
        return (
            f"Highlights could not be read right now ({self.path.name} is in "
            "use by another program) - try again in a moment."
        )

    def _newer_notice(self):
        return (
            f"Highlights ({self.path.name}) were made by a newer version of "
            "this program - they are not used and the file is read-only here; "
            "it was left as it is."
        )

    # ---- changing -------------------------------------------------------

    @staticmethod
    def _check_rule(rule):
        """Refuse text that could never be shown or stored consistently."""
        if not rule.pattern.strip():
            raise ValueError("A highlight needs a pattern.")

        if len(rule.pattern) > MAX_REGEX_CHARS:
            raise ValueError(
                f"The pattern is too long (at most {MAX_REGEX_CHARS} characters)."
            )

    def add(self, rule):
        """Append a rule.  A duplicate id is refused with ``HighlightError``.

        Everything in this file is a Global Library preset, so ``is_global``
        is set here even when the caller did not set it.
        """
        if not isinstance(rule, AppHighlightRule):
            raise TypeError("add() expects an AppHighlightRule")

        rule = replace(rule, is_global=True)
        self._check_rule(rule)

        def change(state):
            if any(existing.id == rule.id for existing in state.rules):
                raise HighlightError(
                    f"There is already a highlight with the id {rule.id!r}."
                )

            if len(state.rules) >= MAX_RULES:
                raise HighlightError(
                    f"The Global Library is full (at most {MAX_RULES} highlights)."
                )

            state.rules = [*state.rules, rule]

        return self._change(change)

    def update(self, rule_id, **changes):
        """Change named fields of one rule.  Unknown fields are refused."""
        if not changes:
            return self.load()

        unknown = [name for name in changes if name not in _MUTABLE_FIELDS]

        if unknown:
            raise ValueError(
                "These highlight fields cannot be changed: " + ", ".join(sorted(unknown))
            )

        def change(state):
            for index, rule in enumerate(state.rules):
                if rule.id != rule_id:
                    continue

                changed = replace(rule, **changes)
                self._check_rule(changed)

                if changed == rule:
                    return False

                state.rules = list(state.rules)
                state.rules[index] = changed
                return

            return False

        return self._change(change)

    def remove(self, rule_id):
        """Remove one rule (a missing id changes nothing)."""

        def change(state):
            kept = [rule for rule in state.rules if rule.id != rule_id]

            if len(kept) == len(state.rules):
                return False

            state.rules = kept

        return self._change(change)

    def toggle(self, rule_id, enabled):
        """Switch one rule on or off (a missing id changes nothing)."""
        enabled = bool(enabled)

        def change(state):
            for index, rule in enumerate(state.rules):
                if rule.id != rule_id:
                    continue

                if rule.enabled == enabled:
                    return False

                state.rules = list(state.rules)
                state.rules[index] = replace(rule, enabled=enabled)
                return

            return False

        return self._change(change)

    def _change(self, update):
        with self._lock:
            read = self._read()
            state = HighlightLibraryState(list(read.state.rules), read.state.notice)

            if read.status in ("newer", "unreadable"):
                return state  # never touch such a file

            if update(state) is False:
                return state  # nothing to write (also leaves a damaged file alone)

            try:
                self._write(
                    state,
                    damaged=read.status == "damaged",
                    extras=read.extras,
                )
            except _WriteError as exc:
                state.notice = exc.notice
                return state

            state.notice = ""
            return state

    def _write(self, state, damaged=False, extras=None):
        folder = self.path.parent
        data = dict(extras or {})
        data["version"] = SCHEMA_VERSION
        data["rules"] = [rule_to_dict(rule) for rule in state.rules[:MAX_RULES]]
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
                f"The highlights file ({self.path.name}) is in use by another "
                "program, so it could not be written - try again in a moment."
            ) from None
        except OSError as exc:
            raise _WriteError(
                f"The highlights could not be written to {self.path} "
                f"({exc.strerror or exc}). Check that the folder is writable."
            ) from None
        finally:
            if temp is not None:
                try:
                    os.unlink(temp)
                except OSError:
                    pass
