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

import time
from pathlib import Path

from nicegui import Client, background_tasks, run, ui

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
        self._counting = False
        self._dirty = False  # rows must be read again
        self._count_dirty = False  # the match count must be read again
        self.loading = False
        self.page = 0  # 0 = newest rows
        self.page_size = logic.DEFAULT_PAGE_SIZE
        self.total = None  # None while the count is running
        self.count_failed = False
        self._pending = None  # (filter, page, size) asked by the user, not yet shown
        self._count_after = 0.0  # throttle while a load streams in
        self._rows_after = 0.0
        self.shown = 0  # rows on screen
        self.shown_page = 0
        self.shown_size = logic.DEFAULT_PAGE_SIZE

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

            with ui.row().classes("w-full items-center gap-2"):
                self.btn_newest = (
                    ui.button("Newest", on_click=lambda: self.go_to("newest"))
                    .props("dense flat").mark("pager-newest")
                )
                self.btn_newer = (
                    ui.button("Newer", on_click=lambda: self.go_to("newer"))
                    .props("dense flat").mark("pager-newer")
                )
                self.btn_older = (
                    ui.button("Older", on_click=lambda: self.go_to("older"))
                    .props("dense flat").mark("pager-older")
                )
                self.btn_oldest = (
                    ui.button("Oldest", on_click=lambda: self.go_to("oldest"))
                    .props("dense flat").mark("pager-oldest")
                )
                self.size_select = (
                    ui.select(
                        list(logic.PAGE_SIZES),
                        value=self.page_size,
                        label="Rows per page",
                        on_change=self.size_changed,
                    )
                    .props("dense outlined")
                    .mark("pager-size")
                )
                self.pager_label = (
                    ui.label("").classes("text-sm").mark("pager-label")
                )

            self.status = (
                ui.label(self.status_text)
                .classes("text-sm whitespace-pre-line")
                .mark("status")
            )
            self.count = ui.label("").classes("text-xs text-gray-600").mark("count")

        self.update_pager()
        ui.timer(0.2, self.tick)
        self._dirty = True  # show whatever is already loaded (second tab)
        self._count_dirty = True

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
                self._count_after = 0.0  # final numbers right away
                self._rows_after = 0.0
                self.new_data()
                background_tasks.create(
                    run.io_bound(self.session.db.checkpoint),
                    name="checkpoint",
                )
            elif kind in ("sources_cleared", "dropped"):
                # everything may have changed (or events were lost): go back
                # to the newest rows and re-read the full state
                self.page = 0
                self._dirty = True
                self._count_dirty = True
            elif kind in ("refresh", "source_added"):
                self.new_data()

        now = time.monotonic()

        if (
            self._count_dirty
            and not self._counting
            and now >= self._count_after
        ):
            # while a load streams in, count at most every 2 s (every count
            # holds a read snapshot that keeps the WAL file from shrinking)
            self._count_after = now + 2.0 if self.loading else 0.0
            background_tasks.create(self.run_count(), name="count rows")

        if (
            self._dirty
            and not self._searching
            and (self._pending is not None or now >= self._rows_after)
        ):
            self._rows_after = now + 1.0 if self.loading else 0.0
            await self.run_search()

    def new_data(self):
        """New rows arrived.  On the newest page the rows are refreshed; on
        an older page the page stays as it is (only the total changes)."""
        self._count_dirty = True

        if self.page == 0:
            self._dirty = True

    async def run_search(self):
        """At most one search per tab at a time; if more events arrive while
        it runs, one more search follows.

        A request from the user (filter, page, page size) becomes the shown
        state only when its search succeeded; a bad filter leaves filter,
        page and total as they were.  A result that a newer request has
        already replaced is dropped (no flash of old rows)."""
        self._searching = True

        try:
            while self._dirty:
                self._dirty = False
                request = self._pending
                self._pending = None

                if request is None:
                    request = (self.applied_filter, self.page, self.page_size)

                text, page, size = request
                result = await run.io_bound(
                    self.session.search,
                    text,
                    logic.page_offset(page, size),
                    size,
                )

                if self._pending is not None:
                    self._dirty = True  # a newer request is waiting
                    continue

                if result.ok:
                    self.commit_request(text, page, size)
                elif size != self.page_size:
                    self.size_select.set_value(self.page_size)

                self.show_result(result, page, size)
        except Exception as exc:  # never show a traceback to the user
            if exc.__class__.__name__ != "CancelledError":
                self.count.set_text(
                    "The rows could not be read. Try again or reopen the log."
                )
        finally:
            self._searching = False

    def commit_request(self, text, page, size):
        """The search for this filter / page / size worked: make it the
        current state."""
        if text != self.applied_filter:
            self.applied_filter = text
            self.total = None  # shows "counting..." until the new count
            self.count_failed = False
            self.session.interrupt_count()  # a count of the old filter

        self._count_after = 0.0
        self._count_dirty = True  # also refreshes N for the same filter
        self.page = page
        self.page_size = size

    async def run_count(self):
        """At most one count per tab at a time.  It uses its own database
        connection, so the rows are not held back by it."""
        self._counting = True

        try:
            while self._count_dirty:
                self._count_dirty = False
                text = self.applied_filter
                result = await run.io_bound(self.session.count, text)

                if result.cancelled:
                    self._count_dirty = True  # stopped on purpose; count again
                    continue

                if text != self.applied_filter:
                    continue  # the filter changed meanwhile; count again

                self.count_failed = not result.ok

                if result.ok:
                    self.total = result.total
                    last = logic.last_page(self.total, self.page_size)

                    if self.page > last:  # e.g. rows were removed
                        self.page = last
                        self._dirty = True

                self.update_pager()
        except Exception as exc:  # never show a traceback to the user
            if exc.__class__.__name__ != "CancelledError":
                self.pager_label.set_text("The row count is not available.")
        finally:
            self._counting = False

    def show_result(self, result, page=0, size=logic.DEFAULT_PAGE_SIZE):
        if not result.ok:
            self.count.set_text(
                "Filter not applied - still showing the previous result. "
                + result.error
            )
            self.count.classes(replace="text-sm text-red-700")
            return

        self.count.classes(replace="text-xs text-gray-600")
        self.count.set_text("")
        self.grid.options["rowData"] = logic.grid_rows(result.rows)
        self.grid.update()
        self.shown = len(result.rows)
        self.shown_page = page
        self.shown_size = size
        self.update_pager()

    def update_pager(self):
        self.pager_label.set_text(
            logic.pager_text(
                self.shown_page, self.shown_size, self.shown, self.total,
                counting=not self.count_failed,
            )
        )
        newest = self.page <= 0
        older = logic.can_go_older(
            self.page, self.page_size, self.shown, self.total
        )
        self.btn_newest.set_enabled(not newest)
        self.btn_newer.set_enabled(not newest)
        self.btn_older.set_enabled(older)
        self.btn_oldest.set_enabled(
            self.total is not None
            and self.page < logic.last_page(self.total, self.page_size)
        )

    # ---- user actions -------------------------------------------------------

    async def go_to(self, where):
        """Pager buttons: newest / newer / older / oldest."""
        if where == "newest":
            page = 0
        elif where == "newer":
            page = self.page - 1
        elif where == "older":
            page = self.page + 1
        else:
            page = logic.last_page(self.total, self.page_size)

        if self.total is not None:
            page = logic.clamp_page(page, self.total, self.page_size)

        await self.request(self.applied_filter, max(0, page), self.page_size)

    async def size_changed(self, event):
        try:
            size = int(event.value)
        except (TypeError, ValueError):
            return

        if size == self.page_size or size not in logic.PAGE_SIZES:
            return

        await self.request(self.applied_filter, 0, size)

    async def apply_filter(self, _event=None):
        # a new filter starts at the newest rows
        await self.request((self.filter_input.value or "").strip(), 0, self.page_size)

    async def request(self, text, page, size):
        """Ask for rows; the screen state changes when the search worked."""
        self._pending = (text, page, size)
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
        self.page = 0
        self._dirty = True
        self._count_dirty = True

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
