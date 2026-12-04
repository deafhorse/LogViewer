# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The empty-state Welcome Screen (shown while no log is open).

It gives a first-run and "New Workspace" state something useful to do:
open files or a folder, paste a path, or pick up a recent file / folder from
the Global Library.  It is only a view - the page still owns opening, loading
and the recent lists.
"""

from pathlib import Path

from nicegui import ui

from logview.services.workspaces import format_bytes
from logview.ui import filter_logic


class WelcomeScreen:
    """One welcome view per page (built once, hidden while rows are open)."""

    def __init__(self, page):
        self.page = page
        self.container = None
        self.recents_box = None
        self.workspaces_box = None
        self.path_input = None

    def build(self):
        self.container = (
            ui.column()
            .classes(
                "w-full h-full items-center justify-center gap-3 p-6 "
                "lv-surface overflow-auto"
            )
            .mark("welcome-screen")
        )

        with self.container:
            ui.label("LogView").classes("text-4xl font-semibold")
            ui.label(
                "Open local log files or folders to start investigating."
            ).classes("text-sm lv-muted")

            with ui.row().classes("items-center gap-2"):
                ui.button(
                    "Open Files...",
                    icon="description",
                    on_click=self.page.open_files_clicked,
                ).props("dense no-caps").mark("welcome-open-files").tooltip(
                    "Pick one or more log files"
                )
                ui.button(
                    "Open Folder...",
                    icon="folder_open",
                    on_click=self.page.open_folder_clicked,
                ).props("dense no-caps").mark("welcome-open-folder").tooltip(
                    "Load every log file in a folder"
                )
                ui.button(
                    "Browse...",
                    icon="travel_explore",
                    on_click=self.page.browse_clicked,
                ).props("dense no-caps").mark("welcome-browse").tooltip(
                    "Use the built-in file and folder picker"
                )

            with ui.row().classes(
                "w-full max-w-2xl items-center no-wrap gap-1"
            ):
                self.path_input = (
                    ui.input(
                        label="Path",
                        placeholder="Paste a log file or folder path",
                    )
                    .classes("grow")
                    .props("dense outlined")
                    .on("keydown.enter", self.open_typed)
                    .mark("welcome-path")
                )
                ui.button("Open", on_click=self.open_typed).props(
                    "dense color=primary no-caps"
                ).mark("welcome-open")

            self.recents_box = (
                ui.column()
                .classes("w-full max-w-3xl gap-2")
                .mark("welcome-recents")
            )

            self.workspaces_box = (
                ui.column()
                .classes("w-full max-w-3xl gap-1")
                .mark("welcome-workspaces")
            )
            self.render()

            ui.label(
                "Named Workspaces keep their own files, filters and Log Store."
            ).classes("text-xs lv-muted")

            ui.label(
                "Ctrl+K Command Palette · / Filter · Ctrl+B Sidebar · "
                "Ctrl+J Inspector"
            ).classes("text-xs lv-muted")

        return self.container

    def render(self):
        """Redraw the two recent cards from the Global Library state."""
        if self.recents_box is None or self.recents_box.is_deleted:
            return

        self.recents_box.clear()
        state = self.page.settings_state
        files = list(getattr(state, "recent_files", []) or [])
        folders = list(getattr(state, "recent_folders", []) or [])

        with self.recents_box:
            with ui.row().classes(
                "w-full no-wrap items-stretch gap-3"
            ):
                self._card(
                    "Recent Files",
                    files,
                    "welcome-recent-file",
                    self.open_recent_file,
                )
                self._card(
                    "Recent Folders",
                    folders,
                    "welcome-recent-folder",
                    self.open_recent_folder,
                )

        self.render_workspaces()

    def render_workspaces(self):
        """Draw the Saved Workspaces cards (Open / Rename / Delete)."""
        if self.workspaces_box is None or self.workspaces_box.is_deleted:
            return

        self.workspaces_box.clear()
        summaries = list(getattr(self.page, "named_list", []) or [])

        with self.workspaces_box:
            ui.label("Saved Workspaces").classes("text-sm font-medium")

            if not summaries:
                ui.label(
                    "No saved Workspaces yet - open some logs, then use "
                    "Workspace > Save Workspace As..."
                ).classes("text-xs lv-muted")
                return

            for summary in summaries:
                safe = filter_logic.marker_name(summary.id)

                with ui.card().classes(
                    "w-full gap-1 p-2 lv-panel"
                ).mark(f"workspace-card-{safe}"):
                    with ui.row().classes(
                        "w-full items-center no-wrap gap-2"
                    ):
                        with ui.column().classes("grow gap-0"):
                            ui.label(summary.name).classes("text-sm font-medium")
                            files = (
                                f"{summary.source_count:,} file"
                                if summary.source_count == 1
                                else f"{summary.source_count:,} files"
                            )
                            ui.label(
                                f"{files} · {format_bytes(summary.db_bytes)}"
                            ).classes("text-xs lv-muted")

                        (
                            ui.button(
                                "Open",
                                on_click=lambda _event, value=summary.id:
                                self.page.open_named_workspace(value),
                            )
                            .props("dense no-caps size=sm")
                            .mark(f"workspace-open-{safe}")
                        )
                        (
                            ui.button(
                                "Rename",
                                on_click=lambda _event, value=summary.id:
                                self.page.rename_named_workspace(value),
                            )
                            .props("flat dense no-caps size=sm")
                            .mark(f"workspace-rename-{safe}")
                        )
                        (
                            ui.button(
                                "Delete",
                                on_click=lambda _event, value=summary.id:
                                self.page.delete_named_workspace(value),
                            )
                            .props("flat dense no-caps size=sm color=negative")
                            .mark(f"workspace-delete-{safe}")
                        )

    def _card(self, title, paths, marker, on_click):
        with ui.card().classes(
            "grow basis-0 min-w-0 gap-1 p-3 lv-panel"
        ):
            ui.label(title).classes("text-sm font-medium")

            if not paths:
                ui.label("Nothing yet.").classes("text-xs lv-muted")
                return

            for index, path in enumerate(paths[:6]):
                shown = Path(path).name or path
                ui.button(
                    shown, on_click=lambda _event, p=path: on_click(p)
                ).props("flat dense no-caps align=left").classes(
                    "w-full justify-start"
                ).style("text-transform: none;").mark(f"{marker}-{index}").tooltip(
                    path
                )

    async def open_typed(self, _event=None):
        """Take the pasted path and run the same checks as the top bar."""
        text = (self.path_input.value or "").strip()

        if not text:
            self.page.set_status(
                "Type a file or folder path first, or use Browse..."
            )
            return

        self.page.path_input.set_value(text)
        await self.page.open_path()

    async def open_recent_file(self, path):
        self.page.path_input.set_value(path)
        await self.page.open_path()

    async def open_recent_folder(self, path):
        self.page.path_input.set_value(path)
        await self.page.open_folder_path(path)

    def set_visible(self, visible):
        if self.container is not None:
            self.container.set_visibility(bool(visible))
