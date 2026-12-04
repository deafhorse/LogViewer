# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The SQL inspector panel: starter recipes, editor, run / stop, results.

The panel is a thin screen over ``services/sql_console.py`` (which owns the
read-only connection and the guards).  It only:
* offers five click-first recipes and one compact CodeMirror editor;
* runs a query in a worker thread (``run.io_bound``), so the page stays live;
* shows the columns and rows, with a row cap and a plain status line;
* lets a result row with an ``id`` jump to that entry in the main grid;
* exports the current result as a spreadsheet-safe CSV download.

The filter and the row order come from the grid, exactly as the console
promises: ``current_view`` is the rows on screen, not the whole store.
"""

import csv
import io
from datetime import datetime

from nicegui import run, ui

from logview.core.sql_console import STARTER_RECIPES
from logview.services.export import guard_csv_cell
from logview.services.sql_console import (
    DEFAULT_ROW_CAP,
    DEFAULT_TIMEOUT_S,
    MAX_ROW_CAP,
    SqlConsoleService,
    SqlQueryResult,
)

_CSS = """
.lv-sql-editor .cm-editor {
  font-size: 12px;
  border: 1px solid var(--lv-border);
  border-radius: 4px;
}
.lv-sql-editor .cm-scroller { max-height: 95px; }
body.body--dark .lv-sql-editor .cm-editor {
  background: var(--lv-surface) !important;
  color: var(--lv-text) !important;
}
body.body--dark .lv-sql-editor .cm-gutters {
  background: var(--lv-surface-alt) !important;
  color: var(--lv-text-muted) !important;
  border-color: var(--lv-border) !important;
}
"""


class SqlPanel:
    """One SQL console per browser tab."""

    def __init__(self, page):
        self.page = page
        self.service = SqlConsoleService(page.session)
        self.editor = None
        self.run_button = None
        self.stop_button = None
        self.cap_select = None
        self.export_button = None
        self.status = None
        self.results = None
        self.last_result = None
        self._running = False

    # ---- building -----------------------------------------------------------

    def build(self):
        """Create the panel inside the current slot (the SQL drawer tab)."""
        ui.add_css(_CSS)
        mode = getattr(getattr(self.page, "theme", None), "mode", "system")
        theme = "basicDark" if mode == "dark" else "basicLight"

        with ui.column().classes("w-full gap-1 p-1").mark("sql-panel"):
            with ui.row().classes(
                "w-full items-center gap-1 flex-wrap"
            ).style("min-height: 0;"):
                for recipe in STARTER_RECIPES:
                    async def run_recipe(_event=None, item=recipe):
                        await self.load_recipe(item)

                    (
                        ui.button(recipe.title, on_click=run_recipe)
                        .props("flat dense no-caps size=sm")
                        .mark(f"sql-recipe-{recipe.id}")
                        .tooltip(recipe.description)
                    )

                ui.space()

                self.run_button = (
                    ui.button("Run", icon="play_arrow", on_click=self.run_query)
                    .props("dense color=primary no-caps size=sm")
                    .mark("sql-run")
                    .tooltip("Run the query (Ctrl+Enter in the editor does too)")
                )
                self.stop_button = (
                    ui.button(
                        "Stop", icon="stop", on_click=self.cancel_query
                    )
                    .props("dense color=negative no-caps size=sm")
                    .mark("sql-stop")
                    .tooltip("Stop the running query")
                )
                self.cap_select = (
                    ui.select(
                        {DEFAULT_ROW_CAP: "1,000 rows", MAX_ROW_CAP: "5,000 rows"},
                        value=DEFAULT_ROW_CAP,
                    )
                    .props("dense outlined options-dense")
                    .classes("w-32")
                    .mark("sql-cap")
                    .tooltip("How many result rows are shown at most")
                )
                self.export_button = (
                    ui.button(
                        "Export CSV",
                        icon="download",
                        on_click=self.export_csv,
                    )
                    .props("flat dense no-caps size=sm")
                    .mark("sql-export")
                    .tooltip("Save the last result as a CSV file")
                )

            self.editor = (
                ui.codemirror(
                    value=STARTER_RECIPES[0].sql,
                    language="SQL",
                    theme=theme,
                    line_wrapping=True,
                    keymap={"Mod-Enter": self.run_query},
                )
                .classes("w-full lv-sql-editor")
                .style("height: 95px; min-height: 95px;")
                .mark("sql-editor")
            )

            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                self.status = (
                    ui.label(
                        "Ready. Pick a recipe or type a query, then press Run."
                    )
                    .classes("text-xs lv-muted grow")
                    .mark("sql-status")
                )

            self.results = (
                ui.column()
                .classes("w-full gap-1")
                .style("min-height: 60px;")
                .mark("sql-results")
            )

            with self.results:
                ui.label(
                    "Results appear here. Queries run over current_view: the "
                    "rows of the active filter."
                ).classes("text-xs lv-muted")

        self.stop_button.set_visibility(False)

    # ---- running ------------------------------------------------------------

    async def load_recipe(self, recipe):
        """Load a starter query into the editor and run it at once."""
        if self.editor is not None:
            self.editor.set_value(recipe.sql)

        await self.run_query()

    async def run_query(self, _event=None):
        """Run the editor text off the event loop and show the result."""
        if self._running:
            return

        sql = (self.editor.value or "") if self.editor is not None else ""
        self._running = True
        self._set_busy(True)
        self.set_status("Running...")

        try:
            result = await run.io_bound(
                self.service.execute,
                sql,
                self.page.log_grid.filter,
                self.row_cap(),
                DEFAULT_TIMEOUT_S,
            )
        except Exception as exc:  # never show a traceback to the user
            result = SqlQueryResult(
                error=(
                    "The query could not run "
                    f"({exc.__class__.__name__}). Try again."
                )
            )
        finally:
            self._running = False
            self._set_busy(False)

        self.show_result(result)

    def cancel_query(self, _event=None):
        """Stop the running query (the result is marked cancelled)."""
        if not self._running:
            return

        self.service.cancel()
        self.set_status("Stopping the query...")

    def _set_busy(self, busy):
        if self.run_button is not None:
            if busy:
                self.run_button.disable()
            else:
                self.run_button.enable()
        if self.cap_select is not None:
            if busy:
                self.cap_select.disable()
            else:
                self.cap_select.enable()
        if self.export_button is not None:
            if busy:
                self.export_button.disable()
            else:
                self.export_button.enable()
        if self.stop_button is not None:
            self.stop_button.set_visibility(bool(busy))

    # ---- showing ------------------------------------------------------------

    def row_cap(self):
        """The selected row cap, clamped to the allowed range."""
        value = getattr(self.cap_select, "value", DEFAULT_ROW_CAP)

        try:
            value = int(value)
        except (TypeError, ValueError):
            return DEFAULT_ROW_CAP

        return min(max(1, value), MAX_ROW_CAP)

    def set_status(self, text):
        if self.status is not None and not self.status.is_deleted:
            self.status.set_text(text)

    def apply_theme(self, mode):
        """Keep the editor's colours in step with the page light / dark mode."""
        if self.editor is None or self.editor.is_deleted:
            return

        self.editor.set_theme("basicDark" if mode == "dark" else "basicLight")
        self.editor.update()

    def show_result(self, result):
        """Put one ``SqlQueryResult`` on screen (status line and rows)."""
        self.last_result = result
        results = (
            self.results
            if self.results is not None and not self.results.is_deleted
            else None
        )

        if results is not None:
            results.clear()

        if result.cancelled:
            self.set_status("Query stopped. No rows were changed or added.")
            return

        if result.error:
            self.set_status(result.error)

            if results is not None:
                with results:
                    ui.label(result.error).classes("text-xs text-red-700")

            return

        count = len(result.rows)
        text = f"{count:,} rows in {result.elapsed_ms:,.0f} ms"

        if result.truncated:
            text += (
                f" - first {count:,} only; add a LIMIT or raise the row cap "
                "to see more"
            )

        self.set_status(text)

        if not result.columns:
            if results is not None:
                with results:
                    ui.label("The query returned no columns.").classes(
                        "text-xs lv-muted"
                    )
            return

        if not result.rows:
            if results is not None:
                with results:
                    ui.label("No rows match this query.").classes(
                        "text-xs lv-muted"
                    )
            return

        self._build_grid(result, results)

    def _build_grid(self, result, results=None):
        fields = [f"c{index}" for index in range(len(result.columns))]
        column_defs = [
            {
                "headerName": name,
                "field": fields[index],
                "sortable": True,
                "resizable": True,
            }
            for index, name in enumerate(result.columns)
        ]
        row_data = [
            {fields[index]: value for index, value in enumerate(row)}
            for row in result.rows
        ]

        with results:
            grid = (
                ui.aggrid(
                    {
                        "columnDefs": column_defs,
                        "rowData": row_data,
                        "defaultColDef": {"sortable": True, "resizable": True},
                        "rowSelection": "single",
                        "animateRows": False,
                    }
                )
                .classes("w-full")
                .style("height: 180px;")
                .mark("sql-results-grid")
            )

        grid.on("cellClicked", self._cell_clicked)

    async def _cell_clicked(self, event):
        """A result cell was clicked: jump when the row has an ``id``."""
        result = self.last_result

        if result is None or not result.columns:
            return

        args = event.args if isinstance(event.args, dict) else {}
        data = args.get("data") if isinstance(args.get("data"), dict) else {}
        row = {
            name: data.get(f"c{index}")
            for index, name in enumerate(result.columns)
        }

        await self.handle_row_click(row)

    async def handle_row_click(self, row_dict):
        """Jump to the log entry of a clicked result row (used by tests too).

        Returns True when the grid was moved to the row.
        """
        if not isinstance(row_dict, dict):
            self.set_status("That result row could not be read.")
            return False

        if "id" not in row_dict:
            self.set_status(
                "This result has no id column, so it cannot jump to a log "
                "entry. Include id in the SELECT to enable the jump."
            )
            return False

        row_id = row_dict.get("id")

        if row_id is None:
            self.set_status("That result row has no id; nothing to jump to.")
            return False

        jumped = await self.page.jump_to_row_id(row_id)

        if jumped:
            self.set_status(f"Jumped to log entry {row_id}.")

        return bool(jumped)

    # ---- exporting ----------------------------------------------------------

    def export_csv(self, _event=None):
        """Download the last result as a formula-safe CSV file."""
        result = self.last_result

        if result is None or result.error or not result.columns:
            self.set_status("Run a query first, then export its result.")
            return

        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow([guard_csv_cell(name) for name in result.columns])

        for row in result.rows:
            writer.writerow([guard_csv_cell(value) for value in row])

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        filename = f"logview-sql-{stamp}.csv"
        ui.download.content(
            buffer.getvalue().encode("utf-8-sig"), filename, "text/csv"
        )
        self.set_status(f"Exported {len(result.rows):,} rows as {filename}.")
