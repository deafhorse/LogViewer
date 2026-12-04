# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Open Files / Open Folder / Save As through the desktop window's own dialogs.

In window mode (ADR-0004) NiceGUI owns a pywebview window, and that window can
show the operating system's file dialog itself.  These functions ask it for a
path and return the same :class:`native_dialog.DialogResult` that the tkinter
and kdialog/zenity providers return, so callers handle both the same way.

Every function is ``async`` and runs on the event loop (the window call is
already asynchronous), so the page never needs ``run.io_bound`` for it.

Browser-tab mode has no desktop window; :func:`is_available` is then False and
the callers keep using the ``native_dialog`` providers (ADR-0002).
"""

import asyncio
import re
from pathlib import Path

from nicegui import app

from logview.ui import native_dialog

ALL_FILES_FILTER = "All files (*.*)"

WINDOW_DIALOG_TIMEOUT = 600.0
"""Seconds to wait for the window's picker; a person may take minutes to choose."""

_PYWEBVIEW_FILTER = re.compile(
    r"^([\w ]+)\((\*(?:\.(?:\w+|\*))*(?:;\*(?:\.(?:\w+|\*))*)*)\)$"
)
"""The exact pattern pywebview uses in ``webview/util.py`` (``parse_file_type``).

pywebview raises ValueError for a filter that does not match, and that error
happens inside the window process: NiceGUI then never answers and the await
would hang.  So every filter is checked here first (see ``_ask``).
"""


def _current_window():
    """The desktop window NiceGUI opened, or None when there is none."""
    return app.native.main_window


_window_getter = _current_window
"""Test seam: tests replace this function with one that returns a fake window."""


def is_available():
    """True only when a desktop window exists (window mode, pywebview running)."""
    try:
        return _window_getter() is not None
    except Exception:  # no window support at all: callers use the other path
        return False


def _dialog_kinds():
    """``(open, folder, save)`` dialog type values for this pywebview version."""
    import webview

    if hasattr(webview, "FileDialog"):
        return webview.FileDialog.OPEN, webview.FileDialog.FOLDER, webview.FileDialog.SAVE

    return webview.OPEN_DIALOG, webview.FOLDER_DIALOG, webview.SAVE_DIALOG


def webview_file_types(filetypes=None):
    """Turn ``(label, pattern)`` pairs into pywebview's ``'Label (*.a;*.b)'`` strings.

    ``("Log files", "*.log *.txt")`` becomes ``"Log files (*.log;*.txt)"``.  An
    "All files (*.*)" entry is added unless one of the entries already is it.
    """
    types = filetypes or native_dialog.DEFAULT_FILETYPES
    entries = []

    for label, pattern in types:
        parts = ["*.*" if part == "*" else part for part in str(pattern).split()]

        if parts:
            entries.append(f"{label} ({';'.join(parts)})")

    if not any("*.*" in entry for entry in entries):
        entries.append(ALL_FILES_FILTER)

    return tuple(entries)


def _paths_from(chosen):
    """A DialogResult from what pywebview returned (None, a str or a sequence)."""
    if not chosen:
        return native_dialog.DialogResult.cancel()

    if isinstance(chosen, str):
        return native_dialog.DialogResult.picked((chosen,))

    return native_dialog.DialogResult.picked(tuple(chosen))


async def _ask(dialog_kind, **options):
    # A filter pywebview would reject must never reach the window: the error
    # would happen inside the window process and NiceGUI would wait forever.
    for text in options.get("file_types", ()):
        if not _PYWEBVIEW_FILTER.search(text):
            return native_dialog.DialogResult.not_available(
                f'The file type name "{text}" cannot be shown by the window file '
                "picker. Use the in-app folder browser instead."
            )

    try:
        window = _window_getter()
        open_kind, folder_kind, save_kind = _dialog_kinds()
        kinds = {"open": open_kind, "folder": folder_kind, "save": save_kind}
        # NiceGUI's create_file_dialog waits in a worker thread for the window's
        # answer.  wait_for cancels our await after the timeout, so the page is
        # freed.  It cannot stop that worker thread, which stays parked until the
        # window answers (NiceGUI has no timeout there); a late answer is then
        # discarded.  That is a known limitation of NiceGUI's native layer.
        chosen = await asyncio.wait_for(
            window.create_file_dialog(dialog_type=kinds[dialog_kind], **options),
            timeout=WINDOW_DIALOG_TIMEOUT,
        )
    except asyncio.TimeoutError:
        return native_dialog.DialogResult.not_available(
            "The window file picker did not answer within "
            f"{int(WINDOW_DIALOG_TIMEOUT // 60)} minutes. Use the in-app folder "
            "browser instead."
        )
    except Exception as exc:
        # Any failure of the window picker leads to the in-app fallback,
        # never to a broken page.  The class name is enough for support.
        return native_dialog.DialogResult.not_available(
            "The window file picker could not be opened "
            f"({exc.__class__.__name__}). Use the in-app folder browser instead."
        )

    return _paths_from(chosen)


async def pick_files(initial_dir=None, title="Open Log Files"):
    """Let the user pick one or more files.  ``title`` is kept for symmetry only."""
    return await _ask(
        "open",
        directory=initial_dir or "",
        allow_multiple=True,
        save_filename="",
        file_types=(),
    )


async def pick_folder(initial_dir=None, title="Open Log Folder"):
    """Let the user pick one folder.  ``title`` is kept for symmetry only."""
    return await _ask(
        "folder",
        directory=initial_dir or "",
        allow_multiple=False,
        save_filename="",
        file_types=(),
    )


async def pick_save_path(
    initial_dir=None, filename="", filetypes=None, title="Export Logs"
):
    """Let the user choose where to save.  ``title`` is kept for symmetry only.

    The window does not add the default extension itself (the Windows tkinter
    picker does), so a chosen name without a suffix gets it here.
    """
    result = await _ask(
        "save",
        directory=initial_dir or "",
        allow_multiple=False,
        save_filename=filename or "",
        file_types=webview_file_types(filetypes),
    )

    if not result.ok or Path(result.path).suffix:
        return result

    extension = native_dialog.default_extension(filetypes)

    if not extension:
        return result

    return native_dialog.DialogResult.picked((result.path + extension,))
