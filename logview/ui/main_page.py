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

import asyncio
import time
from pathlib import Path

from nicegui import Client, background_tasks, run, ui

from logview.core.filter import timevalue
from logview.services import browse
from logview.services.ingest import DEFAULT_PARSER
from logview.services.session import CONTEXT_CHOICES
from logview.services.saved_filters import NameExistsError, SavedFilterError, SavedFilterStore
from logview.ui import filter_logic, logic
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
        self._index_shown = None  # percent of the index build shown under the status
        self._cancel_note = ""  # what the loader said when it was stopped
        self._cancel_shown = False
        self.total = None  # None while the count is running
        self.count_failed = False
        self._count_after = 0.0  # throttle while a load streams in
        self.log_grid = LogGrid(session, COLUMNS)
        self.log_grid.context_handler = self.open_cell_menu
        # the click-built part of the filter (chips, time range, right click)
        self.level_chips = filter_logic.ChipSet()
        self.file_chips = filter_logic.ChipSet()
        self.extras = []  # ready filter pieces from right-click choices
        self.facet_levels = []  # [(key, name, rows)], most severe first
        self.facet_files = []  # [(key, path, rows)]
        self._apply_seq = 0  # numbers the calls of apply_filter
        self._menu_dialog = None
        self.file_spelling = {}  # file key -> path, for a file picked by right click
        self._facets_dirty = False
        self._facets_busy = False
        self._facets_after = 0.0
        self._range_applied = ("", "")  # From / To text of the last apply
        self._warning = ""  # the From / To warning shown in the note line
        self._cap_note = ""  # why context is not shown (too many rows), or ""
        # saved filters (the file is shared by all tabs; see services/saved_filters.py)
        self.store = SavedFilterStore(session.app_dir)
        self.saved = []  # [SavedFilter], in saved order
        self.saved_errors = {}  # name -> why its text no longer compiles
        self.saved_active = {}  # name -> True when excluded (NOT); insertion order kept
        self.saved_mode = "all"  # "all" = AND, "any" = OR, for two or more active
        self.history = []  # applied filter texts, newest first
        self._saved_notice = ""  # the last file notice shown in this tab
        self._history_lock = asyncio.Lock()  # history writes go one at a time, in order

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

            # ---- the filter bar: everything here works by clicking ------------
            self.level_row = ui.row().classes("w-full items-center gap-1")
            self.file_row = ui.row().classes("w-full items-center gap-1")

            with ui.row().classes("w-full items-center gap-2"):
                self.from_input = (
                    ui.input(label="From", placeholder="10:30  or  2026-12-02 10:30")
                    .classes("w-56")
                    .props("dense outlined clearable")
                    .on("keydown.enter", self.apply_filter)
                    .on("blur", self.range_blur)
                    .mark("from")
                )
                self.to_input = (
                    ui.input(label="To", placeholder="10:45  or  2026-12-02 10:45")
                    .classes("w-56")
                    .props("dense outlined clearable")
                    .on("keydown.enter", self.apply_filter)
                    .on("blur", self.range_blur)
                    .mark("to")
                )

                for minutes, label in filter_logic.QUICK_RANGES:
                    ui.button(
                        label, on_click=lambda m=minutes: self.quick_range(m)
                    ).props("dense flat no-caps").mark(f"quick-{minutes}")

                ui.button("Clear filters", on_click=self.clear_filters).props(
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
                        on_change=self.context_changed,
                    )
                    .props("dense no-caps")
                    .mark("context")
                )

            self.extras_row = ui.row().classes("w-full items-center gap-1")
            self.extras_row.set_visibility(False)

            self.saved_row = ui.row().classes("w-full items-center gap-1").mark("saved-row")

            with ui.row().classes("w-full items-center no-wrap gap-1"):
                self.filter_input = (
                    ui.input(label="Filter", placeholder="level=ERROR AND source=*sip*")
                    .classes("grow")
                    .props("dense outlined clearable")
                    .on("keydown.enter", self.apply_typed)
                    .mark("filter")
                )

                with ui.button(icon="history").props("flat dense round").mark("history"):
                    ui.tooltip("Recent filters")
                    self.history_menu = ui.menu()

                ui.button(icon="bookmark_add", on_click=self.save_clicked).props(
                    "flat dense round"
                ).mark("save-filter").tooltip("Save the filter that is applied now, under a name")

            ui.label(logic.filter_hint()).classes("text-xs text-gray-500")
            self.active_line = (
                ui.label("")
                .classes("text-xs text-gray-700 break-all")
                .mark("active-filter")
            )
            self.active_line.set_visibility(False)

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
        self.render_chips()
        self.render_saved()
        self.render_history()
        self._facets_dirty = True  # chips for whatever is already loaded
        ui.timer(0.05, self.reload_saved, once=True)  # read filters.json (off the page build)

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
        self._index_shown = None  # the next tick adds the index line again
        self.status.set_text(text)

    def sync_index_status(self):
        """While the full-text index is built after a big load, a second
        line under the status says how far it is; it goes away when done."""
        progress = getattr(self.session, "index_progress", None)
        percent = progress() if callable(progress) else None

        if self.loading:
            percent = None

        if percent == self._index_shown:
            return

        self._index_shown = percent

        if percent is None:
            self.status.set_text(self.status_text)
        else:
            self.status.set_text(
                f"{self.status_text}\nIndexing for fast search... {percent}%"
            )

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
                self._facets_dirty = True
                self._facets_after = 0.0
                background_tasks.create(
                    run.io_bound(self.session.db.checkpoint),
                    name="checkpoint",
                )
            elif kind in ("sources_cleared", "dropped"):
                # everything may have changed (or events were lost): start
                # again from the top and re-read the count
                self.restart_view()

                if kind == "sources_cleared" and self.reset_click_filters():
                    background_tasks.create(self.apply_filter(), name="apply filter")
            elif kind in ("refresh", "source_added"):
                self._count_dirty = True
                self._facets_dirty = True

        self.sync_cancel_button()
        self.sync_index_status()

        if self.loading:
            # the loader sends no note per batch, so while it runs the count
            # is asked again by the clock (throttled to every 2 s below);
            # otherwise the total (and the grid) would stay at the size of
            # the first batch until the load ends
            self._count_dirty = True
            self._facets_dirty = True

        now = time.monotonic()

        if self._facets_dirty and not self._facets_busy and now >= self._facets_after:
            # the chip counts follow the data; while a load streams in they
            # are read at most every 5 s
            self._facets_after = now + 5.0 if self.loading else 0.0
            background_tasks.create(self.run_facets(), name="level and file counts")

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
        self._facets_dirty = True
        self._facets_after = 0.0
        self.update_rows_label()

    async def run_count(self):
        """At most one count per tab at a time.  It uses its own database
        connection, so the rows are not held back by it."""
        self._counting = True

        try:
            while self._count_dirty:
                self._count_dirty = False
                text, context = self.log_grid.filter, self.log_grid.context
                result = await run.io_bound(self.session.count, text, context)

                if result.cancelled:
                    self._count_dirty = True  # stopped on purpose; count again
                    continue

                if (text, context) != (self.log_grid.filter, self.log_grid.context):
                    continue  # the filter changed meanwhile; count again

                self.count_failed = not result.ok

                if result.ok and result.context_capped != self.log_grid.capped:
                    # rows were added and the filter crossed the context cap
                    # (or fell back under it): show the other kind of rows
                    self.log_grid.capped = result.context_capped
                    self._cap_note = result.context_note
                    self.show_notes()
                    self.log_grid.reset(interrupt=False)
                    self.total = None
                    self.update_rows_label()
                    self._count_dirty = True
                    continue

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

    # ---- the filter bar ---------------------------------------------------

    def click_state(self):
        """What the bar holds besides the typed filter."""
        return {
            "levels": self.level_chips,
            "files": self.file_chips,
            "time_from": (self.from_input.value or "").strip(),
            "time_to": (self.to_input.value or "").strip(),
            "extras": self.extras,
            "saved": self.saved_text(),
        }

    def snapshot(self):
        """A copy of the click-built state, to go back to if a change fails."""
        return (
            self.level_chips.copy(),
            self.file_chips.copy(),
            list(self.extras),
            self.from_input.value or "",
            self.to_input.value or "",
            dict(self.saved_active),
            self.saved_mode,
        )

    def restore(self, snap):
        self.level_chips, self.file_chips, extras, time_from, time_to, active, mode = snap
        self.extras = list(extras)
        self.saved_active = dict(active)
        self.saved_mode = mode
        self.from_input.set_value(time_from)
        self.to_input.set_value(time_to)
        self.render_chips()
        self.render_saved()

    async def change(self, mutate):
        """Change the click-built state, show the result - and put the state
        (and the chips) back if the new filter could not be applied."""
        snap = self.snapshot()
        mutate()
        self.render_chips()
        self.render_saved()

        if await self.apply_filter() is False:
            self.restore(snap)

    def reset_click_filters(self):
        """Switch every chip on, empty the time range and the right-click
        choices (not the typed filter).  True if anything was set."""
        was_set = filter_logic.has_click_filters(**self.click_state())
        self.level_chips = filter_logic.ChipSet()
        self.file_chips = filter_logic.ChipSet()
        self.extras = []
        self.saved_active = {}
        self.saved_mode = "all"
        self.from_input.set_value("")
        self.to_input.set_value("")
        self.render_chips()
        self.render_saved()

        return was_set

    def file_names(self):
        """``{file key: path}`` for the file chips' filter pieces."""
        names = dict(self.file_spelling)
        names.update({key: source for key, source, _ in self.facet_files})

        return names

    async def apply_filter(self, _event=None):
        """Join chips, time range, right-click choices and the typed filter
        (AND) and show the rows.  Returns True when the filter was applied,
        False when it could not be (the previous result stays, a plain note
        says why) and None when a newer call took over."""
        self._apply_seq += 1
        seq = self._apply_seq
        typed = (self.filter_input.value or "").strip()
        problem = self.session.check_filter(typed)  # the typed part on its own

        if problem:
            self.set_note(
                "Filter not applied - still showing the previous result. " + problem,
                error=True,
            )
            return False

        state = self.click_state()
        newest = None

        if state["time_from"] or state["time_to"]:
            newest = await run.io_bound(self.session.newest_time)

            if seq != self._apply_seq:
                return None  # a newer call started meanwhile: it decides

            state = self.click_state()  # read again: it may have changed

        try:
            text = filter_logic.compose_filter(
                typed, newest=newest, file_names=self.file_names(), **state
            )
        except ValueError as exc:
            self.set_note(
                "Filter not applied - still showing the previous result. " + str(exc),
                error=True,
            )
            return False

        self._range_applied = (state["time_from"], state["time_to"])
        result, changed, committed = await self.log_grid.apply(
            filter_text=text, context=self.context_value()
        )

        if not committed or seq != self._apply_seq:
            return None  # a newer request decides

        if not result.ok:
            self.set_note(
                "Filter not applied - still showing the previous result. "
                + result.error
                + (f"\nThe filter was: {text}" if text != typed else "")
                + self.saved_hint(),
                error=True,
            )
            return False

        warning = filter_logic.range_warning(state["time_from"], state["time_to"], newest)
        self._warning = warning or ""
        self._cap_note = result.context_note
        self.show_notes()

        if changed:
            self.total = None  # shows "counting..." until the new count
            self.count_failed = False
            self._count_after = 0.0
            self._count_dirty = True
            self.update_rows_label()

        return True

    def saved_hint(self):
        """Names the saved filters in use (a saved text that is fine alone
        can still be too long or too nested once it is joined with the rest)."""
        if not self.saved_active:
            return ""

        names = ", ".join(f'"{n}"' for n in self.saved_active)

        return f"\nSaved filters in use: {names}. If one of them is the cause, switch it off."

    async def apply_typed(self, _event=None):
        """Enter in the filter box: apply, and remember what was typed (the
        history holds typed filters only, not chip clicks)."""
        typed = (self.filter_input.value or "").strip()

        if await self.apply_filter() is True and typed:
            background_tasks.create(self.record_history(typed), name="filter history")

    def show_notes(self):
        """The note line (From / To warning, then why context is not shown)
        and the Active filter line, from what the last apply / count found."""
        self.set_note(
            "\n".join(part for part in (self._warning, self._cap_note) if part),
            error=bool(self._warning),
        )
        self.show_active_filter(self.log_grid.filter, context_applied=not self._cap_note)

    def show_active_filter(self, text, context_applied=False):
        """The line under the bar: the whole filter as text (hidden when only
        the typed filter is in use - it is in its own box, unless context is
        on).  ``context_applied``: context rows are really shown."""
        context = self.context_value() if context_applied else 0
        clicks = filter_logic.has_click_filters(**self.click_state())

        if (clicks or context) and text:
            self.active_line.set_text(filter_logic.active_filter_text(text, context))
            self.active_line.set_visibility(True)
        else:
            self.active_line.set_visibility(False)

    def context_value(self):
        """Entries of context chosen in the selector (0 = none)."""
        value = self.context_select.value

        return value if value in CONTEXT_CHOICES else 0

    async def context_changed(self, _event=None):
        if self.context_value() == self.log_grid.context:
            return

        if await self.apply_filter() is False:
            # not applied (e.g. a bad typed filter): the toggle goes back
            self.context_select.set_value(self.log_grid.context)

    async def range_blur(self, _event=None):
        """Leaving From / To applies the range when it was edited."""
        now = (
            (self.from_input.value or "").strip(),
            (self.to_input.value or "").strip(),
        )

        if now != self._range_applied:
            await self.apply_filter()

    async def quick_range(self, minutes):
        """Last N minutes, counted back from the newest row (not the clock)."""
        newest = await run.io_bound(self.session.newest_time)

        if not newest:
            self.set_note("There are no rows with a date yet.", error=True)
            return

        try:
            start = filter_logic.minutes_back(newest, minutes)
        except (ValueError, OverflowError):
            self.set_note(
                f"The newest row's time ({newest}) cannot be used for a quick "
                "range. Type From and To yourself.",
                error=True,
            )
            return

        def mutate():
            self.from_input.set_value(start)
            self.to_input.set_value("")

        await self.change(mutate)

    async def clear_filters(self, _event=None):
        """Everything back to "show all": chips, range, right-click choices
        and the typed filter."""
        self.reset_click_filters()
        self.filter_input.set_value("")
        await self.apply_filter()

    async def toggle_level(self, key):
        await self.change(lambda: self.level_chips.toggle(key, [k for k, _, _ in self.facet_levels]))

    async def toggle_file(self, key):
        await self.change(lambda: self.file_chips.toggle(key, [k for k, _, _ in self.facet_files]))

    async def remove_extra(self, clause):
        def mutate():
            if clause in self.extras:
                self.extras.remove(clause)

        await self.change(mutate)

    # ---- saved filters and history ------------------------------------------

    def saved_text(self):
        """The active saved filters as one filter piece ("" for none)."""
        by_name = {f.name: f.text for f in self.saved if f.name not in self.saved_errors}
        items = [
            (by_name[name], negate)
            for name, negate in self.saved_active.items()
            if name in by_name
        ]

        return filter_logic.compose_saved(items, self.saved_mode)

    async def reload_saved(self):
        """Read filters.json again (off the event loop) and redraw."""
        state = await run.io_bound(self.store.load)

        if self.take_state(state):
            await self.apply_filter()

    def take_state(self, state):
        """Use a state read from disk: the list, the history, the filters
        whose text no longer compiles, and the active set without the ones
        that are gone.  Shows a notice about a damaged file once.  Returns
        True when an active filter had to be dropped."""
        self.saved = list(state.filters)
        self.history = list(state.history)
        self.saved_errors = {}

        for item in self.saved:
            problem = self.session.check_filter(item.text)

            if problem:
                self.saved_errors[item.name] = problem

        usable = {f.name for f in self.saved if f.name not in self.saved_errors}
        kept = {n: neg for n, neg in self.saved_active.items() if n in usable}
        dropped = len(kept) != len(self.saved_active)
        self.saved_active = kept

        if state.notice and state.notice != self._saved_notice:
            ui.notify(
                state.notice, type="warning", multi_line=True, close_button=True, timeout=0
            )

        self._saved_notice = state.notice
        self.render_saved()
        self.render_history()

        return dropped

    def render_saved(self):
        """The "Saved" row: one chip per saved filter (filled = in use, red
        outline with NOT = excluded, grey = its text no longer works) with a
        small menu, and the Match all / any switch for two or more."""
        self.saved_row.clear()

        with self.saved_row:
            ui.label("Saved").classes("text-xs text-gray-600")

            if not self.saved:
                ui.label(
                    "none yet - set up a filter, then use the bookmark button next to the filter box"
                ).classes("text-xs text-gray-500")

            for item in self.saved:
                self.make_saved_chip(item)

            if len(self.saved_active) >= 2:
                ui.toggle(
                    {"all": "Match all", "any": "Match any"},
                    value=self.saved_mode,
                    on_change=lambda event: self.mode_changed(event.value),
                ).props("dense no-caps").mark("saved-mode").tooltip(
                    "All = a row must fit every active saved filter (AND); "
                    "any = it may fit just one (OR)"
                )

    def make_saved_chip(self, item):
        name = item.name
        marker = filter_logic.marker_name(name)
        problem = self.saved_errors.get(name)
        active = name in self.saved_active
        negate = self.saved_active.get(name, False)
        label = "NOT " + name if active and negate else name

        with ui.row().classes("items-center gap-0 no-wrap"):
            if problem:
                props = "dense disable outline color=grey-7"
                tip = "This saved filter no longer works: " + problem
            elif active and negate:
                props = "dense clickable outline color=negative text-color=negative"
                tip = item.text + "\n(excluded - click to switch it off)"
            elif active:
                props = "dense clickable color=deep-purple text-color=white"
                tip = item.text
            else:
                props = "dense clickable outline color=deep-purple text-color=deep-purple"
                tip = item.text + "\n(Ctrl or Shift + click adds it to the filters in use)"

            chip = ui.chip(label).props(props).mark(f"saved-chip-{marker}")

            with chip:
                ui.tooltip(tip).classes("whitespace-pre-line")

            chip.on(
                "click",
                lambda event, n=name: self.saved_clicked(n, event),
                args=["ctrlKey", "shiftKey", "metaKey"],
            )

            with ui.button(icon="arrow_drop_down").props(
                "flat dense round size=sm"
            ).mark(f"saved-menu-{marker}") as arrow:
                with ui.menu() as menu:
                    if not problem:
                        ui.menu_item(
                            "Stop excluding (NOT)" if negate else "Exclude (NOT)",
                            on_click=lambda n=name: self.toggle_saved_not(n),
                        ).mark(f"saved-not-{marker}")

                    ui.menu_item(
                        "Rename...", on_click=lambda n=name: self.rename_saved(n)
                    ).mark(f"saved-rename-{marker}")
                    ui.menu_item(
                        "Edit text", on_click=lambda n=name: self.edit_saved(n)
                    ).mark(f"saved-edit-{marker}")
                    ui.menu_item(
                        "Delete...", on_click=lambda n=name: self.delete_saved(n)
                    ).mark(f"saved-delete-{marker}")

            arrow.tooltip("Menu")
            chip.on("contextmenu.prevent", lambda _event, m=menu: m.open())

    async def saved_clicked(self, name, event=None):
        """Click = this filter only (or none, when it already is the only
        one); Ctrl / Shift + click = add it to or take it out of the set."""
        if name in self.saved_errors:
            return

        args = getattr(event, "args", None)
        args = args if isinstance(args, dict) else {}
        many = bool(args.get("ctrlKey") or args.get("shiftKey") or args.get("metaKey"))

        def mutate():
            if many:
                if name in self.saved_active:
                    del self.saved_active[name]
                else:
                    self.saved_active[name] = False
            elif list(self.saved_active.items()) == [(name, False)]:
                self.saved_active = {}
            else:
                self.saved_active = {name: False}

        await self.change(mutate)

    async def toggle_saved_not(self, name):
        """Exclude this filter (NOT), or take the exclusion off again."""
        def mutate():
            self.saved_active[name] = not self.saved_active.get(name, False)

        await self.change(mutate)

    async def mode_changed(self, mode):
        if mode not in ("all", "any") or mode == self.saved_mode:
            return

        def mutate():
            self.saved_mode = mode

        await self.change(mutate)

    async def edit_saved(self, name):
        """Put the saved text into the filter box to edit it.  If the saved
        filter was in use it is switched off, so its text is not applied twice."""
        for item in self.saved:
            if item.name == name:
                was_active = self.saved_active.pop(name, None) is not None
                self.filter_input.set_value(item.text)
                self.render_saved()
                self.set_note(
                    f'"{name}" is in the filter box. Change it and press Enter; '
                    "save it again under the same name to replace the old one."
                )

                if was_active:
                    await self.apply_filter()

                return

    async def save_clicked(self, _event=None):
        """Ask for a name and save the filter that is applied now."""
        typed = (self.filter_input.value or "").strip()
        applied = await self.apply_filter()  # a typed filter that is not applied yet

        if applied is False:
            return

        if applied is True and typed:
            background_tasks.create(self.record_history(typed), name="filter history")

        text = (self.log_grid.filter or "").strip()

        if not text:
            self.set_note(
                "There is no filter to save yet. Set one up first (chips, "
                "time range or the filter box).",
                error=True,
            )
            return

        async def action(name, replace):
            try:
                state = await run.io_bound(self.store.save, name, text, replace)
            except NameExistsError as exc:
                return f"{exc} Pick another name, or replace the old filter.", True
            except SavedFilterError as exc:
                return str(exc), False

            self.take_state(state)
            ui.notify(f'Saved "{name.strip()}".')

            return None, False

        self.ask_name("Save filter", "", action, offer_replace=True)

    async def rename_saved(self, old):
        async def action(new, _replace):
            try:
                state = await run.io_bound(self.store.rename, old, new)
            except SavedFilterError as exc:
                return str(exc), False

            new = new.strip()
            self.saved_active = {
                (new if key.casefold() == old.casefold() else key): value
                for key, value in self.saved_active.items()
            }

            if self.take_state(state):
                await self.apply_filter()

            return None, False

        self.ask_name("Rename filter", old, action)

    def ask_name(self, title, value, action, offer_replace=False):
        """A small dialog with one name box.  ``action(name, replace)`` returns
        ``(message, offer_replace)``: a message keeps the dialog open and shows
        it; ``None`` closes the dialog."""
        with ui.dialog() as dialog, ui.card().classes("w-96 gap-2"):
            ui.label(title).classes("text-base font-medium")
            box = (
                ui.input(label="Name", value=value)
                .props("dense outlined autofocus")
                .classes("w-full")
                .mark("name-input")
            )
            message = ui.label("").classes("text-xs text-red-700 whitespace-pre-line")

            with ui.row():
                ok = ui.button("Save" if offer_replace else "OK").props("dense").mark("name-ok")
                replace = (
                    ui.button("Replace the old one")
                    .props("dense color=warning no-caps")
                    .mark("name-replace")
                )
                replace.set_visibility(False)
                ui.button("Cancel", on_click=lambda: self.discard(dialog)).props("dense flat")

        async def go(replacing=False):
            text, offer = await action(box.value or "", replacing)

            if text is None:
                self.discard(dialog)
                return

            message.set_text(text)
            replace.set_visibility(bool(offer and offer_replace))

        ok.on_click(lambda: go(False))
        replace.on_click(lambda: go(True))
        box.on("keydown.enter", lambda: go(False))
        dialog.open()

    async def delete_saved(self, name):
        with ui.dialog() as dialog, ui.card().classes("gap-2"):
            ui.label(f'Delete the saved filter "{name}"? This cannot be undone.').classes(
                "break-all"
            )

            with ui.row():
                ui.button("Delete", on_click=lambda: dialog.submit(True)).props(
                    "dense color=negative"
                ).mark("delete-ok")
                ui.button("Cancel", on_click=lambda: dialog.submit(False)).props("dense flat")

        dialog.open()
        answer = await dialog
        dialog.delete()

        if not answer:
            return

        try:
            state = await run.io_bound(self.store.delete, name)
        except SavedFilterError as exc:
            self.set_note(str(exc), error=True)
            return

        if self.take_state(state):
            await self.apply_filter()

    async def record_history(self, text):
        """Remember a typed filter, one write at a time (a convenience: a
        file problem is ignored, anything else is a bug and is logged by the
        background task)."""
        async with self._history_lock:
            try:
                state = await run.io_bound(self.store.remember, text)
            except (SavedFilterError, OSError):
                return  # the history is a convenience

        self.history = list(state.history)
        self.render_history()

    def render_history(self):
        if self.queue is None or self.history_menu.is_deleted:  # the tab is gone
            return

        self.history_menu.clear()

        with self.history_menu:
            if not self.history:
                ui.menu_item("No filters yet").props("disable")

            for i, text in enumerate(self.history):
                item = ui.menu_item(
                    filter_logic.shorten(text),
                    on_click=lambda t=text: self.history_picked(t),
                ).mark(f"history-item-{i}")
                item.tooltip(text)

    async def history_picked(self, text):
        """Use a filter from the history: it goes into the filter box, and
        chips, time range and saved filters are cleared."""
        typed = self.filter_input.value or ""
        snap = self.snapshot()
        self.reset_click_filters()
        self.filter_input.set_value(text)

        result = await self.apply_filter()

        if result is False:
            self.restore(snap)
            self.filter_input.set_value(typed)
        elif result is True:
            background_tasks.create(self.record_history(text), name="filter history")

    # ---- counts for the chips ----------------------------------------------

    async def run_facets(self):
        """Read the level and file counts (off the event loop) and redraw the
        chips when they changed.  Counts are over all loaded rows - they do
        not follow the other filters, so the chips always show what exists.
        Spellings the filter treats as one (ERR / error / ERROR; paths that
        differ only in case) share one chip."""
        self._facets_busy = True

        try:
            while self._facets_dirty:
                self._facets_dirty = False
                result = await run.io_bound(self.session.facets)

                if not result.ok:
                    continue

                levels = filter_logic.group_levels(result.levels)
                files = filter_logic.group_files(result.files)

                if (levels, files) != (self.facet_levels, self.facet_files):
                    self.facet_levels = levels
                    self.facet_files = files
                    self.render_chips()
        except Exception:  # the chips are a convenience: never break the page
            pass
        finally:
            self._facets_busy = False

    def render_chips(self):
        """Draw the level chips, file chips and right-click choice chips.  A
        group that is switched off (or named by "show only") always has its
        chip, even past the cap or when no row has it any more."""
        self.level_row.clear()
        self.file_row.clear()
        self.extras_row.clear()
        shown_levels = filter_logic.chip_entries(self.facet_levels, self.level_chips)
        shown_files = filter_logic.chip_entries(self.facet_files, self.file_chips)

        with self.level_row:
            ui.label("Levels").classes("text-xs text-gray-600")

            for key, name, count in shown_levels:
                self.make_chip(
                    f"{filter_logic.level_label(name)}  {count:,}",
                    off=not self.level_chips.is_on(key),
                    color=filter_logic.level_color(key),
                    marker=f"level-chip-{filter_logic.marker_name(key)}",
                    click=lambda value=key: self.toggle_level(value),
                    usable=not filter_logic.has_wildcard(key),
                )

            more = len({k for k, _, _ in self.facet_levels} - {e[0] for e in shown_levels})

            if more > 0:
                ui.label(f"+{more} more levels").classes("text-xs text-gray-500")

        self.level_row.set_visibility(bool(shown_levels))

        labels = filter_logic.file_labels([source for _, source, _ in shown_files])

        with self.file_row:
            ui.label("Files").classes("text-xs text-gray-600")

            for key, source, count in shown_files:
                label = labels.get(source, source)
                self.make_chip(
                    f"{label}  {count:,}",
                    off=not self.file_chips.is_on(key),
                    color="primary",
                    marker=f"file-chip-{filter_logic.marker_name(label)}",
                    click=lambda value=key: self.toggle_file(value),
                    tip=source,
                    usable=not filter_logic.has_wildcard(key),
                )

            more = len({k for k, _, _ in self.facet_files} - {e[0] for e in shown_files})

            if more > 0:
                ui.label(
                    f"+{more} more files (use the filter box: file=...)"
                ).classes("text-xs text-gray-500")

        self.file_row.set_visibility(bool(shown_files))

        with self.extras_row:
            ui.label("Also").classes("text-xs text-gray-600")

            for clause in self.extras:
                shown = clause if len(clause) <= 70 else clause[:67] + "..."
                self.make_chip(
                    shown,
                    off=False,
                    color="secondary",
                    marker="extra-chip",
                    click=lambda value=clause: self.remove_extra(value),
                    tip="Click to remove this condition",
                    icon="close",
                )

        self.extras_row.set_visibility(bool(self.extras))

    @staticmethod
    def make_chip(text, off, color, marker, click, tip=None, icon=None, usable=True):
        """One clickable chip.  Filled = shown (white text on a dark colour,
        dark text on the light ones); outlined = switched off (coloured text
        on the page background, so it stays readable)."""
        text_color = filter_logic.chip_text_color(color)
        props = f"dense clickable color={color}"

        if off:
            props += " outline text-color=grey-7"
        else:
            props += f" text-color={text_color}"

        chip = ui.chip(text, icon=icon, on_click=click).props(props)
        chip.mark(marker)

        if not usable:
            chip.props("disable")
            tip = "This name has * or ? in it, which a filter reads as wildcards - it cannot be switched here."

        if tip:
            chip.tooltip(tip)

        return chip

    # ---- right click on a cell ------------------------------------------------

    async def open_cell_menu(self, row_id, column, selection=""):
        """Offer the filters that fit the clicked cell (a small dialog, since
        the grid has no menu of its own).  A menu that is still open is
        closed first."""
        row = await run.io_bound(self.session.row_by_id, row_id)

        if row is None:
            return

        choices = self.cell_choices(row, column, selection)

        if not choices:
            choices = {"title": "Row", "buttons": []}

        # on every cell: forget all filters and show this row among its neighbours
        choices["buttons"] = [
            *choices["buttons"],
            (
                "ctx-show",
                "Show in context (clears all filters)",
                ("show_context", (row_id, row["time"])),
            ),
        ]

        if self._menu_dialog is not None:
            self.discard(self._menu_dialog)
            self._menu_dialog = None

        with ui.dialog() as dialog, ui.card().classes("gap-1"):
            ui.label(choices["title"]).classes("text-sm font-medium break-all")

            if choices.get("note"):
                ui.label(choices["note"]).classes("text-xs text-gray-600")

            for marker, label, action in choices["buttons"]:
                ui.button(
                    label,
                    on_click=lambda a=action: self.run_choice(dialog, a),
                ).props("dense flat no-caps align=left").classes("w-full").mark(marker)

            ui.button("Cancel", on_click=lambda: self.discard(dialog)).props(
                "dense flat no-caps"
            ).classes("w-full")

        dialog.on("hide", dialog.delete)
        self._menu_dialog = dialog
        dialog.open()

    def cell_choices(self, row, column, selection=""):
        """``{"title", "note", "buttons": [(marker, label, action)]}`` for a
        clicked cell, or None.  An action is ``(kind, value)``."""
        shorten = lambda text: text if len(text) <= 40 else text[:37] + "..."  # noqa: E731
        wildcard_note = (
            "This has * or ? in it - a filter reads those as wildcards, "
            "so it cannot be switched here."
        )

        if column == "level":
            key = filter_logic.level_key(row["level"])
            name = filter_logic.level_label(key)

            if filter_logic.has_wildcard(key):
                return {"title": f"Level: {name}", "note": wildcard_note, "buttons": []}

            return {
                "title": f"Level: {name}",
                "buttons": [
                    ("ctx-only", f"Show only {name}", ("only_level", key)),
                    ("ctx-hide", f"Hide {name}", ("hide_level", key)),
                ],
            }

        if column == "file":
            source = row["source"] if isinstance(row["source"], str) else ""
            key = filter_logic.file_key(source)
            name = row["file"] or "(no file)"

            if filter_logic.has_wildcard(key):
                return {"title": f"File: {name}", "note": wildcard_note, "buttons": []}

            return {
                "title": f"File: {name}",
                "buttons": [
                    ("ctx-only", f"Show only {shorten(name)}", ("only_file", source)),
                    ("ctx-hide", f"Hide {shorten(name)}", ("hide_file", source)),
                ],
            }

        if column == "time":
            stamp = row["time"]

            if not isinstance(stamp, str) or not timevalue.DATE_START.match(stamp):
                return None

            return {
                "title": f"Time: {stamp}",
                "buttons": [
                    ("ctx-from", "Show from this time", ("from", stamp)),
                    ("ctx-until", "Show until this time", ("until", stamp)),
                ],
            }

        if column == "message":
            text = filter_logic.pick_text(row["message"], selection)

            if not text:
                return None

            chosen = "the selected text" if selection.strip() and text in selection else "the message"
            note = None

            if filter_logic.has_wildcard(text):
                note = "The text has * or ? - in a filter these also act as wildcards, so a few more rows may match."

            return {
                "title": f"Text: {shorten(text)}",
                "note": note,
                "buttons": [
                    ("ctx-only", f"Show only rows with {chosen}", ("only_text", text)),
                    ("ctx-hide", f"Hide rows with {chosen}", ("hide_text", text)),
                ],
            }

        return None

    @staticmethod
    def discard(dialog):
        """Close a menu dialog and remove it from the page."""
        dialog.close()
        dialog.delete()

    async def run_choice(self, dialog, action):
        self.discard(dialog)

        if self._menu_dialog is dialog:
            self._menu_dialog = None

        kind, value = action

        if kind == "show_context":
            await self.show_in_context(*value)
            return

        def mutate():
            if kind == "only_level":
                self.level_chips.show_only(value)
            elif kind == "hide_level":
                self.level_chips.hide(value)
            elif kind == "only_file":
                key = filter_logic.file_key(value)
                self.file_chips.show_only(key)
            elif kind == "hide_file":
                self.file_chips.hide(filter_logic.file_key(value))
            elif kind == "from":
                self.from_input.set_value(value)
            elif kind == "until":
                self.to_input.set_value(value)
            elif kind in ("only_text", "hide_text"):
                clause = filter_logic.contains_clause(value, negate=kind == "hide_text")

                if clause not in self.extras:
                    self.extras.append(clause)

        if kind in ("only_file", "hide_file"):
            # the filter should spell the path as the log has it
            self.file_spelling[filter_logic.file_key(value)] = value

        await self.change(mutate)

    async def show_in_context(self, row_id, stamp):
        """Clear every filter (chips, time range, Also, saved filters and the
        typed box - same as Clear filters), then jump to the row and flash it."""
        if not isinstance(stamp, str) or not stamp:
            # checked first: nothing is cleared for a row that cannot be found
            self.set_note(
                "That row has no time, so it cannot be located. "
                "The filters were left as they are.",
                error=True,
            )
            return

        self.reset_click_filters()
        self.filter_input.set_value("")

        if await self.apply_filter() is not True:
            return  # a newer change took over, or the note says why

        key = self.log_grid.key
        result = await run.io_bound(
            self.session.position_of_row, "", self.log_grid.order, stamp, row_id, 0
        )

        if key != self.log_grid.key:
            return  # the view changed meanwhile: the position is stale

        if not result.ok:
            self.set_note(result.error, error=True)
            return

        if self.total is not None and result.index >= self.total:
            self._count_after = 0.0
            self._count_dirty = True  # the rows are there, the count is behind

        self.log_grid.jump_to(result.index)
        self.log_grid.flash_row(row_id)
        self.set_note("Showing the row among all rows (all filters cleared).")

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

        self.show_notes()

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
            self.log_grid.context,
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
