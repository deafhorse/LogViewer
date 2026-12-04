# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The Export dialog: save the rows shown now as CSV or JSON.

The page knows which filter and order are on screen; this dialog asks only
two things - the format and whether the grey context entries should come
along - and then hands over to the operating system's "Save As" window.  When
no native window can open (headless Linux, SSH, no tkinter), a small in-app
path box appears instead so the app never dead-ends.

The actual writing lives in ``logview/services/export.py`` and runs in a
worker thread (``run.io_bound``), so a big export never freezes the page.  Its
progress and the final plain-language result are shown in the dialog and on
the page's status line.
"""

from datetime import datetime
from pathlib import Path

from nicegui import run, ui

from logview.services import export as export_service
from logview.ui import native_dialog, window_dialog

FILE_TYPES = {
    "csv": (("CSV files", "*.csv"), ("All files", "*")),
    "json": (("JSON files", "*.json"), ("All files", "*")),
}
"""What the native save window offers for each format."""

FORMAT_LABELS = {"csv": "CSV (Excel/Calc safe)", "json": "JSON"}
"""The two choices of the format selector."""


def default_name(format):
    """A sensible file name for a new export (the native box can change it)."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

    return f"logview-export-{stamp}.{format}"


class ExportDialog:
    """One export dialog for one browser tab."""

    def __init__(self, page):
        self.page = page
        self.dialog = None
        self.format = None  # the toggle
        self.context_box = None  # "Include context entries"
        self.status = None  # the line inside the dialog
        self.go_button = None
        self.close_button = None
        self.busy = False  # an export is running

    # ---- opening the dialog -------------------------------------------------

    async def open(self):
        """Show the format / context choices (does nothing if already open)."""
        if self.busy or not self._dialog_gone():
            return

        context = self.context_value()

        with ui.dialog() as dialog, ui.card().classes("w-[30rem] gap-2"):
            ui.label("Export the rows shown now").classes("text-base font-medium")
            ui.label(
                "The filter and the row order are the ones on screen."
            ).classes("text-xs text-gray-600")
            self.format = (
                ui.toggle(FORMAT_LABELS, value="csv")
                .props("dense no-caps")
                .mark("export-format")
            )
            self.context_box = (
                ui.checkbox("Include context entries", value=False)
                .mark("export-context")
            )
            self.context_box.set_visibility(context > 0)

            if context > 0:
                ui.label(
                    f"Also save the {context} entries before and after each "
                    "match; a match column tells them apart."
                ).classes("text-xs text-gray-600")

            self.status = (
                ui.label("")
                .classes("text-xs text-gray-700 whitespace-pre-line")
                .mark("export-status")
            )

            with ui.row().classes("items-center gap-1"):
                self.go_button = (
                    ui.button(
                        "Choose file & Export...",
                        on_click=self.choose_and_export,
                    )
                    .props("dense color=primary no-caps")
                    .mark("export-go")
                )
                self.close_button = (
                    ui.button("Close", on_click=self._close)
                    .props("dense flat no-caps")
                    .mark("export-close")
                )

        self.dialog = dialog
        dialog.open()

    def context_value(self):
        """The context size the grid has applied right now (0 = none)."""
        value = getattr(self.page.log_grid, "context", 0)

        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    def _dialog_gone(self):
        return self.dialog is None or self.dialog.is_deleted

    def _close(self, _event=None):
        """Close and remove this dialog (safe to call twice)."""
        if self._dialog_gone():
            self.dialog = None
            return

        dialog, self.dialog = self.dialog, None
        dialog.close()
        dialog.delete()

    # ---- choosing the destination ------------------------------------------

    async def choose_and_export(self, _event=None):
        """Ask the OS where to save, then start the streaming export."""
        if self.busy:
            return

        self.busy = True
        self.go_button.disable()
        self.close_button.disable()

        try:
            format = self._chosen_format()
            filetypes = FILE_TYPES[format]
            name = default_name(format)
            start = await self.page.dialog_start_folder()
            if window_dialog.is_available():
                picked = await window_dialog.pick_save_path(
                    start, name, filetypes, "Export Logs"
                )
            else:
                picked = await run.io_bound(
                    native_dialog.pick_save_path,
                    start,
                    name,
                    filetypes,
                    "Export Logs",
                )

            if picked.cancelled:
                self._close()  # the user changed their mind: no note, no file
                return

            if picked.unavailable:
                path = await self.ask_path(start, name)
            else:
                path = picked.path

            if not path:
                return

            await self._run(format, path)
        finally:
            self.busy = False

            if not self._dialog_gone():
                self.go_button.enable()
                self.close_button.enable()

    def _chosen_format(self):
        value = getattr(self.format, "value", "csv")

        return value if value in FORMAT_LABELS else "csv"

    async def ask_path(self, start, name):
        """The in-app fallback for systems without a native save window."""
        suggested = str(Path(start) / name) if start else name

        with ui.dialog() as dialog, ui.card().classes("w-[36rem] gap-2"):
            ui.label("Where should the export be saved?").classes(
                "text-base font-medium"
            )
            ui.label(
                "The operating system's Save As window is not available here; "
                "type the full path and file name instead."
            ).classes("text-xs text-gray-600")
            box = (
                ui.input(label="File path", value=suggested)
                .props("dense outlined autofocus")
                .classes("w-full")
                .mark("export-path-input")
            )
            message = ui.label("").classes("text-xs text-red-700")

            async def ok(_event=None):
                text = (box.value or "").strip()

                if not text:
                    message.set_text("Type a file path first.")
                    return

                dialog.submit(text)

            ui.button("Save", on_click=ok).props("dense").mark("export-path-ok")
            ui.button("Cancel", on_click=lambda: dialog.submit(None)).props(
                "dense flat"
            )
            box.on("keydown.enter", ok)

        dialog.open()
        answer = await dialog
        dialog.delete()

        return (str(answer).strip() or None) if answer else None

    # ---- running the export -------------------------------------------------

    async def _run(self, format, path):
        """Stream the export in a worker thread and report progress."""
        context = self.context_value()
        include_context = bool(self.context_box.value) and context > 0
        progress = {"rows": 0}

        def on_progress(rows):
            progress["rows"] = rows  # read by the timer on the UI thread

        def show_progress():
            text = f"Exporting... {progress['rows']:,} rows so far."
            self.page.set_status(text)

            if not self._dialog_gone():
                self.status.set_text(text)

        timer = ui.timer(0.25, show_progress)

        try:
            result = await run.io_bound(
                export_service.export,
                self.page.session,
                path,
                format,
                filter_text=self.page.log_grid.filter,
                order=self.page.log_grid.order,
                context=context,
                include_context=include_context,
                on_progress=on_progress,
            )
        except export_service.ExportError as exc:
            text = str(exc)
            self.page.set_status(text)
            self.page.set_note(text, error=True)

            if not self._dialog_gone():
                self.status.set_text(text)

            ui.notify(text, type="negative", multi_line=True)
            return
        except Exception as exc:  # never show a traceback to the user
            text = (
                f"The export failed ({exc.__class__.__name__}). "
                "Nothing was written; try another folder."
            )
            self.page.set_status(text)

            if not self._dialog_gone():
                self.status.set_text(text)

            ui.notify(text, type="negative", multi_line=True)
            return
        finally:
            timer.cancel()

        text = f"Exported {result.rows:,} rows to {result.path}"
        self.page.set_status(text)

        if not self._dialog_gone():
            self.status.set_text(text)

        ui.notify(text)
