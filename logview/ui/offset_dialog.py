# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The per-file Clock Offset dialog (S10).

A file whose clock is wrong (a server in another time zone, a device that
lost NTP) can be shifted without touching the log file: the rows in the Log
Store get a corrected ``timestamp`` and keep the original one in
``raw_timestamp``.  The dialog offers three click-first ways to find the
offset:

* a relative shift typed as ``+3.5s`` / ``-500ms`` / ``+1h`` (with presets);
* a time-zone / hour shift picked from ``-12h .. +12h``;
* "align this event to that time": enter one timestamp from the file and the
  timestamp it should read as; the exact offset is computed.

All log text is shown as plain text; the file itself is never modified.
"""

import os
from pathlib import Path

from nicegui import ui

from logview.core.time_offset import (
    format_offset_short,
    offset_between,
    parse_offset_text,
    shift_canonical_timestamp,
)

HOUR_MS = 60 * 60 * 1000
FALLBACK_SAMPLE = "2026-12-02 10:00:00.000"
"""Used for the live preview when the Log Store has no row with a time."""


def _norm_key(path):
    return os.path.normcase(os.path.abspath(str(path)))


class OffsetDialog:
    """The Clock Offset dialog of one browser tab."""

    def __init__(self, page):
        self.page = page
        self.dialog = None
        self.source = ""
        self.offset_ms = 0
        self._sources = []
        self._sample = FALLBACK_SAMPLE
        self._title = None
        self._file_select = None
        self._relative = None
        self._hours = None
        self._align_source = None
        self._align_target = None
        self._preview = None
        self._error = None

    # ---- opening / closing --------------------------------------------------

    def open(self, source=None, current_offset_ms=0):
        """Open the dialog for ``source`` (the saved offset is used when the
        caller does not pass ``current_offset_ms``)."""
        self._discard()
        self._sources = self._open_sources()
        self.source = str(source or (self._sources[0] if self._sources else ""))

        if self.source and _norm_key(self.source) not in {
            _norm_key(path) for path in self._sources
        }:
            self._sources.insert(0, self.source)

        try:
            current_offset_ms = int(current_offset_ms or 0)
        except (TypeError, ValueError, OverflowError):
            current_offset_ms = 0

        if current_offset_ms == 0 and self.source:
            current_offset_ms = self.page.session.source_offset_ms(self.source)

        self.offset_ms = current_offset_ms

        try:
            newest = self.page.session.newest_time()
        except Exception:
            newest = None

        if isinstance(newest, str) and len(newest) >= 19:
            self._sample = newest

        self._build()
        self._sync_fields()
        self.dialog.open()

    def _open_sources(self):
        """The files the dialog can offer, in a stable order (the Workspace's
        spelling first, then any other loaded source)."""
        paths = []
        seen = set()

        try:
            entries = self.page.session.workspace_sources()
        except Exception:
            entries = []

        for entry in entries:
            path = str(getattr(entry, "path", entry) or "")

            if not path or _norm_key(path) in seen:
                continue

            seen.add(_norm_key(path))
            paths.append(path)

        for source in list(getattr(self.page.session.ingest, "sources", [])):
            path = str(source)

            if not path or _norm_key(path) in seen:
                continue

            seen.add(_norm_key(path))
            paths.append(path)

        return paths

    def close(self, _event=None):
        if self.dialog is not None:
            try:
                self.dialog.close()
            except Exception:
                pass

        self._discard()

    def _discard(self):
        dialog, self.dialog = self.dialog, None

        if dialog is not None:
            try:
                dialog.delete()
            except Exception:
                pass

    # ---- building -----------------------------------------------------------

    def _build(self):
        with ui.dialog() as dialog, ui.card().classes(
            "gap-2 w-[36rem] max-w-full"
        ):
            self._title = (
                ui.label(self._title_text())
                .classes("text-base font-medium")
                .mark("offset-title")
            )

            if len(self._sources) > 1:
                self._file_select = (
                    ui.select(
                        {path: Path(path).name for path in self._sources},
                        value=self.source,
                        label="File",
                        on_change=self._file_changed,
                    )
                    .props("dense outlined")
                    .classes("w-full")
                    .mark("offset-file")
                )

            ui.label(
                "The log file is never changed: the rows in the Log Store are "
                "shown at the corrected time and keep the original one."
            ).classes("text-xs lv-muted")

            # 1) relative shift
            ui.label("Relative shift").classes("text-xs font-medium pt-1")
            self._relative = (
                ui.input(
                    "Offset",
                    value=format_offset_short(self.offset_ms) or "0",
                    placeholder="+3.5s, -500ms, +1h 30m",
                    on_change=self._relative_changed,
                )
                .props("dense outlined")
                .classes("w-full")
                .mark("offset-relative")
            )

            with ui.row().classes("gap-1 flex-wrap"):
                for label, value, token in (
                    ("-1h", -HOUR_MS, "minus-1h"),
                    ("+1h", HOUR_MS, "plus-1h"),
                    ("-1s", -1000, "minus-1s"),
                    ("+1s", 1000, "plus-1s"),
                    ("Reset to 0", 0, "reset"),
                ):
                    (
                        ui.button(
                            label,
                            on_click=lambda _event, v=value: self._preset(v),
                        )
                        .props("dense flat no-caps size=sm")
                        .mark(f"offset-preset-{token}")
                    )

            # 2) time-zone / hour shift
            ui.label("Time zone / hour shift").classes("text-xs font-medium pt-1")
            hour_options = {hours: f"{hours:+d}h" for hours in range(-12, 13)}
            current_hours = (
                int(round(self.offset_ms / HOUR_MS))
                if self.offset_ms % HOUR_MS == 0 and -12 <= self.offset_ms / HOUR_MS <= 12
                else 0
            )
            self._hours = (
                ui.select(
                    hour_options,
                    value=current_hours,
                    label="Shift by whole hours",
                    on_change=self._hours_changed,
                )
                .props("dense outlined")
                .classes("w-full")
                .mark("offset-tz-hours")
            )

            # 3) align an event
            ui.label("Align an event to a target time").classes(
                "text-xs font-medium pt-1"
            )
            self._align_source = (
                ui.input(
                    "Timestamp in this file",
                    placeholder="2026-12-02 10:00:00.000",
                    on_change=self._align_changed,
                )
                .props("dense outlined")
                .classes("w-full")
                .mark("offset-align-source")
            )
            self._align_target = (
                ui.input(
                    "It should read as",
                    placeholder="2026-12-02 10:00:03.500",
                    on_change=self._align_changed,
                )
                .props("dense outlined")
                .classes("w-full")
                .mark("offset-align-target")
            )

            self._error = (
                ui.label("")
                .classes("text-xs text-negative whitespace-pre-line")
                .mark("offset-error")
            )
            self._preview = (
                ui.label("")
                .classes("text-xs font-mono")
                .mark("offset-preview")
            )

            with ui.row().classes("w-full justify-end gap-1 pt-1"):
                (
                    ui.button("Cancel", on_click=self.close)
                    .props("dense flat no-caps")
                    .mark("offset-cancel")
                )
                (
                    ui.button("Reset", on_click=self._reset)
                    .props("dense no-caps color=negative")
                    .mark("offset-reset")
                    .tooltip("Remove the offset and show the file's own times")
                )
                (
                    ui.button("Apply", on_click=self._apply)
                    .props("dense no-caps color=primary")
                    .mark("offset-apply")
                )

        self.dialog = dialog

    def _title_text(self):
        name = Path(self.source).name if self.source else "no file"
        label = format_offset_short(self.offset_ms)

        return f"Clock Offset - {name}" + (f" ({label})" if label else "")

    # ---- the three ways to pick an offset ----------------------------------

    def _preset(self, value):
        self.offset_ms = int(value)
        self._sync_fields()

    def _relative_changed(self, event=None):
        text = getattr(event, "value", None)

        if text is None and self._relative is not None:
            text = self._relative.value

        try:
            offset = parse_offset_text(str(text or ""))
        except ValueError as exc:
            self._show_error(str(exc))
            return

        self.offset_ms = offset
        self._show_error("")
        self._sync_hours()
        self._update_preview()

    def _hours_changed(self, event=None):
        value = getattr(event, "value", 0)

        try:
            hours = int(value)
        except (TypeError, ValueError, OverflowError):
            hours = 0

        self.offset_ms = hours * HOUR_MS
        self._show_error("")
        self._sync_relative()
        self._update_preview()

    def _align_changed(self, event=None):
        source = self._align_source.value if self._align_source else ""
        target = self._align_target.value if self._align_target else ""

        if not (source or "").strip() or not (target or "").strip():
            self._show_error("")
            return

        try:
            offset = offset_between(
                self._align_timestamp(source), self._align_timestamp(target)
            )
        except ValueError as exc:
            self._show_error(str(exc))
            return

        self.offset_ms = offset
        self._show_error("")
        self._sync_relative()
        self._sync_hours()
        self._update_preview()

    def _align_timestamp(self, text):
        """A full canonical timestamp; a bare time takes the preview's
        date, so ``10:00:03.500`` works in the align boxes."""
        text = str(text or "").strip()

        if not text:
            raise ValueError("Enter both timestamps.")

        if " " not in text:
            text = f"{self._sample[:10]} {text}"

        return text

    def _file_changed(self, event=None):
        source = getattr(event, "value", None)

        if source is None and self._file_select is not None:
            source = self._file_select.value

        self.source = str(source or "")
        self.offset_ms = self.page.session.source_offset_ms(self.source)

        if self._title is not None:
            self._title.set_text(self._title_text())

        self._sync_fields()

    # ---- keeping the widgets in step --------------------------------------

    def _set_input(self, widget, text):
        if widget is not None and widget.value != text:
            widget.set_value(text)

    def _sync_relative(self):
        self._set_input(
            self._relative, format_offset_short(self.offset_ms) or "0"
        )

    def _sync_hours(self):
        if self._hours is None:
            return

        if self.offset_ms % HOUR_MS == 0 and -12 <= self.offset_ms / HOUR_MS <= 12:
            self._set_input(self._hours, int(self.offset_ms / HOUR_MS))

    def _sync_fields(self):
        self._sync_relative()
        self._sync_hours()
        self._show_error("")

        if self._title is not None:
            self._title.set_text(self._title_text())

        self._update_preview()

    def _show_error(self, text):
        if self._error is not None:
            self._error.set_text(text)

    def _update_preview(self):
        if self._preview is None:
            return

        shifted = shift_canonical_timestamp(self._sample, self.offset_ms)

        if not isinstance(shifted, str):
            shifted = self._sample

        before = self._sample[11:] if len(self._sample) > 11 else self._sample
        after = shifted[11:] if len(shifted) > 11 else shifted
        self._preview.set_text(f"{before} -> {after}")

    # ---- actions ------------------------------------------------------------

    async def _apply(self, _event=None):
        if not self.source:
            self._show_error("Open a log file first.")
            return

        ok = await self.page.apply_source_offset(self.source, self.offset_ms)

        if ok:
            self.close()

    async def _reset(self, _event=None):
        if not self.source:
            self._show_error("Open a log file first.")
            return

        ok = await self.page.apply_source_offset(self.source, 0)

        if ok:
            self.close()
