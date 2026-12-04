# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Live Tail controls: follow / pause state, toolbar toggle, resume pill.

The page owns one :class:`TailControls`.  It keeps the browser-side concerns
(toolbar button, floating pill, Status Bar indicator, scroll hook) apart from
the pure :class:`TailState` machine, which has no NiceGUI or browser
dependency and can be unit-tested on its own.

Plain-English rules
-------------------
* Live Tail OFF: nothing is polled and nothing moves.
* FOLLOWING: new rows arrive and the view stays on the live edge (the top
  when the grid shows newest first, the bottom when it shows oldest first).
* PAUSED_FOLLOW: the user scrolled away.  New rows are counted, the viewport
  is never yanked, and a ``+N new rows · Resume Follow`` pill offers the way
  back.  Clicking it (or pressing the palette command) returns to FOLLOWING
  and jumps to the live edge.

The scroll hook is a tiny body script that listens for wheel and scrollbar
mouse events on the grid container and sends ``lv-user-scroll``.  It does not
change ``log_grid.py`` at all.
"""

import time
from pathlib import Path

from nicegui import run, ui

from logview.ui.commands import Command

PULSE_WINDOW_S = 30.0
"""How long a file chip keeps its "new data" pulse after a tail batch."""

SCROLL_SCRIPT = """
<script>
window.__lvTailScrollBind = (gridId) => {
  let tries = 0;
  const component = () => {
    try { return getElement(gridId); } catch (e) { return null; }
  };
  const emit = () => {
    try { emitEvent('lv-user-scroll', {}); } catch (e) {}
  };
  const bind = () => {
    const comp = component();
    const root = comp && (comp.$el || comp);
    if (!root || !root.addEventListener) {
      if (++tries < 200) setTimeout(bind, 50);
      return;
    }
    if (root.__lvTailScrollBound) return;
    root.__lvTailScrollBound = true;
    root.addEventListener('wheel', emit, { passive: true });
    root.addEventListener('mousedown', (event) => {
      const target = event.target;
      if (target && target.closest && target.closest(
          '.ag-body-viewport, .ag-body-horizontal-scroll, '
          + '.ag-body-vertical-scroll, .ag-scrollbar')) {
        emit();
      }
    }, true);
  };
  bind();
};
</script>
"""


class TailState:
    """Pure follow / pause state of Live Tail (no browser, no NiceGUI)."""

    OFF = "OFF"
    FOLLOWING = "FOLLOWING"
    PAUSED_FOLLOW = "PAUSED_FOLLOW"

    def __init__(self):
        self.enabled = False
        self.state = self.OFF
        self.pending_rows = 0
        # source -> monotonic timestamp of the last tail batch; drives the
        # green "new data" pulse next to file chips
        self.recent_sources = {}

    def enable(self):
        """Live Tail is on: follow the live edge."""
        self.enabled = True
        self.state = self.FOLLOWING
        self.pending_rows = 0

    def disable(self):
        """Live Tail is off: forget the rows that arrived while paused."""
        self.enabled = False
        self.state = self.OFF
        self.pending_rows = 0

    def user_scrolled_away(self):
        """The reader moved the view: stop yanking it while following."""
        if self.state == self.FOLLOWING:
            self.state = self.PAUSED_FOLLOW

    def resume_follow(self):
        """Back to the live edge (only meaningful while Live Tail is on)."""
        if self.enabled:
            self.state = self.FOLLOWING

        self.pending_rows = 0

    def on_new_rows(self, source, count, now=None):
        """A tail batch arrived for ``source`` (``count`` rows)."""
        try:
            count = int(count)
        except (TypeError, ValueError, OverflowError):
            return

        if count <= 0:
            return

        if now is None:
            now = time.monotonic()

        self.recent_sources[str(source)] = now

        if self.state == self.PAUSED_FOLLOW:
            self.pending_rows += count

    def is_source_pulsing(self, source, now=None, window_s=PULSE_WINDOW_S):
        """True if ``source`` got tail rows within the last ``window_s``."""
        stamp = self.recent_sources.get(str(source))

        if stamp is None:
            return False

        if now is None:
            now = time.monotonic()

        return (now - stamp) <= float(window_s)

    def status_text(self, dropped=0):
        """The Status Bar text for the current state."""
        if self.state == self.OFF:
            text = "Tail: Off"
        elif self.state == self.FOLLOWING:
            text = "Tail: Following"
        else:
            text = f"Tail: Paused (+{self.pending_rows:,} new)"

        if dropped:
            text += f" · {dropped:,} events lost"

        return text


class TailControls:
    """The page's Live Tail widgets and their actions."""

    def __init__(self, page):
        self.page = page
        self.tail_state = TailState()
        self.toggle_button = None
        self.toggle_dot = None
        self.status_label = None
        self.pill = None
        self.dropped_events = 0

        # A second tab opened while the session already tails: show it.
        if getattr(page.session, "live_tail_enabled", False):
            self.tail_state.enable()

    @property
    def state(self):
        """The current state name (``OFF`` / ``FOLLOWING`` / ``PAUSED_FOLLOW``)."""
        return self.tail_state.state

    @property
    def pending_rows(self):
        """Rows that arrived while the reader was scrolled away."""
        return self.tail_state.pending_rows

    # ---- building -------------------------------------------------------

    def build_toggle(self, parent):
        """The toolbar button (Row 1, next to Time): Tail + green pulse dot."""
        with parent:
            self.toggle_dot = (
                ui.element("span")
                .classes("rounded-full animate-pulse")
                .style(
                    "width: 8px; height: 8px; display: inline-block; "
                    "background: #22c55e;"
                )
                .mark("tail-dot")
            )
            self.toggle_button = (
                ui.button("Tail", on_click=self.toggle)
                .props("dense flat no-caps size=sm")
                .mark("tail-toggle")
                .tooltip(
                    "Live Tail: keep reading the open files as they grow. "
                    "Click to turn it on or off (Alt+L). When you scroll away, "
                    "the view pauses and a Resume pill appears."
                )
            )

        self.sync()

    def build_pill(self, parent):
        """The floating ``+N new rows · Resume Follow`` pill."""
        with parent:
            self.pill = (
                ui.button("+0 new rows · Resume Follow", on_click=self.resume)
                .props("dense no-caps color=primary")
                .classes("absolute bottom-3 right-6 z-20 shadow-lg")
                .mark("tail-resume-pill")
                .tooltip("Jump to the newest rows and keep following Live Tail")
            )

        self.pill.set_visibility(False)
        self.sync()

    def build_status(self, parent=None):
        """The small ``Tail: Off / Following / Paused`` Status Bar label."""
        if parent is not None:
            with parent:
                self.status_label = self._status_label()
        else:
            self.status_label = self._status_label()

        self.sync()

    def _status_label(self):
        return (
            ui.label(self.tail_state.status_text())
            .classes("text-xs lv-muted")
            .mark("tail-status")
        )

    def install_scroll_hook(self):
        """Attach the tiny browser listener on the grid container."""
        grid = getattr(getattr(self.page, "log_grid", None), "element", None)

        if grid is None:
            return

        ui.add_body_html(SCROLL_SCRIPT)

        try:
            grid.client.run_javascript(f"window.__lvTailScrollBind({grid.id})")
        except Exception:  # never let browser plumbing break the page
            pass

    # ---- actions --------------------------------------------------------

    async def toggle(self, _event=None):
        """Toolbar click / Alt+L: OFF -> FOLLOWING -> OFF."""
        if self.tail_state.enabled:
            await self.disable()
        else:
            await self.enable()

    async def enable(self):
        """Turn the session's Live Tail on and start at the live edge."""
        result = await run.io_bound(self.page.session.set_live_tail, True)
        result = result if isinstance(result, dict) else {}

        if not result.get("enabled", True):
            self.tail_state.disable()
            self.sync()
            return

        self.tail_state.enable()
        self.sync()
        self.follow_edge()

        stale = result.get("stale") or []

        if stale:
            names = ", ".join(
                Path(str(path)).name or str(path) for path in stale[:5]
            )
            more = "" if len(stale) <= 5 else f" and {len(stale) - 5} more"
            ui.notify(
                f"Live Tail could not safely follow {len(stale):,} file(s) "
                f"changed on disk: {names}{more}. Use Reload changed files to "
                "read them again.",
                type="warning",
                multi_line=True,
                close_button=True,
                timeout=0,
            )

    async def disable(self):
        """Turn Live Tail off (the tail thread stops at its next tick)."""
        await run.io_bound(self.page.session.set_live_tail, False)
        self.tail_state.disable()
        self.sync()

    async def resume(self, _event=None):
        """Pill / palette: back to FOLLOWING and jump to the live edge."""
        if not self.tail_state.enabled:
            await self.enable()
            return

        self.tail_state.resume_follow()
        self.sync()
        self.follow_edge()

    def on_user_scroll(self, _event=None):
        """The browser says the reader moved the grid: pause following."""
        if self.tail_state.state != TailState.FOLLOWING:
            return

        self.tail_state.user_scrolled_away()
        self.sync()

    def on_tail_batch(self, source, count, now=None):
        """Remember one tail batch (called from the page's timer)."""
        self.tail_state.on_new_rows(source, count, now)

    def after_tail_batches(self):
        """A page timer finished draining tail batches: update the screen."""
        self.sync()

        if self.tail_state.state == TailState.FOLLOWING:
            self.follow_edge()

    def follow_edge(self):
        """Put the view on the live edge for the current row order."""
        grid = getattr(self.page, "log_grid", None)

        if grid is None:
            return

        if getattr(grid, "order", "desc") == "asc":
            grid.go_bottom()
        else:
            grid.go_top()

    def is_pulsing(self, source):
        """For the file chips: did ``source`` get rows in the last 30 s?"""
        return self.tail_state.is_source_pulsing(source)

    def note_dropped(self, count):
        """The mailbox lost events: keep that visible in the Status Bar."""
        try:
            count = int(count)
        except (TypeError, ValueError, OverflowError):
            return

        if count <= 0:
            return

        self.dropped_events += count
        self.sync()

    # ---- screen sync ----------------------------------------------------

    def sync(self):
        """Show the current state on every built widget (safe before build)."""
        if self.toggle_dot is not None and not self.toggle_dot.is_deleted:
            self.toggle_dot.set_visibility(self.tail_state.enabled)

        if self.status_label is not None and not self.status_label.is_deleted:
            self.status_label.set_text(
                self.tail_state.status_text(self.dropped_events)
            )

        if self.pill is not None and not self.pill.is_deleted:
            show = (
                self.tail_state.state == TailState.PAUSED_FOLLOW
                and self.tail_state.pending_rows > 0
            )

            if show:
                self.pill.set_text(
                    f"+{self.tail_state.pending_rows:,} new rows · Resume Follow"
                )

            self.pill.set_visibility(show)

    # ---- command palette ------------------------------------------------

    def register_commands(self, registry):
        """Add the Live Tail commands to the page's palette / shortcuts."""
        registry.register(
            Command(
                "tail.toggle",
                "Toggle Live Tail",
                "View",
                self.toggle,
                "Alt+L",
                ("tail", "live", "follow", "stream", "pause"),
            )
        )
        registry.register(
            Command(
                "tail.resume",
                "Resume Following Live Tail",
                "View",
                self.resume,
                "",
                ("tail", "resume", "follow", "live", "edge"),
            )
        )
