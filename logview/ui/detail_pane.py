# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The Smart Detail Inspector (the "Detail" tab of the bottom drawer).

One selected log row, shown in full: every line of its message on the left,
and on the right the entities found in it (IP addresses, Call-IDs, URLs,
status codes, ...) plus its parsed JSON fields.  An entity or a field can be
turned into a filter with one click, which is the quickest way from "what is
this?" to "show me every row like it".

All log text is rendered with plain NiceGUI labels (text only, never HTML).
"Copy Safe (Redacted)" runs the :class:`~logview.core.redact.Redactor`, so a
message can be pasted into a ticket without leaking addresses or passwords.
"""

import json

from nicegui import run, ui

from logview.core.redact import Redactor
from logview.ui import filter_logic
from logview.ui.tokens import extract_entities, flat_json_fields, try_pretty_payload

EMPTY_TEXT = (
    "Click any log row to inspect its full message, parsed fields, and "
    "clickable entities."
)

ENTITY_ICONS = {
    "ipv4": "lan",
    "ipv4_port": "settings_ethernet",
    "ipv6": "lan",
    "sip_call_id": "phone",
    "uuid": "fingerprint",
    "url": "link",
    "status": "flag",
}


def load_full_row(session, row_id):
    """One whole row for the inspector, including ``line`` and ``extra``.

    ``LogSession.row_by_id`` gives the full message but not the records-mode
    fields, so the row is read once more through the normal search (the same
    service path the grid uses).  Any problem simply leaves those optional
    fields out; the message is still shown.
    """
    try:
        row_id = int(row_id)
    except (TypeError, ValueError, OverflowError):
        return None

    row = session.row_by_id(row_id)

    if row is None:
        return None

    row = dict(row)
    row["id"] = row_id

    try:
        result = session.search(f"id={row_id}", offset=0, limit=1)

        if getattr(result, "ok", False) and result.rows:
            full = result.rows[0]

            for key in ("line", "extra", "raw_time"):
                if key in full:
                    row[key] = full[key]
    except Exception:  # the optional fields must never break the inspector
        pass

    return row


class DetailPane:
    """The Detail tab for one browser tab."""

    def __init__(self, page):
        self.page = page
        self.root = None
        self.empty = None
        self.body = None
        self.row = None
        self.row_id = None
        self.pretty = False
        self._known = None  # the grid's row data, for a line number
        self._entities = []
        self._parsed = None
        self._pretty_text = None
        self._message_label = None
        self._dialog = None

    # ---- building / clearing ------------------------------------------------

    def build(self, container=None):
        """Build the pane inside ``container`` (the drawer's Detail panel)."""
        if self.root is not None:
            return

        if container is None:
            self._build_root()
            return

        container.clear()

        with container:
            self._build_root()

    def _build_root(self):
        self.root = ui.column().classes("w-full gap-2 p-2").mark("detail-pane")

        with self.root:
            self.empty = (
                ui.label(EMPTY_TEXT)
                .classes("text-sm lv-muted p-4")
                .mark("detail-empty")
            )
            self.body = ui.column().classes("w-full gap-2")

        self.body.set_visibility(False)

    def clear(self):
        """No row selected: show the empty state again."""
        self.row = None
        self.row_id = None
        self._known = None
        self._entities = []
        self._parsed = None
        self._pretty_text = None
        self._message_label = None

        if self.body is not None:
            self.body.clear()
            self.body.set_visibility(False)

        if self.empty is not None:
            self.empty.set_text(EMPTY_TEXT)
            self.empty.set_visibility(True)

    def remember_row(self, data):
        """Keep the grid's copy of a clicked row (it has the line number)."""
        if not isinstance(data, dict):
            return

        try:
            data = dict(data)
            data["id"] = int(data.get("id"))
        except (TypeError, ValueError, OverflowError):
            return

        self._known = data

    # ---- selecting a row ----------------------------------------------------

    def show_row(self, row):
        """Show one already loaded row dict."""
        if not isinstance(row, dict):
            self.clear()
            return

        self.row = dict(row)

        try:
            self.row_id = int(self.row.get("id"))
        except (TypeError, ValueError, OverflowError):
            self.row_id = None

        self._render()

    async def show_row_id(self, row_id):
        """Load and show one row by id (off the event loop)."""
        try:
            row_id = int(row_id)
        except (TypeError, ValueError, OverflowError):
            self.clear()
            return None

        row = await run.io_bound(load_full_row, self.page.session, row_id)

        if row is None:
            self.clear()
            self.page.set_note(
                f"Log entry {row_id:,} is not in the loaded rows any more.",
                error=True,
            )
            return None

        known = self._known

        if known is not None and known.get("id") == row_id:
            for key in ("line", "extra", "raw_time"):
                if key in known and key not in row:
                    row[key] = known[key]

        self.show_row(row)
        self.row_id = row_id

        return row

    # ---- rendering ----------------------------------------------------------

    def _message(self):
        value = self.row.get("message") if isinstance(self.row, dict) else ""

        return value if isinstance(value, str) else ("" if value is None else str(value))

    def _display_text(self):
        if self.pretty and self._pretty_text:
            return self._pretty_text

        return self._message()

    def _render(self):
        if self.body is None or self.row is None:
            return

        self.body.clear()
        self.empty.set_visibility(False)
        self.body.set_visibility(True)

        message = self._message()
        extra = self.row.get("extra")

        if isinstance(extra, (dict, list)):
            extra_json = json.dumps(extra, ensure_ascii=False)
        elif isinstance(extra, str):
            extra_json = extra
        else:
            extra_json = None

        self._entities = extract_entities(message)
        self._parsed, self._pretty_text = try_pretty_payload(message, extra_json)

        with self.body:
            self._build_header()
            self._build_actions()
            self._build_columns()

    def _build_header(self):
        line = self.row.get("line")
        line = "-" if line is None else line

        with ui.row().classes(
            "w-full items-center gap-1 flex-wrap"
        ).mark("detail-header"):
            for marker, text in (
                ("detail-time", f"Time: {self.row.get('time') or '-'}"),
                ("detail-level", f"Level: {self.row.get('level') or '-'}"),
                ("detail-file", f"File: {self.row.get('file') or '-'}"),
                ("detail-line", f"Line: {line}"),
            ):
                ui.badge(text).props("color=grey-8").mark(marker)

            raw_time = self.row.get("raw_time")

            if raw_time:
                badge = (
                    ui.badge(f"Original: {raw_time}")
                    .props("color=orange-8")
                    .mark("detail-raw-time")
                )
                badge.tooltip(
                    "The time as written in the file; the grid shows it "
                    "shifted by this file's clock offset."
                )

            ui.button(
                "Bookmark (B)",
                icon="star",
                on_click=self.bookmark_row,
            ).props("dense flat no-caps size=sm").mark("detail-bookmark").tooltip(
                "Add or remove a bookmark for this row (B / F9)"
            )

    def _build_actions(self):
        with ui.row().classes("w-full items-center gap-1 flex-wrap"):
            ui.button(
                "Copy Raw",
                icon="content_copy",
                on_click=self.copy_raw,
            ).props("dense flat no-caps size=sm").mark("detail-copy-raw")

            ui.button(
                "Copy Safe (Redacted)",
                icon="shield",
                on_click=self.copy_safe,
            ).props("dense flat no-caps size=sm").mark("detail-copy-safe")

            ui.button(
                "Show in Context",
                icon="my_location",
                on_click=self.show_in_context,
            ).props("dense flat no-caps size=sm").mark("detail-show-context")

            ui.space()

            ui.switch(
                "Pretty Print",
                value=self.pretty,
                on_change=self._pretty_changed,
            ).props("dense").mark("detail-pretty")

    def _build_columns(self):
        with ui.row().classes("w-full items-start no-wrap gap-3"):
            with ui.column().classes("w-1/2 min-w-0 gap-1"):
                ui.label("Message").classes("text-xs font-medium")

                with ui.column().classes(
                    "w-full overflow-auto rounded border"
                ).style("max-height: 42vh; min-height: 6rem;"):
                    self._message_label = (
                        ui.label(self._display_text())
                        .classes("whitespace-pre-wrap font-mono text-xs p-2")
                        .style("word-break: break-word;")
                        .mark("detail-message")
                    )

            with ui.column().classes("w-1/2 min-w-0 gap-2").mark(
                "detail-structured"
            ):
                self._build_entities()
                self._build_json()

    def _build_entities(self):
        with ui.column().classes("w-full gap-1").mark("detail-entities"):
            ui.label("Detected Entities").classes("text-xs font-medium")

            if not self._entities:
                ui.label("No known entities in this message.").classes(
                    "text-xs lv-muted"
                ).mark("detail-entities-empty")
                return

            with ui.row().classes("w-full gap-1 flex-wrap"):
                for index, entity in enumerate(self._entities):
                    chip = ui.chip(
                        entity["label"],
                        icon=ENTITY_ICONS.get(entity["kind"], "label"),
                        on_click=lambda item=entity: self.open_entity_menu(item),
                    ).props("dense clickable")
                    chip.mark(f"detail-entity-{index}")
                    chip.tooltip(f'{entity["kind"]}: {entity["value"]}')

    def _build_json(self):
        with ui.column().classes("w-full gap-1").mark("detail-json"):
            ui.label("Parsed JSON Fields").classes("text-xs font-medium")

            if isinstance(self._parsed, dict):
                fields = flat_json_fields(self._parsed)

                if fields:
                    with ui.column().classes("w-full gap-1"):
                        for index, (key, value) in enumerate(fields):
                            with ui.row().classes(
                                "w-full items-center no-wrap gap-1"
                            ):
                                ui.chip(f"{key}: {value}").props("dense").classes(
                                    "max-w-full"
                                ).mark(f"detail-json-field-{index}")
                                ui.button(
                                    "Only",
                                    on_click=lambda k=key, v=value: self.filter_json_field(
                                        k, v, False
                                    ),
                                ).props("dense flat no-caps size=sm").mark(
                                    f"detail-json-only-{index}"
                                )
                                ui.button(
                                    "Hide",
                                    on_click=lambda k=key, v=value: self.filter_json_field(
                                        k, v, True
                                    ),
                                ).props("dense flat no-caps size=sm").mark(
                                    f"detail-json-hide-{index}"
                                )
                                ui.button(
                                    "Pin as column",
                                    icon="view_column",
                                    on_click=lambda k=key: self.page.toggle_json_column(
                                        k
                                    ),
                                ).props("dense flat no-caps size=sm").mark(
                                    f"detail-pin-col-{self._safe_key(key)}"
                                ).tooltip(
                                    "Show this JSON field as a grid column"
                                )
                else:
                    ui.label("No top-level scalar fields.").classes(
                        "text-xs lv-muted"
                    )
            elif self._parsed is not None:
                ui.label("Top-level JSON array (see the viewer below).").classes(
                    "text-xs lv-muted"
                )

            if self._parsed is not None:
                try:
                    ui.json_editor(
                        {
                            "content": {"json": self._parsed},
                            "mode": "tree",
                            "readOnly": True,
                        }
                    ).classes("w-full").style("height: 18rem;").mark(
                        "detail-json-editor"
                    )
                except Exception:
                    ui.label(self._pretty_text or "").classes(
                        "font-mono text-xs whitespace-pre-wrap"
                    ).mark("detail-json-text")
            elif self._pretty_text:
                ui.label("XML payload").classes("text-xs lv-muted")
                ui.label(self._pretty_text).classes(
                    "font-mono text-xs whitespace-pre-wrap"
                ).mark("detail-json-text")
            else:
                ui.label("No JSON or XML payload found.").classes(
                    "text-xs lv-muted"
                ).mark("detail-json-empty")

    # ---- actions ------------------------------------------------------------

    @staticmethod
    def _safe_key(key):
        return "".join(
            char if char.isalnum() else "_" for char in str(key)
        )[:48] or "field"

    async def bookmark_row(self, _event=None):
        """Add or remove the bookmark of the row shown in the inspector."""
        row_id = self.row_id if self.row_id is not None else (
            self.row.get("id") if isinstance(self.row, dict) else None
        )

        if row_id is None:
            self._notify("That row cannot be bookmarked (it has no id).")
            return

        try:
            row_id = int(row_id)
        except (TypeError, ValueError, OverflowError):
            self._notify("That row cannot be bookmarked (its id is not valid).")
            return

        await self.page.toggle_bookmark_row(row_id)

    def _pretty_changed(self, event=None):
        value = getattr(event, "value", None)
        self.pretty = bool(value) if value is not None else not self.pretty

        if self._message_label is not None and not self._message_label.is_deleted:
            self._message_label.set_text(self._display_text())

    def _clipboard(self, text):
        if not text:
            return

        try:
            ui.clipboard.write(text)
        except Exception:  # a headless test or an insecure context
            pass

    @staticmethod
    def _notify(text):
        try:
            ui.notify(text)
        except Exception:  # no page context (e.g. a direct unit test)
            pass

    async def copy_raw(self, _event=None):
        """Copy the message exactly as stored; returns the copied text."""
        text = self._message()
        self._clipboard(text)
        self._notify("Copied raw entry.")
        return text

    def redacted_text(self):
        """The message with Safe-Share redaction applied."""
        text = self._message()

        return Redactor().redact_text(text) if text else text

    async def copy_safe(self, _event=None):
        """Copy the redacted message; returns the copied text."""
        text = self.redacted_text()
        self._clipboard(text)
        self._notify("Copied redacted entry.")
        return text

    async def show_in_context(self, _event=None):
        """Clear the filters and jump to the selected row in the grid."""
        if self.row is None:
            return

        row_id = self.row.get("id", self.row_id)
        stamp = self.row.get("time")

        if row_id is None or not isinstance(stamp, str) or not stamp:
            self.page.set_note(
                "That row cannot be located in the grid (it has no id or time).",
                error=True,
            )
            return

        await self.page.show_in_context(int(row_id), stamp)

    def _discard_dialog(self, dialog):
        try:
            dialog.close()
        except Exception:
            pass

        try:
            dialog.delete()
        except Exception:
            pass

        if self._dialog is dialog:
            self._dialog = None

    async def open_entity_menu(self, entity):
        """The small menu of one entity chip: Only / Hide / Copy."""
        if self._dialog is not None:
            self._discard_dialog(self._dialog)

        value = entity.get("value", "")
        kind = entity.get("kind", "entity")

        with ui.dialog() as dialog, ui.card().classes("gap-1 min-w-72"):
            ui.label(entity.get("label") or value).classes(
                "text-sm font-medium break-all"
            )
            ui.label(f"{kind}: {value}").classes(
                "text-xs text-gray-600 break-all"
            )

            ui.button(
                "Show only this",
                on_click=lambda: self._entity_action(dialog, entity, "only"),
            ).props("dense flat no-caps align=left").classes("w-full").mark(
                "detail-entity-only"
            )
            ui.button(
                "Hide this",
                on_click=lambda: self._entity_action(dialog, entity, "hide"),
            ).props("dense flat no-caps align=left").classes("w-full").mark(
                "detail-entity-hide"
            )
            ui.button(
                "Copy value",
                on_click=lambda: self._entity_action(dialog, entity, "copy"),
            ).props("dense flat no-caps align=left").classes("w-full").mark(
                "detail-entity-copy"
            )
            ui.button(
                "Cancel", on_click=lambda: self._discard_dialog(dialog)
            ).props("dense flat no-caps").classes("w-full")

        self._dialog = dialog
        dialog.open()

    async def _entity_action(self, dialog, entity, action):
        self._discard_dialog(dialog)
        value = str(entity.get("value", ""))

        if not value:
            return

        if action == "copy":
            self._clipboard(value)
            self._notify("Copied value.")
            return

        clause = filter_logic.contains_clause(value, negate=action == "hide")

        if clause not in self.page.extras:
            self.page.extras.append(clause)

        await self.page.apply_filter()

    async def filter_json_field(self, key, value, negate=False):
        """Turn one JSON field into a message filter (Only / Hide)."""
        value = str(value)

        if not value:
            return

        clause = filter_logic.contains_clause(value, negate=negate)

        if clause not in self.page.extras:
            self.page.extras.append(clause)

        await self.page.apply_filter()
