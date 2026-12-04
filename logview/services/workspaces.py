# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Named Workspaces: a saved investigation with its own Log Store.

Each saved Workspace lives in ``workspaces/`` inside the application folder:

    index.json           metadata of every saved Workspace (atomic writes)
    <id>.json            the full WorkspaceState
    <id>.db              a clean SQLite copy of the Log Store at save time

The SQLite copy is made with ``sqlite3.Connection.backup()``, so a running
WAL database is snapshotted consistently (a plain file copy is not).  The
copy is written to ``<id>.db.tmp`` first and then moved into place with
``os.replace``; the JSON and the index use the same atomic-write rules as the
other stores.  A damaged index is copied to ``index.json.damaged-<time>``
before a new one is written and is never silently deleted.

Nothing here raises for a disk problem: the caller gets ``None``, an empty
list or ``False`` and can show a plain-language message.  No NiceGUI here.
"""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from logview.core import paths
from logview.services import workspace as workspace_mod
from logview.services.workspace import (
    MAX_NAME,
    WorkspaceStore,
    _clean_name,
    _clean_state,
    _clean_workspace_id,
    _lock_for,
)

INDEX_NAME = "index.json"
"""File name of the named-Workspace index inside ``workspaces``."""

MAX_INDEX_BYTES = 256 * 1024
_RETRIES = 5
_RETRY_WAIT = 0.05
_SAFE_ID = re.compile(r"[0-9A-Za-z_-]+")


@dataclass(frozen=True)
class NamedWorkspaceSummary:
    """One card / menu entry of a saved Workspace."""

    id: str
    name: str
    updated_at: str
    source_count: int
    db_bytes: int = 0


def format_bytes(size):
    """A short, human-readable disk size (``1.2 MB``)."""
    try:
        size = max(0, int(size))
    except (TypeError, ValueError, OverflowError):
        size = 0

    if size < 1024:
        return f"{size} B"

    for unit in ("KB", "MB", "GB"):
        size /= 1024.0

        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}"

    return f"{size:.1f} GB"


class _NamedStateStore(WorkspaceStore):
    """``WorkspaceStore`` for one named ``<id>.json`` instead of workspace.json.

    Reuses the reading, validation, atomic-write and damaged-backup rules of
    the active Workspace file, only with another path.
    """

    def __init__(self, path):
        self.path = Path(path)
        self._lock = _lock_for(self.path)


class NamedWorkspaceStore:
    """The saved Named Workspaces inside ``app_dir``.

    Every method may block on the disk, so a page calls it through
    ``run.io_bound``.  It is safe to use from several threads: the whole
    read-check-write of the index is covered by one shared per-file lock.
    """

    def __init__(self, app_dir=None):
        self.app_dir = Path(app_dir if app_dir is not None else paths.default_app_dir())
        self.directory = paths.workspaces_dir(self.app_dir)
        self.index_path = self.directory / INDEX_NAME
        self._lock = _lock_for(self.index_path)

    # ---- reading ---------------------------------------------------------

    def list_workspaces(self):
        """Every saved Workspace, in index order (never raises)."""
        try:
            entries, _status = self._read_index()
            summaries = []

            for entry in entries:
                workspace_id = entry["id"]
                state_path = self._state_path(workspace_id)

                if not state_path.is_file():
                    continue

                summaries.append(
                    NamedWorkspaceSummary(
                        id=workspace_id,
                        name=entry["name"],
                        updated_at=entry["updated_at"],
                        source_count=entry["source_count"],
                        db_bytes=self._db_bytes(workspace_id),
                    )
                )

            return summaries
        except (OSError, ValueError, TypeError):
            return []

    def load_workspace(self, workspace_id):
        """``(WorkspaceState, db_path)`` for a saved id, or ``None``."""
        workspace_id = _clean_workspace_id(workspace_id)

        if not workspace_id:
            return None

        state_path = self._state_path(workspace_id)
        db_path = self._db_path(workspace_id)

        if not state_path.is_file() or not db_path.is_file():
            return None

        try:
            state = _NamedStateStore(state_path).load()
        except (OSError, ValueError, TypeError):
            return None

        return state, db_path

    # ---- writing ---------------------------------------------------------

    def save_workspace(
        self,
        name,
        state,
        source_db_conn_or_path,
        workspace_id=None,
    ):
        """Save a Workspace under ``name``; ``None`` when it cannot be saved.

        ``source_db_conn_or_path`` is the active Log Store: a
        ``sqlite3.Connection`` or a file path.  The copy is WAL-safe because
        it uses SQLite's own backup API.  A new Workspace gets a safe id made
        from the name plus a short hash; an existing one can be overwritten by
        passing its ``workspace_id``.
        """
        raw_name = name.strip() if isinstance(name, str) else ""

        if not raw_name or len(raw_name) > MAX_NAME:
            return None

        clean_name = _clean_name(raw_name)

        if not clean_name:
            return None

        with self._lock:
            entries, status = self._read_index()

            if status == "unreadable":
                return None  # never replace a file another program is using

            workspace_id = (
                _clean_workspace_id(workspace_id)
                if workspace_id is not None
                else self._new_id(clean_name)
            )

            if not workspace_id or not _SAFE_ID.fullmatch(workspace_id):
                return None

            prepared = _clean_state(state)
            prepared.name = clean_name
            prepared.workspace_id = workspace_id

            try:
                self.directory.mkdir(parents=True, exist_ok=True)

                if not self._snapshot_database(
                    source_db_conn_or_path, self._db_path(workspace_id)
                ):
                    return None

                saved = _NamedStateStore(self._state_path(workspace_id)).save(prepared)

                if saved.notice:
                    return None
            except (OSError, ValueError, TypeError, sqlite3.Error):
                return None

            summary = NamedWorkspaceSummary(
                id=workspace_id,
                name=clean_name,
                updated_at=_stamp(),
                source_count=len(prepared.sources),
                db_bytes=self._db_bytes(workspace_id),
            )

            # newest first; one entry per id
            entries = [entry for entry in entries if entry["id"] != workspace_id]
            entries.insert(0, _summary_entry(summary))

            try:
                self._write_index(entries, damaged=status == "damaged")
            except (OSError, ValueError, TypeError):
                return None

            return summary

    def rename_workspace(self, workspace_id, new_name):
        """Give a saved Workspace another name; ``None`` when it is missing."""
        workspace_id = _clean_workspace_id(workspace_id)
        raw_name = new_name.strip() if isinstance(new_name, str) else ""

        if not workspace_id or not raw_name or len(raw_name) > MAX_NAME:
            return None

        clean_name = _clean_name(raw_name)

        if not clean_name:
            return None

        with self._lock:
            entries, status = self._read_index()

            if status == "unreadable":
                return None

            entry = next(
                (item for item in entries if item["id"] == workspace_id), None
            )

            if entry is None:
                return None

            state_path = self._state_path(workspace_id)

            if not state_path.is_file():
                return None

            try:
                state_store = _NamedStateStore(state_path)
                state = state_store.load()
                state.name = clean_name
                state.workspace_id = workspace_id
                saved = state_store.save(state)

                if saved.notice:
                    return None
            except (OSError, ValueError, TypeError):
                return None

            entry["name"] = clean_name
            entry["updated_at"] = _stamp()

            try:
                self._write_index(entries, damaged=status == "damaged")
            except (OSError, ValueError, TypeError):
                return None

            return NamedWorkspaceSummary(
                id=workspace_id,
                name=clean_name,
                updated_at=entry["updated_at"],
                source_count=entry["source_count"],
                db_bytes=self._db_bytes(workspace_id),
            )

    def delete_workspace(self, workspace_id):
        """Remove a saved Workspace and its Log Store; False on a problem."""
        workspace_id = _clean_workspace_id(workspace_id)

        if not workspace_id:
            return False

        with self._lock:
            entries, status = self._read_index()

            if status == "unreadable":
                return False

            remaining = [entry for entry in entries if entry["id"] != workspace_id]
            had_entry = len(remaining) != len(entries)
            found_file = False
            failed = False

            for path in (
                self._state_path(workspace_id),
                self._db_path(workspace_id),
                self._db_path(workspace_id).with_name(f"{workspace_id}.db-wal"),
                self._db_path(workspace_id).with_name(f"{workspace_id}.db-shm"),
            ):
                for attempt in range(_RETRIES):
                    try:
                        found_file = found_file or path.exists()
                        path.unlink(missing_ok=True)
                        break
                    except PermissionError:  # a virus scanner has it open
                        if attempt + 1 == _RETRIES:
                            failed = True
                        else:
                            time.sleep(_RETRY_WAIT)
                    except OSError:
                        failed = True
                        break

            try:
                self._write_index(remaining, damaged=status == "damaged")
            except (OSError, ValueError, TypeError):
                failed = True

            return (had_entry or found_file) and not failed

    # ---- paths -----------------------------------------------------------

    def _state_path(self, workspace_id):
        return self.directory / f"{workspace_id}.json"

    def _db_path(self, workspace_id):
        return self.directory / f"{workspace_id}.db"

    def _db_bytes(self, workspace_id):
        total = 0

        for path in (
            self._db_path(workspace_id),
            self._db_path(workspace_id).with_name(f"{workspace_id}.db-wal"),
            self._db_path(workspace_id).with_name(f"{workspace_id}.db-shm"),
        ):
            try:
                total += path.stat().st_size
            except OSError:
                pass

        return total

    def _new_id(self, name):
        slug = re.sub(r"[^0-9a-z]+", "-", name.casefold()).strip("-")[:40] or "workspace"
        used = {entry["id"] for entry in self.list_workspaces()}
        salt = 0

        while True:
            digest = hashlib.blake2b(
                f"{name}\x00{time.time_ns()}\x00{salt}".encode("utf-8"),
                digest_size=4,
            ).hexdigest()
            candidate = f"{slug}-{digest}"

            if candidate not in used and not self._state_path(candidate).exists():
                return candidate

            salt += 1

    # ---- the SQLite snapshot --------------------------------------------

    def _snapshot_database(self, source, destination):
        """Copy the Log Store to ``destination`` with SQLite's backup API."""
        destination = Path(destination)
        temp = destination.with_name(destination.name + ".tmp")

        for path in (
            temp,
            temp.with_name(temp.name + "-wal"),
            temp.with_name(temp.name + "-shm"),
        ):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

        source_conn = None
        target = None
        close_source = False

        try:
            if isinstance(source, sqlite3.Connection):
                source_conn = source
            else:
                source_path = Path(source)

                if not source_path.is_file():
                    return False

                source_conn = sqlite3.connect(str(source_path))
                close_source = True

            target = sqlite3.connect(str(temp))
            source_conn.backup(target)
            target.commit()
        except (OSError, sqlite3.Error, ValueError, TypeError):
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass

            return False
        finally:
            if target is not None:
                try:
                    target.close()
                except sqlite3.Error:
                    pass

            if source_conn is not None and close_source:
                try:
                    source_conn.close()
                except sqlite3.Error:
                    pass

        # A stale WAL next to the old main file must never be replayed into
        # the fresh copy: remove the target's sidecars before the replace.
        for suffix in ("-wal", "-shm"):
            try:
                destination.with_name(destination.name + suffix).unlink(missing_ok=True)
            except OSError:
                pass

        try:
            os.replace(temp, destination)
        except OSError:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass

            return False

        return True

    # ---- the index file --------------------------------------------------

    def _read_index(self):
        """``(entries, status)``; a damaged / missing file is never deleted."""
        data = None

        for attempt in range(_RETRIES):
            try:
                if self.index_path.stat().st_size > MAX_INDEX_BYTES:
                    return [], "damaged"

                with open(self.index_path, "r", encoding="utf-8-sig") as handle:
                    data = json.load(handle)

                break
            except FileNotFoundError:
                return [], "ok"
            except PermissionError:
                if attempt + 1 < _RETRIES:
                    time.sleep(_RETRY_WAIT)
                    continue

                return [], "unreadable"
            except OSError:
                return [], "unreadable"
            except (ValueError, RecursionError):
                return [], "damaged"

        if not isinstance(data, list):
            return [], "damaged"

        entries = []
        seen = set()

        for item in data:
            if not isinstance(item, dict):
                continue

            workspace_id = _clean_workspace_id(item.get("id"))

            if not workspace_id or workspace_id in seen:
                continue

            seen.add(workspace_id)
            entries.append(
                {
                    "id": workspace_id,
                    "name": _clean_name(item.get("name")) or workspace_id,
                    "updated_at": workspace_mod._text(item.get("updated_at"), 40),
                    "source_count": max(
                        0,
                        int(item.get("source_count"))
                        if isinstance(item.get("source_count"), int)
                        and not isinstance(item.get("source_count"), bool)
                        else 0,
                    ),
                }
            )

        return entries, "ok"

    def _write_index(self, entries, damaged=False):
        folder = self.index_path.parent
        temp = None

        try:
            folder.mkdir(parents=True, exist_ok=True)

            if damaged and self.index_path.is_file():
                stamp = time.strftime("%Y%m%d-%H%M%S")
                shutil.copy2(
                    self.index_path,
                    folder / f"{self.index_path.name}.damaged-{stamp}",
                )

            handle, temp = tempfile.mkstemp(
                dir=folder, prefix=self.index_path.name + ".", suffix=".tmp"
            )

            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump(entries, out, ensure_ascii=False, indent=1)
                out.flush()
                os.fsync(out.fileno())

            for attempt in range(_RETRIES):
                try:
                    os.replace(temp, self.index_path)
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


def _summary_entry(summary):
    return {
        "id": summary.id,
        "name": summary.name,
        "updated_at": summary.updated_at,
        "source_count": summary.source_count,
    }


def _stamp():
    return time.strftime("%Y-%m-%dT%H:%M:%S")
