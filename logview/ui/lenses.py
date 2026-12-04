# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Pinned Investigation Lenses: named filters one click away.

A lens is a small ``{id, name, filter_text}`` record in the active Workspace
(max ``MAX_LENSES``).  Clicking one puts its text in the filter box and
applies it; the ``x`` unpins it.  The match count on each lens is read off
the event loop with the session's own count connection, one lens at a time,
so a slow count never delays the grid's paging.
"""

from nicegui import background_tasks, run, ui

from logview.services.workspace import MAX_LENSES
from logview.ui import filter_logic


class PinnedLensesPanel:
    """The Pinned Lenses block of one page (built inside the sidebar)."""

    def __init__(self, page):
        self.page = page
        self.box = None
        self.list_box = None
        self.badges = {}  # lens id -> ui.badge
        self._counting = False

    def build(self, box):
        """Build the panel once inside ``box`` and draw the saved lenses."""
        self.box = box
        box.clear()

        with box:
            (
                ui.button(
                    "Pin current filter",
                    icon="push_pin",
                    on_click=self.pin_current,
                )
                .props("dense no-caps size=sm")
                .mark("pin-lens")
                .tooltip(
                    "Save the filter in the box as a named lens (at most "
                    f"{MAX_LENSES})"
                )
            )
            self.list_box = ui.column().classes("w-full gap-1").mark("lens-list")

        self.render()

    def render(self):
        """Redraw the lens rows and ask for fresh match counts."""
        if self.list_box is None or self.list_box.is_deleted:
            return

        self.list_box.clear()
        self.badges = {}
        lenses = list(self.page.lenses)

        with self.list_box:
            if not lenses:
                ui.label("No pinned lenses yet.").classes("text-xs lv-muted")

            for lens in lenses:
                safe = filter_logic.marker_name(lens["id"])

                with ui.row().classes("w-full items-center no-wrap gap-1"):
                    (
                        ui.button(
                            lens["name"],
                            on_click=lambda item=lens: self.apply_lens(item),
                        )
                        .props("flat dense no-caps align=left size=sm")
                        .classes("grow justify-start")
                        .style("text-transform: none; min-width: 0;")
                        .mark(f"lens-item-{safe}")
                        .tooltip(lens["filter_text"])
                    )
                    badge = (
                        ui.badge("...")
                        .props("color=primary")
                        .mark(f"lens-count-{safe}")
                        .tooltip("Rows that match this lens")
                    )
                    self.badges[lens["id"]] = badge
                    (
                        ui.button(
                            "×",
                            on_click=lambda item=lens: self.unpin(item),
                        )
                        .props("flat dense no-caps size=sm")
                        .mark(f"lens-unpin-{safe}")
                        .tooltip("Unpin this lens")
                    )

        self.schedule_counts()

    # ---- counts ----------------------------------------------------------

    def schedule_counts(self):
        """Refresh the badges in the background; at most one pass at a time."""
        if self._counting or not self.badges:
            return

        background_tasks.create(self._count_all(), name="lens counts")

    async def _count_all(self):
        self._counting = True

        try:
            for lens in list(self.page.lenses):
                result = await run.io_bound(
                    self.page.session.count, lens["filter_text"]
                )
                badge = self.badges.get(lens["id"])

                if badge is None or badge.is_deleted:
                    continue

                if result.ok:
                    badge.set_text(f"{result.total:,}")
                elif result.cancelled:
                    continue  # the grid stopped the count; keep the old value
                else:
                    badge.set_text("?")
        except Exception:  # the badges are a convenience: never break the page
            pass
        finally:
            self._counting = False

    # ---- the actions -----------------------------------------------------

    async def pin_current(self, _event=None):
        """Ask for a name (default: the active filter) and pin that filter."""
        text = (
            self.page.log_grid.filter
            or self.page.filter_input.value
            or ""
        ).strip()

        if not text:
            ui.notify(
                "Type a filter in the filter box first, then pin it as a lens.",
                type="warning",
            )
            return

        problem = self.page.session.check_filter(text)

        if problem:
            ui.notify(
                "This filter cannot be pinned yet: " + problem,
                type="warning",
                multi_line=True,
                close_button=True,
            )
            return

        if len(self.page.lenses) >= MAX_LENSES:
            ui.notify(
                f"There are already {MAX_LENSES} pinned lenses - unpin one first.",
                type="warning",
            )
            return

        name = await self._ask_name(text)

        if name is None:
            return

        name = " ".join(name.split())[:80] or " ".join(text.split())[:80]

        if not name:
            return

        lens = {
            "id": self._new_id(),
            "name": name,
            "filter_text": text,
        }
        self.page.lenses = [*self.page.lenses, lens]
        self.page.lenses_changed()
        ui.notify(f'Pinned "{lens["name"]}".', type="positive")

    async def apply_lens(self, lens):
        """Click: put the lens text in the filter box and apply it."""
        self.page.filter_input.set_value(lens["filter_text"])
        await self.page.apply_typed()

    def unpin(self, lens):
        """Remove one lens and save the Workspace."""
        self.page.lenses = [
            item for item in self.page.lenses if item["id"] != lens["id"]
        ]
        self.page.lenses_changed()

    def _new_id(self):
        used = {lens["id"] for lens in self.page.lenses}
        number = len(used) + 1

        while f"lens-{number}" in used:
            number += 1

        return f"lens-{number}"

    async def _ask_name(self, default):
        with ui.dialog() as dialog, ui.card():
            ui.label("Pin current filter as a lens").classes("text-sm font-medium")
            field = (
                ui.input(label="Lens name", value=default[:80])
                .props("dense outlined autofocus")
                .classes("w-72")
                .mark("lens-name-input name-input")
            )

            with ui.row().classes("w-full justify-end gap-1"):
                (
                    ui.button(
                        "Pin", on_click=lambda: dialog.submit(field.value or "")
                    )
                    .props("dense color=primary no-caps")
                    .mark("lens-name-save name-ok")
                )
                (
                    ui.button("Cancel", on_click=lambda: dialog.submit(None))
                    .props("flat dense no-caps")
                    .mark("lens-name-cancel name-cancel")
                )

        dialog.open()

        try:
            answer = await dialog
        finally:
            dialog.delete()

        return answer.strip() if isinstance(answer, str) else answer
