# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Looking at the folders of this PC (for the "Browse..." dialog).

Only the file system is listed here; file contents are never read.  Problems
come back as ``BrowseError`` whose text says what happened and what to do.
"""

import os
import string
import sys
from dataclasses import dataclass
from pathlib import Path


class BrowseError(Exception):
    """A folder could not be listed.  ``str(error)`` is meant for the user."""


@dataclass(frozen=True)
class Entry:
    """One line of a folder listing.  ``size`` is in bytes (None for folders
    and for files whose size could not be read)."""

    name: str
    path: str
    is_dir: bool
    size: int | None = None


def roots():
    """Places to start browsing: existing drive letters on Windows, or ``/``
    and the user's home folder on other systems."""
    if sys.platform == "win32":
        listdrives = getattr(os, "listdrives", None)  # Python 3.12+, Windows

        if listdrives is not None:
            try:
                return [Entry(d, d, True) for d in listdrives()]
            except OSError:
                pass

        # Older fallback: probing a dead network drive can stall for a while.
        found = []

        for letter in string.ascii_uppercase:
            drive = f"{letter}:\\"

            try:
                if os.path.exists(drive):
                    found.append(Entry(drive, drive, True))
            except OSError:
                continue

        return found

    result = [Entry("/", "/", True)]

    try:
        home = Path.home()
    except (RuntimeError, KeyError, OSError):
        return result

    if str(home) != "/":
        result.append(Entry(str(home), str(home), True))

    return result


def _denied(path):
    return BrowseError(
        f"Access denied: {path}\nYou are not allowed to open this folder. "
        "Choose another folder or ask the owner for access."
    )


def _scan(path):
    """Entries of a folder as a list of ``os.DirEntry``; raises BrowseError.

    Uses ``os.scandir`` directly so each failure keeps its real cause on every
    Python version (newer versions make ``Path.exists`` hide access errors).
    """
    text = os.fspath(path) if not isinstance(path, str) else path

    if not text.strip():
        raise BrowseError(
            "No folder was given. Type a folder path or pick one from the list."
        )

    if len(text) == 2 and text[1] == ":" and text[0].isalpha():
        raise BrowseError(
            f"'{text}' is not a full path (a drive on its own means "
            f"'the current folder on that drive'). Type {text}\\ or pick the "
            "drive from the list."
        )

    try:
        with os.scandir(text) as it:
            return list(it)
    except FileNotFoundError:
        raise BrowseError(
            f"Folder not found: {path}\n"
            "Check the spelling, or go up and pick the folder from the list."
        ) from None
    except NotADirectoryError:
        raise BrowseError(
            f"This is a file, not a folder: {path}\n"
            "Open it as a file, or choose the folder that contains it."
        ) from None
    except PermissionError:
        raise _denied(path) from None
    except ValueError:
        raise BrowseError(
            f"This is not a usable path: {path}\n"
            "Check the spelling and try again."
        ) from None
    except OSError as exc:
        raise BrowseError(
            f"The folder could not be read: {path}\n{exc.strerror or exc}. "
            "Try again or choose another folder."
        ) from None


def list_dir(path):
    """List a folder: sub-folders first, then files, each sorted without
    regard to upper/lower case.  Returns a list of ``Entry``."""
    folders = []
    files = []

    for child in _scan(path):
        try:
            is_dir = child.is_dir()
        except OSError:
            is_dir = False

        full = os.path.join(os.fspath(path), child.name)

        if is_dir:
            folders.append(Entry(child.name, full, True))
            continue

        try:
            size = child.stat().st_size
        except OSError:
            size = None

        files.append(Entry(child.name, full, False, size))

    def key(entry):
        return (entry.name.casefold(), entry.name)

    folders.sort(key=key)
    files.sort(key=key)

    return folders + files


def files_in(folder):
    """All files below a folder, sub-folders included - the same rule as
    logp.py's "Open Directory" (``rglob("*")``, files only, in the order the
    file system returns them; logp.py does not sort).  Returns path strings."""
    _scan(folder)  # raises BrowseError for a bad folder
    root = Path(folder)

    try:
        return [str(p) for p in root.rglob("*") if p.is_file()]
    except PermissionError:
        raise BrowseError(
            f"Access denied: {folder}\nSome content of this folder cannot be "
            "read. Choose another folder or ask the owner for access."
        ) from None
    except OSError as exc:
        raise BrowseError(
            f"The folder could not be read: {folder}\n{exc.strerror or exc}. "
            "Try again or choose another folder."
        ) from None
