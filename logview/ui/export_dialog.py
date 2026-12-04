# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The Export dialog: save the rows shown now as CSV or JSON.

The page knows which filter and order are on screen; this dialog asks only
two things - the format and whether the grey context entries should come
along - and then hands over to the desktop window's "Save As" window (ADR-0004).
In browser mode, or when that window cannot answer, a small in-app path box
appears instead so the app never dead-ends.

The actual writing lives in ``logview/services/export.py`` and runs in a
worker thread (``run.io_bound``), so a big export never freezes the page.  Its
progress and the final plain-language result are shown in the dialog and on
the page's status line.
"""

from datetime import datetime
from pathlib import Path

from nicegui import run, ui

from logview.core.redact import RedactionProfile, Redactor
from logview.services import export as export_service
from logview.ui import window_dialog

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
        self.redact_box = None  # "Redact sensitive data (Safe-Share)"
        self.redact_options = None  # the collapsible detail switches
        self.redact_toggles = {}  # profile field -> checkbox
        self.redact_salt = None  # "Reusable salt (optional)"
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

            self.redact_box = (
                ui.checkbox(
                    "Redact sensitive data (Safe-Share)",
                    value=False,
                    on_change=self.redaction_toggled,
                )
                .mark("export-redact")
            )

            with ui.expansion("Redaction options", icon="shield").classes(
                "w-full"
            ).mark("export-redact-options") as options:
                self.redact_options = options
                ui.label(
                    "Addresses and names become readable aliases (IP_001, "
                    "MAIL_001); passwords always become <REDACTED_SECRET>."
                ).classes("text-xs text-gray-600")

                with ui.column().classes("gap-0"):
                    for field, label in (
                        ("ipv4", "IPs"),
                        ("ipv6", "IPv6 addresses"),
                        ("email", "Emails"),
                        ("sip_uri", "SIP URIs"),
                        ("mac", "MACs"),
                        ("secrets", "Secrets"),
                        ("phone", "Phones"),
                    ):
                        self.redact_toggles[field] = (
                            ui.checkbox(label, value=field != "phone")
                            .props("dense")
                            .mark(f"export-redact-{field}")
                        )

                self.redact_salt = (
                    ui.input(
                        "Reusable salt (optional)",
                        placeholder="the same salt gives the same aliases again",
                    )
                    .props("dense outlined clearable")
                    .classes("w-full")
                    .mark("export-redact-salt")
                )

            self.redact_options.set_visibility(False)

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

    def redaction_toggled(self, _event=None):
        """Show the detail switches only while Safe-Share is on."""
        if self.redact_options is not None:
            self.redact_options.set_visibility(bool(self.redact_box.value))

    def redaction_profile(self):
        """The profile described by the dialog's switches."""
        def on(name, default=True):
            box = self.redact_toggles.get(name)

            return default if box is None else bool(box.value)

        return RedactionProfile(
            ipv4=on("ipv4"),
            ipv6=on("ipv6"),
            email=on("email"),
            sip_uri=on("sip_uri"),
            mac=on("mac"),
            secrets=on("secrets"),
            phone=on("phone", False),
        )

    def redactor(self):
        """The redactor for this export, or None when Safe-Share is off."""
        if self.redact_box is None or not self.redact_box.value:
            return None

        salt = (self.redact_salt.value or "").strip() if self.redact_salt else ""
        # An empty box means "use a fresh random salt": exports cannot be
        # correlated with each other by accident.
        return Redactor(self.redaction_profile(), salt=salt or None)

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

                if picked.cancelled:
                    self._close()  # the user changed their mind: no note, no file
                    return

                if picked.ok:
                    path = picked.path
                else:
                    path = await self.ask_path(start, name)  # window could not answer
            else:
                path = await self.ask_path(start, name)  # browser mode: in-app box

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
        redactor = self.redactor()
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
                redactor=redactor,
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
