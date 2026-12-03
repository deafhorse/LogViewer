# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The "Browse..." dialog: pick a file or a folder on this PC.

It only lists names (through ``logview.services.browse``); it never reads file
contents.  Every folder read runs in a worker thread so a slow disk or a big
folder cannot freeze the page.
"""

from nicegui import run, ui

from logview.services import browse
from logview.ui import logic


class FolderBrowser:
    """One dialog.  ``await FolderBrowser().pick(start)`` returns the chosen
    path (a file, or a folder via "Use this folder"), or None if cancelled."""

    def __init__(self):
        self.current = ""  # "" = the list of drives / start places
        self.dialog = None
        self.path_label = None
        self.message = None
        self.list_area = None
        self.roots_row = None

    async def pick(self, start=""):
        with ui.dialog() as self.dialog, ui.card().classes("w-[44rem] max-w-full"):
            ui.label("Choose a log file or folder").classes("text-lg")
            self.roots_row = ui.row().classes("gap-1")
            self.path_label = ui.label("").classes("text-sm break-all")
            self.message = ui.label("").classes("text-sm text-red-700")
            self.message.set_visibility(False)

            with ui.scroll_area().classes("w-full h-80 border"):
                self.list_area = ui.column().classes("w-full gap-0")

            with ui.row().classes("w-full justify-between"):
                with ui.row():
                    ui.button("Up", on_click=self._go_up).props("flat dense")
                    ui.button(
                        "Use this folder", on_click=self._use_folder
                    ).props("dense")
                ui.button("Cancel", on_click=lambda: self.dialog.submit(None)).props(
                    "flat dense"
                )

        self.dialog.open()
        await self._fill_roots()
        await self._show(start)

        return await self.dialog

    async def _fill_roots(self):
        try:
            roots = await run.io_bound(browse.roots)
        except Exception:  # a failing drive probe must not break the dialog
            roots = []

        self.roots_row.clear()

        with self.roots_row:
            for root in roots:
                ui.button(
                    root.name, on_click=lambda _e, p=root.path: self._show(p)
                ).props("flat dense no-caps")

    async def _show(self, path):
        """Show a folder; an empty path shows only the start places."""
        self.message.set_visibility(False)
        self.list_area.clear()

        if not path:
            self.current = ""
            self.path_label.set_text("Pick a drive or folder above.")
            return

        try:
            entries = await run.io_bound(browse.list_dir, path)
        except browse.BrowseError as exc:
            self.message.set_text(str(exc))
            self.message.set_visibility(True)
            return

        self.current = path
        self.path_label.set_text(path)
        shown, hidden = logic.limit_entries(entries)

        with self.list_area:
            if not shown:
                ui.label("(empty folder)").classes("text-sm text-gray-500 p-2")

            for entry in shown:
                if entry.is_dir:
                    ui.button(
                        f"[folder] {entry.name}",
                        on_click=lambda _e, p=entry.path: self._show(p),
                    ).props("flat dense no-caps align=left").classes("w-full")
                else:
                    ui.button(
                        entry.name,
                        on_click=lambda _e, p=entry.path: self.dialog.submit(p),
                    ).props("flat dense no-caps align=left").classes("w-full")

            if hidden:
                ui.label(
                    f"... and {hidden:,} more not shown. Type the path in the "
                    "path field instead."
                ).classes("text-sm text-gray-500 p-2")

    async def _go_up(self):
        await self._show(logic.parent_of(self.current) or "")

    def _use_folder(self):
        if self.current:
            self.dialog.submit(self.current)
        else:
            self.message.set_text("Open a folder first, then press Use this folder.")
            self.message.set_visibility(True)
