# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The right-click menu of a grid cell.

The grid sends a row id, a column and the selected text; this module turns
that into the filter choices that fit the cell ("show only", "hide", "from
this time", ...) and into the small dialog that offers them.  ``cell_choices``
is plain data and is tested without a screen.
"""

from nicegui import run, ui

from logview.core.filter import timevalue
from logview.ui import filter_logic


def cell_choices(row, column, selection=""):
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
                ("ctx-highlight", "Highlight this", ("highlight_text", text)),
            ],
        }

    return None


def discard(dialog):
    """Close a menu dialog and remove it from the page."""
    dialog.close()
    dialog.delete()


class CellMenu:
    """The right-click dialog of one page and the actions it can run."""

    def __init__(self, page):
        self.page = page
        self.dialog = None

    async def open(self, row_id, column, selection=""):
        """Offer the filters that fit the clicked cell (a small dialog, since
        the grid has no menu of its own).  A menu that is still open is
        closed first."""
        page = self.page
        row = await run.io_bound(page.session.row_by_id, row_id)

        if row is None:
            return

        choices = cell_choices(row, column, selection)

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

        if self.dialog is not None:
            discard(self.dialog)
            self.dialog = None

        with ui.dialog() as dialog, ui.card().classes("gap-1"):
            ui.label(choices["title"]).classes("text-sm font-medium break-all")

            if choices.get("note"):
                ui.label(choices["note"]).classes("text-xs text-gray-600")

            for marker, label, action in choices["buttons"]:
                ui.button(
                    label,
                    on_click=lambda a=action: self.run_choice(dialog, a),
                ).props("dense flat no-caps align=left").classes("w-full").mark(marker)

            ui.button("Cancel", on_click=lambda: discard(dialog)).props(
                "dense flat no-caps"
            ).classes("w-full")

        dialog.on("hide", dialog.delete)
        self.dialog = dialog
        dialog.open()

    async def run_choice(self, dialog, action):
        page = self.page
        discard(dialog)

        if self.dialog is dialog:
            self.dialog = None

        kind, value = action

        if kind == "show_context":
            await self.show_in_context(*value)
            return

        if kind == "highlight_text":
            try:
                page.add_workspace_highlight(
                    value, mode="text", scope="span"
                )
            except ValueError as exc:
                page.set_note(f"The highlight was not added: {exc}", error=True)
                return

            page.highlight_panel.render()
            page.set_note(f"Highlight added: {value[:60]}")
            return

        def mutate():
            if kind == "only_level":
                page.level_chips.show_only(value)
            elif kind == "hide_level":
                page.level_chips.hide(value)
            elif kind == "only_file":
                key = filter_logic.file_key(value)
                page.file_chips.show_only(key)
            elif kind == "hide_file":
                page.file_chips.hide(filter_logic.file_key(value))
            elif kind == "from":
                page.from_input.set_value(value)
            elif kind == "until":
                page.to_input.set_value(value)
            elif kind in ("only_text", "hide_text"):
                clause = filter_logic.contains_clause(value, negate=kind == "hide_text")

                if clause not in page.extras:
                    page.extras.append(clause)

        if kind in ("only_file", "hide_file"):
            # the filter should spell the path as the log has it
            page.file_spelling[filter_logic.file_key(value)] = value

        await page.change(mutate)

    async def show_in_context(self, row_id, stamp):
        """Clear every filter (chips, time range, Also, saved filters and the
        typed box - same as Clear filters), then jump to the row and flash it."""
        page = self.page

        if not isinstance(stamp, str) or not stamp:
            # checked first: nothing is cleared for a row that cannot be found
            page.set_note(
                "That row has no time, so it cannot be located. "
                "The filters were left as they are.",
                error=True,
            )
            return

        page.reset_click_filters()
        page.filter_input.set_value("")

        if await page.apply_filter() is not True:
            return  # a newer change took over, or the note says why

        key = page.log_grid.key
        result = await run.io_bound(
            page.session.position_of_row, "", page.log_grid.order, stamp, row_id, 0
        )

        if key != page.log_grid.key:
            return  # the view changed meanwhile: the position is stale

        if not result.ok:
            page.set_note(result.error, error=True)
            return

        if page.total is not None and result.index >= page.total:
            page._count_after = 0.0
            page._count_dirty = True  # the rows are there, the count is behind

        page.log_grid.jump_to(result.index)
        page.log_grid.flash_row(row_id)
        page.set_note("Showing the row among all rows (all filters cleared).")
