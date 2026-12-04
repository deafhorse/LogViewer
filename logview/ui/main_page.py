# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The one page of the app (``/``), arranged as the 4-zone shell.

Zones
-----
* top: ``toolbar.py`` - compact opening, filter and navigation controls.
* left: ``sidebar.py`` - Open Files and Saved Filters, collapsible.
* centre: the log grid (``log_grid.py``) - as much space as possible,
  collapsible bottom drawer below it (``bottom_drawer.py``).
* bottom: status line and the drawer toggle.

This module coordinates: it owns the filter state and the loading events and
delegates the widgets to the modules above.  Threading, in plain words
---------------------------------------------------------------------
* Loading a log runs on a background thread inside the services layer.  That
  thread only drops small notes into this tab's mailbox (``EventQueue``).
* A timer on the page (``ui.timer``, every 0.2 s) empties the mailbox on the
  UI thread and updates the status line and the row count.  The grid itself
  (``log_grid.py``) asks for rows only when you scroll.
* Anything that can block (the database search, listing a folder, asking the
  disk what a path is) goes through ``await run.io_bound(...)``, so the page
  and all other tabs stay responsive.
* Each open browser tab has its own mailbox (``hub.register()`` when the page
  is built, ``hub.unregister()`` when the tab goes away).
"""

import inspect
import time
import uuid
from dataclasses import replace
from pathlib import Path

from nicegui import Client, background_tasks, run, ui

from logview.core import colors, paths
from logview.core.bookmarks import (
    Bookmark,
    bookmark_key,
    bookmark_sort_key,
    compute_message_hash,
)
from logview.core.highlight import (
    AppHighlightRule,
    DEFAULT_HIGHLIGHT_COLOR,
    validate_rule_pattern,
)
from logview.core.time_offset import MAX_OFFSET_MS, format_offset_short
from logview.services import browse
from logview.services.bookmarks import BookmarkResolver, BookmarkStore
from logview.services.events import Event
from logview.services.find import FindService
from logview.services.highlights import HighlightStore
from logview.services.ingest import DEFAULT_PARSER
from logview.services.session import CONTEXT_CHOICES, ORDERS
from logview.services.settings import (
    DENSITIES,
    DRAWER_MAX_HEIGHT,
    DRAWER_MIN_HEIGHT,
    DRAWER_TABS,
    MAX_RECENT_FILES,
    SIDEBAR_MAX_WIDTH,
    SIDEBAR_MIN_WIDTH,
    SettingsStore,
    remember_path,
)
from logview.services.workspace import (
    MAX_NAME,
    STATUS_CHANGED,
    STATUS_MISSING,
    WorkspaceState,
)
from logview.services.workspaces import NamedWorkspaceStore
from logview.ui import chips, dnd, filter_logic, logic, window_dialog
from logview.ui.bookmark_panel import BookmarkPanel
from logview.ui.bottom_drawer import BottomDrawer
from logview.ui.cell_menu import CellMenu, cell_choices
from logview.ui.chart_panel import ChartPanel
from logview.ui.commands import Command, CommandRegistry
from logview.ui.detail_pane import DetailPane
from logview.ui.export_dialog import ExportDialog
from logview.ui.find_bar import FindBar
from logview.ui.folder_browser import FolderBrowser
from logview.ui.highlight_panel import HighlightPanel
from logview.ui.lenses import PinnedLensesPanel
from logview.ui.log_grid import (
    DEFAULT_DENSITY,
    MAX_JSON_COLUMNS,
    LogGrid,
    sanitize_json_columns,
)
from logview.ui.offset_dialog import OffsetDialog
from logview.ui.palette import CommandPalette
from logview.ui.patterns_panel import PatternsPanel
from logview.ui.saved_panel import SavedFiltersPanel
from logview.ui.sidebar import RAIL_WIDTH, Sidebar
from logview.ui.sql_panel import SqlPanel
from logview.ui.tail_controls import TailControls, TailState
from logview.ui.theme import ThemeController
from logview.ui.toolbar import TopToolbar
from logview.ui.welcome import WelcomeScreen


SHORTCUT_SCRIPT = """
<script>
(function () {
  if (window.__lvStudioShortcuts) return;
  window.__lvStudioShortcuts = true;
  const combos = {
    KeyK: 'Ctrl+K',
    KeyB: 'Ctrl+B',
    KeyJ: 'Ctrl+J',
    KeyG: 'Ctrl+G',
    KeyO: 'Ctrl+O',
    KeyF: 'Ctrl+F',
  };
  document.addEventListener('keydown', (event) => {
    const ctrl = event.ctrlKey || event.metaKey;
    let combo = null;
    if (ctrl && !event.shiftKey && !event.altKey && combos[event.code]) {
      combo = combos[event.code];
    } else if (ctrl && event.shiftKey && !event.altKey && event.code === 'KeyS') {
      combo = 'Ctrl+Shift+S';
    } else if (event.altKey && !ctrl && !event.shiftKey && event.code === 'KeyT') {
      combo = 'Alt+T';
    } else if (event.altKey && !ctrl && !event.shiftKey && event.code === 'KeyL') {
      combo = 'Alt+L';
    } else if (event.altKey && !ctrl && !event.shiftKey && event.code === 'ArrowUp') {
      combo = 'Alt+Up';
    } else if (event.altKey && !ctrl && !event.shiftKey && event.code === 'ArrowDown') {
      combo = 'Alt+Down';
    } else if (event.code === 'F9' && !ctrl && !event.altKey) {
      combo = 'F9';
    } else if (event.code === 'F3' && !ctrl && !event.altKey) {
      combo = event.shiftKey ? 'Shift+F3' : 'F3';
    }
    if (combo) {
      event.preventDefault();
      emitEvent('lv-shortcut', {combo: combo});
    }
  }, true);
})();
</script>
"""

COLUMNS = [
    {"headerName": "Time", "field": "time", "width": 190},
    {
        "headerName": "Level",
        "field": "level",
        "width": logic.LEVEL_COLUMN_WIDTH,
        ":cellStyle": logic.level_style_js(),
    },
    {
        "headerName": "File",
        "field": "file",
        "width": 200,
        # a subtle 4 px colour tag; the value is a validated #rrggbb
        ":cellStyle": logic.file_style_js(),
    },
    {
        "headerName": "Line",
        "field": "line",
        "width": 80,
        "type": "rightAligned",
    },
    {
        "headerName": "Message",
        "field": "message",
        "flex": 1,
        "minWidth": 300,
        # a joined multi-line message shows its first line; the tooltip has all
        ":tooltipValueGetter": logic.TOOLTIP_JS,
    },
]


class MainPage:
    """The screen of one browser tab."""

    def __init__(self, session, hub, initial_paths=None):
        self.session = session
        self.hub = hub
        self.queue = None
        # files/folders typed after the program name; the first page that
        # opens takes them (a second tab starts empty, as before)
        self._initial_paths = list(initial_paths or [])
        self.load_errors = []
        self.load_notices = []  # e.g. "app.log: 3 lines could not be read ..."
        self.status_text = "Ready. Open a log file or a folder."
        self._counting = False
        self._count_dirty = False  # the match count must be read again
        self._cancelling = False  # Cancel was clicked, the loader has not stopped yet
        self._index_shown = None  # percent of the index build shown under the status
        self._cancel_note = ""  # what the loader said when it was stopped
        self._cancel_shown = False
        self.total = None  # None while the count is running
        self.count_failed = False
        self._count_after = 0.0  # throttle while a load streams in
        # the Global Library: recent folders and screen preferences, shared
        # by every tab and kept outside the workspace (Clear all leaves it)
        self.settings = SettingsStore(session.app_dir)
        self.settings_state = None  # read in build(), before the first view
        # Named Workspaces (saved snapshots with their own Log Store)
        self.named_workspaces = NamedWorkspaceStore(session.app_dir)
        self.named_list = []  # [NamedWorkspaceSummary], newest first
        state = getattr(session, "workspace_state", None)
        self.workspace_name = getattr(state, "name", "") or ""
        self.workspace_id = getattr(state, "workspace_id", "") or ""
        self.file_colors = dict(getattr(state, "file_colors", {}) or {})
        self.lenses = [dict(lens) for lens in getattr(state, "lenses", []) or []]
        self.column_state = [
            dict(column) for column in getattr(state, "column_state", []) or []
        ]
        self.lenses_panel = PinnedLensesPanel(self)
        self._lens_after = 0.0  # throttles the live lens match counts
        self.log_grid = LogGrid(session, COLUMNS)
        self.log_grid.page = self  # the detail pane is reached from a row click
        # S5: bookmarks, the merged-view Δt column and promoted JSON columns
        self.show_delta = False
        self.json_columns = self.json_columns_from_state()
        self._columns_guard = False
        self.bookmarks = []  # [Bookmark] of the active Workspace
        self.bookmarks_store = BookmarkStore(session.app_dir)
        self.bookmark_resolver = BookmarkResolver(session)
        self.bookmark_keys = set()  # {(normcase(source), line)} for the grid
        self.bookmark_panel = BookmarkPanel(self)
        self._bookmark_pos = -1
        self._bm_save_task = None
        self._bm_dirty = False
        self.log_grid.bookmark_keys_provider = self.bookmark_key_set
        self.log_grid.star_handler = self.toggle_bookmark_row
        self.log_grid.density = DEFAULT_DENSITY
        self.tail_controls = TailControls(self)
        self.cell_menu = CellMenu(self)
        self.export_dialog = ExportDialog(self)
        self.chart_panel = ChartPanel(self)
        self.detail_pane = DetailPane(self)
        self.offset_dialog = OffsetDialog(self)
        self.selected_row_id = None
        self.sql_panel = None  # built with the inspector drawer
        self.patterns_panel = PatternsPanel(self)
        self.log_grid.context_handler = self.open_cell_menu
        # S4: highlights (Global Library presets + in-memory Workspace rules)
        # and the inline Find overlay.  The grid asks for both per block.
        self.highlight_store = HighlightStore(session.app_dir)
        self.global_highlight_rules = []
        self.highlight_rules = []
        self.highlights_loaded = False
        self.highlight_panel = HighlightPanel(self)
        self.find_spec = None
        self.find_service = FindService(session)
        self.find_bar = FindBar(self)
        self.log_grid.highlight_provider = self.highlight_provider
        # the click-built part of the filter (chips, time range, right click)
        self.level_chips = filter_logic.ChipSet()
        self.file_chips = filter_logic.ChipSet()
        self.extras = []  # ready filter pieces from right-click choices
        self.facet_levels = []  # [(key, name, rows)], most severe first
        self.facet_files = []  # [(key, path, rows)]
        self._apply_seq = 0  # numbers the calls of apply_filter
        self.file_spelling = {}  # file key -> path, for a file picked by right click
        self._facets_dirty = False
        self._facets_busy = False
        self._facets_after = 0.0
        self._range_applied = ("", "")  # From / To text of the last apply
        self._warning = ""  # the From / To warning shown in the note line
        self._cap_note = ""  # why context is not shown (too many rows), or ""
        # saved filters and history (the file is shared by all tabs)
        self.saved_panel = SavedFiltersPanel(self)
        # the active Workspace is auto-saved in the background, one write at a
        # time; rapid clicks only mark it dirty and the loop saves the latest
        self._ws_dirty = False
        self._ws_task = None
        # the open sources checked against the disk when a Workspace resumes
        # (phase #7): "unchanged", "changed" or "missing"
        self.source_statuses = []
        self.missing_sources = []  # [WorkspaceSource] shown in the sidebar
        self._stale_dismissed = False
        # the Studio shell: theme, commands / palette, welcome screen and the
        # two splitters (sidebar / inspector drawer)
        self.theme = None
        self.commands = CommandRegistry()
        self.palette = None
        self.welcome = None
        self.grid_wrapper = None
        self.side_splitter = None
        self.main_splitter = None
        self._welcome_shown = None
        self._sidebar_guard = False
        self._drawer_guard = False
        self._sidebar_save_timer = None  # debounces splitter drag writes
        self._drawer_save_timer = None
        self._register_commands()

    @property
    def saved_active(self):
        return self.saved_panel.saved_active

    @saved_active.setter
    def saved_active(self, value):
        self.saved_panel.saved_active = value

    @property
    def saved_mode(self):
        return self.saved_panel.saved_mode

    @saved_mode.setter
    def saved_mode(self, value):
        self.saved_panel.saved_mode = value

    @property
    def loading(self):
        """True while the loader is busy - for every tab, not only the one
        that started the load (the loader keeps this state itself)."""
        return self.session.ingest.busy

    # ---- building the 4-zone screen -------------------------------------

    def build(self, client):
        self.queue = self.hub.register()
        client.on_delete(self.close)

        if self._initial_paths:
            # a cold start with file arguments: the first tick opens them
            # through open_path(), exactly like a typed path
            self.queue.put(Event("open_paths", paths=tuple(self._initial_paths)))
            self._initial_paths = []

        # Read the Global Library before the first view: settings.json is a
        # small capped local file, so this one read is safe on the page build
        # (every write goes through run.io_bound in the background).  The
        # saved order must be in place before the grid's datasource asks for
        # its first block.
        self.settings_state = self.settings.load()
        self.log_grid.order = self.settings_state.sort_order
        self.log_grid._want_order = self.settings_state.sort_order
        self.show_delta = bool(self.settings_state.show_delta)
        self.json_columns = self.json_columns_from_state()
        self.log_grid.set_columns_config(self.show_delta, self.json_columns)
        self.log_grid.density = (
            self.settings_state.density
            if self.settings_state.density in DENSITIES
            else DEFAULT_DENSITY
        )

        self.theme = ThemeController(self)

        # the shell fills the viewport; NiceGUI's page padding would clip the
        # bottom status bar by 16 px on each side
        ui.add_css(".nicegui-content { padding: 0 !important; }")

        with ui.column().classes("w-full gap-0 p-0").style(
            "height: 100vh; overflow: hidden;"
        ):
            # zone 1: the two-row command bar
            self.toolbar = TopToolbar(self)
            self.toolbar.build()

            self.side_splitter = (
                ui.splitter(
                    value=self.settings_state.sidebar_width,
                    limits=(RAIL_WIDTH, SIDEBAR_MAX_WIDTH),
                    on_change=self.sidebar_resized,
                )
                .props("unit=px")
                .classes("w-full grow")
                .style("min-height: 0;")
            )

            with self.side_splitter.before:
                # zone 2: activity rail + collapsible sidebar panels
                self.sidebar = Sidebar(self)
                self.sidebar.build()
                self.highlight_panel.build(self.sidebar.highlights_panel)
                # S5: the Bookmarks rail view (the placeholder goes)
                self.sidebar.bookmarks_panel.clear()
                self.sidebar.bookmarks_panel.mark("bookmarks-panel")
                self.bookmark_panel.build(self.sidebar.bookmarks_panel)

            with self.side_splitter.after:
                with ui.column().classes("w-full h-full gap-0").style(
                    "min-width: 0; min-height: 0;"
                ):
                    # the non-blocking banner for files changed while closed
                    self.build_stale_banner()

                    self.main_splitter = (
                        ui.splitter(
                            horizontal=True,
                            reverse=True,
                            value=0,
                            limits=(0, DRAWER_MAX_HEIGHT),
                            on_change=self.drawer_resized,
                        )
                        .props("unit=px")
                        .classes("w-full grow")
                        .style("min-height: 0;")
                    )

                    with self.main_splitter.before:
                        with ui.column().classes(
                            "w-full h-full gap-0 relative"
                        ).style("min-height: 0;"):
                            # zone 3: the grid is never deleted or re-created.
                            # The empty-state Welcome Screen is an opaque
                            # overlay on top of it, shown and hidden with
                            # set_visibility; marker="grid" always stays in
                            # the element tree and keeps its state.
                            self.grid_wrapper = (
                                ui.column()
                                .classes("w-full h-full gap-0 relative")
                                .style("min-height: 0;")
                            )

                            with self.grid_wrapper:
                                self.log_grid.build()
                                self.log_grid.element.on(
                                    "cellClicked", self._on_grid_cell_clicked
                                )
                                self.log_grid.element.style(
                                    replace=(
                                        "flex: 1 1 0; min-height: 0; "
                                        "width: 100%; height: 100%;"
                                    )
                                )
                                self.tail_controls.build_pill(self.grid_wrapper)
                                self.tail_controls.install_scroll_hook()
                                self.find_bar.build(self.grid_wrapper)

                            self.welcome = WelcomeScreen(self)
                            self.welcome.build()
                            self.welcome.container.classes(
                                "absolute inset-0 z-10"
                            )

                    with self.main_splitter.after:
                        # zone 4: resizable inspector drawer (hidden at start)
                        self.bottom_drawer = BottomDrawer(self)
                        self.bottom_drawer.build()
                        self.chart_panel.build(
                            self.bottom_drawer.panel("chart")
                        )
                        # the Smart Detail Inspector fills its tab
                        self.bottom_drawer.panel("detail").clear()
                        self.detail_pane.build(
                            self.bottom_drawer.panel("detail")
                        )
                        # the SQL console fills its tab (the placeholder goes)
                        self.sql_panel = SqlPanel(self)
                        self.bottom_drawer.panel("sql").clear()

                        with self.bottom_drawer.panel("sql"):
                            self.sql_panel.build()

                        self.patterns_panel.build(
                            self.bottom_drawer.panel("patterns")
                        )

            self.build_status_bar()

        # the page logic below uses these names; the widgets live in the modules
        self.path_input = self.toolbar.path_input
        self.parser_select = self.toolbar.parser_select
        self.cancel_button = self.toolbar.cancel_button
        self.filter_input = self.toolbar.filter_input
        self.history_menu = self.toolbar.history_menu
        self.level_row = self.toolbar.level_row
        self.extras_row = self.toolbar.extras_row
        self.active_line = self.toolbar.active_line
        self.from_input = self.toolbar.from_input
        self.to_input = self.toolbar.to_input
        self.context_select = self.toolbar.context_select
        self.order_toggle = self.toolbar.order_toggle
        self.jump_input = self.toolbar.jump_input
        self.file_row = self.sidebar.file_row
        self.missing_row = self.sidebar.missing_row
        self.saved_row = self.sidebar.saved_row
        self.saved_panel.bind(self.saved_row, self.history_menu)

        # the shell's own pieces: palette, keyboard router, saved layout
        self.palette = CommandPalette(self.commands)
        self.build_keyboard()
        self.theme.set_mode(self.settings_state.theme)
        self.toolbar.sync_time_badge()
        self.tail_controls.sync()
        self.apply_sidebar_visibility()
        self.apply_drawer_visibility()
        self.update_welcome(force=True)
        self.welcome.render()

        if self.order_toggle.value != self.settings_state.sort_order:
            # the grid already has the saved order: the toggle's change
            # handler sees the same order and stops (nothing is re-applied)
            self.order_toggle.set_value(self.settings_state.sort_order)

        if self.settings_state.notice:
            ui.notify(
                self.settings_state.notice,
                type="warning",
                multi_line=True,
                close_button=True,
                timeout=0,
            )

        self.restore_workspace_state()
        self.update_rows_label()
        self.sync_cancel_button()
        self.render_chips()
        self.render_saved()
        self.render_history()
        self._facets_dirty = True  # chips for whatever is already loaded
        # read filters.json and show the resumed Workspace (off the page build)
        ui.timer(0.05, self.resume_workspace, once=True)
        # the Saved Workspaces cards / menu (a small local index file)
        ui.timer(0.05, self.reload_named_workspaces, once=True)
        # Global highlight presets are a small file too; read them once.
        ui.timer(0.05, self.load_highlights, once=True)
        # S5: the active Workspace's bookmarks (a small file, off the build)
        ui.timer(0.05, self.load_bookmarks, once=True)

        if self.loading:  # a second tab opened while a load is running
            progress = self.session.ingest.progress()
            self.set_status(logic.progress_text(
                progress.current, progress.files_done, progress.files_total, progress.rows
            ))

        ui.timer(0.2, self.tick)
        # the grid wrapper is mounted after the first paint; sync its theme
        # class once more so the initial load matches the saved mode
        ui.timer(0.3, self.theme.apply_grid_theme, once=True)
        self._count_dirty = True  # count whatever is already loaded (second tab)

    # ---- the Studio command registry / palette / keyboard ------------------

    def _register_commands(self):
        """Register every shell action once; the palette and the keyboard
        router share this list."""
        add = self.commands.register
        add(Command("file.open_files", "Open Files...", "File",
                    self.open_files_clicked, "Ctrl+O",
                    ("open", "load", "files")))
        add(Command("file.open_folder", "Open Folder...", "File",
                    self.open_folder_clicked, "",
                    ("open", "load", "folder", "directory")))
        add(Command("file.browse", "Browse Files & Folders...", "File",
                    self.browse_clicked, "",
                    ("browse", "picker", "open")))
        add(Command("workspace.new", "New Workspace", "Workspace",
                    self.clear_all, "",
                    ("clear", "reset", "new")))
        add(Command("workspace.save_as", "Save Workspace As...", "Workspace",
                    self.save_workspace_as, "",
                    ("save", "workspace", "named", "snapshot")))
        add(Command("filter.pin_lens", "Pin Current Filter as Lens", "Filter",
                    self.pin_current_lens, "",
                    ("pin", "lens", "saved", "filter")))
        add(Command("workspace.reload_changed", "Reload Changed Files",
                    "Workspace", self.reload_changed_clicked, "",
                    ("reload", "refresh", "changed", "disk")))
        add(Command("filter.focus", "Focus Filter Box", "Filter",
                    self.focus_filter, "/",
                    ("search", "filter", "type")))
        add(Command("filter.clear", "Clear All Filters", "Filter",
                    self.clear_filters, "",
                    ("clear", "reset", "filter")))
        add(Command("filter.save", "Save Current Filter...", "Filter",
                    self.save_clicked, "",
                    ("save", "bookmark", "filter")))
        add(Command("find.open", "Find in Logs...", "Find",
                    self.find_bar.open, "Ctrl+F",
                    ("find", "search", "inline", "highlight")))
        add(Command("find.next", "Find Next Match", "Find",
                    self.find_bar.next_clicked, "F3",
                    ("find", "next", "forward", "search")))
        add(Command("find.prev", "Find Previous Match", "Find",
                    self.find_bar.prev_clicked, "Shift+F3",
                    ("find", "previous", "back", "search")))
        add(Command("view.toggle_sidebar", "Toggle Sidebar", "View",
                    self.toggle_sidebar, "Ctrl+B",
                    ("sidebar", "rail", "panel")))
        add(Command("view.toggle_drawer", "Toggle Inspector Drawer", "View",
                    self.toggle_drawer, "Ctrl+J",
                    ("inspector", "drawer", "bottom", "panel")))
        add(Command("view.tab_detail", "Show Detail Tab", "View",
                    lambda: self.show_drawer_tab("detail"), "",
                    ("detail", "inspector", "tab")))
        add(Command("view.tab_chart", "Show Timeline Tab", "View",
                    lambda: self.show_drawer_tab("chart"), "Ctrl+G",
                    ("timeline", "chart", "graph", "tab")))
        add(Command("view.tab_patterns", "Show Patterns Tab", "View",
                    lambda: self.show_drawer_tab("patterns"), "",
                    ("patterns", "noise", "tab")))
        add(Command("view.tab_sql", "Show SQL Console Tab", "View",
                    lambda: self.show_drawer_tab("sql"), "",
                    ("sql", "query", "console", "tab")))
        add(Command("view.toggle_order", "Toggle Sort Order (Newest / Oldest)",
                    "View", self.toggle_sort_order, "",
                    ("order", "sort", "newest", "oldest")))
        add(Command("view.palette", "Command Palette", "View",
                    self.toggle_palette, "Ctrl+K",
                    ("commands", "search", "palette", "go to")))
        add(Command("nav.top", "Jump to Top", "Navigate",
                    self.log_grid.go_top, "Home",
                    ("top", "first", "scroll")))
        add(Command("nav.bottom", "Jump to Bottom", "Navigate",
                    self.log_grid.go_bottom, "End",
                    ("bottom", "last", "scroll")))
        add(Command("export.open", "Export Visible Rows...", "Export",
                    self.export_clicked, "Ctrl+Shift+S",
                    ("export", "save", "csv", "json")))
        add(Command("theme.cycle", "Cycle Theme (System / Light / Dark)",
                    "Theme", self.cycle_theme, "Alt+T",
                    ("theme", "dark", "light", "system", "colour")))
        add(Command("time.offset", "Set Per-File Clock Offset...", "Time",
                    self.open_offset_dialog, "",
                    ("clock", "offset", "skew", "time", "align", "timezone")))
        add(Command("bookmark.toggle", "Bookmark Selected Row", "Bookmarks",
                    self.toggle_bookmark_selected, "B",
                    ("bookmark", "star", "pin", "row")))
        add(Command("bookmark.next", "Next Bookmark", "Bookmarks",
                    self.next_bookmark, "Alt+Down",
                    ("bookmark", "next", "jump")))
        add(Command("bookmark.prev", "Previous Bookmark", "Bookmarks",
                    self.prev_bookmark, "Alt+Up",
                    ("bookmark", "previous", "back", "jump")))
        add(Command("view.toggle_delta", "Show/Hide Elapsed Time (Δt) Column",
                    "View", self.toggle_delta_column, "",
                    ("delta", "elapsed", "time", "column", "gap", "toggle")))
        add(Command("view.density_compact", "Density: Compact", "View",
                    lambda: self.set_density("compact"), "",
                    ("density", "compact", "rows", "height")))
        add(Command("view.density_normal", "Density: Normal", "View",
                    lambda: self.set_density("normal"), "",
                    ("density", "normal", "rows", "height")))
        add(Command("view.density_preview", "Density: Wrap Preview", "View",
                    lambda: self.set_density("preview"), "",
                    ("density", "preview", "wrap", "rows", "height")))
        self.tail_controls.register_commands(self.commands)

    def build_status_bar(self):
        """The slim bottom strip: status, count, rows, jump and drawer tabs."""
        with ui.row().classes(
            "w-full items-center no-wrap gap-2 px-2 py-0 lv-bar lv-border border-t"
        ).style("min-height: 28px;").mark("status-bar") as status_row:
            self.status = (
                ui.label(self.status_text)
                .classes("text-xs whitespace-pre-line")
                .mark("status")
            )
            self.count = ui.label("").classes("text-xs lv-muted").mark("count")
            self.offset_indicator = (
                ui.label("").classes("text-xs").mark("offset-indicator")
            )
            self.offset_indicator.set_visibility(False)
            self.tail_controls.build_status(status_row)

            ui.space()

            self.rows_label = (
                ui.label("").classes("text-xs").mark("rows-label")
            )
            ui.button(
                "Top", icon="vertical_align_top", on_click=self.log_grid.go_top
            ).props("flat dense no-caps size=sm").mark("go-top").tooltip(
                "Jump to the first row (Home)"
            )
            ui.button(
                "Bottom",
                icon="vertical_align_bottom",
                on_click=self.log_grid.go_bottom,
            ).props("flat dense no-caps size=sm").mark("go-bottom").tooltip(
                "Jump to the last row (End)"
            )

            for name, label in (
                ("detail", "Detail"),
                ("chart", "Timeline"),
                ("patterns", "Patterns"),
                ("sql", "SQL"),
            ):
                ui.button(
                    label, on_click=lambda value=name: self.show_drawer_tab(value)
                ).props("flat dense no-caps size=sm").mark(
                    f"status-tab-{name}"
                ).tooltip(f"Show the {label} inspector tab")

            self.drawer_button = (
                ui.button(
                    "Inspector", icon="expand_less", on_click=self.toggle_drawer
                )
                .props("flat dense no-caps size=sm")
                .mark("bottom-drawer-toggle")
                .tooltip("Show or hide the inspector (Ctrl+J)")
            )

    def build_keyboard(self):
        """Global keys: the NiceGUI keyboard element plus a small browser
        bridge that can ``preventDefault`` the browser's own Ctrl shortcuts
        (Ctrl+K would otherwise jump to the address bar)."""
        ui.keyboard(
            on_key=self.handle_key,
            ignore=["input", "textarea", "select"],
        )
        ui.add_body_html(SHORTCUT_SCRIPT)
        ui.on("lv-shortcut", self.on_shortcut_event)
        ui.on("lv-user-scroll", self.tail_controls.on_user_scroll)

    def handle_key(self, event):
        """Keys that are safe without browser meddling: /, Home and End."""
        if not event.action.keydown or event.action.repeat:
            return

        if self.palette is not None and self.palette.is_open:
            if event.key.name == "Escape":
                self.palette.close()
            return

        if (
            self.find_bar is not None
            and self.find_bar.is_open
            and event.key.name == "Escape"
        ):
            self.find_bar.close()
            return

        if event.modifiers.ctrl or event.modifiers.meta or event.modifiers.alt:
            return  # the browser bridge handles these and prevents defaults

        if event.key.name == "/":
            self.run_shortcut("/")
        elif event.key.name in ("b", "B"):
            self.run_shortcut("B")
        elif event.key.name == "F9":
            self.run_shortcut("F9")
        elif event.key.name == "Home":
            self.run_shortcut("Home")
        elif event.key.name == "End":
            self.run_shortcut("End")

    def on_shortcut_event(self, event):
        """A keydown from the browser bridge (Ctrl+K, Ctrl+B, ...)."""
        args = event.args if isinstance(event.args, dict) else {}
        combo = args.get("combo")

        if isinstance(combo, str):
            self.run_shortcut(combo)

    def run_shortcut(self, shortcut):
        """Run the command registered for a shortcut.  Returns True if one ran."""
        aliases = {"F9": "B"}
        command = self.commands.by_shortcut(aliases.get(shortcut, shortcut))

        if command is None:
            return False

        if command.enabled is not None and not command.enabled():
            return False

        result = command.action()

        if inspect.isawaitable(result):
            background_tasks.create(result, name=f"command {command.id}")

        return True

    # ---- theme / palette ----------------------------------------------------

    def cycle_theme(self, _event=None):
        self.theme.cycle(persist=True)

    def toggle_palette(self, _event=None):
        if self.palette is not None:
            self.palette.toggle()

    def open_palette(self, _event=None):
        if self.palette is not None:
            self.palette.open()

    def close_palette(self, _event=None):
        if self.palette is not None:
            self.palette.close()

    def focus_filter(self, _event=None):
        self.filter_input.run_method("focus")

    def toggle_sort_order(self, _event=None):
        order = "asc" if self.order_toggle.value == "desc" else "desc"

        if order != self.order_toggle.value:
            # the toggle's own on_change handler applies it (the same path a
            # click takes, including the rollback when the filter is invalid)
            self.order_toggle.set_value(order)

    # ---- highlights (S4): Workspace rules + Global Library presets ----------

    def highlight_provider(self):
        """What the grid asks for per block: ``(rules, find_spec)``."""
        return self.active_highlight_rules(), self.find_spec

    def active_highlight_rules(self):
        """Enabled Global presets first, then the Workspace's own rules."""
        global_rules = [
            rule for rule in self.global_highlight_rules if rule.enabled
        ]
        workspace_rules = [rule for rule in self.highlight_rules if rule.enabled]

        return global_rules + workspace_rules

    def refresh_highlights(self):
        """Re-read the cached blocks in place (scroll position stays)."""
        self.log_grid.refresh_highlights()

    async def load_highlights(self):
        """Read the Global Library once, then redraw the panel and the grid."""
        try:
            state = await run.io_bound(self.highlight_store.load)
        except Exception:
            state = None

        if state is not None:
            self.global_highlight_rules = list(state.rules)

            if state.notice:
                ui.notify(
                    state.notice,
                    type="warning",
                    multi_line=True,
                    close_button=True,
                    timeout=0,
                )

        self.highlights_loaded = True
        self.highlight_panel.render()
        self.refresh_highlights()

    def add_workspace_highlight(
        self,
        pattern,
        mode="text",
        scope="span",
        color=DEFAULT_HIGHLIGHT_COLOR,
        case_sensitive=False,
    ):
        """Add an in-memory Workspace rule; returns it or raises ``ValueError``."""
        pattern = pattern if isinstance(pattern, str) else ("" if pattern is None else str(pattern))
        pattern = pattern.strip()
        problem = validate_rule_pattern(pattern, mode)

        if problem:
            raise ValueError(problem)

        rule = AppHighlightRule(
            id=uuid.uuid4().hex,
            pattern=pattern,
            mode=mode,
            color=color,
            scope=scope,
            case_sensitive=case_sensitive,
            enabled=True,
            is_global=False,
        )
        self.highlight_rules.append(rule)
        self.refresh_highlights()
        return rule

    async def promote_highlight(self, rule_id):
        """Copy one Workspace rule into the Global Library and drop it here."""
        rule = next(
            (item for item in self.highlight_rules if item.id == rule_id), None
        )

        if rule is None:
            return

        promoted = replace(rule, id=uuid.uuid4().hex, is_global=True)

        try:
            state = await run.io_bound(self.highlight_store.add, promoted)
        except Exception as exc:
            self.set_note(f"The highlight could not be saved: {exc}", error=True)
            return

        if any(item.id == promoted.id for item in state.rules):
            self.highlight_rules = [
                item for item in self.highlight_rules if item.id != rule_id
            ]

        self.global_highlight_rules = list(state.rules)
        self.highlight_panel.render()
        self.refresh_highlights()

        if state.notice:
            ui.notify(
                state.notice,
                type="warning",
                multi_line=True,
                close_button=True,
                timeout=0,
            )

    async def delete_highlight(self, rule_id, is_global=False):
        """Remove a Workspace rule or a Global Library preset."""
        if is_global:
            try:
                state = await run.io_bound(
                    self.highlight_store.remove, rule_id
                )
            except Exception as exc:
                self.set_note(f"The highlight could not be removed: {exc}", error=True)
                return

            self.global_highlight_rules = list(state.rules)

            if state.notice:
                ui.notify(
                    state.notice,
                    type="warning",
                    multi_line=True,
                    close_button=True,
                    timeout=0,
                )
        else:
            self.highlight_rules = [
                item for item in self.highlight_rules if item.id != rule_id
            ]

        self.highlight_panel.render()
        self.refresh_highlights()

    async def toggle_highlight_rule(self, rule_id, enabled, is_global=False):
        """Switch one Workspace rule or Global preset on or off."""
        enabled = bool(enabled)

        if is_global:
            try:
                state = await run.io_bound(
                    self.highlight_store.toggle, rule_id, enabled
                )
            except Exception as exc:
                self.set_note(f"The highlight could not be changed: {exc}", error=True)
                return

            self.global_highlight_rules = list(state.rules)

            if state.notice:
                ui.notify(
                    state.notice,
                    type="warning",
                    multi_line=True,
                    close_button=True,
                    timeout=0,
                )
        else:
            self.highlight_rules = [
                replace(item, enabled=enabled) if item.id == rule_id else item
                for item in self.highlight_rules
            ]

        self.highlight_panel.render()
        self.refresh_highlights()

    # ---- bookmarks (S5) -----------------------------------------------------

    def bookmark_key_set(self):
        """The set the grid uses for its O(1) star lookup (no SQL)."""
        return self.bookmark_keys

    def _rebuild_bookmark_keys(self):
        self.bookmark_keys = {
            bookmark_key(bookmark.source, bookmark.line)
            for bookmark in self.bookmarks
            if bookmark.line is not None
        }

    def sorted_bookmarks(self):
        """The bookmarks in chronological order (panel, exports, next/prev)."""
        return sorted(self.bookmarks, key=bookmark_sort_key)

    def remember_bookmark_position(self, bookmark):
        for index, item in enumerate(self.sorted_bookmarks()):
            if item.id == bookmark.id:
                self._bookmark_pos = index
                return

    async def load_bookmarks(self):
        """Read the active Workspace's bookmarks, off the event loop."""
        workspace_id = self.workspace_id

        try:
            bookmarks = await run.io_bound(self.bookmarks_store.load, workspace_id)
        except Exception:
            bookmarks = []

        if workspace_id != self.workspace_id:
            return  # the user switched Workspaces while the file was read

        self.bookmarks = list(bookmarks or [])
        self._rebuild_bookmark_keys()
        self._bookmark_pos = -1
        self.bookmark_panel.render()

        if self.bookmarks_store.last_notice:
            ui.notify(
                self.bookmarks_store.last_notice,
                type="warning",
                multi_line=True,
                close_button=True,
                timeout=0,
            )

        # stars may already be cached in the grid: re-read the blocks in place
        self.log_grid.refresh()

    async def save_bookmarks_now(self):
        """Write the current list at once (a star, a delete, a jump)."""
        try:
            saved = await run.io_bound(
                self.bookmarks_store.save, list(self.bookmarks), self.workspace_id
            )
            if isinstance(saved, list):
                self.bookmarks = saved
        except Exception:
            pass

        self._rebuild_bookmark_keys()

        if self.bookmarks_store.last_notice:
            self.set_note(self.bookmarks_store.last_notice, error=True)

        return self.bookmarks

    def schedule_bookmark_save(self):
        """Notes save in the background; rapid typing shares one write."""
        self._bm_dirty = True

        if self._bm_save_task is None or self._bm_save_task.done():
            self._bm_save_task = background_tasks.create(
                self._save_bookmarks_loop(), name="save bookmarks"
            )

    async def _save_bookmarks_loop(self):
        while self._bm_dirty:
            self._bm_dirty = False
            await self.save_bookmarks_now()

    async def flush_bookmark_save(self):
        """Finish a pending note save before the Workspace is switched."""
        self._bm_dirty = True
        task = self._bm_save_task

        if task is not None and not task.done():
            try:
                await task
            except Exception:
                pass
        else:
            await self.save_bookmarks_now()

    def _bookmark_row_data(self, row_id):
        """One row with its line number and extra JSON (records mode)."""
        row = self.session.row_by_id(row_id)

        if row is None:
            return None

        try:
            result = self.session.search(f"id={row_id}", offset=0, limit=1)

            if getattr(result, "ok", False) and result.rows:
                full = result.rows[0]

                for key in ("line", "extra", "source", "time", "message"):
                    if key in full:
                        row[key] = full[key]
        except Exception:
            pass

        row["id"] = row_id
        return row

    async def toggle_bookmark_row(self, row_id):
        """Add or remove the bookmark of one row (star cell, B, detail button)."""
        try:
            row_id = int(row_id)
        except (TypeError, ValueError, OverflowError):
            return

        row = await run.io_bound(self._bookmark_row_data, row_id)

        if not row:
            self.set_note(
                f"Log entry {row_id:,} is not in the loaded rows any more.",
                error=True,
            )
            return

        source = row.get("source")
        message = row.get("message") or ""
        message_hash = compute_message_hash(message)
        line = row.get("line")
        line = line if isinstance(line, int) and not isinstance(line, bool) else None
        existing = None

        if isinstance(source, str) and source:
            if line is not None:
                key = bookmark_key(source, line)

                for bookmark in self.bookmarks:
                    if bookmark.line is not None and bookmark_key(
                        bookmark.source, bookmark.line
                    ) == key:
                        existing = bookmark
                        break
            else:
                for bookmark in self.bookmarks:
                    if (
                        bookmark.line is None
                        and bookmark.source == source
                        and bookmark.message_hash == message_hash
                    ):
                        existing = bookmark
                        break

        if existing is not None:
            self.bookmarks = [
                bookmark
                for bookmark in self.bookmarks
                if bookmark.id != existing.id
            ]
            message_text = f"Bookmark removed from log entry {row_id:,}."
        else:
            snippet = message.replace("\r", " ").replace("\n", " ").strip()[:120]
            bookmark = Bookmark(
                id=uuid.uuid4().hex[:12],
                source=source or row.get("file") or "",
                line=line,
                timestamp_hint=row.get("time"),
                message_hash=message_hash,
                snippet=snippet,
                note="",
                created_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
            )
            self.bookmarks.append(bookmark)
            message_text = (
                f"Bookmarked log entry {row_id:,}."
                if line is not None
                else f"Bookmarked log entry {row_id:,} (matched by its message)."
            )

        await self.save_bookmarks_now()
        self.bookmark_panel.render()
        self.log_grid.refresh()
        self.set_note(message_text)

    async def toggle_bookmark_selected(self, _event=None):
        """The B / F9 command: bookmark the row selected in the grid."""
        if self.selected_row_id is None:
            self.set_note(
                "Select a grid row first, then press B to bookmark it.",
                error=True,
            )
            return

        await self.toggle_bookmark_row(self.selected_row_id)

    def next_bookmark(self, _event=None):
        background_tasks.create(self._step_bookmark(1), name="next bookmark")

    def prev_bookmark(self, _event=None):
        background_tasks.create(self._step_bookmark(-1), name="previous bookmark")

    async def _step_bookmark(self, step):
        bookmarks = self.sorted_bookmarks()

        if not bookmarks:
            self.set_note("There are no bookmarks yet. Select a row and press B.")
            return

        if self._bookmark_pos < 0:
            self._bookmark_pos = 0 if step > 0 else len(bookmarks) - 1
        else:
            self._bookmark_pos = (self._bookmark_pos + step) % len(bookmarks)

        await self.bookmark_panel.jump(bookmarks[self._bookmark_pos])

    def update_bookmark_note(self, bookmark_id, note):
        """Inline note edit; saved in the background."""
        text = note if isinstance(note, str) else ("" if note is None else str(note))
        text = text[:2000]

        for bookmark in self.bookmarks:
            if bookmark.id == bookmark_id:
                if bookmark.note == text:
                    return

                bookmark.note = text
                self.schedule_bookmark_save()
                return

    async def delete_bookmark(self, bookmark_id):
        before = len(self.bookmarks)
        self.bookmarks = [
            bookmark for bookmark in self.bookmarks if bookmark.id != bookmark_id
        ]

        if len(self.bookmarks) == before:
            return

        await self.save_bookmarks_now()
        self.bookmark_panel.render()
        self.log_grid.refresh()
        self.set_note("Bookmark deleted.")

    # ---- columns: Δt, density and promoted JSON fields (S5) ----------------

    def json_columns_from_state(self):
        """Promoted JSON fields kept in the Workspace's ``column_state``."""
        columns = []

        for entry in self.column_state:
            if not isinstance(entry, dict):
                continue

            col_id = entry.get("colId")

            if isinstance(col_id, str) and col_id.startswith("json_"):
                key = col_id[5:]

                if key and key not in columns:
                    columns.append(key)

        return sanitize_json_columns(columns)

    def _sync_column_state(self):
        """Keep the pinned JSON fields in the existing ``column_state`` shape,
        so the Workspace saves them without touching ``workspace.py``."""
        kept = [
            dict(column)
            for column in self.column_state
            if not (
                isinstance(column, dict)
                and str(column.get("colId", "")).startswith("json_")
            )
        ]
        kept.extend(
            {
                "colId": f"json_{key}",
                "width": 160,
                "hide": False,
                "pinned": "",
            }
            for key in self.json_columns
        )
        self.column_state = kept

    def render_columns_menu(self):
        toolbar = getattr(self, "toolbar", None)

        if toolbar is not None:
            toolbar.render_columns()

    def toggle_json_column(self, key):
        """Pin / unpin one ``logs.extra`` field as a grid column."""
        cleaned = sanitize_json_columns([key])

        if not cleaned:
            self.set_note(
                "That JSON field name cannot be a grid column (use letters, "
                "digits, _ @ or -, without dots).",
                error=True,
            )
            return

        key = cleaned[0]

        if key in self.json_columns:
            self.json_columns.remove(key)
            note = f"Unpinned the {key} column."
        elif len(self.json_columns) >= MAX_JSON_COLUMNS:
            self.set_note(
                f"At most {MAX_JSON_COLUMNS} JSON columns can be pinned. "
                "Unpin one first.",
                error=True,
            )
            return
        else:
            self.json_columns.append(key)
            note = f"Pinned the {key} column."

        self._sync_column_state()
        self.log_grid.set_columns_config(self.show_delta, self.json_columns)
        self.render_columns_menu()
        self.schedule_workspace_save()
        self.set_note(note)

    def reset_json_columns(self, _event=None):
        """Unpin every promoted JSON column (Δt stays as it is)."""
        if not self.json_columns:
            self.set_note("There are no pinned JSON columns to reset.")
            return

        self.json_columns = []
        self._sync_column_state()
        self.log_grid.set_columns_config(self.show_delta, self.json_columns)
        self.render_columns_menu()
        self.schedule_workspace_save()
        self.set_note("All pinned JSON columns were removed.")

    def toggle_delta_column(self, _event=None):
        self.set_show_delta(not self.show_delta)

    def delta_switch_changed(self, event):
        if self._columns_guard:
            return

        self.set_show_delta(bool(getattr(event, "value", False)))

    def set_show_delta(self, enabled):
        """Show or hide the merged-view Δt column (a Global Library setting)."""
        enabled = bool(enabled)

        if enabled == self.show_delta:
            self.render_columns_menu()
            return

        self.show_delta = enabled
        self.settings_state.show_delta = enabled
        self.log_grid.set_columns_config(self.show_delta, self.json_columns)

        if getattr(self, "toolbar", None) is not None:
            self.toolbar.sync_columns()

        background_tasks.create(
            run.io_bound(self.settings.set_show_delta, enabled),
            name="save show delta setting",
        )
        self.set_note(
            "Elapsed time (Δt) column shown."
            if enabled
            else "Elapsed time (Δt) column hidden."
        )

    def density_changed(self, event):
        if self._columns_guard:
            return

        self.set_density(getattr(event, "value", DEFAULT_DENSITY))

    def set_density(self, mode):
        """Switch between the fixed Compact / Normal / Wrap Preview presets."""
        if mode not in DENSITIES:
            return

        self.settings_state.density = mode
        self.log_grid.set_density(mode)

        if getattr(self, "grid_wrapper", None) is not None:
            if mode == "preview":
                self.grid_wrapper.classes(add="lv-grid-preview")
            else:
                self.grid_wrapper.classes(remove="lv-grid-preview")

        if getattr(self, "toolbar", None) is not None:
            self.toolbar.sync_columns()

        background_tasks.create(
            run.io_bound(self.settings.set_density, mode),
            name="save density setting",
        )
        labels = {
            "compact": "Compact (24 px)",
            "normal": "Normal (30 px)",
            "preview": "Wrap Preview (62 px, three lines)",
        }
        self.set_note(f"Density: {labels.get(mode, mode)}.")

    # ---- the empty-state welcome screen ------------------------------------

    def is_empty_workspace(self):
        """No open sources, no counted rows and no load running."""
        return (
            not self.loading
            and not self.session.ingest.sources
            and not (self.total or 0)
        )

    def update_welcome(self, force=False):
        """Show the welcome screen exactly while the workspace is empty."""
        if self.welcome is None or self.grid_wrapper is None:
            return

        show = self.is_empty_workspace()

        if not force and show == self._welcome_shown:
            return

        self._welcome_shown = show
        self.welcome.set_visible(show)
        # the grid stays mounted and visible underneath the opaque overlay
        self.grid_wrapper.set_visibility(True)

    # ---- sidebar / drawer layout helpers -----------------------------------

    def apply_sidebar_visibility(self):
        """Show the saved panel state; the rail and splitter follow it."""
        if self.sidebar is None or self.side_splitter is None:
            return

        self.sidebar.set_visible(self.settings_state.sidebar_visible)
        self._sidebar_guard = True

        try:
            self.side_splitter.set_value(
                self.settings_state.sidebar_width
                if self.sidebar.visible
                else RAIL_WIDTH
            )
        finally:
            self._sidebar_guard = False

    def after_sidebar_change(self):
        """The rail or the top-bar toggle changed the panel state."""
        self.settings_state.sidebar_visible = self.sidebar.visible
        self.apply_sidebar_visibility()
        background_tasks.create(
            run.io_bound(self.settings.set_sidebar_visible, self.sidebar.visible),
            name="save sidebar setting",
        )

    def sidebar_resized(self, event):
        """The splitter was released: remember the width in pixels."""
        if (
            self._sidebar_guard
            or self.sidebar is None
            or not self.sidebar.visible
            or not isinstance(event.value, (int, float))
        ):
            return

        width = int(event.value)

        if width < SIDEBAR_MIN_WIDTH:
            return

        width = min(width, SIDEBAR_MAX_WIDTH)
        self.settings_state.sidebar_width = width

        # A drag fires many change events; replace the pending write so the
        # file is written once, after the drag has settled.
        if self._sidebar_save_timer is not None:
            self._sidebar_save_timer.cancel()

        self._sidebar_save_timer = ui.timer(
            0.25, self._save_sidebar_width, once=True
        )

    def _save_sidebar_width(self):
        self._sidebar_save_timer = None
        background_tasks.create(
            run.io_bound(
                self.settings.set_sidebar_width,
                self.settings_state.sidebar_width,
            ),
            name="save sidebar width",
        )

    def apply_drawer_visibility(self):
        """Show / hide the drawer and give its height to the grid."""
        if self.bottom_drawer is None or self.main_splitter is None:
            return

        self.bottom_drawer.set_visible(self.bottom_drawer.visible)
        self._drawer_guard = True

        try:
            self.main_splitter.set_value(
                self.settings_state.drawer_height
                if self.bottom_drawer.visible
                else 0
            )
        finally:
            self._drawer_guard = False

        self.sync_drawer_button()
        self.chart_panel.schedule_refresh()
        self.patterns_panel.schedule_refresh()

    def drawer_resized(self, event):
        """The drawer splitter was released: remember the height."""
        if (
            self._drawer_guard
            or self.bottom_drawer is None
            or not self.bottom_drawer.visible
            or not isinstance(event.value, (int, float))
        ):
            return

        height = int(event.value)

        if height < DRAWER_MIN_HEIGHT:
            return

        height = min(height, DRAWER_MAX_HEIGHT)
        self.settings_state.drawer_height = height

        if self._drawer_save_timer is not None:
            self._drawer_save_timer.cancel()

        self._drawer_save_timer = ui.timer(
            0.25, self._save_drawer_height, once=True
        )

    def _save_drawer_height(self):
        self._drawer_save_timer = None
        background_tasks.create(
            run.io_bound(
                self.settings.set_drawer_height,
                self.settings_state.drawer_height,
            ),
            name="save drawer height",
        )

    def show_drawer_tab(self, name):
        """Open the drawer (if needed) and select one of its four tabs."""
        if name not in DRAWER_TABS:
            return

        self.bottom_drawer.show_tab(name)

        if not self.bottom_drawer.visible:
            self.bottom_drawer.set_visible(True)
            self.apply_drawer_visibility()

        self.sync_drawer_button()

    def drawer_tab_changed(self, name):
        """The drawer tab changed: remember it in the Global Library."""
        if name not in DRAWER_TABS or self.settings_state.drawer_tab == name:
            return

        self.settings_state.drawer_tab = name
        background_tasks.create(
            run.io_bound(self.settings.set_drawer_tab, name),
            name="save drawer tab",
        )

        if name == "chart":
            self.chart_panel.schedule_refresh()

        if name == "patterns":
            self.patterns_panel.schedule_refresh()

    def sync_drawer_button(self):
        if self.drawer_button is not None and not self.drawer_button.is_deleted:
            self.drawer_button.set_text(
                "Hide Inspector" if self.bottom_drawer.visible else "Inspector"
            )

    def build_stale_banner(self):
        """The banner above the grid for files changed while the app was
        closed (phase #7).  Built once and hidden; shown when the disk check
        finds changes, so resumed rows are never held back by it."""
        self.stale_banner = (
            ui.column()
            .classes("w-full gap-0 px-2 py-1 border-b lv-banner-warn")
            .mark("stale-banner")
        )

        with self.stale_banner:
            with ui.row().classes("w-full items-center no-wrap gap-2"):
                self.stale_label = (
                    ui.label("").classes("text-sm grow").mark("stale-text")
                )
                (
                    ui.button(
                        "Reload changed files",
                        icon="refresh",
                        on_click=self.reload_changed_clicked,
                    )
                    .props("dense no-caps")
                    .mark("reload-changed")
                    .tooltip("Read the changed files again and replace their rows")
                )
                (
                    ui.button("Dismiss", on_click=self.dismiss_stale_clicked)
                    .props("dense flat no-caps")
                    .mark("dismiss-stale")
                    .tooltip("Keep looking at the cached rows for now")
                )

        self.stale_banner.set_visibility(False)

        # Window mode: accept files/folders dropped from the desktop.  In a
        # browser tab there is no native window, so this is a no-op.
        dnd.attach_native_drop(self.hub)

    def close(self):
        """The tab went away: keep the latest filter bar, give back the mailbox."""
        if getattr(self.session, "workspace", None) is not None:
            try:  # the last typed text may not have been auto-saved yet
                self.session.save_workspace(
                    self.workspace_state_from_ui(), time.monotonic_ns()
                )
            except Exception:
                pass

        try:  # a note typed in the last moment is small: keep it too
            self.bookmarks_store.save(list(self.bookmarks), self.workspace_id)
        except Exception:
            pass

        if self.queue is not None:
            self.hub.unregister(self.queue)
            self.queue = None

    def toggle_sidebar(self, _event=None):
        self.sidebar.toggle()
        self.after_sidebar_change()

    def toggle_drawer(self, _event=None):
        self.bottom_drawer.toggle()
        self.apply_drawer_visibility()

    # ---- the auto-saved Workspace ------------------------------------------

    @staticmethod
    def chips_to_state(chips):
        """A ``ChipSet`` as the plain dict that is written to disk."""
        if chips.only is not None:
            return {"mode": "only", "items": sorted(chips.only)}

        return {"mode": "hide", "items": sorted(chips.hidden)}

    @staticmethod
    def chips_from_state(value):
        """A ``ChipSet`` from a Workspace dict (tolerant of older shapes)."""
        if not isinstance(value, dict):
            return filter_logic.ChipSet()

        mode = value.get("mode")
        items = value.get("items")

        if not isinstance(items, list):
            items = value.get("only") if mode == "only" else value.get("hidden")

        items = [item for item in items if isinstance(item, str)] if isinstance(items, list) else []

        if mode in ("only", "show", "include") or value.get("only") is not None:
            return filter_logic.ChipSet(only=items)

        return filter_logic.ChipSet(hidden=items)

    def restore_workspace_state(self):
        """Put the saved Workspace into the widgets, without applying it yet."""
        state = getattr(self.session, "workspace_state", None)

        if state is None:
            return

        self.workspace_name = state.name
        self.workspace_id = state.workspace_id
        self.file_colors = dict(state.file_colors)
        self.lenses = [dict(lens) for lens in state.lenses]
        self.column_state = [dict(column) for column in state.column_state]
        self.json_columns = self.json_columns_from_state()
        self.log_grid.set_columns_config(self.show_delta, self.json_columns)

        if getattr(self, "toolbar", None) is not None:
            self.toolbar.sync_columns()

        self.filter_input.set_value(state.filter_text)
        self.from_input.set_value(state.from_time)
        self.to_input.set_value(state.to_time)
        self._range_applied = (state.from_time, state.to_time)
        self.level_chips = self.chips_from_state(state.level_chips)
        self.file_chips = self.chips_from_state(state.file_chips)
        self.extras = [text for text in state.extras if isinstance(text, str)]
        self.saved_active = {
            name: bool(negate) for name, negate in state.saved_active.items()
        }
        self.saved_mode = state.saved_mode if state.saved_mode in ("all", "any") else "all"

        # The file chips were saved as their keys; map the known sources to
        # their real paths until the counts arrive.
        for source in self.session.workspace_sources():
            self.file_spelling[filter_logic.file_key(source.path)] = source.path

        # If the Workspace is empty (fresh start or after New Workspace), keep
        # the Global Library's preferred sort order instead of forcing "desc".
        has_workspace = bool(
            self.session.workspace_sources()
            or state.filter_text
            or state.from_time
            or state.to_time
            or state.extras
            or state.saved_active
            or state.context
        )
        if has_workspace and state.order in ORDERS:
            order = state.order
        elif self.settings_state.sort_order in ORDERS:
            order = self.settings_state.sort_order
        else:
            order = state.order if state.order in ORDERS else "desc"
        context = state.context if state.context in CONTEXT_CHOICES else 0
        # set the applied state and the widgets together, so the change
        # handlers see "already applied" and do not start a second filter run
        self.log_grid.order = order
        self.log_grid._want_order = order
        self.log_grid.context = context
        self.log_grid._want_context = context
        self.order_toggle.set_value(order)
        self.context_select.set_value(context)

        self.toolbar.sync_time_badge()
        self.toolbar.sync_workspace_button()

        if self.lenses_panel is not None:
            self.lenses_panel.render()

        if self.welcome is not None:
            self.welcome.render()

        if state.notice:
            ui.notify(
                state.notice,
                type="warning",
                multi_line=True,
                close_button=True,
                timeout=0,
            )

    async def resume_workspace(self):
        """Read the Global Library, then show the resumed Workspace at once.

        Only after the rows are on screen is the disk asked which files
        changed; that check runs off the event loop, so a slow disk never
        delays the resumed view."""
        await self.reload_saved()
        await self.apply_filter()
        self.update_welcome()
        await self.check_resumed_sources()

    async def check_resumed_sources(self):
        """Ask the disk about the open sources (off the event loop)."""
        statuses = await run.io_bound(self.session.check_workspace_sources)
        self.apply_source_status(statuses)

    def apply_source_status(self, statuses):
        """Remember what the disk said and redraw the stale banner and the
        missing-file entries of the sidebar."""
        self.source_statuses = list(statuses or [])
        self.missing_sources = [
            item.source
            for item in self.source_statuses
            if item.status == STATUS_MISSING
        ]
        self.render_stale_banner()
        self.render_chips()

    def changed_statuses(self):
        return [
            item for item in self.source_statuses if item.status == STATUS_CHANGED
        ]

    def _changed_files_text(self, paths):
        """Plain-language banner text naming the changed files."""
        labels = filter_logic.file_labels(paths)
        names = [labels.get(path, path) for path in paths]

        if len(names) == 1:
            return f"Changed on disk: {names[0]}"

        shown = names[:5]
        text = f"{len(names)} files changed on disk: {', '.join(shown)}"

        if len(names) > len(shown):
            text += f" and {len(names) - len(shown)} more"

        return text

    def render_stale_banner(self):
        """Show the banner for changed files, unless it was dismissed."""
        changed = self.changed_statuses()

        if not changed or self._stale_dismissed:
            self.stale_banner.set_visibility(False)
            return

        self.stale_label.set_text(
            self._changed_files_text([item.source.path for item in changed])
        )
        self.stale_banner.set_visibility(True)

    def dismiss_stale_clicked(self, _event=None):
        """Keep the cached rows; the banner goes away until the next check."""
        self._stale_dismissed = True
        self.stale_banner.set_visibility(False)

    async def reload_changed_clicked(self, _event=None):
        """Reload only the changed files, then refresh the whole view (the
        active filter, the order and unchanged files stay as they are)."""
        changed = [item.source.path for item in self.changed_statuses()]

        if not changed:
            self.render_stale_banner()
            return

        self.set_status(f"Reloading {len(changed):,} changed file(s)...")
        reloaded = await run.io_bound(self.session.reload_sources, changed)
        self._stale_dismissed = False
        statuses = await run.io_bound(self.session.check_workspace_sources)
        self.apply_source_status(statuses)
        self.restart_view()

        if reloaded and len(reloaded) == len(changed):
            self.set_status(f"Reloaded {len(reloaded):,} changed file(s).")
        elif reloaded:
            self.set_status(
                f"Reloaded {len(reloaded):,} of {len(changed):,} changed "
                "file(s); the rest could not be read - try again."
            )
        else:
            self.set_status(
                "The changed files could not be reloaded (a load is running, "
                "or the files are not readable now) - try again."
            )

    async def remove_missing_clicked(self, path):
        """Remove a file that is gone from disk, with its cached rows."""
        name = Path(path).name or str(path)

        if self.loading:
            self.set_status(
                f"Loading is still running - wait until it is done, then "
                f"remove {name}."
            )
            return

        self.set_status(f"Removing {name} and its cached rows...")
        removed = await run.io_bound(self.session.remove_source, path)
        statuses = await run.io_bound(self.session.check_workspace_sources)
        self.apply_source_status(statuses)
        self.restart_view()

        if removed:
            self.set_status(f"Removed {name} and its cached rows.")
        else:
            self.set_status(f"{name} could not be removed - try again.")

    def workspace_state_from_ui(self):
        """The current filter bar and view as a saveable Workspace state."""
        order = self.order_toggle.value

        if order not in ORDERS:
            order = self.log_grid.order

        return WorkspaceState(
            name=self.workspace_name,
            workspace_id=self.workspace_id,
            sources=self.session.workspace_sources(),
            filter_text=self.filter_input.value or "",
            from_time=self.from_input.value or "",
            to_time=self.to_input.value or "",
            level_chips=self.chips_to_state(self.level_chips),
            file_chips=self.chips_to_state(self.file_chips),
            extras=list(self.extras),
            saved_active=dict(self.saved_active),
            saved_mode=self.saved_mode if self.saved_mode in ("all", "any") else "all",
            context=self.context_value(),
            order=order,
            lenses=[dict(lens) for lens in self.lenses],
            file_colors=dict(self.file_colors),
            column_state=[dict(column) for column in self.column_state],
            file_offsets=dict(
                getattr(self.session.workspace_state, "file_offsets", {}) or {}
            ),
        )

    def schedule_workspace_save(self, _event=None):
        """Ask for a Workspace save; several quick changes share one write."""
        if getattr(self.session, "workspace", None) is None:
            return

        self._ws_dirty = True

        if self._ws_task is None or self._ws_task.done():
            self._ws_task = background_tasks.create(
                self._save_workspace_loop(), name="save workspace"
            )

    async def _save_workspace_loop(self):
        """Write the latest state, again if it changed while writing."""
        while self._ws_dirty:
            self._ws_dirty = False
            state = self.workspace_state_from_ui()
            stamp = time.monotonic_ns()

            try:
                await run.io_bound(self.session.save_workspace, state, stamp)
            except Exception:  # a workspace save must never break the page
                pass

    async def flush_workspace_save(self):
        """Finish a pending save before the Workspace is emptied."""
        if getattr(self.session, "workspace", None) is None:
            return

        self._ws_dirty = True
        task = self._ws_task

        if task is not None and not task.done():
            try:
                await task
            except Exception:
                pass

    # ---- Named Workspaces (saved snapshots with their own Log Store) -------

    def apply_workspace_state(self, state):
        """Use a state that is already active in the session (after a switch)."""
        self.workspace_name = state.name
        self.workspace_id = state.workspace_id
        self.file_colors = dict(state.file_colors)
        self.lenses = [dict(lens) for lens in state.lenses]
        self.column_state = [dict(column) for column in state.column_state]
        self.source_statuses = []
        self.missing_sources = []
        self.restore_workspace_state()
        self.update_offset_indicator()

        # a named Workspace has its own bookmark file
        self.bookmarks = []
        self._rebuild_bookmark_keys()
        self.bookmark_panel.render()
        background_tasks.create(self.load_bookmarks(), name="load bookmarks")

        if getattr(self, "stale_banner", None) is not None:
            self.render_stale_banner()

    async def reload_named_workspaces(self):
        """Read the index.json list (off the event loop) and redraw the cards."""
        try:
            self.named_list = await run.io_bound(
                self.named_workspaces.list_workspaces
            )
        except Exception:
            self.named_list = []

        self.render_workspace_menu()

        if self.welcome is not None:
            self.welcome.render()

    def render_workspace_menu(self):
        """Redraw the saved-Workspace entries of the Workspace menu."""
        body = getattr(getattr(self, "toolbar", None), "workspace_menu_body", None)

        if body is None or body.is_deleted:
            return

        body.clear()

        with body:
            ui.label("Saved Workspaces").classes(
                "text-xs lv-muted uppercase tracking-wide px-2"
            )

            if not self.named_list:
                ui.label("none yet - use Save Workspace As...").classes(
                    "text-xs lv-muted px-2"
                )

            for summary in self.named_list:
                safe = filter_logic.marker_name(summary.id)
                ui.menu_item(
                    summary.name,
                    on_click=lambda _event, value=summary.id:
                    self.open_named_workspace(value),
                ).mark(f"workspace-switch-{safe}").tooltip(
                    f"{summary.source_count:,} file(s) · "
                    f"{summary.updated_at.replace('T', ' ')}"
                )

    async def ask_workspace_name(self, title, default="", marker="workspace-name"):
        """A small name dialog; returns the text, or None when cancelled."""
        with ui.dialog() as dialog, ui.card():
            ui.label(title).classes("text-sm font-medium")
            field = (
                ui.input(label="Workspace name", value=(default or "")[:MAX_NAME])
                .props("dense outlined autofocus")
                .classes("w-72")
                # the generic aliases match the other name dialogs' helpers
                .mark(f"{marker}-input name-input")
            )

            with ui.row().classes("w-full justify-end gap-1"):
                (
                    ui.button(
                        "Save", on_click=lambda: dialog.submit(field.value or "")
                    )
                    .props("dense color=primary no-caps")
                    .mark(f"{marker}-save name-ok")
                )
                (
                    ui.button("Cancel", on_click=lambda: dialog.submit(None))
                    .props("flat dense no-caps")
                    .mark(f"{marker}-cancel name-cancel")
                )

        dialog.open()

        try:
            answer = await dialog
        finally:
            dialog.delete()

        return answer.strip() if isinstance(answer, str) else answer

    async def save_workspace_as(self, _event=None):
        """Ask for a name and save the current Workspace (and Log Store)."""
        if self.loading:
            ui.notify(
                "Loading is still running - wait until it is done, then save "
                "the Workspace.",
                type="warning",
            )
            return

        name = await self.ask_workspace_name(
            "Save Workspace As...", self.workspace_name or ""
        )

        if name is None:
            return

        if not name:
            ui.notify("Type a name for the Workspace.", type="warning")
            return

        await self.flush_workspace_save()
        state = self.workspace_state_from_ui()
        summary = await run.io_bound(
            self.named_workspaces.save_workspace,
            name,
            state,
            self.session.db_path,
        )

        if summary is None:
            ui.notify(
                f'The Workspace could not be saved as "{name}". Use a name of '
                "1 to 80 characters and check that the data folder is writable.",
                type="negative",
                multi_line=True,
                close_button=True,
            )
            return

        self.named_list = await run.io_bound(self.named_workspaces.list_workspaces)
        self.render_workspace_menu()

        if self.welcome is not None:
            self.welcome.render()

        ui.notify(f'Workspace saved: "{summary.name}".', type="positive")

    async def open_named_workspace(self, workspace_id):
        """Switch to a saved Workspace: its own Log Store and filter bar."""
        if self.loading:
            ui.notify(
                "Loading is still running - wait until it is done, then open "
                "the Workspace.",
                type="warning",
            )
            return

        loaded = await run.io_bound(
            self.named_workspaces.load_workspace, workspace_id
        )

        if loaded is None:
            ui.notify(
                "That saved Workspace is missing its state or Log Store file.",
                type="negative",
            )
            await self.reload_named_workspaces()
            return

        state, db_path = loaded
        await self.flush_bookmark_save()
        await self.flush_workspace_save()
        opened = await run.io_bound(
            self.session.switch_log_store, db_path, state
        )

        if not opened:
            ui.notify(
                "That Workspace's Log Store could not be opened. The current "
                "workspace is unchanged.",
                type="negative",
                multi_line=True,
            )
            return

        self.apply_workspace_state(state)
        self.restart_view()
        await self.apply_filter()
        self.update_welcome(force=True)
        self.schedule_workspace_save()
        await self.reload_named_workspaces()

        ui.notify(f'Opened Workspace "{state.name}".', type="positive")

    async def switch_to_default_workspace(self):
        """Leave a named Workspace and use the normal ``logview.db`` again."""
        state = WorkspaceState()
        await self.flush_bookmark_save()
        await self.flush_workspace_save()
        switched = await run.io_bound(
            self.session.switch_log_store,
            paths.logview_db_file(self.session.app_dir),
            state,
        )

        if switched:
            self.apply_workspace_state(state)

        return switched

    async def rename_named_workspace(self, workspace_id):
        """Rename a saved Workspace (its id and Log Store stay)."""
        current = next(
            (item for item in self.named_list if item.id == workspace_id), None
        )
        name = await self.ask_workspace_name(
            "Rename Workspace",
            current.name if current is not None else "",
            marker="workspace-rename",
        )

        if name is None:
            return

        if not name:
            ui.notify("Type a name for the Workspace.", type="warning")
            return

        summary = await run.io_bound(
            self.named_workspaces.rename_workspace, workspace_id, name
        )

        if summary is None:
            ui.notify(
                "The Workspace could not be renamed. Use a name of 1 to 80 "
                "characters.",
                type="negative",
            )
            return

        if self.workspace_id == workspace_id:
            self.workspace_name = summary.name
            self.session.set_workspace_extras(name=summary.name)
            self.toolbar.sync_workspace_button()
            self.schedule_workspace_save()

        await self.reload_named_workspaces()
        ui.notify(f'Renamed to "{summary.name}".', type="positive")

    async def delete_named_workspace(self, workspace_id):
        """Delete a saved Workspace after a confirmation."""
        target = next(
            (item for item in self.named_list if item.id == workspace_id), None
        )
        name = target.name if target is not None else workspace_id

        with ui.dialog() as dialog, ui.card():
            ui.label(
                f'Delete the saved Workspace "{name}" and its Log Store? '
                "This cannot be undone."
            ).classes("text-sm").style("max-width: 24rem;")

            with ui.row().classes("w-full justify-end gap-1"):
                (
                    ui.button(
                        "Delete", on_click=lambda: dialog.submit(True)
                    )
                    .props("dense color=negative no-caps")
                    .mark("workspace-delete-confirm")
                )
                (
                    ui.button("Cancel", on_click=lambda: dialog.submit(False))
                    .props("flat dense no-caps")
                    .mark("workspace-delete-cancel")
                )

        dialog.open()

        try:
            confirmed = await dialog
        finally:
            dialog.delete()

        if not confirmed:
            return

        if self.workspace_id == workspace_id:
            if not await self.switch_to_default_workspace():
                ui.notify(
                    "The Workspace is open and could not be left, so it was "
                    "not deleted. Close the app and try again.",
                    type="negative",
                    multi_line=True,
                )
                return

        deleted = await run.io_bound(
            self.named_workspaces.delete_workspace, workspace_id
        )

        if deleted:
            ui.notify(f'Deleted Workspace "{name}".', type="positive")
        else:
            ui.notify(
                f'The Workspace "{name}" could not be deleted. Close the app '
                "and try again.",
                type="negative",
                multi_line=True,
            )

        await self.reload_named_workspaces()

    # ---- per-file colours and lenses ---------------------------------------

    def cycle_file_color(self, source):
        """Click on a file's colour dot: next palette colour, saved at once."""
        current = colors.file_color(source, self.file_colors)
        self.file_colors[source] = colors.next_file_color(current)
        self.session.set_workspace_extras(file_colors=self.file_colors)
        self.render_chips()
        # cached grid blocks still hold the old colour: re-read them
        self.log_grid.reset(interrupt=False)

        if self.total is not None:
            self.log_grid.set_total(self.total)

        self.schedule_workspace_save()

    def lenses_changed(self):
        """The lens list changed: save it and redraw its block."""
        self.session.set_workspace_extras(lenses=self.lenses)
        self.lenses_panel.render()
        self.render_workspace_menu()
        self.schedule_workspace_save()

    async def pin_current_lens(self, _event=None):
        await self.lenses_panel.pin_current()

    # ---- status helpers ---------------------------------------------------

    def set_status(self, text):
        self.status_text = text
        self._index_shown = None  # the next tick adds the index line again
        self.status.set_text(text)

    def sync_index_status(self):
        """While the full-text index is built after a big load, a second
        line under the status says how far it is; it goes away when done."""
        progress = getattr(self.session, "index_progress", None)
        percent = progress() if callable(progress) else None

        if self.loading:
            percent = None

        if percent == self._index_shown:
            return

        self._index_shown = percent

        if percent is None:
            self.status.set_text(self.status_text)
        else:
            self.status.set_text(
                f"{self.status_text}\nIndexing for fast search... {percent}%"
            )

    def set_note(self, text, error=False):
        """The small line under the status: a hint or a plain error."""
        self.count.classes(
            replace="text-sm text-red-700" if error else "text-xs lv-muted"
        )
        self.count.set_text(text)

    def update_rows_label(self):
        self.rows_label.set_text(
            logic.rows_text(
                self.total,
                filtered=bool(self.log_grid.filter),
                counting=not self.count_failed,
            )
        )

    # ---- the timer: events -> screen -------------------------------------

    async def tick(self):
        if self.queue is None:
            return

        tail_batches = 0

        for event in self.queue.drain():
            kind = event.kind

            if kind == "status":
                self.set_status(event.text)
            elif kind == "error":
                self.load_errors.append(event.text)
                ui.notify(
                    f"{event.title}: {event.text}\n"
                    "This file was skipped. Check that it is a readable log "
                    "and that the parser fits.",
                    type="negative",
                    multi_line=True,
                    close_button=True,
                    timeout=0,
                )
            elif kind == "progress":
                if not self._cancelling:
                    self.set_status(logic.progress_text(
                        event.source, event.files_done, event.files_total, event.total
                    ))
            elif kind == "notice":
                self.load_notices.append(event.text)
            elif kind == "tail_batch":
                # rows grew in one open file: the count, the chips and (when
                # following) the live edge follow; a paused reader is never
                # moved (the floating pill just counts the new rows)
                self.tail_controls.on_tail_batch(event.source, event.count)
                self._count_dirty = True
                self._facets_dirty = True
                self.chart_panel.schedule_refresh()
                tail_batches += 1
            elif kind == "cancelled":
                self._cancel_note = logic.cancelled_text(
                    event.source, event.count, event.total, event.skipped
                )
            elif kind == "open_paths":
                # a second instance or a desktop drop: same checks as typing
                await self.open_handed_paths(event.paths)
            elif kind == "open_workspace":
                await self.open_workspace_by_name(event.text)
            elif kind == "loaded":
                self._cancelling = False

                if self._cancel_note:
                    text = self._cancel_note
                    self._cancel_note = ""
                else:
                    text = logic.loaded_text(
                        event.total,
                        len(self.load_errors),
                        len(self.session.ingest.sources),
                    )

                self.set_status(logic.with_notices(text, self.load_notices))
                self.load_errors = []
                self.load_notices = []
                self._count_after = 0.0  # final numbers right away
                self._count_dirty = True
                self._facets_dirty = True
                self._facets_after = 0.0
                self.schedule_workspace_save()
                background_tasks.create(
                    run.io_bound(self.session.db.checkpoint),
                    name="checkpoint",
                )
                self.chart_panel.schedule_refresh()
                self.patterns_panel.schedule_refresh()
            elif kind in ("sources_cleared", "dropped"):
                # everything may have changed (or events were lost): start
                # again from the top and re-read the count
                if kind == "dropped":
                    self.tail_controls.note_dropped(event.total)

                self.restart_view()

                if kind == "sources_cleared":
                    # New Workspace in another tab: reset this bar too, or a
                    # later auto-save would put the old filter back.
                    self.reset_filter_bar()
                    background_tasks.create(self.apply_filter(), name="apply filter")

                self.schedule_workspace_save()
                self.chart_panel.schedule_refresh()
                self.patterns_panel.schedule_refresh()
            elif kind in ("refresh", "source_added"):
                self._count_dirty = True
                self._facets_dirty = True

                if kind == "source_added":
                    self.schedule_workspace_save()

                self.chart_panel.schedule_refresh()
                self.patterns_panel.schedule_refresh()

        if tail_batches:
            self.tail_controls.after_tail_batches()

        self.sync_cancel_button()
        self.sync_index_status()
        self.update_welcome()

        if self.loading:
            # the loader sends no note per batch, so while it runs the count
            # is asked again by the clock (throttled to every 2 s below);
            # otherwise the total (and the grid) would stay at the size of
            # the first batch until the load ends
            self._count_dirty = True
            self._facets_dirty = True

        now = time.monotonic()

        if self._facets_dirty and not self._facets_busy and now >= self._facets_after:
            # the chip counts follow the data; while a load streams in they
            # are read at most every 5 s
            self._facets_after = now + 5.0 if self.loading else 0.0
            background_tasks.create(self.run_facets(), name="level and file counts")

        if (
            self._count_dirty
            and not self._counting
            and now >= self._count_after
        ):
            # while a load streams in, count at most every 2 s (every count
            # holds a read snapshot that keeps the WAL file from shrinking);
            # the grid re-reads its rows when the count changes
            self._count_after = now + 2.0 if self.loading else 0.0
            background_tasks.create(self.run_count(), name="count rows")

    def sync_cancel_button(self):
        """The Cancel button shows only while the loader is busy."""
        busy = self.loading

        if busy != self._cancel_shown:
            self._cancel_shown = busy
            self.cancel_button.set_visibility(busy)

    def cancel_clicked(self, _event=None):
        if self.session.ingest.cancel_load():
            self._cancelling = True
            self.set_status("Cancelling... (rows already loaded stay)")

    def restart_view(self):
        """Same filter and order, empty cache, top of the list, new count."""
        self.total = None
        self.count_failed = False
        self.log_grid.reset()
        self._count_dirty = True
        self._facets_dirty = True
        self._facets_after = 0.0
        self.update_rows_label()
        self.update_welcome()

    async def run_count(self):
        """At most one count per tab at a time.  It uses its own database
        connection, so the rows are not held back by it."""
        self._counting = True

        try:
            while self._count_dirty:
                self._count_dirty = False
                text, context = self.log_grid.filter, self.log_grid.context
                result = await run.io_bound(self.session.count, text, context)

                if result.cancelled:
                    self._count_dirty = True  # stopped on purpose; count again
                    continue

                if (text, context) != (self.log_grid.filter, self.log_grid.context):
                    continue  # the filter changed meanwhile; count again

                self.count_failed = not result.ok

                if result.ok and result.context_capped != self.log_grid.capped:
                    # rows were added and the filter crossed the context cap
                    # (or fell back under it): show the other kind of rows
                    self.log_grid.capped = result.context_capped
                    self._cap_note = result.context_note
                    self.show_notes()
                    self.log_grid.reset(interrupt=False)
                    self.total = None
                    self.update_rows_label()
                    self._count_dirty = True
                    continue

                if result.ok:
                    self.total = result.total
                    self.log_grid.set_total(self.total)

                    if self.tail_controls.state == TailState.FOLLOWING:
                        # oldest first: the live edge is the bottom, which
                        # only exists after the new count is known
                        self.tail_controls.follow_edge()

                    # live lens badges follow the data, at most every 5 s and
                    # one count at a time (never on the paging path)
                    now = time.monotonic()

                    if now >= self._lens_after:
                        self._lens_after = now + 5.0
                        self.lenses_panel.schedule_counts()

                self.update_rows_label()
        except Exception as exc:  # never show a traceback to the user
            if exc.__class__.__name__ != "CancelledError":
                self.rows_label.set_text("The row count is not available.")
        finally:
            self._counting = False

    # ---- user actions -------------------------------------------------------

    # ---- the filter bar ---------------------------------------------------

    def click_state(self):
        """What the bar holds besides the typed filter."""
        return {
            "levels": self.level_chips,
            "files": self.file_chips,
            "time_from": (self.from_input.value or "").strip(),
            "time_to": (self.to_input.value or "").strip(),
            "extras": self.extras,
            "saved": self.saved_text(),
        }

    def snapshot(self):
        """A copy of the click-built state, to go back to if a change fails."""
        return (
            self.level_chips.copy(),
            self.file_chips.copy(),
            list(self.extras),
            self.from_input.value or "",
            self.to_input.value or "",
            dict(self.saved_active),
            self.saved_mode,
        )

    def restore(self, snap):
        self.level_chips, self.file_chips, extras, time_from, time_to, active, mode = snap
        self.extras = list(extras)
        self.saved_active = dict(active)
        self.saved_mode = mode
        self.from_input.set_value(time_from)
        self.to_input.set_value(time_to)
        self.render_chips()
        self.render_saved()

    async def change(self, mutate):
        """Change the click-built state, show the result - and put the state
        (and the chips) back if the new filter could not be applied.  Returns
        what ``apply_filter`` returned (True / False / None)."""
        snap = self.snapshot()
        mutate()
        self.render_chips()
        self.render_saved()

        result = await self.apply_filter()

        if result is False:
            self.restore(snap)

        return result

    def reset_click_filters(self):
        """Switch every chip on, empty the time range and the right-click
        choices (not the typed filter).  True if anything was set."""
        was_set = filter_logic.has_click_filters(**self.click_state())
        self.level_chips = filter_logic.ChipSet()
        self.file_chips = filter_logic.ChipSet()
        self.extras = []
        self.saved_active = {}
        self.saved_mode = "all"
        self.from_input.set_value("")
        self.to_input.set_value("")
        self.render_chips()
        self.render_saved()

        return was_set

    def file_names(self):
        """``{file key: path}`` for the file chips' filter pieces."""
        names = dict(self.file_spelling)
        names.update({key: source for key, source, _ in self.facet_files})

        return names

    async def apply_filter(self, _event=None):
        """Join chips, time range, right-click choices and the typed filter
        (AND) and show the rows.  Returns True when the filter was applied,
        False when it could not be (the previous result stays, a plain note
        says why) and None when a newer call took over."""
        self._apply_seq += 1
        seq = self._apply_seq
        typed = (self.filter_input.value or "").strip()
        problem = self.session.check_filter(typed)  # the typed part on its own

        if problem:
            self.set_note(
                "Filter not applied - still showing the previous result. " + problem,
                error=True,
            )
            return False

        state = self.click_state()
        newest = None

        if state["time_from"] or state["time_to"]:
            newest = await run.io_bound(self.session.newest_time)

            if seq != self._apply_seq:
                return None  # a newer call started meanwhile: it decides

            state = self.click_state()  # read again: it may have changed

        try:
            text = filter_logic.compose_filter(
                typed, newest=newest, file_names=self.file_names(), **state
            )
        except ValueError as exc:
            self.set_note(
                "Filter not applied - still showing the previous result. " + str(exc),
                error=True,
            )
            return False

        self._range_applied = (state["time_from"], state["time_to"])
        self.toolbar.sync_time_badge()
        result, changed, committed = await self.log_grid.apply(
            filter_text=text, context=self.context_value()
        )

        if not committed or seq != self._apply_seq:
            return None  # a newer request decides

        if not result.ok:
            self.set_note(
                "Filter not applied - still showing the previous result. "
                + result.error
                + (f"\nThe filter was: {text}" if text != typed else "")
                + self.saved_hint(),
                error=True,
            )
            return False

        warning = filter_logic.range_warning(state["time_from"], state["time_to"], newest)
        self._warning = warning or ""
        self._cap_note = result.context_note
        self.show_notes()
        self.schedule_workspace_save()

        if changed:
            self.total = None  # shows "counting..." until the new count
            self.count_failed = False
            self._count_after = 0.0
            self._count_dirty = True
            self.update_rows_label()

        self.chart_panel.schedule_refresh()
        self.patterns_panel.schedule_refresh()

        return True

    def saved_hint(self):
        """Names the saved filters in use (a saved text that is fine alone
        can still be too long or too nested once it is joined with the rest)."""
        if not self.saved_active:
            return ""

        names = ", ".join(f'"{n}"' for n in self.saved_active)

        return f"\nSaved filters in use: {names}. If one of them is the cause, switch it off."

    async def apply_typed(self, _event=None):
        """Enter in the filter box: apply, and remember what was typed (the
        history holds typed filters only, not chip clicks)."""
        typed = (self.filter_input.value or "").strip()

        if await self.apply_filter() is True and typed:
            background_tasks.create(self.record_history(typed), name="filter history")

    def show_notes(self):
        """The note line (From / To warning, then why context is not shown)
        and the Active filter line, from what the last apply / count found."""
        self.set_note(
            "\n".join(part for part in (self._warning, self._cap_note) if part),
            error=bool(self._warning),
        )
        self.show_active_filter(self.log_grid.filter, context_applied=not self._cap_note)

    def show_active_filter(self, text, context_applied=False):
        """The line under the bar: the whole filter as text (hidden when only
        the typed filter is in use - it is in its own box, unless context is
        on).  ``context_applied``: context rows are really shown."""
        context = self.context_value() if context_applied else 0
        clicks = filter_logic.has_click_filters(**self.click_state())

        if (clicks or context) and text:
            self.active_line.set_text(filter_logic.active_filter_text(text, context))
            self.active_line.set_visibility(True)
        else:
            self.active_line.set_visibility(False)

    def context_value(self):
        """Entries of context chosen in the selector (0 = none)."""
        value = self.context_select.value

        return value if value in CONTEXT_CHOICES else 0

    async def context_changed(self, _event=None):
        if self.context_value() == self.log_grid.context:
            return

        if await self.apply_filter() is False:
            # not applied (e.g. a bad typed filter): the toggle goes back
            self.context_select.set_value(self.log_grid.context)

    async def range_blur(self, _event=None):
        """Leaving From / To applies the range when it was edited."""
        now = (
            (self.from_input.value or "").strip(),
            (self.to_input.value or "").strip(),
        )

        if now != self._range_applied:
            await self.apply_filter()

    async def quick_range(self, minutes):
        """Last N minutes, counted back from the newest row (not the clock)."""
        newest = await run.io_bound(self.session.newest_time)

        if not newest:
            self.set_note("There are no rows with a date yet.", error=True)
            return

        try:
            start = filter_logic.minutes_back(newest, minutes)
        except (ValueError, OverflowError):
            self.set_note(
                f"The newest row's time ({newest}) cannot be used for a quick "
                "range. Type From and To yourself.",
                error=True,
            )
            return

        def mutate():
            self.from_input.set_value(start)
            self.to_input.set_value("")

        await self.change(mutate)

    async def clear_filters(self, _event=None):
        """Everything back to "show all": chips, range, right-click choices
        and the typed filter."""
        self.reset_click_filters()
        self.filter_input.set_value("")
        await self.apply_filter()

    async def toggle_level(self, key):
        await self.change(lambda: self.level_chips.toggle(key, [k for k, _, _ in self.facet_levels]))

    async def toggle_file(self, key):
        await self.change(lambda: self.file_chips.toggle(key, [k for k, _, _ in self.facet_files]))

    async def remove_extra(self, clause):
        def mutate():
            if clause in self.extras:
                self.extras.remove(clause)

        await self.change(mutate)

    # ---- saved filters and history (the widgets live in saved_panel) --------

    def saved_text(self):
        return self.saved_panel.saved_text()

    async def reload_saved(self):
        await self.saved_panel.reload()

    def take_state(self, state):
        return self.saved_panel.take_state(state)

    def render_saved(self):
        self.saved_panel.render()

    async def saved_clicked(self, name, event=None):
        await self.saved_panel.clicked(name, event)

    async def toggle_saved_not(self, name):
        await self.saved_panel.toggle_not(name)

    async def mode_changed(self, mode):
        await self.saved_panel.mode_changed(mode)

    async def edit_saved(self, name):
        await self.saved_panel.edit(name)

    async def save_clicked(self, _event=None):
        await self.saved_panel.save_clicked()

    async def rename_saved(self, old):
        await self.saved_panel.rename(old)

    async def delete_saved(self, name):
        await self.saved_panel.delete(name)

    async def record_history(self, text, label=""):
        await self.saved_panel.record_history(text, label)

    def render_history(self):
        self.saved_panel.render_history()

    async def history_picked(self, text, label=""):
        await self.saved_panel.history_picked(text, label)

    # ---- counts for the chips ----------------------------------------------

    async def run_facets(self):
        """Read the level and file counts (off the event loop) and redraw the
        chips when they changed.  Counts are over all loaded rows - they do
        not follow the other filters, so the chips always show what exists.
        Spellings the filter treats as one (ERR / error / ERROR; paths that
        differ only in case) share one chip."""
        self._facets_busy = True

        try:
            while self._facets_dirty:
                self._facets_dirty = False
                result = await run.io_bound(self.session.facets)

                if not result.ok:
                    continue

                levels = filter_logic.group_levels(result.levels)
                files = filter_logic.group_files(result.files)

                if (levels, files) != (self.facet_levels, self.facet_files):
                    self.facet_levels = levels
                    self.facet_files = files
                    self.render_chips()
        except Exception:  # the chips are a convenience: never break the page
            pass
        finally:
            self._facets_busy = False

    def render_chips(self):
        """Draw the level chips (toolbar), file chips (sidebar) and the
        right-click choice chips (toolbar)."""
        chips.render_level_chips(
            self.level_row, self.facet_levels, self.level_chips, self.toggle_level
        )
        chips.render_file_chips(
            self.file_row,
            self.facet_files,
            self.file_chips,
            self.toggle_file,
            file_colors=self.file_colors,
            on_color=self.cycle_file_color,
            pulsing=self.tail_controls.is_pulsing,
            offset_labels=self.file_offset_labels(),
            on_offset_click=self.open_offset_dialog,
        )
        chips.render_missing_files(
            self.missing_row,
            [entry.path for entry in self.missing_sources],
            self.remove_missing_clicked,
        )
        chips.render_extra_chips(self.extras_row, self.extras, self.remove_extra)
        self.update_offset_indicator()

    def file_offset_labels(self):
        """``{source: "+1h"}`` for the file chips (only files with an offset
        get a text label; the others still get the small clock icon)."""
        labels = {}

        for _key, source, _count in self.facet_files:
            try:
                offset = self.session.source_offset_ms(source)
            except Exception:
                offset = 0

            if offset:
                labels[source] = format_offset_short(offset)

        return labels

    def update_offset_indicator(self):
        """The status-bar line naming the files whose clock is shifted."""
        indicator = getattr(self, "offset_indicator", None)

        if indicator is None or indicator.is_deleted:
            return

        try:
            offsets = dict(
                getattr(self.session.workspace_state, "file_offsets", {}) or {}
            )
        except Exception:
            offsets = {}

        active = [
            (str(path), int(value))
            for path, value in offsets.items()
            if isinstance(value, int)
            and not isinstance(value, bool)
            and value != 0
            and abs(value) <= MAX_OFFSET_MS
        ]

        if not active:
            indicator.set_text("")
            indicator.set_visibility(False)
            return

        parts = [
            f"{Path(path).name or path} {format_offset_short(value)}"
            for path, value in active[:3]
        ]

        if len(active) > 3:
            parts.append(f"+{len(active) - 3} more")

        indicator.set_text("Clock offset: " + ", ".join(parts))
        indicator.tooltip(
            "Times are shown shifted for these files; the Detail inspector "
            "shows the original time of each row."
        )
        indicator.set_visibility(True)

    def _offset_default_source(self):
        """The file the offset dialog should start on: the selected row's
        file, else the first open file."""
        if self.selected_row_id is not None:
            try:
                row = self.session.row_by_id(self.selected_row_id)
            except Exception:
                row = None

            if isinstance(row, dict) and row.get("source"):
                return str(row["source"])

        for entry in self.session.workspace_sources():
            path = str(getattr(entry, "path", entry) or "")

            if path:
                return path

        for source in list(getattr(self.session.ingest, "sources", [])):
            if source:
                return str(source)

        return ""

    def open_offset_dialog(self, source=None):
        """Open the Clock Offset dialog for ``source`` (or the selected /
        first open file).  Also the ``time.offset`` palette command."""
        try:
            source = str(source or self._offset_default_source())
        except Exception:
            source = ""

        if not source:
            self.set_note(
                "Open a log file first, then set its clock offset.", error=True
            )
            return

        try:
            current = self.session.source_offset_ms(source)
        except Exception:
            current = 0

        self.offset_dialog.open(source, current_offset_ms=current)

    async def apply_source_offset(self, source, offset_ms):
        """Shift one file's stored rows and show the result at once.

        The database work runs off the event loop in one transaction; the
        grid, facets, chart, patterns and the saved Workspace are refreshed
        afterwards.  Returns True on success, False when nothing changed.
        """
        try:
            source = str(source)
            offset_ms = int(offset_ms or 0)
        except (TypeError, ValueError, OverflowError):
            self.set_note(
                "The clock offset must be a whole number of milliseconds.",
                error=True,
            )
            return False

        if abs(offset_ms) > MAX_OFFSET_MS:
            self.set_note(
                "The clock offset is larger than one year; choose a smaller one.",
                error=True,
            )
            return False

        name = Path(source).name or source
        self.set_status(f"Applying clock offset to {name}...")

        try:
            result = await run.io_bound(
                self.session.set_source_offset, source, offset_ms
            )
        except Exception as exc:
            self.set_note(
                f"The clock offset could not be applied to {name}: {exc}",
                error=True,
            )
            self.set_status("Clock offset failed; nothing was changed.")
            return False

        if result.get("cancelled"):
            self.set_status("Clock offset cancelled; nothing was changed.")
            return False

        # A new view: rows changed order and every cached block is stale.
        self.log_grid.reset(interrupt=True)
        self._facets_dirty = True
        background_tasks.create(self.run_facets(), name="offset facets")
        self.render_chips()

        try:
            await self.apply_filter()
        except Exception:
            pass  # a filter error is already shown by apply_filter itself

        self.chart_panel.schedule_refresh()
        self.patterns_panel.schedule_refresh()
        self.update_offset_indicator()
        self.schedule_workspace_save()

        if result.get("needs_fts_rebuild"):
            self.set_status(
                f"Clock offset applied to {name}; rebuilding the search "
                "index in the background..."
            )
        elif offset_ms:
            self.set_status(
                f"Clock offset {format_offset_short(offset_ms)} applied to "
                f"{name}. The original times are kept."
            )
        else:
            self.set_status(
                f"Clock offset removed from {name}; its own times are shown again."
            )

        return True

    # ---- right click on a cell (the dialog lives in cell_menu) --------------

    async def open_cell_menu(self, row_id, column, selection=""):
        await self.cell_menu.open(row_id, column, selection)

    async def _on_grid_cell_clicked(self, event):
        """A left click on a grid row: show it in the Detail inspector."""
        args = event.args if isinstance(event.args, dict) else {}
        column = args.get("column")
        col_id = args.get("colId")

        if not col_id and isinstance(column, dict):
            col_id = column.get("colId")

        if col_id == "bookmarked":
            return  # the ★ cell toggles the bookmark in the browser side

        data = args.get("data")

        if not isinstance(data, dict):
            return

        try:
            row_id = int(data.get("id"))
        except (TypeError, ValueError, OverflowError):
            return

        self.selected_row_id = row_id
        self.detail_pane.remember_row(data)
        self.show_drawer_tab("detail")
        await self.detail_pane.show_row_id(row_id)

    async def select_row(self, row_id):
        """Show one row in the Detail inspector (also used by smoke tests)."""
        try:
            row_id = int(row_id)
        except (TypeError, ValueError, OverflowError):
            return None

        self.selected_row_id = row_id
        self.show_drawer_tab("detail")

        return await self.detail_pane.show_row_id(row_id)

    def cell_choices(self, row, column, selection=""):
        return cell_choices(row, column, selection)

    async def run_choice(self, dialog, action):
        await self.cell_menu.run_choice(dialog, action)

    async def show_in_context(self, row_id, stamp):
        await self.cell_menu.show_in_context(row_id, stamp)

    async def order_changed(self, event):
        order = event.value

        if order not in ("desc", "asc") or order == self.log_grid.order:
            return

        result, _changed, committed = await self.log_grid.apply(order=order)

        if not committed:
            return

        if not result.ok:
            self.set_note(result.error, error=True)
            return

        self.show_notes()
        self.settings_state.sort_order = order
        background_tasks.create(
            run.io_bound(self.settings.set_sort_order, order),
            name="save sort setting",
        )
        self.schedule_workspace_save()

        if self.total is not None:  # same rows, other direction: no recount
            self.log_grid.set_total(self.total)

    async def jump_clicked(self, _event=None):
        """Scroll to the row at a typed time (in the current filter/order)."""
        text = (self.jump_input.value or "").strip()

        if not text:
            self.set_note("Type a time to jump to, e.g. 10:30 or 2026-12-02 10:30:15.", error=True)
            return

        await self.jump_to_time_text(text)

    async def jump_to_time_text(self, text):
        """Scroll to the row at ``text`` in the current filter and order.

        The same path as the Jump box; the Timeline calls it with a bucket
        label (a date, a minute or a second), and the grid is pinned to that
        time while rows arrive.
        """
        text = (text or "").strip()

        if not text:
            self.set_note("Type a time to jump to, e.g. 10:30 or 2026-12-02 10:30:15.", error=True)
            return

        key = self.log_grid.key
        result = await run.io_bound(
            self.session.position_of_time,
            self.log_grid.filter,
            text,
            self.log_grid.order,
            self.log_grid.context,
        )

        if key != self.log_grid.key:
            return  # filter or order changed meanwhile: the position is stale

        if not result.ok:
            self.set_note(result.error, error=True)
            return

        if self.total is not None and result.index >= self.total:
            # the rows are there, the count is behind (a load is running)
            self._count_after = 0.0
            self._count_dirty = True

        self.log_grid.jump_to(result.index, result.target)
        self.set_note(f"Jumped to {result.target}.")

    async def jump_to_row_id(self, row_id):
        """Move the grid to one known log entry (the SQL console's jump).

        Returns True when the grid was moved.  A row that no longer exists,
        has no time, or is hidden by the active filter gives a plain note and
        no jump.  The position and the visibility check are read with the
        grid's own filter and order, so "position N" means the same row the
        grid would show there.
        """
        try:
            row_id = int(row_id)
        except (TypeError, ValueError, OverflowError):
            self.set_note("That log entry id is not valid.", error=True)
            return False

        grid = self.log_grid
        key = grid.key
        row = await run.io_bound(self.session.row_by_id, row_id)

        if row is None:
            self.set_note(
                f"Log entry {row_id:,} is not in the loaded rows any more.",
                error=True,
            )
            return False

        stamp = row.get("time")

        if not isinstance(stamp, str) or not stamp:
            self.set_note(
                f"Log entry {row_id:,} has no time to jump to.", error=True
            )
            return False

        result = await run.io_bound(
            self.session.position_of_row,
            grid.filter,
            grid.order,
            stamp,
            row_id,
            grid.context,
        )

        if key != grid.key:
            return False  # the filter or order changed meanwhile

        if not result.ok:
            self.set_note(result.error, error=True)
            return False

        # position_of_row counts the rows before a row even when the active
        # filter hides it; read the row at that position to be sure.
        page = await run.io_bound(
            self.session.search,
            grid.filter,
            result.index,
            1,
            grid.order,
            grid.context,
        )

        if key != grid.key:
            return False

        if not page.ok:
            self.set_note(page.error, error=True)
            return False

        if not page.rows or page.rows[0].get("id") != row_id:
            self.set_note(
                f"Log entry {row_id:,} is hidden by the active filter. "
                "Change or clear the filter to see it in the grid.",
                error=True,
            )
            return False

        grid.jump_to(result.index, stamp)
        grid.flash_row(row_id)
        self.set_note(f"Jumped to log entry {row_id:,}.")
        return True

    async def jump_to_sample_id(self, row_id):
        """Scroll to one known row by its id (the Patterns "Sample" button).

        The row's time is read first, then its position in the current filter
        and order; if the view changed while reading, the jump is dropped.
        """
        try:
            row_id = int(row_id)
        except (TypeError, ValueError, OverflowError):
            return

        row = await run.io_bound(self.session.row_by_id, row_id)

        if not row:
            self.set_note(
                "That sample row is no longer in the loaded rows.", error=True
            )
            return

        stamp = row.get("time") or ""

        if not stamp:
            self.set_note(
                "That sample row has no time, so the grid cannot jump to it.",
                error=True,
            )
            return

        key = self.log_grid.key
        result = await run.io_bound(
            self.session.position_of_row,
            self.log_grid.filter,
            self.log_grid.order,
            stamp,
            row_id,
            self.log_grid.context,
        )

        if key != self.log_grid.key:
            return

        if not result.ok:
            self.set_note(result.error, error=True)
            return

        if self.total is not None and result.index >= self.total:
            self._count_after = 0.0
            self._count_dirty = True

        self.log_grid.jump_to(result.index, result.target)
        self.log_grid.flash_row(row_id)
        self.set_note(f"Jumped to {result.target}.")

    async def dialog_start_folder(self):
        """Where a native picker or the in-app dialog starts: the folder of
        the typed path if it exists, else the newest recent folder, else Home."""
        kind, path = await run.io_bound(logic.classify_path, self.path_input.value)
        start = path

        if kind == "file":
            start = str(Path(path).parent)
        elif kind != "folder":
            start = ""

        # open where the dialog was last time, then the recent folders
        state = await run.io_bound(self.settings.load)
        recent = ([state.last_dialog_dir] if state.last_dialog_dir else []) + list(
            state.recent_folders
        )
        return await run.io_bound(
            logic.start_folder, start, recent, str(Path.home())
        )

    async def browse_clicked(self, _event=None):
        start = await self.dialog_start_folder()
        chosen = await FolderBrowser(self.settings).pick(start)

        if chosen:
            self.path_input.set_value(chosen)
            await self.open_path()  # same checks as the Open button

    async def open_files_clicked(self, _event=None):
        """Open Files... - selected files load into this workspace.

        Window mode uses the desktop window's own picker; browser mode (no
        window) goes straight to the in-app folder browser (ADR-0004)."""
        if not window_dialog.is_available():
            await self.browse_clicked()
            return

        start = await self.dialog_start_folder()
        result = await window_dialog.pick_files(start)

        if result.cancelled:
            return

        if result.unavailable:
            await self.browse_clicked()  # seamless in-app fallback
            return

        files = list(result.paths)

        if files:
            self.remember_folder(str(Path(files[0]).parent))

            for path in files:
                self.remember_file(path)

            self.start_load(files)

    async def open_folder_clicked(self, _event=None):
        """Open Folder... - the folder goes through the same checks as a
        typed path (drive refusal, the 2,000-file question, the cap).

        Window mode uses the desktop window's own picker; browser mode (no
        window) goes straight to the in-app folder browser (ADR-0004)."""
        if not window_dialog.is_available():
            await self.browse_clicked()
            return

        start = await self.dialog_start_folder()
        result = await window_dialog.pick_folder(start)

        if result.cancelled:
            return

        if result.unavailable:
            await self.browse_clicked()  # seamless in-app fallback
            return

        if result.path:
            self.path_input.set_value(result.path)
            await self.open_folder_path(result.path)

    async def export_clicked(self, _event=None):
        """Export the rows the grid shows now (CSV or JSON, same filter
        and order).  The dialog lives in ``export_dialog.py``."""
        await self.export_dialog.open()

    async def open_path(self, _event=None):
        kind, path = await run.io_bound(logic.classify_path, self.path_input.value)

        if kind == "empty":
            self.set_status("Type a file or folder path first, or use Browse...")
            return

        if kind == "missing":
            self.set_status(
                f"Not found: {path}\nCheck the spelling, or use Browse... to pick it."
            )
            return

        if kind == "file":
            self.remember_folder(str(Path(path).parent))
            self.remember_file(path)
            self.start_load([path])
            return

        await self.open_folder_path(path)

    async def open_handed_paths(self, paths):
        """Open paths sent by a second instance or dropped on the window.

        Each one goes through :meth:`open_path`, so the usual checks still
        apply: a missing path is reported, a whole drive is refused, a folder
        with more than 2,000 files asks first, and recent files are recorded.
        """
        for raw in paths or ():
            path = str(raw).strip()

            if not path:
                continue

            self.path_input.set_value(path)
            await self.open_path()

    async def open_workspace_by_name(self, name):
        """Activate the saved Workspace called ``name`` (hand-off request)."""
        name = (name or "").strip()

        if not name:
            return

        await self.reload_named_workspaces()
        match = next(
            (
                summary
                for summary in self.named_list
                if summary.name.casefold() == name.casefold()
            ),
            None,
        )

        if match is None:
            ui.notify(
                f'Workspace "{name}" was not found; the current one is unchanged.',
                type="warning",
            )
            return

        await self.open_named_workspace(match.id)

    async def open_folder_path(self, path):
        """Load a folder after the same safety checks everywhere (typed path,
        in-app browser, native folder picker)."""
        if await run.io_bound(logic.is_root_path, path):
            self.set_status(
                f"{path} is a whole drive (or the top of the file system) - "
                "that is too much to load. Pick the folder that holds your logs."
            )
            return

        self.remember_folder(path)
        self.set_status(f"Looking for files in {path} ...")

        try:
            files = await run.io_bound(browse.files_in, path)
        except browse.BrowseError as exc:
            self.set_status(str(exc))
            return

        decision = logic.folder_file_decision(len(files))

        if decision == "empty":
            self.set_status(f"There are no files in {path}.")
        elif decision == "refuse":
            self.set_status(
                f"{path} holds {len(files):,} files - too many to load at once "
                f"(limit {logic.MAX_FILE_COUNT:,}). Pick a smaller folder."
            )
        elif decision == "confirm" and not await self.confirm_many(path, len(files)):
            self.set_status("Cancelled. Nothing was loaded.")
        else:
            self.start_load(files)

    def remember_folder(self, path):
        """Remember a folder this process and in the Global Library (recent
        folders and the folder the browse dialog opens in next time)."""
        path = (path or "").strip()

        if not path:
            return

        logic.add_recent_folder(path)  # kept for the current process / old callers
        self.settings_state.recent_folders = logic.remember_folder(
            self.settings_state.recent_folders, path
        )
        self.settings_state.last_dialog_dir = path

        def save():
            # each call reads the file again, so other tabs lose nothing
            self.settings.add_recent_folder(path)
            self.settings.set_last_dialog_dir(path)

        background_tasks.create(run.io_bound(save), name="save recent folder")

        if self.welcome is not None:
            self.welcome.render()

    def remember_file(self, path):
        """Remember an individually opened file in the Global Library."""
        path = (path or "").strip()

        if not path:
            return

        self.settings_state.recent_files = remember_path(
            self.settings_state.recent_files, path, MAX_RECENT_FILES
        )
        background_tasks.create(
            run.io_bound(self.settings.add_recent_file, path),
            name="save recent file",
        )

        if self.welcome is not None:
            self.welcome.render()

    async def confirm_many(self, path, count):
        with ui.dialog() as dialog, ui.card():
            ui.label(
                f"{path} holds {count:,} files. Loading them all can take a "
                "long time. Continue?"
            )

            with ui.row():
                ui.button("Load all", on_click=lambda: dialog.submit(True))
                ui.button("Cancel", on_click=lambda: dialog.submit(False)).props("flat")

        dialog.open()
        answer = await dialog
        dialog.delete()

        return bool(answer)

    def reset_filter_bar(self):
        """Back to a fresh Workspace: no typed filter, chips, range or extras,
        newest first, no context.  The saved filters (Global Library) stay."""
        self._range_applied = ("", "")
        self._warning = ""
        self._cap_note = ""
        self.set_note("")
        self.reset_click_filters()
        self.file_spelling = {}
        self.filter_input.set_value("")
        default_order = (
            self.settings_state.sort_order
            if self.settings_state.sort_order in ORDERS
            else "desc"
        )
        self.log_grid.order = default_order
        self.log_grid._want_order = default_order
        self.log_grid.context = 0
        self.log_grid._want_context = 0
        self.order_toggle.set_value(default_order)
        self.context_select.set_value(0)

    async def clear_all(self, _event=None):
        """Start a new Workspace: empty the Log Store and the Workspace file,
        and reset the filter bar.  The Global Library (recent folders, sidebar,
        sort preference, and saved filters) stays intact."""
        if self.loading:
            self.set_status(
                "Loading is still running - wait until it is done, then start "
                "a new Workspace."
            )
            return

        # A named Workspace keeps its rows in its own <id>.db: leave it first,
        # or clearing would erase the saved snapshot instead of the default
        # Log Store.
        if self.workspace_id:
            if not await self.switch_to_default_workspace():
                self.set_status(
                    "The named Workspace could not be left, so nothing was "
                    "cleared. Try again."
                )
                return

        await self.flush_workspace_save()
        await run.io_bound(self.session.clear)
        self.load_errors = []
        self.load_notices = []
        self.workspace_name = ""
        self.workspace_id = ""
        self.file_colors = {}
        self.lenses = []
        self.column_state = []
        self.json_columns = []
        self.log_grid.set_columns_config(self.show_delta, [])
        self.render_columns_menu()
        self.selected_row_id = None
        self.detail_pane.clear()
        self.reset_filter_bar()
        self.lenses_panel.render()
        self.toolbar.sync_workspace_button()
        # Workspace ad-hoc highlights belong to the Workspace; Global presets
        # (highlights.json) stay in the Global Library.
        self.highlight_rules = []
        self.highlight_panel.render()
        self.find_bar.close()
        await self.apply_filter()
        self.restart_view()
        self.set_status("Cleared. 0 files open. A new Workspace is ready.")
        self.update_welcome(force=True)
        self.schedule_workspace_save()

    def start_load(self, files):
        """Hand the files to the loader (it works in the background)."""
        # a file that is open (any spelling of its path) is not read again;
        # one that was cut short or failed is read again
        new = [f for f in files if not self.session.ingest.is_open(f)]

        if not new:
            self.set_status("These files are already open - nothing was loaded again.")
            return

        skipped = len(files) - len(new)

        self.load_errors = []
        self.load_notices = []
        note = f" ({skipped:,} already open, skipped)" if skipped else ""
        self.set_status(f"Loading {len(new):,} file(s){note}...")
        self.session.ingest.add(new, self.parser_select.value or DEFAULT_PARSER)
        self.update_welcome()


def register_pages(session, hub, initial_paths=None):
    """Create the page ``/``.  Every browser tab gets its own ``MainPage``.

    ``initial_paths`` (``logview file.log folder``) go to the first page that
    opens only; later tabs start empty like before.
    """
    pending = list(initial_paths or [])

    def take_initial_paths():
        taken = list(pending)
        pending.clear()
        return taken

    @ui.page("/")
    def index(client: Client):
        MainPage(session, hub, initial_paths=take_initial_paths()).build(client)
