# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The compact top toolbar of the main page.

Zone 1 of the 4-zone shell: opening controls, the filter box, level chips,
time range, navigation, and the row count.  The file chips and the saved
filters live in the sidebar, so this area stays short and leaves the height
to the log grid.
"""

from nicegui import ui

from logview.services.ingest import DEFAULT_PARSER
from logview.services.session import CONTEXT_CHOICES
from logview.ui import filter_logic, logic


class TopToolbar:
    """Builds the top controls and keeps a reference to every element the page
    updates later (status, count, chips, inputs)."""

    def __init__(self, page):
        self.page = page

    def build(self):
        page = self.page

        with ui.column().classes("w-full gap-1 p-1 border-b bg-white").mark("toolbar"):
            # ---- opening a log -------------------------------------------
            with ui.row().classes("w-full items-center no-wrap gap-1"):
                self.sidebar_button = (
                    ui.button(icon="view_sidebar", on_click=page.toggle_sidebar)
                    .props("flat dense round")
                    .mark("sidebar-toggle")
                    .tooltip("Show or hide the sidebar")
                )

                self.path_input = (
                    ui.input(
                        label="Log file or folder",
                        placeholder="Type a path or use Browse...",
                    )
                    .classes("grow")
                    .props("dense outlined")
                    .on("keydown.enter", page.open_path)
                    .mark("path")
                )
                ui.button(
                    "Open Files...", on_click=page.open_files_clicked
                ).props("dense").mark("open-files").tooltip(
                    "Pick one or more files in the operating system's own window"
                )
                ui.button(
                    "Open Folder...", on_click=page.open_folder_clicked
                ).props("dense").mark("open-folder").tooltip(
                    "Pick a folder in the operating system's own window"
                )
                ui.button("Browse...", on_click=page.browse_clicked).props(
                    "dense"
                ).mark("browse").tooltip(
                    "Use the built-in file and folder picker instead"
                )
                self.parser_select = ui.select(
                    page.session.parsers.names(),
                    value=DEFAULT_PARSER,
                    label="Parser",
                ).props("dense outlined")
                ui.button("Open", on_click=page.open_path).props(
                    "dense color=primary"
                ).mark("open")
                ui.button("New Workspace", on_click=page.clear_all).props(
                    "dense flat"
                ).mark("clear").tooltip(
                    "Clear the open files and the filter bar and start a fresh "
                    "Workspace (saved filters are kept)"
                )
                self.cancel_button = (
                    ui.button("Cancel", on_click=page.cancel_clicked)
                    .props("dense color=negative")
                    .mark("cancel")
                )
                self.cancel_button.set_visibility(False)

                with ui.row().classes("items-center gap-1").mark("export-slot"):
                    self.export_button = (
                        ui.button("Export...", on_click=page.export_clicked)
                        .props("dense no-caps")
                        .mark("export")
                        .tooltip(
                            "Save the rows shown now (same filter and order) "
                            "as a CSV or JSON file"
                        )
                    )

            # ---- the filter box and its helpers --------------------------
            with ui.row().classes("w-full items-center no-wrap gap-1"):
                self.filter_input = (
                    ui.input(label="Filter", placeholder="level=ERROR AND source=*sip*")
                    .classes("grow")
                    .props("dense outlined clearable")
                    .on("keydown.enter", page.apply_typed)
                    .on("blur", page.schedule_workspace_save)
                    .mark("filter")
                )
                self.filter_input.tooltip(logic.filter_hint())

                with ui.button(icon="history").props("flat dense round").mark("history"):
                    ui.tooltip("Recent filters")
                    self.history_menu = ui.menu()

                ui.button(icon="bookmark_add", on_click=page.save_clicked).props(
                    "flat dense round"
                ).mark("save-filter").tooltip(
                    "Save the filter that is applied now, under a name"
                )

            self.active_line = (
                ui.label("")
                .classes("text-xs text-gray-700 break-all")
                .mark("active-filter")
            )
            self.active_line.set_visibility(False)

            # ---- level chips and right-click choices ---------------------
            self.level_row = ui.row().classes("w-full items-center gap-1").mark("level-row")
            self.extras_row = ui.row().classes("w-full items-center gap-1")
            self.extras_row.set_visibility(False)

            # ---- time range and clear ------------------------------------
            with ui.row().classes("w-full items-center no-wrap gap-1"):
                self.from_input = (
                    ui.input(label="From", placeholder="10:30  or  2026-12-02 10:30")
                    .classes("w-44")
                    .props("dense outlined clearable")
                    .on("keydown.enter", page.apply_filter)
                    .on("blur", page.range_blur)
                    .mark("from")
                )
                self.to_input = (
                    ui.input(label="To", placeholder="10:45  or  2026-12-02 10:45")
                    .classes("w-44")
                    .props("dense outlined clearable")
                    .on("keydown.enter", page.apply_filter)
                    .on("blur", page.range_blur)
                    .mark("to")
                )

                for minutes, label in filter_logic.QUICK_RANGES:
                    ui.button(
                        label, on_click=lambda m=minutes: page.quick_range(m)
                    ).props("dense flat no-caps").mark(f"quick-{minutes}")

                ui.button("Clear filters", on_click=page.clear_filters).props(
                    "dense flat no-caps"
                ).mark("clear-filters")

                ui.label("Context").classes("text-xs text-gray-600").tooltip(
                    "With a filter: also show this many entries before and after "
                    "each match, in the same file (grey)"
                )
                self.context_select = (
                    ui.toggle(
                        {n: str(n) for n in CONTEXT_CHOICES},
                        value=0,
                        on_change=page.context_changed,
                    )
                    .props("dense no-caps")
                    .mark("context")
                )

            # ---- order and navigation ------------------------------------
            with ui.row().classes("w-full items-center no-wrap gap-1"):
                self.order_toggle = (
                    ui.toggle(
                        {"desc": "Newest first", "asc": "Oldest first"},
                        value="desc",
                        on_change=page.order_changed,
                    )
                    .props("dense no-caps")
                    .mark("order")
                )
                ui.button("Top", on_click=page.log_grid.go_top).props(
                    "dense flat"
                ).mark("go-top")
                ui.button("Bottom", on_click=page.log_grid.go_bottom).props(
                    "dense flat"
                ).mark("go-bottom")
                self.jump_input = (
                    ui.input(
                        label="Jump to time",
                        placeholder="10:30  or  2026-12-02 10:30:15",
                    )
                    .props("dense outlined")
                    .on("keydown.enter", page.jump_clicked)
                    .mark("jump")
                )
                ui.button("Go", on_click=page.jump_clicked).props(
                    "dense flat"
                ).mark("jump-go")
                ui.space()
                self.rows_label = ui.label("").classes("text-sm").mark("rows-label")
