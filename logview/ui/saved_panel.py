# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Saved filters and the typed-filter history (the "Saved Filters" panel).

The file itself is shared by all tabs (``services/saved_filters.py``); this
module owns one tab's copy of the list, the active set (with NOT) and the
AND / OR mode, draws the chips and runs the small dialogs.  It is a widget
module - the pure text combining stays in ``filter_logic``.
"""

import asyncio

from nicegui import background_tasks, run, ui

from logview.services.saved_filters import (
    NameExistsError,
    SavedFilterError,
    SavedFilterStore,
)
from logview.ui import filter_logic


class SavedFiltersPanel:
    """The saved-filter state and widgets of one browser tab."""

    def __init__(self, page):
        self.page = page
        self.store = SavedFilterStore(page.session.app_dir)
        self.saved = []  # [SavedFilter], in saved order
        self.saved_errors = {}  # name -> why its text no longer compiles
        self.saved_active = {}  # name -> True when excluded (NOT); insertion order kept
        self.saved_mode = "all"  # "all" = AND, "any" = OR, for two or more active
        self.history = []  # applied filter texts, newest first
        self.history_labels = {}  # filter text -> saved filter name(s), if any
        self.row = None  # the sidebar row that holds the chips
        self.history_menu = None  # the menu under the history button
        self._notice = ""  # the last file notice shown in this tab
        self._history_lock = asyncio.Lock()  # history writes go one at a time, in order

    def bind(self, row, history_menu):
        """Give the panel the widgets it redraws (called once the shell exists)."""
        self.row = row
        self.history_menu = history_menu

    # ---- the text -----------------------------------------------------------

    def saved_text(self):
        """The active saved filters as one filter piece ("" for none)."""
        by_name = {f.name: f.text for f in self.saved if f.name not in self.saved_errors}
        items = [
            (by_name[name], negate)
            for name, negate in self.saved_active.items()
            if name in by_name
        ]

        return filter_logic.compose_saved(items, self.saved_mode)

    # ---- loading the file ---------------------------------------------------

    async def reload(self):
        """Read filters.json again (off the event loop) and redraw."""
        state = await run.io_bound(self.store.load)

        if self.take_state(state):
            await self.page.apply_filter()

    def take_state(self, state):
        """Use a state read from disk: the list, the history, the filters
        whose text no longer compiles, and the active set without the ones
        that are gone.  Shows a notice about a damaged file once.  Returns
        True when an active filter had to be dropped."""
        self.saved = list(state.filters)
        self.history = list(state.history)
        self.history_labels = dict(state.history_labels)
        self.saved_errors = {}

        for item in self.saved:
            problem = self.page.session.check_filter(item.text)

            if problem:
                self.saved_errors[item.name] = problem

        usable = {f.name for f in self.saved if f.name not in self.saved_errors}
        kept = {n: neg for n, neg in self.saved_active.items() if n in usable}
        dropped = len(kept) != len(self.saved_active)
        self.saved_active = kept

        if state.notice and state.notice != self._notice:
            ui.notify(
                state.notice, type="warning", multi_line=True, close_button=True, timeout=0
            )

        self._notice = state.notice
        self.render()
        self.render_history()

        return dropped

    # ---- drawing the chips --------------------------------------------------

    def render(self):
        """The "Saved Filters" panel: one chip per saved filter (filled = in
        use, red outline with NOT = excluded, grey = its text no longer works)
        with a small menu, and the Match all / any switch for two or more."""
        if self.row is None or self.row.is_deleted:
            return

        self.row.clear()

        with self.row:
            if not self.saved:
                ui.label(
                    "none yet - set up a filter, then use the bookmark button next to the filter box"
                ).classes("text-xs text-gray-500")

            for item in self.saved:
                self.make_chip(item)

            if len(self.saved_active) >= 2:
                ui.toggle(
                    {"all": "Match all", "any": "Match any"},
                    value=self.saved_mode,
                    on_change=lambda event: self.mode_changed(event.value),
                ).props("dense no-caps").mark("saved-mode").tooltip(
                    "All = a row must fit every active saved filter (AND); "
                    "any = it may fit just one (OR)"
                )

    def make_chip(self, item):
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
                lambda event, n=name: self.clicked(n, event),
                args=["ctrlKey", "shiftKey", "metaKey"],
            )

            with ui.button(icon="arrow_drop_down").props(
                "flat dense round size=sm"
            ).mark(f"saved-menu-{marker}") as arrow:
                with ui.menu() as menu:
                    if not problem:
                        ui.menu_item(
                            "Stop excluding (NOT)" if negate else "Exclude (NOT)",
                            on_click=lambda n=name: self.toggle_not(n),
                        ).mark(f"saved-not-{marker}")

                    ui.menu_item(
                        "Rename...", on_click=lambda n=name: self.rename(n)
                    ).mark(f"saved-rename-{marker}")
                    ui.menu_item(
                        "Edit text", on_click=lambda n=name: self.edit(n)
                    ).mark(f"saved-edit-{marker}")
                    ui.menu_item(
                        "Delete...", on_click=lambda n=name: self.delete(n)
                    ).mark(f"saved-delete-{marker}")

            arrow.tooltip("Menu")
            chip.on("contextmenu.prevent", lambda _event, m=menu: m.open())

    # ---- clicking the chips -------------------------------------------------

    async def clicked(self, name, event=None):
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

        if await self.page.change(mutate) is True and self.saved_active:
            await self.record_applied_saved()

    async def toggle_not(self, name):
        """Exclude this filter (NOT), or take the exclusion off again."""
        def mutate():
            self.saved_active[name] = not self.saved_active.get(name, False)

        if await self.page.change(mutate) is True and self.saved_active:
            await self.record_applied_saved()

    async def mode_changed(self, mode):
        if mode not in ("all", "any") or mode == self.saved_mode:
            return

        def mutate():
            self.saved_mode = mode

        if await self.page.change(mutate) is True and self.saved_active:
            await self.record_applied_saved()

    async def edit(self, name):
        """Put the saved text into the filter box to edit it.  If the saved
        filter was in use it is switched off, so its text is not applied twice."""
        for item in self.saved:
            if item.name == name:
                was_active = self.saved_active.pop(name, None) is not None
                self.page.filter_input.set_value(item.text)
                self.render()
                self.page.set_note(
                    f'"{name}" is in the filter box. Change it and press Enter; '
                    "save it again under the same name to replace the old one."
                )

                if was_active:
                    await self.page.apply_filter()

                return

    # ---- saving, renaming, deleting -----------------------------------------

    async def save_clicked(self, _event=None):
        """Ask for a name and save the filter that is applied now."""
        typed = (self.page.filter_input.value or "").strip()
        applied = await self.page.apply_filter()  # a typed filter that is not applied yet

        if applied is False:
            return

        if applied is True and typed:
            background_tasks.create(self.record_history(typed), name="filter history")

        text = (self.page.log_grid.filter or "").strip()

        if not text:
            self.page.set_note(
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

    async def rename(self, old):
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
                await self.page.apply_filter()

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

    async def delete(self, name):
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
            self.page.set_note(str(exc), error=True)
            return

        if self.take_state(state):
            await self.page.apply_filter()

    @staticmethod
    def discard(dialog):
        """Close a dialog and remove it from the page."""
        dialog.close()
        dialog.delete()

    # ---- history ------------------------------------------------------------

    async def record_history(self, text, label=""):
        """Remember an applied filter, one write at a time (a convenience: a
        file problem is ignored, anything else is a bug and is logged by the
        background task).  ``label`` is the saved filter name when a saved
        filter was applied, empty for a typed filter."""
        async with self._history_lock:
            try:
                state = await run.io_bound(self.store.remember, text, label)
            except (SavedFilterError, OSError):
                return  # the history is a convenience

        self.history = list(state.history)
        self.history_labels = dict(state.history_labels)
        self.render_history()

    async def record_applied_saved(self):
        """Remember the filter a saved-filter click applied, under the names
        in use: the history menu shows the names, the tooltip the text."""
        label = filter_logic.saved_history_label(self.saved_active.items(), self.saved_mode)
        text = (self.page.log_grid.filter or "").strip()

        if label and text:
            await self.record_history(text, label)

    def render_history(self):
        if self.page.queue is None or self.history_menu is None or self.history_menu.is_deleted:
            return  # the tab is gone

        self.history_menu.clear()

        with self.history_menu:
            if not self.history:
                ui.menu_item("No filters yet").props("disable")

            for i, text in enumerate(self.history):
                label = self.history_labels.get(text, "")
                shown = filter_logic.shorten(label) if label else filter_logic.shorten(text)
                item = ui.menu_item(
                    shown,
                    on_click=lambda t=text, l=label: self.history_picked(t, l),
                ).mark(f"history-item-{i}")
                item.tooltip(text)

    async def history_picked(self, text, label=""):
        """Use a filter from the history: it goes into the filter box, and
        chips, time range and saved filters are cleared.  A named entry keeps
        its name when it goes back to the top of the history."""
        page = self.page
        typed = page.filter_input.value or ""
        snap = page.snapshot()
        page.reset_click_filters()
        page.filter_input.set_value(text)

        result = await page.apply_filter()

        if result is False:
            page.restore(snap)
            page.filter_input.set_value(typed)
        elif result is True:
            background_tasks.create(
                self.record_history(text, label), name="filter history"
            )
