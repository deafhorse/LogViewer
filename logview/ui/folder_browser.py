# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The "Browse..." dialog: pick a file or a folder on this PC, Explorer style.

A web page cannot open the system Explorer, so this dialog imitates its main
parts: an address bar, clickable path segments, quick links on the left, and a
table with name / size / modified.  It only lists names (through
``logview.services.browse``); it never reads file contents.  Every folder read
runs in a worker thread so a slow disk or a big folder cannot freeze the page.
"""

from nicegui import background_tasks, run, ui

from logview.services import browse
from logview.services.settings import SettingsStore
from logview.ui import logic

NAME_COLUMNS = [
    {"name": "name", "label": "Name", "field": "name", "align": "left"},
    {"name": "size", "label": "Size", "field": "size", "align": "right"},
    {"name": "modified", "label": "Modified", "field": "modified", "align": "left"},
]

NAME_SLOT = """
<q-td :props="props">
  <q-icon :name="props.row.is_dir ? 'folder' : 'description'"
          :color="props.row.is_dir ? 'amber-8' : 'grey-7'" size="sm" class="q-mr-sm" />
  {{ props.row.name }}
</q-td>
"""


def row_for(entry):
    """One table row (plain dict) for a folder listing entry."""
    return {
        "path": entry.path,
        "name": entry.name,
        "is_dir": entry.is_dir,
        "size": browse.format_size(entry.size),
        "modified": browse.format_modified(entry.modified),
    }


DIALOG_CSS = """
.fb-table .q-table--col-auto-width { display: none; }
.fb-table tr.selected td { background: rgba(59, 130, 246, 0.30) !important; }
.fb-link .q-btn__content { flex-wrap: nowrap; min-width: 0; }
.fb-link .block { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.fb-link .q-icon { flex-shrink: 0; }
"""


class FolderBrowser:
    """One dialog.  ``await FolderBrowser().pick(start)`` returns the chosen
    path (a file, or a folder via "Open"), or None if cancelled."""

    def __init__(self, settings=None):
        self.settings = settings if settings is not None else SettingsStore()
        self.current = ""  # "" = nothing shown yet / list of drives
        self.entries = []  # everything in the current folder
        self.selected = None  # the clicked row (dict) or None
        self.dialog = None
        self.address = None
        self.crumbs_row = None
        self.message = None
        self.table = None
        self.note = None
        self.name_filter = None
        self.links_column = None

    async def pick(self, start=""):
        ui.add_css(DIALOG_CSS)

        with ui.dialog() as self.dialog, ui.card().classes("w-[60rem] max-w-full"):
            ui.label("Choose a log file or folder").classes("text-lg")

            with ui.row().classes("w-full items-center no-wrap"):
                ui.button(icon="arrow_upward", on_click=self._go_up).props(
                    "flat dense"
                ).tooltip("Up one folder")
                self.address = (
                    ui.input(placeholder="Type a path and press Enter")
                    .classes("grow")
                    .props("dense outlined")
                    .on("keydown.enter", self._address_entered)
                    .mark("fb-address")
                )

            self.crumbs_row = ui.row().classes("w-full items-center gap-0")
            self.message = ui.label("").classes("text-sm text-red-700 whitespace-pre-line")
            self.message.set_visibility(False)

            with ui.row().classes("w-full no-wrap items-stretch"):
                self.links_column = ui.column().classes("w-44 gap-0 shrink-0")

                with ui.column().classes("grow gap-1 min-w-0"):
                    self.name_filter = (
                        ui.input(placeholder="Filter file names, e.g. *.log")
                        .classes("w-full")
                        .props("dense outlined clearable")
                        .on_value_change(self._refresh_table)
                        .mark("fb-filter")
                    )
                    self.table = (
                        ui.table(
                            columns=NAME_COLUMNS,
                            rows=[],
                            row_key="path",
                            selection="single",
                        )
                        .props("dense flat hide-bottom")
                        .classes("w-full fb-table")
                        .style("height: 20rem; overflow: auto")
                        .mark("fb-table")
                    )
                    self.table.add_slot("body-cell-name", NAME_SLOT)
                    self.table.on(
                        "rowClick", self._row_clicked, js_handler="(evt, row) => emit(row)"
                    )
                    self.table.on(
                        "rowDblclick", self._row_double, js_handler="(evt, row) => emit(row)"
                    )
                    self.note = ui.label("").classes("text-sm text-gray-500")
                    self.note.set_visibility(False)

            with ui.row().classes("w-full justify-end"):
                ui.button("Open", on_click=self._open_clicked).props(
                    "dense color=primary"
                ).mark("fb-open")
                ui.button("Cancel", on_click=lambda: self.dialog.submit(None)).props(
                    "flat dense"
                ).mark("fb-cancel")

        self.dialog.open()
        await self._fill_links()
        await self._show(start)

        result = await self.dialog
        self.dialog.delete()

        return result

    # ---- left column: drives, quick links, recent folders ---------------

    async def _fill_links(self):
        try:
            roots = await run.io_bound(browse.roots)
            links = await run.io_bound(browse.quick_links)
        except Exception:  # a failing drive probe must not break the dialog
            roots, links = [], []

        # Recent folders come from the Global Library (they survive restarts
        # and Clear all); the in-memory list is only a fallback for the moment
        # before the first background write has finished.
        state = await run.io_bound(self.settings.load)
        recent = state.recent_folders or logic.recent_folders()
        self.links_column.clear()

        with self.links_column:
            self._link_group("This PC", [(r.name, r.path) for r in roots], "computer")
            self._link_group("Places", [(e.name, e.path) for e in links], "star")
            self._link_group(
                "Recent", [(p, p) for p in recent], "history", marker="fb-recent"
            )

    def _link_group(self, title, items, icon, marker=None):
        if not items:
            return

        ui.label(title).classes("text-xs text-gray-500 pt-2")

        for number, (label, path) in enumerate(items):
            button = (
                ui.button(label, icon=icon, on_click=lambda _e, p=path: self._show(p))
                .props("flat dense no-caps align=left no-wrap")
                .classes("w-full fb-link")
                .tooltip(path)
            )

            if marker:
                button.mark(f"{marker}-{number}")

    # ---- showing a folder ----------------------------------------------------

    def _error(self, text):
        self.message.set_text(text)
        self.message.set_visibility(True)

    async def _show(self, path, select=None):
        """Show a folder.  An error keeps the previous folder on screen."""
        self.message.set_visibility(False)

        if not path:
            return

        try:
            entries = await run.io_bound(browse.list_dir, path)
        except browse.BrowseError as exc:
            self._error(str(exc))
            return

        self.current = path
        self.entries = entries
        self.selected = None
        self.address.set_value(path)
        self._fill_crumbs()
        self._refresh_table(select=select)

        # the next Browse... reopens here, also after a restart
        background_tasks.create(
            run.io_bound(self.settings.set_last_dialog_dir, path),
            name="save dialog folder",
        )

    def _fill_crumbs(self):
        self.crumbs_row.clear()

        with self.crumbs_row:
            for i, (label, full) in enumerate(browse.breadcrumbs(self.current)):
                if i:
                    ui.label(">").classes("text-gray-400 px-1")

                ui.button(
                    label, on_click=lambda _e, p=full: self._show(p)
                ).props("flat dense no-caps size=sm")

    def _refresh_table(self, _event=None, select=None):
        pattern = self.name_filter.value if self.name_filter else ""
        visible = browse.filter_entries(self.entries, pattern)
        shown, hidden = logic.limit_entries(visible)
        rows = [row_for(e) for e in shown]

        self.selected = None
        self.table.rows = rows
        self.table.selected = []

        if select:
            for row in rows:
                if row["path"] == select:
                    self.selected = row
                    self.table.selected = [row]

        self.table.update()

        if hidden:
            self.note.set_text(
                f"... and {hidden:,} more not shown. Type a file name in the "
                "filter box or the full path in the address bar."
            )
            self.note.set_visibility(True)
        elif not rows:
            self.note.set_text("(nothing to show here)")
            self.note.set_visibility(True)
        else:
            self.note.set_visibility(False)

    # ---- user actions ---------------------------------------------------------

    async def _address_entered(self, _event=None):
        kind, path = await run.io_bound(logic.classify_path, self.address.value)

        if kind == "folder":
            await self._show(path)
        elif kind == "file":
            # show its folder with the file selected; "Open" then takes it
            await self._show(str(logic.parent_of(path) or ""), select=path)
        elif kind == "empty":
            self._error("Type a folder path first, then press Enter.")
        else:
            self._error(
                f"Not found: {path}\nCheck the spelling, or click the "
                "folders above and in the list."
            )

    async def _go_up(self):
        parent = logic.parent_of(self.current)

        if parent:
            await self._show(parent)

    def _row_clicked(self, event):
        row = event.args if isinstance(event.args, dict) else None
        self.selected = row
        self.table.selected = [row] if row else []
        self.table.update()

    async def _row_double(self, event):
        row = event.args if isinstance(event.args, dict) else None

        if not row:
            return

        if row.get("is_dir"):
            await self._show(row["path"])
        else:
            self.dialog.submit(row["path"])

    def _open_clicked(self):
        if self.selected and not self.selected.get("is_dir"):
            self.dialog.submit(self.selected["path"])
        elif self.current:
            self.dialog.submit(self.current)
        else:
            self._error("Open a folder first, then press Open.")
