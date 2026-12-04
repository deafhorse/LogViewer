# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The Patterns inspector tab: "Noise Killer" and "What's New?".

The tab has two views:

* **All Patterns** - one row per repeated message shape, with Count, %, a
  level badge, the template and three actions: Mute (hide that shape), Only
  (show only it) and Sample (jump to one real row).
* **What's New?** - a baseline comparison split at a time (rows before vs
  rows at / after) or between two open files: New in Incident, Spiking (3x+)
  and Disappeared.

Scans run off the event loop through ``services/patterns.py``.  A refresh is
only done while the inspector is open on this tab, like the Timeline panel.
"""

from nicegui import background_tasks, run, ui

from logview.core import levels
from logview.core.patterns import (
    DEFAULT_SCAN_LIMIT,
    filter_clause_for,
)
from logview.services.patterns import PatternsService
from logview.ui import filter_logic


def _dominant_level(group):
    """The level shown in the badge: the most frequent, then more severe."""
    if not group.levels:
        return "INFO"

    return max(
        group.levels,
        key=lambda level: (
            group.levels[level],
            levels.rank_of(level),
            level,
        ),
    )


def _pattern_word(count):
    return "pattern" if count == 1 else "patterns"


class PatternsPanel:
    """The Patterns tab of one browser tab: widgets, reads and actions."""

    def __init__(self, page):
        self.page = page
        self.service = PatternsService(page.session)
        self.container = None
        self.summary = None
        self.note = None
        self.scan_all_button = None
        self.refresh_button = None
        self.cancel_button = None
        self.mode_toggle = None
        self.list_view = None
        self.list_items = None
        self.diff_view = None
        self.split_input = None
        self.source_a = None
        self.source_b = None
        self.compare_button = None
        self.diff_summary = None
        self.diff_note = None
        self.diff_body = None
        self.mode = "all"
        self._seq = 0  # numbers refresh calls; only the newest may draw
        self._running = False

    # ---- building ---------------------------------------------------------

    def build(self, container=None):
        """Create the panel (inside the drawer's Patterns tab when given)."""
        if container is not None:
            container.clear()
            with container:
                self._build()
        else:
            self._build()

        return self.container

    def _build(self):
        self.container = (
            ui.column()
            .classes("w-full h-full gap-0 p-2")
            .style("min-height: 0;")
            .mark("patterns-panel")
        )
        self.container.patterns_panel = self

        with self.container:
            with ui.row().classes(
                "w-full items-center no-wrap gap-2 pb-1"
            ).style("min-height: 0;"):
                self.summary = (
                    ui.label("Patterns will appear here.")
                    .classes("text-xs lv-muted grow")
                    .mark("patterns-summary")
                )
                self.scan_all_button = (
                    ui.button(
                        "Scan all",
                        icon="all_inclusive",
                        on_click=self.scan_all_clicked,
                    )
                    .props("flat dense no-caps size=sm")
                    .mark("patterns-scan-all")
                    .tooltip("Read every matching row, not only the newest ones")
                )
                self.scan_all_button.set_visibility(False)
                self.refresh_button = (
                    ui.button(
                        "Refresh",
                        icon="refresh",
                        on_click=self.refresh_clicked,
                    )
                    .props("flat dense no-caps size=sm")
                    .mark("patterns-refresh")
                    .tooltip("Read the patterns again")
                )
                self.cancel_button = (
                    ui.button(
                        "Cancel",
                        icon="stop_circle",
                        on_click=self.cancel_clicked,
                    )
                    .props("flat dense no-caps size=sm color=negative")
                    .mark("patterns-cancel")
                    .tooltip("Stop the scan that is running")
                )
                self.cancel_button.set_visibility(False)
                self.mode_toggle = (
                    ui.toggle(
                        {"all": "All Patterns", "diff": "What's New?"},
                        value="all",
                        on_change=self._mode_changed,
                    )
                    .props("dense no-caps")
                    .mark("patterns-mode")
                    .tooltip(
                        "All patterns, or what is new / spiking / gone "
                        "compared with a baseline"
                    )
                )

            self.note = (
                ui.label("")
                .classes("text-xs lv-muted")
                .mark("patterns-note")
            )
            self.note.set_visibility(False)

            self.list_view = ui.scroll_area().classes("w-full grow").style(
                "min-height: 120px;"
            )

            with self.list_view:
                self.list_items = (
                    ui.column()
                    .classes("w-full gap-0")
                    .mark("patterns-list")
                )

            self._build_diff_view()

        self.diff_view.set_visibility(False)

    def _build_diff_view(self):
        self.diff_view = (
            ui.column()
            .classes("w-full grow gap-1")
            .style("min-height: 0;")
            .mark("patterns-diff-panel")
        )

        with self.diff_view:
            with ui.row().classes(
                "w-full items-center no-wrap gap-2 flex-wrap"
            ):
                ui.label("Before / after time").classes("text-xs")
                self.split_input = (
                    ui.input(
                        placeholder="e.g. 10:30 or 2026-12-02 10:30"
                    )
                    .props("dense outlined")
                    .classes("w-64")
                    .mark("patterns-split-time")
                    .tooltip(
                        "Rows before this time are the baseline; rows at or "
                        "after it are the incident"
                    )
                )

            with ui.row().classes(
                "w-full items-center no-wrap gap-2 flex-wrap"
            ):
                ui.label("or File A vs File B").classes("text-xs")
                self.source_a = (
                    ui.select(options={}, label="File A (before)")
                    .props("dense outlined")
                    .classes("w-56")
                    .mark("patterns-source-a")
                )
                self.source_b = (
                    ui.select(options={}, label="File B (incident)")
                    .props("dense outlined")
                    .classes("w-56")
                    .mark("patterns-source-b")
                )
                self.compare_button = (
                    ui.button(
                        "Compare",
                        icon="compare_arrows",
                        on_click=self.compare_clicked,
                    )
                    .props("dense color=primary no-caps size=sm")
                    .mark("patterns-compare")
                    .tooltip("Compare the baseline with the incident")
                )

            self.diff_note = (
                ui.label("")
                .classes("text-xs lv-muted")
                .mark("patterns-diff-note")
            )
            self.diff_note.set_visibility(False)
            self.diff_summary = (
                ui.label("No comparison yet.")
                .classes("text-xs lv-muted")
                .mark("patterns-diff-summary")
            )

            self.diff_body = (
                ui.scroll_area().classes("w-full grow").style(
                    "min-height: 120px;"
                )
            )

    # ---- state ------------------------------------------------------------

    def is_active(self):
        """True while the inspector drawer is open on the Patterns tab."""
        drawer = getattr(self.page, "bottom_drawer", None)

        if drawer is None or not getattr(drawer, "visible", False):
            return False

        tabs = getattr(drawer, "tabs", None)

        if tabs is not None:
            return tabs.value == "patterns"

        state = getattr(self.page, "settings_state", None)

        return getattr(state, "drawer_tab", None) == "patterns"

    def _set_running(self, running):
        self._running = bool(running)

        if self.cancel_button is not None and not self.cancel_button.is_deleted:
            self.cancel_button.set_visibility(self._running)

    def _set_note(self, text):
        if self.note is None or self.note.is_deleted:
            return

        self.note.set_text(text or "")
        self.note.set_visibility(bool(text))

    def _set_diff_note(self, text):
        if self.diff_note is None or self.diff_note.is_deleted:
            return

        self.diff_note.set_text(text or "")
        self.diff_note.set_visibility(bool(text))

    # ---- refreshing -------------------------------------------------------

    def schedule_refresh(self):
        """Ask for a fresh pattern scan; only while this tab is showing."""
        if not self.is_active() or self.container is None or self.mode != "all":
            self.service.cancel()
            return

        self.service.cancel()
        self._seq += 1
        background_tasks.create(
            self._scheduled(self._seq, DEFAULT_SCAN_LIMIT),
            name="patterns refresh",
        )

    async def _scheduled(self, seq, scan_limit):
        filter_text = getattr(self.page.log_grid, "filter", "")
        self._set_running(True)

        try:
            result = await run.io_bound(
                self.service.analyze, filter_text, scan_limit
            )
        except Exception:
            if seq == self._seq:
                self._show_problem("The patterns could not be read. Try again.")

            return
        finally:
            if seq == self._seq:
                self._set_running(False)

        if seq != self._seq or self.mode != "all":
            return

        if result.cancelled:
            if seq == self._seq:
                self.summary.set_text("Pattern scan cancelled.")

            return

        self.render(result)

    async def refresh(self, scan_limit=DEFAULT_SCAN_LIMIT):
        """Read the patterns now and draw them (button and tests)."""
        if self.container is None:
            return

        self.service.cancel()
        self._seq += 1
        seq = self._seq
        filter_text = getattr(self.page.log_grid, "filter", "")
        self._set_running(True)

        try:
            result = await run.io_bound(
                self.service.analyze, filter_text, scan_limit
            )
        except Exception:
            if seq == self._seq:
                self._show_problem("The patterns could not be read. Try again.")

            return
        finally:
            if seq == self._seq:
                self._set_running(False)

        if seq != self._seq:
            return

        if result.cancelled:
            self.summary.set_text("Pattern scan cancelled.")
            return

        if self.mode != "all":
            return

        self.render(result)

    async def refresh_clicked(self, _event=None):
        await self.refresh()

    async def scan_all_clicked(self, _event=None):
        await self.refresh(scan_limit=None)

    def cancel_clicked(self, _event=None):
        if not self._running:
            return

        self.service.cancel()
        self.summary.set_text("Cancelling the pattern scan...")

    # ---- drawing the All Patterns view -----------------------------------

    def _show_problem(self, text):
        self._set_running(False)

        if self.summary is not None and not self.summary.is_deleted:
            self.summary.set_text("The patterns are not available.")

        if self.list_items is not None and not self.list_items.is_deleted:
            self.list_items.clear()

        if self.scan_all_button is not None and not self.scan_all_button.is_deleted:
            self.scan_all_button.set_visibility(False)

        self._set_note(text)

    def render(self, result):
        """Draw one ``PatternsResult`` (empty, capped, error or real groups)."""
        if self.container is None or self.summary is None:
            return

        self._set_running(False)

        if result.cancelled:
            return

        if result.error:
            self._show_problem(result.error)
            return

        self._set_note("")

        patterns = len(result.groups)
        word = _pattern_word(patterns)

        if result.scanned_rows:
            if result.capped:
                self.summary.set_text(
                    f"Analyzed newest {result.scanned_rows:,} rows (capped) · "
                    f"{patterns:,} {word}"
                )
            else:
                self.summary.set_text(
                    f"Analyzed {result.scanned_rows:,} rows · "
                    f"{patterns:,} {word}"
                )
        else:
            self.summary.set_text("No rows match the current filter.")

        if self.scan_all_button is not None and not self.scan_all_button.is_deleted:
            self.scan_all_button.set_visibility(bool(result.capped))

        self._sync_sources()
        self.list_items.clear()

        with self.list_items:
            if not result.groups:
                ui.label(
                    "No repeated messages to group in this view."
                ).classes("text-xs lv-muted p-1")
                return

            for index, group in enumerate(result.groups):
                self._make_row(index, group)

    def _make_row(self, index, group):
        with ui.row().classes(
            "w-full items-center no-wrap gap-2 py-0.5 lv-border border-b"
        ).mark(f"pattern-row-{index}"):
            ui.label(f"{group.count:,}").classes(
                "text-xs w-14 text-right font-medium"
            )
            ui.label(f"{group.pct:.1f}%").classes(
                "text-xs w-12 text-right lv-muted"
            )
            level = _dominant_level(group)
            ui.badge(level, color=filter_logic.level_color(level)).classes(
                "text-[10px]"
            )
            template = group.template or "(empty message)"
            (
                ui.label(template)
                .classes("text-xs font-mono grow")
                .style("overflow: hidden; text-overflow: ellipsis;")
                .mark(f"pattern-template-{index}")
                .tooltip(template)
            )

            mute = (
                ui.button(
                    "Mute",
                    icon="volume_off",
                    on_click=lambda group=group: self.mute_group(group),
                )
                .props("flat dense no-caps size=sm")
                .mark(f"pattern-mute-{index}")
            )
            mute.tooltip(
                group.mute_reason
                if not group.can_mute or not group.wildcard
                else "Hide rows that match this pattern"
            )

            if not group.can_mute or not group.wildcard:
                mute.props("disable")

            only = (
                ui.button(
                    "Only",
                    icon="filter_alt",
                    on_click=lambda group=group: self.only_group(group),
                )
                .props("flat dense no-caps size=sm")
                .mark(f"pattern-only-{index}")
                .tooltip("Show only rows that match this pattern")
            )

            if not group.can_mute or not group.wildcard:
                only.props("disable")

            sample = (
                ui.button(
                    "Sample",
                    icon="my_location",
                    on_click=lambda group=group: self.show_sample(group),
                )
                .props("flat dense no-caps size=sm")
                .mark(f"pattern-sample-{index}")
                .tooltip("Jump the grid to a real row of this pattern")
            )

            if group.sample_id is None:
                sample.props("disable")

    # ---- actions ----------------------------------------------------------

    async def _add_clause(self, clause):
        """Append a ready filter piece and apply it (with rollback on error)."""
        change = getattr(self.page, "change", None)

        if callable(change):
            def mutate():
                if clause not in self.page.extras:
                    self.page.extras.append(clause)

            await change(mutate)
            return

        if clause not in self.page.extras:
            self.page.extras.append(clause)

        render = getattr(self.page, "render_chips", None)

        if callable(render):
            render()

        await self.page.apply_filter()

    async def mute_group(self, group):
        """Hide every row of this template (a ``message!=`` filter piece)."""
        if not group.can_mute or not group.wildcard:
            return

        await self._add_clause(filter_clause_for(group.wildcard, negate=True))

    async def only_group(self, group):
        """Show only the rows of this template (a ``message=`` filter piece)."""
        if not group.can_mute or not group.wildcard:
            return

        await self._add_clause(filter_clause_for(group.wildcard, negate=False))

    async def show_sample(self, group):
        """Jump the grid to one real row of this template."""
        if group.sample_id is None:
            return

        jump = getattr(self.page, "jump_to_sample_id", None)

        if callable(jump):
            await jump(group.sample_id)

    # ---- What's New? ------------------------------------------------------

    def _mode_changed(self, event):
        value = getattr(event, "value", None)
        self.mode = "diff" if value == "diff" else "all"
        showing_diff = self.mode == "diff"

        if self.list_view is not None and not self.list_view.is_deleted:
            self.list_view.set_visibility(not showing_diff)

        if self.diff_view is not None and not self.diff_view.is_deleted:
            self.diff_view.set_visibility(showing_diff)

        if showing_diff:
            self.service.cancel()
            self._set_running(False)
            self._sync_sources()
            self._set_diff_note("")
        else:
            self.schedule_refresh()

    def _open_sources(self):
        """The open source paths, in open order."""
        sources = []

        try:
            for entry in self.page.session.workspace_sources():
                path = getattr(entry, "path", None)

                if path:
                    sources.append(str(path))
        except Exception:
            sources = []

        if not sources:
            try:
                sources = [str(path) for path in self.page.session.ingest.sources]
            except Exception:
                sources = []

        return sources

    def _sync_sources(self):
        """Refresh the File A / File B choices from the open files."""
        if self.source_a is None or self.source_b is None:
            return

        if self.source_a.is_deleted or self.source_b.is_deleted:
            return

        sources = self._open_sources()
        labels = filter_logic.file_labels(sources)
        options = {path: labels.get(path, path) for path in sources}

        for select in (self.source_a, self.source_b):
            current = select.value if select.value in options else None

            if list(select.options or {}) != list(options):
                select.set_options(options, value=current)

    async def compare_clicked(self, _event=None):
        await self.compare()

    async def compare(self):
        """Run the baseline comparison the controls describe."""
        if self.container is None:
            return

        self._sync_sources()
        split = (self.split_input.value or "").strip() if self.split_input else ""
        source_a = self.source_a.value if self.source_a else ""
        source_b = self.source_b.value if self.source_b else ""
        source_a = "" if source_a is None else str(source_a)
        source_b = "" if source_b is None else str(source_b)

        if not split and not (source_a and source_b):
            self._set_diff_note(
                "Choose a before time, or File A and File B, then compare."
            )
            return

        filter_text = getattr(self.page.log_grid, "filter", "")
        self.service.cancel()
        self._seq += 1
        seq = self._seq
        self._set_running(True)
        self._set_diff_note("Comparing the two windows...")

        try:
            diff, error = await run.io_bound(
                self.service.compare_windows,
                filter_text,
                split,
                source_a,
                source_b,
                DEFAULT_SCAN_LIMIT,
            )
        except Exception:
            diff, error = None, "The comparison could not be read. Try again."
        finally:
            if seq == self._seq:
                self._set_running(False)

        if seq != self._seq:
            return

        if error:
            self._set_diff_note(error)
            self.diff_summary.set_text("No comparison yet.")
            self.diff_body.clear()
            return

        self._set_diff_note("")
        self.render_diff(diff)

    def render_diff(self, diff):
        """Draw the three "What's New?" sections."""
        if self.diff_body is None or self.diff_summary is None:
            return

        if diff is None:
            self.diff_summary.set_text("No comparison yet.")
            self.diff_body.clear()
            return

        self.diff_summary.set_text(
            f"{len(diff.new):,} new · {len(diff.spiking):,} spiking · "
            f"{len(diff.disappeared):,} disappeared"
        )
        self.diff_body.clear()

        with self.diff_body:
            self._diff_section(
                "New in Incident", "new", diff.new, self._new_counts
            )
            self._diff_section(
                "Spiking (3×+)", "spiking", diff.spiking, self._spike_counts
            )
            self._diff_section(
                "Disappeared", "disappeared", diff.disappeared,
                self._gone_counts,
            )

    @staticmethod
    def _new_counts(entry):
        return f"{entry.target_count:,} rows now"

    @staticmethod
    def _spike_counts(entry):
        return f"{entry.baseline_count:,} → {entry.target_count:,}"

    @staticmethod
    def _gone_counts(entry):
        return f"{entry.baseline_count:,} before, none now"

    def _diff_section(self, title, status, entries, count_text):
        ui.label(title).classes("text-xs font-medium pt-1").mark(
            f"patterns-diff-{status}"
        )

        if not entries:
            ui.label("none").classes("text-xs lv-muted pl-2")
            return

        for index, entry in enumerate(entries):
            with ui.row().classes(
                "w-full items-center no-wrap gap-2 py-0.5 lv-border border-b"
            ).mark(f"pattern-diff-{status}-{index}"):
                (
                    ui.label(entry.template or "(empty message)")
                    .classes("text-xs font-mono grow")
                    .style("overflow: hidden; text-overflow: ellipsis;")
                    .mark(f"pattern-diff-template-{status}-{index}")
                    .tooltip(entry.template)
                )
                ui.label(count_text(entry)).classes(
                    "text-xs lv-muted w-32 text-right"
                )

                if entry.ratio is not None:
                    ui.badge(f"{entry.ratio:.1f}×").props(
                        "color=warning"
                    ).classes("text-[10px]")

                reason = (
                    "Hide rows that match this pattern"
                    if entry.can_mute and entry.wildcard
                    else "This pattern is too generic to mute safely."
                )
                mute = (
                    ui.button(
                        "Mute",
                        icon="volume_off",
                        on_click=lambda entry=entry: self._mute_entry(entry),
                    )
                    .props("flat dense no-caps size=sm")
                    .mark(f"pattern-diff-mute-{status}-{index}")
                    .tooltip(reason)
                )

                if not entry.can_mute or not entry.wildcard:
                    mute.props("disable")

                sample = (
                    ui.button(
                        "Sample",
                        icon="my_location",
                        on_click=lambda entry=entry: self._sample_entry(entry),
                    )
                    .props("flat dense no-caps size=sm")
                    .mark(f"pattern-diff-sample-{status}-{index}")
                    .tooltip("Jump the grid to a real row of this pattern")
                )

                if entry.sample_id is None:
                    sample.props("disable")

    async def _mute_entry(self, entry):
        if not entry.can_mute or not entry.wildcard:
            return

        await self._add_clause(
            filter_clause_for(entry.wildcard, negate=True)
        )

    async def _sample_entry(self, entry):
        if entry.sample_id is None:
            return

        jump = getattr(self.page, "jump_to_sample_id", None)

        if callable(jump):
            await jump(entry.sample_id)


__all__ = ["PatternsPanel"]
