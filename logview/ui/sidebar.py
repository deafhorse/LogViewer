# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The left zone: a 44 px Activity Rail plus the panel container.

The rail stays visible when the panels are collapsed, like the side bars of
modern editors.  Clicking the active rail button collapses / expands the
panel area; clicking another button switches to that view and expands it.
Every panel stays mounted, so chips and their markers are never lost when
another view is shown.
"""

from nicegui import ui

RAIL_WIDTH = 44
"""Pixels the activity rail always occupies."""

RAIL_ITEMS = (
    ("sources", "folder_open", "Open Files"),
    ("filters", "filter_alt", "Saved Filters & Lenses"),
    ("bookmarks", "star_border", "Bookmarks"),
    ("highlights", "palette", "Highlights"),
)

VIEW_PANELS = {
    "sources": ("open-files", "lenses", "saved-filters"),
    "filters": ("lenses", "saved-filters"),
    "bookmarks": ("bookmarks",),
    "highlights": ("highlights",),
}


class Sidebar:
    """Builds the rail and the panels and switches / collapses the view."""

    def __init__(self, page):
        self.page = page
        self.visible = True
        self.active = "sources"
        self.root = None
        self.column = None
        self.rail_buttons = {}
        self.panels = {}
        self.panel_boxes = {}

    def build(self):
        self.root = ui.row().classes(
            "w-full h-full no-wrap items-stretch gap-0"
        ).style("min-width: 0;")

        with self.root:
            with ui.column().classes(
                "w-11 shrink-0 h-full lv-rail items-center gap-1 py-1"
            ).mark("activity-rail"):
                for key, icon, tip in RAIL_ITEMS:
                    button = (
                        ui.button(
                            icon=icon,
                            on_click=lambda value=key: self.rail_clicked(value),
                        )
                        .props("flat dense round size=sm")
                        .mark(f"rail-{key}")
                        .tooltip(tip)
                    )
                    self.rail_buttons[key] = button

            self.column = (
                ui.column()
                .classes("grow h-full gap-2 p-2 lv-panel overflow-auto")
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
                    # sources whose file is gone but whose cached rows are
                    # still shown (phase #7): a badge and a Remove button each
                    self.missing_row = (
                        ui.column().classes("w-full gap-1").mark("missing-files")
                    )

                self.lenses_panel = self.add_panel("lenses", "Pinned Lenses")

                with self.lenses_panel:
                    self.page.lenses_panel.build(self.lenses_panel)

                self.saved_filters_panel = self.add_panel(
                    "saved-filters", "Saved Filters"
                )

                with self.saved_filters_panel:
                    self.saved_row = (
                        ui.row()
                        .classes("w-full items-center gap-1")
                        .mark("saved-row")
                    )

                self.bookmarks_panel = self.add_panel("bookmarks", "Bookmarks")

                with self.bookmarks_panel:
                    ui.label(
                        "Bookmark lists will live here (S5)."
                    ).classes("text-xs lv-muted")

                self.highlights_panel = self.add_panel("highlights", "Highlights")

                with self.highlights_panel:
                    ui.label(
                        "Highlight presets and rules will live here (S4)."
                    ).classes("text-xs lv-muted")

        self.select_tab(self.active, expand=False)
        return self.root

    def add_panel(self, key, title):
        """Create (once) a titled panel body and return it.

        Future panels register themselves with a stable ``key``; the body is
        the place where their widgets go.  The whole box (title + body) is
        kept in ``panel_boxes`` so a view switch can hide it without removing
        any widget.
        """
        if key in self.panels:
            return self.panels[key]

        box = ui.column().classes("w-full gap-1")

        with box:
            ui.label(title).classes(
                "text-xs font-semibold lv-muted uppercase tracking-wide"
            )
            body = ui.column().classes("w-full gap-1")

        self.panels[key] = body
        self.panel_boxes[key] = box
        return body

    def select_tab(self, key, expand=True):
        """Show one rail view (its panels) and mark its rail button active."""
        if key not in VIEW_PANELS:
            return

        self.active = key
        shown = VIEW_PANELS[key]

        for panel_key, box in self.panel_boxes.items():
            box.set_visibility(panel_key in shown)

        for rail_key, button in self.rail_buttons.items():
            if rail_key == key:
                button.props("color=primary")
            else:
                button.props(remove="color")

        if expand:
            self.set_visible(True)

    def rail_clicked(self, key):
        """A rail button: toggle the active view, or switch to another."""
        if key == self.active:
            self.set_visible(not self.visible)
        else:
            self.select_tab(key)

        self.page.after_sidebar_change()

    def set_visible(self, visible):
        """Show or hide the panel area (the rail always stays)."""
        self.visible = bool(visible)

        if self.column is not None:
            self.column.set_visibility(self.visible)

    def toggle(self):
        """Hide the panels (the grid takes the width back) or show them."""
        self.set_visible(not self.visible)
