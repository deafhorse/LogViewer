# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Semantic light / dark / system theming for the Studio shell.

The page uses only the design tokens below (``--lv-*``) in its utility
classes, so every bar, panel and border follows the chosen mode without
per-widget colour code.  ``ui.dark_mode`` switches Quasar and the browser;
a small browser helper keeps the AG Grid theme class in step and follows the
operating system while the mode is ``"system"``.
"""

import json

from nicegui import background_tasks, run, ui

from logview.services.settings import THEMES

__all__ = [
    "THEMES",
    "ThemeController",
    "next_theme",
    "theme_icon",
    "theme_label",
]

_ICONS = {"system": "brightness_auto", "light": "light_mode", "dark": "dark_mode"}
_LABELS = {"system": "System", "light": "Light", "dark": "Dark"}

_CSS = """
:root {
  --lv-bg: #f4f6f8;
  --lv-surface: #ffffff;
  --lv-surface-alt: #eef2f6;
  --lv-border: #d5dde5;
  --lv-text: #1c2733;
  --lv-text-muted: #5d6b78;
  --lv-accent: #2563eb;
  --lv-badge-bg: #e3e9f0;
  --lv-warn-bg: #fef3c7;
  --lv-warn-text: #78350f;
  --lv-warn-border: #f59e0b;
}
body.body--dark {
  --lv-bg: #0f1419;
  --lv-surface: #171f27;
  --lv-surface-alt: #202b35;
  --lv-border: #2d3945;
  --lv-text: #e6edf3;
  --lv-text-muted: #9aa8b5;
  --lv-accent: #6cb0ff;
  --lv-badge-bg: #263442;
  --lv-warn-bg: #3a2a0a;
  --lv-warn-text: #fde68a;
  --lv-warn-border: #b45309;
}
body {
  background: var(--lv-bg);
  color: var(--lv-text);
}
.lv-bar {
  background: var(--lv-surface) !important;
  color: var(--lv-text) !important;
}
.lv-panel {
  background: var(--lv-surface-alt) !important;
  color: var(--lv-text) !important;
}
.lv-surface {
  background: var(--lv-surface) !important;
  color: var(--lv-text) !important;
}
.lv-border {
  border-color: var(--lv-border) !important;
}
.lv-muted {
  color: var(--lv-text-muted) !important;
}
.lv-rail {
  background: var(--lv-surface-alt) !important;
  border-right: 1px solid var(--lv-border);
}
.lv-badge {
  background: var(--lv-badge-bg);
  color: var(--lv-text-muted);
}
.lv-selected {
  background: var(--lv-surface-alt) !important;
  outline: 1px solid var(--lv-accent);
}
.lv-banner-warn {
  background: var(--lv-warn-bg) !important;
  color: var(--lv-warn-text) !important;
  border-color: var(--lv-warn-border) !important;
}
body.body--dark .q-field--outlined .q-field__control:before {
  border-color: var(--lv-border);
}
body.body--dark .q-field--outlined:hover .q-field__control:before {
  border-color: var(--lv-text-muted);
}
.lv-kbd {
  background: var(--lv-badge-bg);
  color: var(--lv-text-muted);
  border: 1px solid var(--lv-border);
  border-radius: 4px;
  padding: 0 4px;
  font-size: 11px;
  line-height: 16px;
}
"""

_GRID_THEME_JS = """
(() => {
  window.__lvThemeMode = %s;
  window.__lvApplyGridTheme = () => {
    const mode = window.__lvThemeMode;
    const media = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
    const dark = mode === 'dark' || (mode === 'system' && media && media.matches);
    document.querySelectorAll(
      '.ag-theme-mode, .ag-theme-quartz, .ag-theme-quartz-dark'
    ).forEach((el) => {
      el.classList.toggle('ag-theme-quartz', !dark);
      el.classList.toggle('ag-theme-quartz-dark', !!dark);
      el.setAttribute('data-ag-theme-mode', dark ? 'dark' : 'light');
    });
  };
  window.__lvApplyGridTheme();
  if (window.matchMedia && !window.__lvThemeMediaBound) {
    window.__lvThemeMediaBound = true;
    const media = window.matchMedia('(prefers-color-scheme: dark)');
    const changed = () => window.__lvApplyGridTheme();
    if (media.addEventListener) media.addEventListener('change', changed);
    else if (media.addListener) media.addListener(changed);
  }
})();
"""


def next_theme(current):
    """The next mode when the theme button cycles: system -> light -> dark."""
    if current not in THEMES:
        return "system"

    return {"system": "light", "light": "dark", "dark": "system"}[current]


def theme_icon(mode):
    """The Material icon that shows the current mode."""
    return _ICONS.get(mode, _ICONS["system"])


def theme_label(mode):
    """A short plain-language mode name, for a tooltip or menu."""
    return _LABELS.get(mode, _LABELS["system"])


class ThemeController:
    """One page's colour mode: Quasar dark mode, tokens and the grid class."""

    def __init__(self, page):
        self.page = page
        self.mode = "system"
        self.button = None
        self.dark = ui.dark_mode()
        ui.add_css(_CSS)

    def attach_button(self, button):
        """Let the controller update the toolbar icon when the mode changes."""
        self.button = button
        self.sync_button()

    def sync_button(self):
        if self.button is not None and not self.button.is_deleted:
            self.button.props(f"icon={theme_icon(self.mode)}")

    def set_mode(self, mode, persist=False):
        """Apply a mode.  ``persist`` also writes it to the Global Library."""
        mode = mode if mode in THEMES else "system"
        changed = mode != self.mode
        self.mode = mode

        if mode == "dark":
            self.dark.enable()
        elif mode == "light":
            self.dark.disable()
        else:
            self.dark.auto()

        self.sync_button()
        self.apply_grid_theme()

        chart = getattr(self.page, "chart_panel", None)

        if chart is not None:
            chart.schedule_refresh()

        sql_panel = getattr(self.page, "sql_panel", None)

        if sql_panel is not None:
            sql_panel.apply_theme(mode)

        if persist and changed:
            self.page.settings_state.theme = mode
            background_tasks.create(
                run.io_bound(self.page.settings.set_theme, mode),
                name="save theme setting",
            )

        return mode

    def cycle(self, persist=True):
        """Move to the next mode and return it."""
        return self.set_mode(next_theme(self.mode), persist=persist)

    def apply_grid_theme(self):
        """Keep the AG Grid class in step with the mode (browser side)."""
        code = _GRID_THEME_JS % json.dumps(self.mode)
        grid = getattr(self.page, "log_grid", None)
        element = getattr(grid, "element", None)
        client = getattr(element, "client", None)

        if client is not None:  # works outside the page's slot stack too
            client.run_javascript(code)
        else:
            ui.run_javascript(code)
