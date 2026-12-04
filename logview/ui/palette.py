# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The ``Ctrl+K`` Command Palette.

It is a thin view over ``commands.CommandRegistry``: the same commands and
shortcuts the keyboard router uses.  Typing filters the list; Enter runs the
top (or arrow-selected) command, Escape closes the dialog.
"""

import inspect

from nicegui import background_tasks, ui


class CommandPalette:
    """One palette dialog per page."""

    def __init__(self, registry):
        self.registry = registry
        self.results = []
        self.selected = 0
        self._last_query = None  # the text the current list was built from
        self.dialog = None
        self.input = None
        self.list = None
        self.hint = None
        self._build()

    def _build(self):
        with ui.dialog().mark("command-palette") as dialog:
            with ui.card().classes("w-[36rem] max-w-full gap-2 p-3 lv-surface"):
                with ui.row().classes("w-full items-center no-wrap gap-2"):
                    self.input = (
                        ui.input(placeholder="Type a command...")
                        .classes("grow")
                        .props("dense outlined autofocus")
                        .mark("palette-input")
                    )
                    ui.label("Esc").classes("lv-kbd")

                self.list = (
                    ui.column()
                    .classes("w-full gap-0 overflow-auto")
                    .style("max-height: 24rem;")
                    .mark("palette-list")
                )
                self.hint = ui.label("").classes("text-xs lv-muted")

        self.dialog = dialog
        dialog.command_palette = self
        self.input.on_value_change(lambda event: self.refresh(event.value or ""))
        self.input.on("keydown.enter", lambda _event: self.execute_selected())
        self.input.on("keydown.escape", lambda _event: self.close())
        self.input.on("keydown.down.prevent", lambda _event: self.move(1))
        self.input.on("keydown.up.prevent", lambda _event: self.move(-1))

    @property
    def is_open(self):
        return bool(self.dialog.value) if self.dialog is not None else False

    # ---- showing and hiding -------------------------------------------------

    def open(self):
        """Show the dialog with the full list, ready to type."""
        if self.dialog is None or self.dialog.is_deleted:
            return

        self.input.set_value("")
        self.refresh("")
        self.dialog.open()
        self.input.run_method("focus")

    def close(self):
        if self.dialog is not None and not self.dialog.is_deleted:
            self.dialog.close()

    def toggle(self):
        if self.is_open:
            self.close()
        else:
            self.open()

    # ---- the list -----------------------------------------------------------

    def refresh(self, query):
        """Rebuild the list from the registry's ranked search."""
        if self.list is None or self.list.is_deleted:
            return

        self._last_query = query or ""
        self.results = self.registry.search(query, only_enabled=True)
        self.selected = 0
        self.list.clear()

        with self.list:
            if not self.results:
                ui.label("No command matches.").classes(
                    "text-xs lv-muted p-2"
                )
            else:
                for index, command in enumerate(self.results):
                    self._build_item(index, command)

        count = len(self.results)
        noun = "command" if count == 1 else "commands"
        self.hint.set_text(
            f"{count} {noun} · Arrow keys to select · Enter to run · Esc to close"
        )

    def _build_item(self, index, command):
        active = " lv-selected" if index == self.selected else ""
        item = (
            ui.item(on_click=lambda _event, chosen=command: self.execute(chosen))
            .classes("w-full rounded" + active)
            .mark(f"palette-cmd-{command.id}")
        )
        item.command = command

        with item:
            with ui.item_section().props("avatar"):
                ui.badge(command.category).classes("lv-badge text-[10px]")

            with ui.item_section():
                ui.label(command.title).classes("text-sm")

            if command.shortcut:
                with ui.item_section().props("side"):
                    ui.label(command.shortcut).classes("lv-kbd")

    def move(self, delta):
        """Move the highlighted row (wrapping at both ends)."""
        if not self.results:
            return

        self.selected = (self.selected + delta) % len(self.results)

        for index, element in enumerate(self.list.default_slot.children):
            if not hasattr(element, "command"):
                continue

            if index == self.selected:
                element.classes(add="lv-selected")
            else:
                element.classes(remove="lv-selected")

    # ---- running ------------------------------------------------------------

    def execute(self, command):
        """Close the palette and run one command (sync or async)."""
        if command is None:
            return

        if command.enabled is not None and not command.enabled():
            return

        self.close()
        result = command.action()

        if inspect.isawaitable(result):
            background_tasks.create(result, name=f"command {command.id}")

    def execute_selected(self):
        """Enter: run the highlighted result.

        The text is only searched again when it changed since the list was
        built; otherwise the arrow-key selection would be reset to the top.
        """
        current = self.input.value or ""

        if current != self._last_query:
            self.refresh(current)

        if self.results:
            self.execute(self.results[min(self.selected, len(self.results) - 1)])
