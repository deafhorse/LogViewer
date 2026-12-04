# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The shared result type of the Open / Save dialogs, and two small helpers.

Since ADR-0004 the operating system's own file dialogs are shown by the desktop
window (``window_dialog.py``).  That module returns the :class:`DialogResult`
defined here, so every caller handles one result type.

The old tkinter, kdialog and zenity pickers have been retired (ADR-0004,
superseding ADR-0002): they opened as separate windows that could end up behind
the browser tab.  Browser mode (``--browser``) and a window picker that cannot
answer use the in-app NiceGUI folder browser instead.

Contract
--------
A :class:`DialogResult` has one of three statuses:

* ``selected`` - the user picked something; ``paths`` holds the local paths.
* ``cancelled`` - the user closed the picker; callers do nothing.
* ``unavailable`` - no picker could answer (no desktop window, or the window
  picker failed).  Callers fall back to the in-app browser, so the app never
  dead-ends.
"""

from dataclasses import dataclass

SELECTED = "selected"
CANCELLED = "cancelled"
UNAVAILABLE = "unavailable"

DEFAULT_FILETYPES = (("Log files", "*.log"), ("All files", "*"))
"""What the save picker offers when the caller names no file types."""


@dataclass(frozen=True)
class DialogResult:
    """What a file picker returned: paths, a cancellation, or no picker."""

    status: str
    paths: tuple[str, ...] = ()
    message: str = ""

    @classmethod
    def picked(cls, paths):
        """A selection.  An empty selection counts as a cancellation."""
        cleaned = tuple(str(path) for path in paths if str(path))

        if not cleaned:
            return cls(CANCELLED)

        return cls(SELECTED, cleaned)

    @classmethod
    def cancel(cls):
        """The user closed the picker without choosing anything."""
        return cls(CANCELLED)

    @classmethod
    def not_available(cls, message=""):
        """No picker can be shown here; fall back to the in-app browser."""
        return cls(UNAVAILABLE, (), message)

    @property
    def ok(self):
        """True when the user picked at least one path."""
        return self.status == SELECTED

    @property
    def cancelled(self):
        """True when the user closed the picker; callers stay silent."""
        return self.status == CANCELLED

    @property
    def unavailable(self):
        """True when no picker is possible; callers use the in-app browser."""
        return self.status == UNAVAILABLE

    @property
    def path(self):
        """The single path (folder / save pickers), or None."""
        return self.paths[0] if self.paths else None


def _filetypes_or_default(filetypes):
    if not filetypes:
        return tuple(DEFAULT_FILETYPES)

    return tuple((str(label), str(pattern)) for label, pattern in filetypes)


def default_extension(filetypes):
    """``".log"`` from a ``("Log files", "*.log")`` entry, or ``""``.

    The window's save dialog does not complete a typed name by itself, so
    ``window_dialog.pick_save_path`` uses this to add the suffix.
    """
    for _label, pattern in _filetypes_or_default(filetypes):
        for part in str(pattern).split():
            if part.startswith("*.") and len(part) > 2:
                suffix = part[2:]

                if not any(char in suffix for char in "*?[]"):
                    return "." + suffix

    return ""
