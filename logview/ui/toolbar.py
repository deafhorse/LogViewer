# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The two-row Studio command bar (zone 1 of the shell).

Row 1 holds the commands (workspace, open, filter, time range, export, theme,
palette).  Row 2 is the facet strip (level chips, Clear, context, order).
Both rows use the semantic ``lv-*`` classes, so they follow light / dark /
system mode; the old stacked rows and the fixed white background are gone.
"""

from nicegui import ui

from logview.services.ingest import DEFAULT_PARSER
from logview.services.session import CONTEXT_CHOICES
from logview.ui import filter_logic, logic


class TopToolbar:
    """Builds the top controls and keeps a reference to every element the page
    updates later (chips, inputs, active filter line)."""

    def __init__(self, page):
        self.page = page

    def build(self):
        page = self.page

        self.root = (
            ui.column()
            .classes("w-full gap-0 p-0 lv-bar lv-border border-b")
            .mark("toolbar")
        )
        self.root.main_page = page

        with self.root:
            # ---- row 1: the command bar ---------------------------------
            with ui.row().classes(
                "w-full no-wrap items-center gap-1 px-1"
            ).style("height: 40px; min-height: 40px; overflow: hidden;"):
                self.sidebar_button = (
                    ui.button(icon="view_sidebar", on_click=page.toggle_sidebar)
                    .props("flat dense round size=sm")
                    .mark("sidebar-toggle")
                    .tooltip("Show or hide the sidebar (Ctrl+B)")
                )

                with ui.button("Workspace").props(
                    "dense flat no-caps size=sm icon-right=arrow_drop_down"
                ).mark("workspace-menu") as button:
                    self.workspace_button = button
                    button.tooltip("Workspace actions")
                    with ui.menu() as self.workspace_menu:
                        ui.menu_item(
                            "New Workspace", on_click=page.clear_all
                        ).mark("clear").tooltip(
                            "Clear the open files and the filter bar and start "
                            "a fresh Workspace (saved filters are kept)"
                        )
                        ui.menu_item(
                            "Save Workspace As...",
                            on_click=page.save_workspace_as,
                        ).mark("workspace-save-as").tooltip(
                            "Save the open files and the filter bar as a named "
                            "Workspace with its own Log Store"
                        )
                        ui.separator()
                        self.workspace_menu_body = ui.column().classes(
                            "w-full gap-0"
                        )
                    page.render_workspace_menu()

                with ui.button("Open").props(
                    "dense flat no-caps size=sm icon-right=arrow_drop_down"
                ).mark("open-menu") as button:
                    button.tooltip("Open log files or a folder")
                    with ui.menu():
                        ui.menu_item(
                            "Open Files...", on_click=page.open_files_clicked
                        ).mark("open-files").tooltip(
                            "Pick one or more files in the operating system's "
                            "own window"
                        )
                        ui.menu_item(
                            "Open Folder...", on_click=page.open_folder_clicked
                        ).mark("open-folder").tooltip(
                            "Pick a folder in the operating system's own window"
                        )
                        ui.menu_item(
                            "Browse...", on_click=page.browse_clicked
                        ).mark("browse").tooltip(
                            "Use the built-in file and folder picker instead"
                        )
                        ui.separator()

                        with ui.row().classes(
                            "w-[34rem] max-w-full items-center no-wrap gap-1 p-1"
                        ):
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
                            self.parser_select = ui.select(
                                page.session.parsers.names(),
                                value=DEFAULT_PARSER,
                                label="Parser",
                            ).props("dense outlined")
                            ui.button("Open", on_click=page.open_path).props(
                                "dense color=primary size=sm"
                            ).mark("open")

                with ui.row().classes(
                    "items-center no-wrap gap-0 grow"
                ).style("min-width: 12rem;"):
                    self.filter_input = (
                        ui.input(
                            label="Filter",
                            placeholder="level=ERROR AND source=*sip*",
                        )
                        .classes("grow")
                        .props("dense outlined clearable")
                        .on("keydown.enter", page.apply_typed)
                        .on("blur", page.schedule_workspace_save)
                        .mark("filter")
                    )
                    self.filter_input.tooltip(logic.filter_hint())

                    with ui.button(icon="history").props(
                        "flat dense round size=sm"
                    ).mark("history"):
                        ui.tooltip("Recent filters")
                        self.history_menu = ui.menu()

                    ui.button(
                        icon="bookmark_add", on_click=page.save_clicked
                    ).props("flat dense round size=sm").mark("save-filter").tooltip(
                        "Save the filter that is applied now, under a name"
                    )

                with ui.button("Time").props(
                    "dense flat no-caps size=sm icon-right=arrow_drop_down"
                ).mark("time-menu") as button:
                    self.time_button = button
                    button.tooltip("Limit the rows to a time range")
                    with ui.menu():
                        with ui.row().classes(
                            "items-center no-wrap gap-1 p-1"
                        ):
                            self.from_input = (
                                ui.input(
                                    label="From",
                                    placeholder="10:30  or  2026-12-02 10:30",
                                )
                                .classes("w-44")
                                .props("dense outlined clearable")
                                .on("keydown.enter", page.apply_filter)
                                .on("blur", page.range_blur)
                                .mark("from")
                            )
                            self.to_input = (
                                ui.input(
                                    label="To",
                                    placeholder="10:45  or  2026-12-02 10:45",
                                )
                                .classes("w-44")
                                .props("dense outlined clearable")
                                .on("keydown.enter", page.apply_filter)
                                .on("blur", page.range_blur)
                                .mark("to")
                            )
                        ui.separator()

                        with ui.row().classes(
                            "items-center no-wrap gap-1 p-1"
                        ):
                            for minutes, label in filter_logic.QUICK_RANGES:
                                ui.button(
                                    label,
                                    on_click=lambda m=minutes: page.quick_range(m),
                                ).props("dense flat no-caps size=sm").mark(
                                    f"quick-{minutes}"
                                )

                        ui.separator()

                        with ui.row().classes(
                            "items-center no-wrap gap-1 p-1"
                        ):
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
                                "dense flat no-caps size=sm"
                            ).mark("jump-go")

                # Live Tail lives right next to Time (built by tail_controls)
                self.tail_slot = (
                    ui.row()
                    .classes("items-center no-wrap gap-1")
                    .mark("tail-slot")
                )
                page.tail_controls.build_toggle(self.tail_slot)

                self.cancel_button = (
                    ui.button("Cancel", on_click=page.cancel_clicked)
                    .props("dense color=negative size=sm")
                    .mark("cancel")
                )
                self.cancel_button.set_visibility(False)

                with ui.row().classes("items-center gap-1").mark("export-slot"):
                    self.export_button = (
                        ui.button("Export", on_click=page.export_clicked)
                        .props("dense no-caps size=sm")
                        .mark("export")
                        .tooltip(
                            "Save the rows shown now (same filter and order) "
                            "as a CSV or JSON file (Ctrl+Shift+S)"
                        )
                    )

                self.theme_button = (
                    ui.button(icon="brightness_auto", on_click=page.cycle_theme)
                    .props("flat dense round size=sm")
                    .mark("theme-toggle")
                    .tooltip("Theme: System / Light / Dark (Alt+T)")
                )
                page.theme.attach_button(self.theme_button)

                self.palette_button = (
                    ui.button(icon="keyboard_command_key", on_click=page.toggle_palette)
                    .props("flat dense round size=sm")
                    .mark("palette-button")
                    .tooltip("Command Palette (Ctrl+K)")
                )

            # ---- the active filter line (only while a click filter is on) ----
            self.active_line = (
                ui.label("")
                .classes("text-xs lv-muted break-all px-2")
                .mark("active-filter")
            )
            self.active_line.set_visibility(False)

            # ---- row 2: the facet and view strip -------------------------
            with ui.row().classes(
                "w-full no-wrap items-center gap-1 px-1"
            ).style("height: 32px; min-height: 32px; overflow: hidden;"):
                self.level_row = ui.row().classes(
                    "items-center no-wrap gap-1"
                ).mark("level-row")
                self.extras_row = ui.row().classes("items-center no-wrap gap-1")
                self.extras_row.set_visibility(False)

                ui.button("Clear", on_click=page.clear_filters).props(
                    "dense flat no-caps size=sm"
                ).mark("clear-filters").tooltip("Clear every filter")

                ui.space()

                ui.label("Context").classes("text-xs lv-muted").tooltip(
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

                self.order_toggle = (
                    ui.toggle(
                        {"desc": "Newest", "asc": "Oldest"},
                        value="desc",
                        on_change=page.order_changed,
                    )
                    .props("dense no-caps")
                    .mark("order")
                )

                # S5: the compact column menu (Δt, fixed density, JSON pins)
                with ui.button("Cols").props(
                    "dense flat no-caps size=sm icon-right=arrow_drop_down"
                ).mark("columns-menu") as button:
                    button.tooltip("Grid columns, elapsed time and density")
                    with ui.menu() as menu:
                        self.columns_menu = menu
                        self.delta_switch = (
                            ui.switch(
                                "Δt (Elapsed time)",
                                value=bool(getattr(page, "show_delta", False)),
                                on_change=page.delta_switch_changed,
                            )
                            .props("dense")
                            .mark("toggle-delta")
                        )
                        ui.label("Density").classes(
                            "text-xs lv-muted px-2"
                        )
                        self.density_select = (
                            ui.toggle(
                                {
                                    "compact": "Compact",
                                    "normal": "Normal",
                                    "preview": "Wrap Preview",
                                },
                                value=page.settings_state.density,
                                on_change=page.density_changed,
                            )
                            .props("dense no-caps")
                            .mark("density-select")
                        )
                        ui.separator()
                        ui.label("Pinned JSON columns").classes(
                            "text-xs lv-muted uppercase tracking-wide px-2"
                        )
                        self.columns_body = ui.column().classes("w-full gap-0")
                        ui.button(
                            "Reset columns",
                            on_click=page.reset_json_columns,
                        ).props("dense flat no-caps size=sm").mark(
                            "columns-reset"
                        )
                    self.render_columns()


    # ---- small view helpers -------------------------------------------------

    @staticmethod
    def _safe_key(key):
        return "".join(
            char if char.isalnum() else "_" for char in str(key)
        )[:48] or "field"

    def render_columns(self):
        """List the promoted JSON columns with an unpin button each."""
        body = getattr(self, "columns_body", None)

        if body is None or body.is_deleted:
            return

        body.clear()
        columns = list(getattr(self.page, "json_columns", []) or [])

        with body:
            if not columns:
                ui.label("No pinned JSON columns.").classes(
                    "text-xs lv-muted px-2"
                )
                return

            for key in columns:
                with ui.row().classes(
                    "w-full items-center no-wrap gap-1 px-2"
                ):
                    ui.label(key).classes("text-xs grow truncate")
                    ui.button(
                        "×",
                        on_click=lambda value=key: self.page.toggle_json_column(
                            value
                        ),
                    ).props("flat dense no-caps size=sm").mark(
                        f"unpin-json-{self._safe_key(key)}"
                    ).tooltip(f"Unpin {key}")

    def sync_columns(self):
        """Show the page's Δt / density / JSON state in the menu."""
        page = self.page
        page._columns_guard = True

        try:
            if getattr(self, "delta_switch", None) is not None:
                self.delta_switch.set_value(bool(page.show_delta))

            if getattr(self, "density_select", None) is not None:
                self.density_select.set_value(page.settings_state.density)
        finally:
            page._columns_guard = False

        self.render_columns()

    def sync_workspace_button(self):
        """Show the active Workspace's name on the Workspace button."""
        if self.workspace_button is None or self.workspace_button.is_deleted:
            return

        name = (getattr(self.page, "workspace_name", "") or "").strip()
        self.workspace_button.set_text(
            f"Workspace: {name}" if name else "Workspace"
        )

    def sync_time_badge(self):
        """Show the active From / To range on the Time button."""
        if self.time_button is None or self.time_button.is_deleted:
            return

        start = (self.from_input.value or "").strip()
        end = (self.to_input.value or "").strip()

        if start and end:
            text = f"Time: {start} – {end}"
        elif start:
            text = f"Time: {start} – …"
        elif end:
            text = f"Time: … – {end}"
        else:
            text = "Time"

        self.time_button.set_text(text)

    def set_theme_mode(self, mode):
        """Show the current theme on the toolbar button."""
        from logview.ui.theme import theme_icon

        if self.theme_button is not None and not self.theme_button.is_deleted:
            self.theme_button.props(f"icon={theme_icon(mode)}")
