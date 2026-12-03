# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The one page of the app (``/``): open logs, filter, look at the rows.

Threading, in plain words
-------------------------
* Loading a log runs on a background thread inside the services layer.  That
  thread only drops small notes into this tab's mailbox (``EventQueue``).
* A timer on the page (``ui.timer``, every 0.2 s) empties the mailbox on the
  UI thread and updates the status line and the row count.  The grid itself
  (``log_grid.py``) asks for rows only when you scroll.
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
from logview.ui.log_grid import LogGrid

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
        "headerName": "Line",
        "field": "line",
        "width": 80,
        "type": "rightAligned",
    },
    {
        "headerName": "Message",
        "field": "message",
        "flex": 1,
        "minWidth": 300,
        # a joined multi-line message shows its first line; the tooltip has all
        ":tooltipValueGetter": logic.TOOLTIP_JS,
    },
]


class MainPage:
    """The screen of one browser tab."""

    def __init__(self, session, hub):
        self.session = session
        self.hub = hub
        self.queue = None
        self.load_errors = []
        self.load_notices = []  # e.g. "app.log: 3 lines could not be read ..."
        self.status_text = "Ready. Open a log file or a folder."
        self._counting = False
        self._count_dirty = False  # the match count must be read again
        self._cancelling = False  # Cancel was clicked, the loader has not stopped yet
        self._cancel_note = ""  # what the loader said when it was stopped
        self._cancel_shown = False
        self.total = None  # None while the count is running
        self.count_failed = False
        self._count_after = 0.0  # throttle while a load streams in
        self.log_grid = LogGrid(session, COLUMNS)

    @property
    def loading(self):
        """True while the loader is busy - for every tab, not only the one
        that started the load (the loader keeps this state itself)."""
        return self.session.ingest.busy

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
                self.cancel_button = (
                    ui.button("Cancel", on_click=self.cancel_clicked)
                    .props("dense color=negative")
                    .mark("cancel")
                )
                self.cancel_button.set_visibility(False)

            self.filter_input = (
                ui.input(label="Filter", placeholder="level=ERROR AND source=*sip*")
                .classes("w-full")
                .props("dense outlined clearable")
                .on("keydown.enter", self.apply_filter)
                .mark("filter")
            )
            ui.label(logic.filter_hint()).classes("text-xs text-gray-500")

            with ui.row().classes("w-full items-center gap-2"):
                self.order_toggle = (
                    ui.toggle(
                        {"desc": "Newest first", "asc": "Oldest first"},
                        value="desc",
                        on_change=self.order_changed,
                    )
                    .props("dense no-caps")
                    .mark("order")
                )
                ui.button("Top", on_click=self.log_grid.go_top).props("dense flat").mark("go-top")
                ui.button("Bottom", on_click=self.log_grid.go_bottom).props("dense flat").mark("go-bottom")
                self.jump_input = (
                    ui.input(
                        label="Jump to time",
                        placeholder="10:30  or  2026-12-02 10:30:15",
                    )
                    .props("dense outlined")
                    .on("keydown.enter", self.jump_clicked)
                    .mark("jump")
                )
                ui.button("Go", on_click=self.jump_clicked).props("dense flat").mark("jump-go")
                self.rows_label = ui.label("").classes("text-sm").mark("rows-label")

            self.log_grid.build()

            self.status = (
                ui.label(self.status_text)
                .classes("text-sm whitespace-pre-line")
                .mark("status")
            )
            self.count = ui.label("").classes("text-xs text-gray-600").mark("count")

        self.update_rows_label()
        self.sync_cancel_button()

        if self.loading:  # a second tab opened while a load is running
            progress = self.session.ingest.progress()
            self.set_status(logic.progress_text(
                progress.current, progress.files_done, progress.files_total, progress.rows
            ))

        ui.timer(0.2, self.tick)
        self._count_dirty = True  # count whatever is already loaded (second tab)

    def close(self):
        """The tab went away: give back its mailbox."""
        if self.queue is not None:
            self.hub.unregister(self.queue)
            self.queue = None

    # ---- status helpers ---------------------------------------------------

    def set_status(self, text):
        self.status_text = text
        self.status.set_text(text)

    def set_note(self, text, error=False):
        """The small line under the status: a hint or a plain error."""
        self.count.classes(replace="text-sm text-red-700" if error else "text-xs text-gray-600")
        self.count.set_text(text)

    def update_rows_label(self):
        self.rows_label.set_text(
            logic.rows_text(
                self.total,
                filtered=bool(self.log_grid.filter),
                counting=not self.count_failed,
            )
        )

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
            elif kind == "progress":
                if not self._cancelling:
                    self.set_status(logic.progress_text(
                        event.source, event.files_done, event.files_total, event.total
                    ))
            elif kind == "notice":
                self.load_notices.append(event.text)
            elif kind == "cancelled":
                self._cancel_note = logic.cancelled_text(
                    event.source, event.count, event.total, event.skipped
                )
            elif kind == "loaded":
                self._cancelling = False

                if self._cancel_note:
                    text = self._cancel_note
                    self._cancel_note = ""
                else:
                    text = logic.loaded_text(
                        event.total,
                        len(self.load_errors),
                        len(self.session.ingest.sources),
                    )

                self.set_status(logic.with_notices(text, self.load_notices))
                self.load_errors = []
                self.load_notices = []
                self._count_after = 0.0  # final numbers right away
                self._count_dirty = True
                background_tasks.create(
                    run.io_bound(self.session.db.checkpoint),
                    name="checkpoint",
                )
            elif kind in ("sources_cleared", "dropped"):
                # everything may have changed (or events were lost): start
                # again from the top and re-read the count
                self.restart_view()
            elif kind in ("refresh", "source_added"):
                self._count_dirty = True

        self.sync_cancel_button()

        if self.loading:
            # the loader sends no note per batch, so while it runs the count
            # is asked again by the clock (throttled to every 2 s below);
            # otherwise the total (and the grid) would stay at the size of
            # the first batch until the load ends
            self._count_dirty = True

        now = time.monotonic()

        if (
            self._count_dirty
            and not self._counting
            and now >= self._count_after
        ):
            # while a load streams in, count at most every 2 s (every count
            # holds a read snapshot that keeps the WAL file from shrinking);
            # the grid re-reads its rows when the count changes
            self._count_after = now + 2.0 if self.loading else 0.0
            background_tasks.create(self.run_count(), name="count rows")

    def sync_cancel_button(self):
        """The Cancel button shows only while the loader is busy."""
        busy = self.loading

        if busy != self._cancel_shown:
            self._cancel_shown = busy
            self.cancel_button.set_visibility(busy)

    def cancel_clicked(self, _event=None):
        if self.session.ingest.cancel_load():
            self._cancelling = True
            self.set_status("Cancelling... (rows already loaded stay)")

    def restart_view(self):
        """Same filter and order, empty cache, top of the list, new count."""
        self.total = None
        self.count_failed = False
        self.log_grid.reset()
        self._count_dirty = True
        self.update_rows_label()

    async def run_count(self):
        """At most one count per tab at a time.  It uses its own database
        connection, so the rows are not held back by it."""
        self._counting = True

        try:
            while self._count_dirty:
                self._count_dirty = False
                text = self.log_grid.filter
                result = await run.io_bound(self.session.count, text)

                if result.cancelled:
                    self._count_dirty = True  # stopped on purpose; count again
                    continue

                if text != self.log_grid.filter:
                    continue  # the filter changed meanwhile; count again

                self.count_failed = not result.ok

                if result.ok:
                    self.total = result.total
                    self.log_grid.set_total(self.total)

                self.update_rows_label()
        except Exception as exc:  # never show a traceback to the user
            if exc.__class__.__name__ != "CancelledError":
                self.rows_label.set_text("The row count is not available.")
        finally:
            self._counting = False

    # ---- user actions -------------------------------------------------------

    async def apply_filter(self, _event=None):
        text = (self.filter_input.value or "").strip()
        result, changed, committed = await self.log_grid.apply(filter_text=text)

        if not committed:
            return  # a newer request decides

        if not result.ok:
            self.set_note(
                "Filter not applied - still showing the previous result. "
                + result.error,
                error=True,
            )
            return

        self.set_note("")

        if changed:
            self.total = None  # shows "counting..." until the new count
            self.count_failed = False
            self._count_after = 0.0
            self._count_dirty = True
            self.update_rows_label()

    async def order_changed(self, event):
        order = event.value

        if order not in ("desc", "asc") or order == self.log_grid.order:
            return

        result, _changed, committed = await self.log_grid.apply(order=order)

        if not committed:
            return

        if not result.ok:
            self.set_note(result.error, error=True)
            return

        self.set_note("")

        if self.total is not None:  # same rows, other direction: no recount
            self.log_grid.set_total(self.total)

    async def jump_clicked(self, _event=None):
        """Scroll to the row at a typed time (in the current filter/order)."""
        text = (self.jump_input.value or "").strip()

        if not text:
            self.set_note("Type a time to jump to, e.g. 10:30 or 2026-12-02 10:30:15.", error=True)
            return

        key = self.log_grid.key
        result = await run.io_bound(
            self.session.position_of_time,
            self.log_grid.filter,
            text,
            self.log_grid.order,
        )

        if key != self.log_grid.key:
            return  # filter or order changed meanwhile: the position is stale

        if not result.ok:
            self.set_note(result.error, error=True)
            return

        if self.total is not None and result.index >= self.total:
            # the rows are there, the count is behind (a load is running)
            self._count_after = 0.0
            self._count_dirty = True

        self.log_grid.jump_to(result.index, result.target)
        self.set_note(f"Jumped to {result.target}.")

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
        self.load_notices = []
        self.set_status("Cleared. 0 files open.")
        self.restart_view()

    def start_load(self, files):
        """Hand the files to the loader (it works in the background)."""
        # a file that is open (any spelling of its path) is not read again;
        # one that was cut short or failed is read again
        new = [f for f in files if not self.session.ingest.is_open(f)]

        if not new:
            self.set_status("These files are already open - nothing was loaded again.")
            return

        skipped = len(files) - len(new)

        self.load_errors = []
        self.load_notices = []
        note = f" ({skipped:,} already open, skipped)" if skipped else ""
        self.set_status(f"Loading {len(new):,} file(s){note}...")
        self.session.ingest.add(new, self.parser_select.value or DEFAULT_PARSER)


def register_pages(session, hub):
    """Create the page ``/``.  Every browser tab gets its own ``MainPage``."""

    @ui.page("/")
    def index(client: Client):
        MainPage(session, hub).build(client)
