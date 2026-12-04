# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The Bookmarks panel of the left sidebar.

Every saved entry shows its time, file, line and message preview, plus an
inline note box.  A click jumps the grid to the row; a bookmark whose file
changed or whose row is hidden by the active filter says so in plain words
("Show in context" guidance) instead of jumping somewhere wrong.

The list lives in the page (``page.bookmarks``); this module only draws it and
calls the page's bookmark services.  Export uses the pure CSV / Markdown
helpers from ``logview.core.bookmarks``.
"""

from datetime import datetime
from pathlib import Path

from nicegui import run, ui

from logview.core.bookmarks import export_bookmarks_csv, export_bookmarks_markdown
from logview.ui import window_dialog

FILE_TYPES = {
    "csv": (("CSV files", "*.csv"), ("All files", "*")),
    "md": (("Markdown files", "*.md"), ("All files", "*")),
}


def _file_name(path):
    return Path(str(path or "")).name


def _safe_marker(text):
    return "".join(
        char if char.isalnum() else "_" for char in str(text or "")
    )[:48] or "bookmark"


class BookmarkPanel:
    """The Bookmarks rail view for one browser tab."""

    def __init__(self, page):
        self.page = page
        self.root = None
        self.list = None
        self.status = None

    # ---- building -------------------------------------------------------

    def build(self, container):
        """Build inside the sidebar's bookmarks panel body."""
        if self.root is not None:
            return

        self.root = ui.column().classes("w-full gap-1")

        with self.root:
            with ui.row().classes(
                "w-full items-center no-wrap gap-1 flex-wrap"
            ):
                ui.button(
                    "Prev", icon="keyboard_arrow_up", on_click=self.page.prev_bookmark
                ).props("flat dense no-caps size=sm").mark("bm-prev").tooltip(
                    "Previous bookmark (Alt+Up)"
                )
                ui.button(
                    "Next",
                    icon="keyboard_arrow_down",
                    on_click=self.page.next_bookmark,
                ).props("flat dense no-caps size=sm").mark("bm-next").tooltip(
                    "Next bookmark (Alt+Down)"
                )
                ui.button(
                    "Export CSV", on_click=self.export_csv
                ).props("flat dense no-caps size=sm").mark("bm-export-csv")
                ui.button(
                    "Export MD", on_click=self.export_markdown
                ).props("flat dense no-caps size=sm").mark("bm-export-md")

            self.status = (
                ui.label("").classes("text-xs lv-muted whitespace-pre-line")
                .mark("bm-status")
            )
            self.list = ui.column().classes("w-full gap-1").mark("bm-list")

        self.render()

    def set_status(self, text):
        if self.status is not None and not self.status.is_deleted:
            self.status.set_text(text)

    # ---- drawing --------------------------------------------------------

    def render(self):
        """Redraw the chronological list (the page owns the data)."""
        if self.list is None or self.list.is_deleted:
            return

        self.list.clear()
        bookmarks = self.page.sorted_bookmarks()

        with self.list:
            if not bookmarks:
                ui.label("No bookmarks yet. Select a row and press B.").classes(
                    "text-xs lv-muted"
                ).mark("bm-empty")
                return

            for index, bookmark in enumerate(bookmarks):
                self._render_item(index, bookmark)

    def _render_item(self, index, bookmark):
        safe = _safe_marker(bookmark.id)
        time_text = bookmark.timestamp_hint or "no time"
        file_text = _file_name(bookmark.source)
        line_text = "-" if bookmark.line is None else str(bookmark.line)

        with ui.column().classes(
            "w-full gap-1 p-1 rounded border lv-border"
        ).mark(f"bm-item-{index}"):
            with ui.row().classes(
                "w-full items-center no-wrap gap-1"
            ):
                ui.button(
                    f"{time_text} · {file_text}:{line_text}",
                    on_click=lambda value=bookmark: self.jump(value),
                ).props("flat dense no-caps size=sm align=left").classes(
                    "grow justify-start text-left truncate"
                ).mark(f"bm-jump-{index}")

                if bookmark.stale:
                    ui.badge("stale", color="orange").props("dense").mark(
                        f"bm-stale-{index}"
                    )

                ui.button(
                    "×",
                    on_click=lambda value=bookmark: self.page.delete_bookmark(
                        value.id
                    ),
                ).props("flat dense no-caps size=sm").mark(
                    f"bm-delete-{index}"
                ).tooltip("Delete this bookmark")

            if bookmark.snippet:
                ui.label(bookmark.snippet).classes(
                    "text-xs lv-muted whitespace-pre-wrap break-all"
                )

            note = (
                ui.input(
                    value=bookmark.note or "",
                    placeholder="Note (optional)",
                )
                .props("dense outlined")
                .classes("w-full")
                .mark(f"bm-note-{index}")
            )
            note.on_value_change(
                lambda event, item=bookmark: self.page.update_bookmark_note(
                    item.id, event.value
                )
            )
            note.on(
                "blur",
                lambda event, item=bookmark, field=note: self.page.update_bookmark_note(
                    item.id, field.value
                ),
            )
            note.tooltip(f"Bookmark {safe}: notes are saved with the Workspace")

    # ---- actions --------------------------------------------------------

    async def jump(self, bookmark):
        """Resolve the bookmark and move the grid to its row."""
        self.set_status("Looking for the bookmarked row...")

        try:
            row_id, timestamp, stale = await run.io_bound(
                self.page.bookmark_resolver.resolve, bookmark
            )
        except Exception:
            row_id, timestamp, stale = None, None, True

        bookmark.stale = bool(stale)

        if row_id is None:
            message = (
                "This bookmark could not be found any more (the file was "
                "reloaded, truncated or removed). The entry is kept; open the "
                "file again, or delete the bookmark."
            )
            self.set_status(message)
            self.page.set_note(message, error=True)
            self.render()
            return

        if timestamp and timestamp != bookmark.timestamp_hint:
            bookmark.timestamp_hint = timestamp
            await self.page.save_bookmarks_now()

        moved = await self.page.jump_to_row_id(row_id)

        if not moved:
            message = (
                "The bookmarked row is hidden by the active filter. Use "
                "Show in context (right-click the row in the grid) or clear "
                "the filter to see it."
            )
            self.set_status(message)
            self.page.set_note(message, error=True)
            self.render()
            return

        bookmark.stale = False
        self.page.remember_bookmark_position(bookmark)
        self.set_status(f"Jumped to {bookmark.timestamp_hint or 'the bookmark'}.")
        self.render()

    # ---- export ---------------------------------------------------------

    @staticmethod
    def _default_name(extension):
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

        return f"logview-bookmarks-{stamp}.{extension}"

    async def export_csv(self, _event=None):
        await self._export("csv")

    async def export_markdown(self, _event=None):
        await self._export("md")

    async def _export(self, extension):
        bookmarks = self.page.sorted_bookmarks()

        if not bookmarks:
            self.set_status("There are no bookmarks to export yet.")
            return

        if extension == "csv":
            text = export_bookmarks_csv(bookmarks)
        else:
            text = export_bookmarks_markdown(bookmarks)

        name = self._default_name(extension)
        target = Path(self.page.session.app_dir) / name

        try:
            start = await self.page.dialog_start_folder()
        except Exception:
            start = ""

        if window_dialog.is_available():
            try:
                picked = await window_dialog.pick_save_path(
                    start, name, FILE_TYPES[extension], "Export Bookmarks"
                )
            except Exception:
                picked = None

            if picked is not None:
                if picked.cancelled:
                    return

                if picked.ok:
                    target = Path(picked.path)

        try:
            await run.io_bound(_write_text, target, text)
        except OSError as exc:
            self.set_status(
                f"The bookmark export could not be written ({exc.strerror or exc})."
            )
            return

        self.page.set_status(f"Bookmarks exported to {target}")
        self.set_status(f"Saved {len(bookmarks)} bookmark(s) to {target.name}.")


def _write_text(target, text):
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
