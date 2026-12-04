# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The Highlights sidebar panel: quick add, Workspace rules, Global presets.

The panel is only widgets and wording.  The rules themselves, their saving
and the grid refresh live on the page (``MainPage``) so the grid's
``highlight_provider`` and the panel always see the same lists.
"""

from nicegui import ui

from logview.core.highlight import DEFAULT_HIGHLIGHT_COLOR

SWATCHES = (
    "#f59e0b",
    "#ef4444",
    "#22c55e",
    "#3b82f6",
    "#a855f7",
    "#ec4899",
    "#14b8a6",
    "#64748b",
)
"""The preset colours of the little picker (all valid ``#rrggbb``)."""

MODES = {
    "text": "Text",
    "wildcard": "Wildcard",
    "regex": "Regex",
    "filter": "Filter",
}
"""The four pattern languages, value -> name shown in the select."""


class HighlightPanel:
    """Quick add form plus the active Workspace rules and Global presets."""

    def __init__(self, page):
        self.page = page
        self.pattern_input = None
        self.mode_select = None
        self.scope_toggle = None
        self.color = DEFAULT_HIGHLIGHT_COLOR
        self.color_buttons = {}
        self.error = None
        self.list_container = None
        self.add_button = None

    def build(self, container):
        """Build inside the sidebar's ``highlights`` panel body."""
        container.mark("highlights-panel")
        container.clear()

        with container:
            with ui.row().classes("w-full items-center gap-1 no-wrap"):
                self.pattern_input = (
                    ui.input(placeholder="Text, pattern or filter...")
                    .props("dense outlined")
                    .classes("grow")
                    .mark("hl-pattern")
                )
                self.add_button = (
                    ui.button("Add", icon="add", on_click=self.add_clicked)
                    .props("dense no-caps")
                    .mark("hl-add")
                    .tooltip("Add this highlight to the current Workspace")
                )

            with ui.row().classes("w-full items-center gap-1 no-wrap"):
                self.mode_select = (
                    ui.select(MODES, value="text")
                    .props("dense outlined")
                    .classes("w-28")
                    .mark("hl-mode")
                    .tooltip("Text, *wildcard*, regex or a filter expression")
                )
                self.scope_toggle = (
                    ui.toggle({"span": "Word", "row": "Row"}, value="span")
                    .props("dense no-caps")
                    .mark("hl-scope")
                    .tooltip("Colour the matching words, or the whole row")
                )

            with ui.row().classes("w-full items-center gap-1").mark("hl-color"):
                for color in SWATCHES:
                    button = (
                        ui.button(
                            on_click=lambda value=color: self.pick_color(value)
                        )
                        .props("round dense unelevated")
                        .style(f"background: {color}; width: 18px; height: 18px;")
                        .mark(f"hl-color-{color.lstrip('#')}")
                        .tooltip(color)
                    )
                    self.color_buttons[color] = button

            self.error = (
                ui.label("").classes("text-xs text-red-700 whitespace-pre-line")
                .mark("hl-error")
            )
            self.error.set_visibility(False)

            ui.separator()
            self.list_container = ui.column().classes("w-full gap-1").mark("hl-list")

        self.paint_color()
        self.render()

    # ---- quick add --------------------------------------------------------

    def pick_color(self, color):
        self.color = color
        self.paint_color()

    def paint_color(self):
        for color, button in self.color_buttons.items():
            if color == self.color:
                button.props("outline")
            else:
                button.props(remove="outline")

    def show_error(self, message):
        self.error.set_text(message or "")
        self.error.set_visibility(bool(message))

    def add_clicked(self, _event=None):
        pattern = (self.pattern_input.value or "").strip()
        mode = self.mode_select.value if self.mode_select.value in MODES else "text"
        scope = self.scope_toggle.value if self.scope_toggle.value in ("span", "row") else "span"

        try:
            self.page.add_workspace_highlight(
                pattern, mode=mode, scope=scope, color=self.color
            )
        except ValueError as exc:
            self.show_error(str(exc))
            return

        self.show_error("")
        self.pattern_input.set_value("")
        self.render()

    # ---- the list ---------------------------------------------------------

    def render(self):
        """Redraw Workspace rules and Global presets (the page owns the data)."""
        if self.list_container is None:
            return

        rules = list(getattr(self.page, "highlight_rules", []))
        globals_ = list(getattr(self.page, "global_highlight_rules", []))
        self.list_container.clear()

        with self.list_container:
            if not rules and not globals_:
                ui.label("No highlight rules yet.").classes("text-xs lv-muted")
                return

            if rules:
                ui.label("Workspace").classes(
                    "text-[10px] font-semibold lv-muted uppercase tracking-wide"
                )

            for rule in rules:
                self._rule_row(rule)

            if globals_:
                ui.label("Global Library").classes(
                    "text-[10px] font-semibold lv-muted uppercase tracking-wide"
                )

            for rule in globals_:
                self._rule_row(rule)

    def _rule_row(self, rule):
        with ui.row().classes("w-full items-center gap-1 no-wrap"):
            ui.checkbox(
                value=rule.enabled,
                on_change=lambda event, r=rule: self.page.toggle_highlight_rule(
                    r.id, bool(event.value), r.is_global
                ),
            ).props("dense").mark(f"hl-enable-{rule.id}").tooltip(
                "Show this highlight in the grid"
            )

            ui.element("div").classes("w-3 h-3 rounded-sm shrink-0").style(
                f"background: {rule.color}; border: 1px solid #0003;"
            )

            ui.label(rule.pattern).classes("text-xs break-all grow").tooltip(
                f"{MODES.get(rule.mode, rule.mode)} - {rule.scope}"
            )

            ui.badge("Global" if rule.is_global else "Workspace").props(
                "color=primary" if rule.is_global else "color=grey-7"
            ).classes("text-[10px]")

            if not rule.is_global:
                ui.button(
                    "Promote",
                    icon="bookmark_add",
                    on_click=lambda r=rule: self.page.promote_highlight(r.id),
                ).props("flat dense no-caps size=sm").mark(
                    f"hl-promote-{rule.id}"
                ).tooltip("Promote to Global Library")

            ui.button(
                "×",
                on_click=lambda r=rule: self.page.delete_highlight(
                    r.id, r.is_global
                ),
            ).props("flat dense no-caps size=sm").mark(
                f"hl-remove-{rule.id}"
            ).tooltip("Remove this highlight")
