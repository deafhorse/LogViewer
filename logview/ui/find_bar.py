# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The inline Find overlay of the grid (Ctrl+F): seek without filtering.

The overlay floats over the log grid and is hidden when closed, so it costs
no vertical space.  It highlights matches in place (through the grid's own
``hl_spans``) and moves to the next / previous match; every row stays visible
because no filter is changed.

Finding itself lives in ``logview.services.find.FindService``; this module is
the small screen around it.
"""

from nicegui import run, ui

from logview.core.highlight import (
    DEFAULT_HIGHLIGHT_COLOR,
    validate_rule_pattern,
)
from logview.ui import filter_logic


class FindBar:
    """The floating Ctrl+F bar and the seek actions behind its buttons."""

    def __init__(self, page):
        self.page = page
        self.container = None
        self.input = None
        self.case_box = None
        self.regex_box = None
        self.status = None
        self._cursor = None  # (timestamp, id) of the last match found here
        self._signature = None  # needle / mode / case the cursor belongs to

    def build(self, container):
        """Build the overlay inside the relative grid container."""
        self.container = (
            ui.row()
            .classes(
                "absolute top-2 right-4 z-20 items-center gap-1 no-wrap "
                "lv-bar border rounded px-1 py-1 shadow"
            )
            .mark("find-bar")
        )

        with self.container:
            self.input = (
                ui.input(placeholder="Find...", on_change=self.input_changed)
                .props("dense borderless")
                .classes("w-44")
                .mark("find-input")
            )
            self.input.on("keydown.enter", self.next_clicked)
            self.input.on("keydown.escape", self.close)

            self.case_box = (
                ui.checkbox("Case", on_change=self.input_changed)
                .props("dense")
                .mark("find-case")
                .tooltip("Match the capital letters exactly")
            )
            self.regex_box = (
                ui.checkbox("Regex", on_change=self.input_changed)
                .props("dense")
                .mark("find-regex")
                .tooltip("Read the text as a regular expression")
            )
            ui.button(
                "Prev", icon="arrow_upward", on_click=self.prev_clicked
            ).props("flat dense no-caps size=sm").mark("find-prev").tooltip(
                "Previous match (Shift+F3)"
            )
            ui.button(
                "Next", icon="arrow_downward", on_click=self.next_clicked
            ).props("flat dense no-caps size=sm").mark("find-next").tooltip(
                "Next match (F3)"
            )
            ui.button("Highlight", on_click=self.highlight_clicked).props(
                "dense flat no-caps"
            ).mark("find-highlight").tooltip(
                "Keep this term highlighted (adds a Workspace highlight)"
            )
            ui.button("Filter", on_click=self.filter_clicked).props(
                "dense flat no-caps"
            ).mark("find-filter").tooltip(
                "Narrow the grid to rows with this text (changes the filter)"
            )
            ui.button("×", on_click=self.close).props(
                "flat dense no-caps size=sm"
            ).mark("find-close").tooltip("Close Find (Escape)")
            self.status = (
                ui.label("").classes("text-xs lv-muted").mark("find-status")
            )

        self.container.set_visibility(False)

    # ---- open / close -----------------------------------------------------

    @property
    def is_open(self):
        return bool(getattr(self.container, "visible", False))

    def open(self, _event=None):
        """Show the bar and put the cursor in its box."""
        if self.container is None:
            return

        self.container.set_visibility(True)
        self.input.run_method("focus")
        self.input_changed()

    def close(self, _event=None):
        """Hide the bar, drop the inline highlight and leave the rows alone."""
        if self.container is None:
            return

        self.container.set_visibility(False)
        self.page.find_spec = None
        self.page.refresh_highlights()
        self.set_status("")

    def toggle(self, _event=None):
        if self.is_open:
            self.close()
        else:
            self.open()

    # ---- status -----------------------------------------------------------

    def set_status(self, text):
        if self.status is not None:
            self.status.set_text(text)

    def spec(self):
        """The current find state for the highlight renderer, or None."""
        needle = (self.input.value or "") if self.input is not None else ""

        if not needle.strip():
            return None

        return {
            "pattern": needle,
            "mode": "regex" if self._regex else "text",
            "case_sensitive": self._case,
        }

    @property
    def _case(self):
        return bool(self.case_box is not None and self.case_box.value)

    @property
    def _regex(self):
        return bool(self.regex_box is not None and self.regex_box.value)

    # ---- live highlight while typing -------------------------------------

    def input_changed(self, _event=None):
        """Show matches in place as the needle / toggles change."""
        needle = (self.input.value or "") if self.input is not None else ""

        self._cursor = None
        self._signature = None

        if not needle.strip():
            self.page.find_spec = None
            self.page.refresh_highlights()
            self.set_status("")
            return

        mode = "regex" if self._regex else "text"
        problem = validate_rule_pattern(needle, mode)

        if problem:
            self.page.find_spec = None
            self.page.refresh_highlights()
            self.set_status(problem)
            return

        self._signature = (needle, mode, self._case)
        self.page.find_spec = self.spec()
        self.page.refresh_highlights()
        self.set_status("")

    # ---- the seek ---------------------------------------------------------

    async def next_clicked(self, _event=None):
        await self.seek("next")

    async def prev_clicked(self, _event=None):
        await self.seek("prev")

    async def _anchor(self):
        """The row the search starts from, or None for top / bottom."""
        if self._cursor is not None:
            return self._cursor

        selected = self.page.log_grid.selected_id

        if selected is None:
            return None

        row = await run.io_bound(self.page.session.row_by_id, selected)

        if not row or not row.get("time"):
            return None

        return (row["time"], selected)

    async def seek(self, direction):
        """Find and jump to the next / previous match (all rows stay)."""
        if not self.is_open:
            self.open()

        needle = (self.input.value or "") if self.input is not None else ""

        if not needle.strip():
            self.set_status("Type something to find.")
            return

        mode = "regex" if self._regex else "text"
        problem = validate_rule_pattern(needle, mode)

        if problem:
            self.set_status(problem)
            return

        signature = (needle, mode, self._case)
        grid = self.page.log_grid

        if signature != self._signature:
            self._signature = signature
            self._cursor = None
            self.page.find_spec = None

        spec = self.spec()
        self.page.find_spec = spec
        self.page.refresh_highlights()

        key = grid.key
        anchor = await self._anchor()
        result = await run.io_bound(
            self.page.find_service.find,
            needle,
            mode=mode,
            case_sensitive=self._case,
            order=grid.order,
            filter_text=grid.filter,
            anchor=anchor,
            direction=direction,
        )

        if key != grid.key:
            return  # the view changed meanwhile: the answer is stale

        if result.error:
            self.set_status(result.error)
            return

        if result.row_id is None:
            self.set_status(f'No more matches for "{needle}".')
            return

        position = await run.io_bound(
            self.page.session.position_of_row,
            grid.filter,
            grid.order,
            result.timestamp,
            result.row_id,
            grid.context,
        )

        if key != grid.key:
            return

        if not position.ok:
            self.set_status(position.error)
            return

        grid.jump_to(position.index, result.timestamp)
        grid.flash_row(result.row_id)
        grid.select_row(result.row_id)
        self._cursor = (result.timestamp, result.row_id)

        suffix = ""

        if result.wrapped:
            suffix = " (Wrapped to top)" if direction == "next" else " (Wrapped to bottom)"

        self.set_status(f"Match at row {position.index + 1:,}{suffix}")

    # ---- promote the find term -------------------------------------------

    async def highlight_clicked(self, _event=None):
        """Keep this find term highlighted as a Workspace rule."""
        needle = (self.input.value or "") if self.input is not None else ""

        try:
            self.page.add_workspace_highlight(
                needle.strip(),
                mode="regex" if self._regex else "text",
                scope="span",
                color=DEFAULT_HIGHLIGHT_COLOR,
                case_sensitive=self._case,
            )
        except ValueError as exc:
            self.set_status(str(exc))
            return

        self.set_status("Highlight added.")
        self.page.highlight_panel.render()

    async def filter_clicked(self, _event=None):
        """Put this find term into the filter box and apply it."""
        needle = (self.input.value or "") if self.input is not None else ""
        needle = needle.strip()

        if not needle:
            self.set_status("Type something to filter by.")
            return

        clause = filter_logic.contains_clause(needle)
        current = (self.page.filter_input.value or "").strip()
        text = f"({current}) AND {clause}" if current else clause
        self.page.filter_input.set_value(text)
        await self.page.apply_typed()
        self.set_status("Filter added.")
