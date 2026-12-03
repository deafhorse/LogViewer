# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The collapsible left sidebar (zone 2 of the 4-zone shell).

It hosts the Open Files chips and the Saved Filters panel.  ``add_panel`` is
the extension point for future panels (Bookmarks, Highlights): a new feature
adds a titled container here instead of another row above the grid.
"""

from nicegui import ui


class Sidebar:
    """Builds the sidebar and toggles it open / collapsed."""

    def __init__(self, page):
        self.page = page
        self.visible = True
        self.column = None
        self.panels = {}

    def build(self):
        self.column = (
            ui.column()
            .classes("w-72 shrink-0 h-full gap-2 p-2 border-r bg-gray-50 overflow-auto")
            .mark("sidebar")
        )

        with self.column:
            self.open_files_panel = self.add_panel("open-files", "Open Files")

            with self.open_files_panel:
                self.file_row = (
                    ui.row()
                    .classes("w-full items-start gap-1")
                    .mark("file-row")
                )
                # sources whose file is gone but whose cached rows are still
                # shown (phase #7): a badge and a Remove button each
                self.missing_row = (
                    ui.column().classes("w-full gap-1").mark("missing-files")
                )

            self.saved_filters_panel = self.add_panel("saved-filters", "Saved Filters")

            with self.saved_filters_panel:
                self.saved_row = (
                    ui.row()
                    .classes("w-full items-center gap-1")
                    .mark("saved-row")
                )

            # future panels register here, e.g.:
            # self.add_panel("bookmarks", "Bookmarks")
            # self.add_panel("highlights", "Highlights")

        return self.column

    def add_panel(self, key, title):
        """Create (once) a titled panel body and return it.

        Future panels register themselves with a stable ``key``; the body is
        the place where their widgets go.
        """
        if key in self.panels:
            return self.panels[key]

        box = ui.column().classes("w-full gap-1")

        with box:
            ui.label(title).classes(
                "text-xs font-semibold text-gray-600 uppercase tracking-wide"
            )
            body = ui.column().classes("w-full gap-1")

        self.panels[key] = body
        return body

    def set_visible(self, visible):
        """Show or hide the sidebar (used when the page applies the saved
        Global Library setting, without toggling)."""
        self.visible = bool(visible)

        if self.column is not None:
            self.column.set_visibility(self.visible)

    def toggle(self):
        """Hide the sidebar (the grid takes the width back) or show it again."""
        self.set_visible(not self.visible)
