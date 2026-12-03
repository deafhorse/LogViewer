# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The collapsible bottom drawer (zone 4 of the 4-zone shell).

It starts hidden.  The toggle in the status bar opens it; while it is open
the grid shrinks (it keeps its own virtual scrolling).  The Detail, Chart and
SQL panels are empty containers today - the places where the future feature
code goes.  ``panel(name)`` returns one of them.
"""

from nicegui import ui

DRAWER_HEIGHT = "230px"


class BottomDrawer:
    """Builds the drawer and toggles it open / closed."""

    def __init__(self, page):
        self.page = page
        self.visible = False
        self.column = None
        self.panels = {}

    def build(self):
        self.column = (
            ui.column()
            .classes("w-full gap-1 border-t bg-gray-50 p-2 overflow-auto")
            .style(f"height: {DRAWER_HEIGHT}")
            .mark("bottom-drawer")
        )

        with self.column:
            with ui.row().classes("w-full items-center no-wrap"):
                ui.label("Details").classes("text-sm font-medium")
                ui.space()
                ui.button(icon="close", on_click=self.page.toggle_drawer).props(
                    "flat dense round"
                ).tooltip("Close the bottom panel")

            with ui.tabs().props("dense").classes("w-full") as tabs:
                detail = ui.tab("Detail")
                chart = ui.tab("Chart")
                sql = ui.tab("SQL")

            with ui.tab_panels(tabs, value=detail).classes("w-full grow"):
                with ui.tab_panel(detail).mark("bottom-panel-detail") as panel:
                    self.panels["detail"] = panel
                    ui.label(
                        "The detail pane will appear here: full message, stack "
                        "trace and extras of the selected row."
                    ).classes("text-xs text-gray-500")

                with ui.tab_panel(chart) as panel:
                    self.panels["chart"] = panel
                    ui.label(
                        "The chart panel will appear here: rows over time for "
                        "the current filter."
                    ).classes("text-xs text-gray-500")

                with ui.tab_panel(sql) as panel:
                    self.panels["sql"] = panel
                    ui.label(
                        "The SQL console will appear here: run a query over the "
                        "loaded rows."
                    ).classes("text-xs text-gray-500")

        self.column.set_visibility(False)
        return self.column

    def panel(self, name):
        """The container of a tab (``"detail"``, ``"chart"``, ``"sql"``)."""
        return self.panels[name]

    def toggle(self):
        """Show the drawer, or hide it and give the height back to the grid."""
        self.visible = not self.visible
        self.column.set_visibility(self.visible)
