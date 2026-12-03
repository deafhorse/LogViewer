# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The one page of the app (``/``): open logs, filter, look at the rows.

Threading, in plain words
-------------------------
* Loading a log runs on a background thread inside the services layer.  That
  thread only drops small notes into this tab's mailbox (``EventQueue``).
* A timer on the page (``ui.timer``, every 0.2 s) empties the mailbox on the
  UI thread and updates the status line and the grid.
* Anything that can block (the database search, listing a folder, asking the
  disk what a path is) goes through ``await run.io_bound(...)``, so the page
  and all other tabs stay responsive.
* Each open browser tab has its own mailbox (``hub.register()`` when the page
  is built, ``hub.unregister()`` when the tab goes away).
"""

from pathlib import Path

from nicegui import Client, run, ui

from logview.core.queries import ROW_LIMIT
from logview.services import browse
from logview.services.ingest import DEFAULT_PARSER
from logview.ui import logic
from logview.ui.folder_browser import FolderBrowser

COLUMNS = [
    {"headerName": "Time", "field": "time", "width": 190},
    {
        "headerName": "Level",
        "field": "level",
        "width": logic.LEVEL_COLUMN_WIDTH,
        ":cellStyle": logic.level_style_js(),
    },
    {"headerName": "File", "field": "file", "width": 200},
    {
        "headerName": "Message",
        "field": "message",
        "flex": 1,
        "minWidth": 300,
        "tooltipField": "message",
    },
]


class MainPage:
    """The screen of one browser tab."""

    def __init__(self, session, hub):
        self.session = session
        self.hub = hub
        self.queue = None
        self.applied_filter = ""
        self.load_errors = []
        self.status_text = "Ready. Open a log file or a folder."
        self._searching = False
        self._dirty = False
        self.loading = False

    # ---- building the screen -------------------------------------------

    def build(self, client):
        self.queue = self.hub.register()
        client.on_delete(self.close)

        with ui.column().classes("w-full gap-2 p-2"):
            with ui.row().classes("w-full items-center no-wrap"):
                self.path_input = (
                    ui.input(
                        label="Log file or folder",
                        placeholder="Type a path or use Browse...",
                    )
                    .classes("grow")
                    .props("dense outlined")
                    .on("keydown.enter", self.open_path)
                    .mark("path")
                )
                ui.button("Browse...", on_click=self.browse_clicked).props("dense").mark("browse")
                self.parser_select = ui.select(
                    self.session.parsers.names(),
                    value=DEFAULT_PARSER,
                    label="Parser",
                ).props("dense outlined")
                ui.button("Open", on_click=self.open_path).props("dense color=primary").mark("open")
                ui.button("Clear all", on_click=self.clear_all).props("dense flat").mark("clear")

            self.filter_input = (
                ui.input(label="Filter", placeholder="level=ERROR AND source=*sip*")
                .classes("w-full")
                .props("dense outlined clearable")
                .on("keydown.enter", self.apply_filter)
                .mark("filter")
            )
            ui.label(logic.filter_hint()).classes("text-xs text-gray-500")

            self.grid = (
                ui.aggrid(
                    {
                        "columnDefs": COLUMNS,
                        "rowData": [],
                        "animateRows": False,
                        ":getRowId": "params => String(params.data.id)",
                        "overlayNoRowsTemplate": "No rows to show.",
                        "tooltipShowDelay": 300,
                    }
                )
                .classes("w-full")
                .style("height: calc(100vh - 250px); min-height: 300px")
                .mark("grid")
            )

            self.status = (
                ui.label(self.status_text)
                .classes("text-sm whitespace-pre-line")
                .mark("status")
            )
            self.count = ui.label("").classes("text-xs text-gray-600").mark("count")

        ui.timer(0.2, self.tick)
        self._dirty = True  # show whatever is already loaded (second tab)

    def close(self):
        """The tab went away: give back its mailbox."""
        if self.queue is not None:
            self.hub.unregister(self.queue)
            self.queue = None

    # ---- status helpers ---------------------------------------------------

    def set_status(self, text):
        self.status_text = text
        self.status.set_text(text)

    # ---- the timer: events -> screen -------------------------------------

    async def tick(self):
        if self.queue is None:
            return

        for event in self.queue.drain():
            kind = event.kind

            if kind == "status":
                self.set_status(event.text)
            elif kind == "error":
                self.load_errors.append(event.text)
                ui.notify(
                    f"{event.title}: {event.text}\n"
                    "This file was skipped. Check that it is a readable log "
                    "and that the parser fits.",
                    type="negative",
                    multi_line=True,
                    close_button=True,
                    timeout=0,
                )
            elif kind == "loaded":
                self.loading = False
                self.set_status(logic.loaded_text(
                        event.total,
                        len(self.load_errors),
                        len(self.session.ingest.sources),
                    ))
                self.load_errors = []
                self._dirty = True
            elif kind in ("refresh", "source_added", "sources_cleared"):
                self._dirty = True
            elif kind == "dropped":
                # events were lost: re-read the full state
                self._dirty = True

        if self._dirty and not self._searching:
            await self.run_search()

    async def run_search(self):
        """At most one search per tab at a time; if more events arrive while
        it runs, one more search follows."""
        self._searching = True

        try:
            while self._dirty:
                self._dirty = False
                result = await run.io_bound(
                    self.session.search, self.applied_filter, 0, ROW_LIMIT
                )
                self.show_result(result)
        except Exception as exc:  # never show a traceback to the user
            if exc.__class__.__name__ != "CancelledError":
                self.count.set_text(
                    "The rows could not be read. Try again or reopen the log."
                )
        finally:
            self._searching = False

    def show_result(self, result):
        if not result.ok:
            self.count.set_text(
                "Filter not applied - still showing the previous result. "
                + result.error
            )
            self.count.classes(replace="text-sm text-red-700")
            return

        self.count.classes(replace="text-xs text-gray-600")
        self.grid.options["rowData"] = logic.grid_rows(result.rows)
        self.grid.update()
        self.count.set_text(logic.count_text(len(result.rows)))

    # ---- user actions -------------------------------------------------------

    async def apply_filter(self, _event=None):
        self.applied_filter = (self.filter_input.value or "").strip()
        self._dirty = True

        if not self._searching:
            await self.run_search()

    async def browse_clicked(self, _event=None):
        kind, path = await run.io_bound(logic.classify_path, self.path_input.value)
        start = path

        if kind == "file":
            start = str(Path(path).parent)
        elif kind != "folder":
            start = ""

        start = await run.io_bound(
            logic.start_folder, start, logic.recent_folders(), str(Path.home())
        )

        chosen = await FolderBrowser().pick(start)

        if chosen:
            self.path_input.set_value(chosen)
            await self.open_path()  # same checks as the Open button

    async def open_path(self, _event=None):
        kind, path = await run.io_bound(logic.classify_path, self.path_input.value)

        if kind == "empty":
            self.set_status("Type a file or folder path first, or use Browse...")
            return

        if kind == "missing":
            self.set_status(
                f"Not found: {path}\nCheck the spelling, or use Browse... to pick it."
            )
            return

        if kind == "file":
            logic.add_recent_folder(str(Path(path).parent))
            self.start_load([path])
            return

        if await run.io_bound(logic.is_root_path, path):
            self.set_status(
                f"{path} is a whole drive (or the top of the file system) - "
                "that is too much to load. Pick the folder that holds your logs."
            )
            return

        logic.add_recent_folder(path)
        self.set_status(f"Looking for files in {path} ...")

        try:
            files = await run.io_bound(browse.files_in, path)
        except browse.BrowseError as exc:
            self.set_status(str(exc))
            return

        decision = logic.folder_file_decision(len(files))

        if decision == "empty":
            self.set_status(f"There are no files in {path}.")
        elif decision == "refuse":
            self.set_status(
                f"{path} holds {len(files):,} files - too many to load at once "
                f"(limit {logic.MAX_FILE_COUNT:,}). Pick a smaller folder."
            )
        elif decision == "confirm" and not await self.confirm_many(path, len(files)):
            self.set_status("Cancelled. Nothing was loaded.")
        else:
            self.start_load(files)

    async def confirm_many(self, path, count):
        with ui.dialog() as dialog, ui.card():
            ui.label(
                f"{path} holds {count:,} files. Loading them all can take a "
                "long time. Continue?"
            )

            with ui.row():
                ui.button("Load all", on_click=lambda: dialog.submit(True))
                ui.button("Cancel", on_click=lambda: dialog.submit(False)).props("flat")

        dialog.open()
        answer = await dialog
        dialog.delete()

        return bool(answer)

    async def clear_all(self, _event=None):
        """Remove all loaded files and their rows (all tabs see it)."""
        if self.loading:
            self.set_status("Loading is still running - wait until it is done, then clear.")
            return

        await run.io_bound(self.session.db.clear)
        self.session.ingest.remove_all()
        self.load_errors = []
        self.set_status("Cleared. 0 files open.")
        self._dirty = True

    def start_load(self, files):
        """Hand the files to the loader (it works in the background)."""
        already = set(self.session.ingest.sources)
        new = [f for f in files if f not in already]

        if not new:
            self.set_status("These files are already open - nothing was loaded again.")
            return

        skipped = len(files) - len(new)

        self.load_errors = []
        note = f" ({skipped:,} already open, skipped)" if skipped else ""
        self.loading = True
        self.set_status(f"Loading {len(new):,} file(s){note}...")
        self.session.ingest.add(new, self.parser_select.value or DEFAULT_PARSER)


def register_pages(session, hub):
    """Create the page ``/``.  Every browser tab gets its own ``MainPage``."""

    @ui.page("/")
    def index(client: Client):
        MainPage(session, hub).build(client)
