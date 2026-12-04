# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The resizable inspector drawer (zone 4 of the shell).

It starts hidden; the splitter in ``main_page`` gives the grid all the height
until the drawer is shown, then restores the saved ``drawer_height``.  The
Detail, Timeline, Patterns and SQL panels are empty containers today - the
places where the future feature code goes.  ``panel(name)`` returns one.
"""

from nicegui import ui

TABS = (
    ("detail", "Detail", "description"),
    ("chart", "Timeline", "show_chart"),
    ("patterns", "Patterns", "auto_awesome"),
    ("sql", "SQL", "terminal"),
)


class BottomDrawer:
    """Builds the drawer and switches / toggles its tabs."""

    def __init__(self, page):
        self.page = page
        self.visible = False
        self.column = None
        self.tabs = None
        self.panels = {}

    def build(self):
        initial = self.page.settings_state.drawer_tab
        initial = initial if initial in {name for name, _, _ in TABS} else "detail"

        self.column = (
            ui.column()
            .classes("w-full h-full gap-0 lv-panel overflow-auto")
            .mark("bottom-drawer")
        )

        with self.column:
            with ui.row().classes(
                "w-full items-center no-wrap px-2 py-0 lv-border border-b"
            ):
                ui.label("Inspector").classes("text-sm font-medium")
                ui.space()
                ui.button(icon="close", on_click=self.page.toggle_drawer).props(
                    "flat dense round size=sm"
                ).tooltip("Close the inspector")

            self.tabs = ui.tabs(
                value=initial,
                on_change=self.tab_changed,
            ).props("dense align=left").mark("drawer-tabs")

            tab_elements = {}

            with self.tabs:
                for name, label, icon in TABS:
                    tab_elements[name] = ui.tab(name, label, icon)

            with ui.tab_panels(self.tabs, value=initial).classes("w-full grow"):
                with ui.tab_panel(tab_elements["detail"]).mark(
                    "bottom-panel-detail"
                ) as panel:
                    self.panels["detail"] = panel
                    ui.label(
                        "The detail pane will appear here: full message, stack "
                        "trace and extras of the selected row."
                    ).classes("text-xs lv-muted")

                with ui.tab_panel(tab_elements["chart"]).mark(
                    "bottom-panel-chart"
                ) as panel:
                    self.panels["chart"] = panel
                    ui.label(
                        "The timeline will appear here: rows over time for "
                        "the current filter."
                    ).classes("text-xs lv-muted")

                with ui.tab_panel(tab_elements["patterns"]).mark(
                    "bottom-panel-patterns"
                ) as panel:
                    self.panels["patterns"] = panel
                    ui.label(
                        "The patterns panel will appear here: repeated "
                        "messages and noise-killer rules."
                    ).classes("text-xs lv-muted")

                with ui.tab_panel(tab_elements["sql"]).mark(
                    "bottom-panel-sql"
                ) as panel:
                    self.panels["sql"] = panel
                    ui.label(
                        "The SQL console will appear here: run a query over the "
                        "loaded rows."
                    ).classes("text-xs lv-muted")

        self.column.set_visibility(False)
        return self.column

    def tab_changed(self, event):
        """A tab click: remember it in the Global Library."""
        name = event.value

        if name in self.panels:
            self.page.drawer_tab_changed(name)

    def panel(self, name):
        """The container of a tab (``"detail"``, ``"chart"``, ``"patterns"``,
        ``"sql"``)."""
        return self.panels[name]

    def show_tab(self, name):
        """Select one tab (the page also opens the drawer)."""
        if name in self.panels and self.tabs is not None:
            self.tabs.set_value(name)

    def set_visible(self, visible):
        """Show or hide the drawer without touching its tab."""
        self.visible = bool(visible)

        if self.column is not None:
            self.column.set_visibility(self.visible)

    def toggle(self):
        """Show the drawer, or hide it and give the height back to the grid."""
        self.set_visible(not self.visible)
