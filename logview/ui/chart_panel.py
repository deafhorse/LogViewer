# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The interactive Timeline panel of the inspector drawer.

The chart itself is plain ECharts (through NiceGUI's ``ui.echart``): stacked
bars per level, a zoom slider and a brush tool.  Clicking a bar jumps the grid
to that time; dragging a range with the brush fills the From / To boxes and
applies the filter.  Both actions also have plain Python methods
(``handle_bar_click`` / ``handle_range_select``) so the behaviour can be tested
without a browser.

The data comes from ``services/timeline.py`` off the event loop.  A refresh is
only done while the inspector is open on the Timeline tab; switching to it,
changing the filter or the theme, or pressing Refresh asks for a new read.
"""

from nicegui import background_tasks, run, ui

from logview.core.chartdata import build_echarts_option
from logview.services.timeline import TimelineResult, TimelineService

# Browser side.  ``getElement`` and ``emitEvent`` come from NiceGUI.
# The chart is created a little after the element is mounted, so the binder
# retries for a while.  ``brushEnd`` carries the selected x-axis area; for a
# category axis its coordRange may be indices or category labels, so both are
# understood.
_TIMELINE_JS = """
<script>
window.__lvTimelineBind = (chartId) => {
  let tries = 0;

  const component = () => {
    try { return getElement(chartId); } catch (e) { return null; }
  };

  const bind = () => {
    const comp = component();

    if (!comp || !comp.chart) {
      if (++tries < 200) setTimeout(bind, 50);
      return;
    }

    if (!comp.__lvTimelineBound) {
      comp.__lvTimelineBound = true;
      const chart = comp.chart;

      chart.on('click', (event) => {
        if (!event || event.componentType !== 'series' || !event.name) return;

        try {
          emitEvent('lv-chart-click', { bucket: String(event.name) });
        } catch (e) {}
      });

      chart.on('brushEnd', (event) => {
        const areas = (event && event.areas) || [];
        if (!areas.length) return;

        const option = chart.getOption() || {};
        const axis = Array.isArray(option.xAxis) ? option.xAxis[0] : option.xAxis;
        const data = (axis && axis.data) || [];
        let range = areas[0].coordRange || areas[0].range || [];

        if (Array.isArray(range[0])) range = range[0];
        if (range.length < 2) return;

        const index = (value) => {
          if (typeof value === 'number') return Math.round(value);

          if (typeof value === 'string' && value.trim() !== '') {
            const number = Number(value);
            if (Number.isFinite(number)) return Math.round(number);
            return data.indexOf(value);
          }

          return -1;
        };

        let first = index(range[0]);
        let last = index(range[1]);

        if (!Number.isInteger(first) || !Number.isInteger(last)) return;
        if (first > last) { const swap = first; first = last; last = swap; }

        first = Math.max(0, first);
        last = Math.min(data.length - 1, last);

        if (first > last || !data[first] || !data[last]) return;

        try {
          emitEvent('lv-chart-brush', { start: String(data[first]), end: String(data[last]) });
        } catch (e) {}
      });

      // A small debounced observer: dragging the inspector splitter resizes
      // the chart smoothly instead of on every pixel.
      let timer = null;

      if (window.ResizeObserver) {
        const observer = new ResizeObserver(() => {
          clearTimeout(timer);
          timer = setTimeout(() => {
            try { chart.resize(); } catch (e) {}
          }, 60);
        });

        observer.observe(comp.$el);
        comp.__lvTimelineObserver = observer;
      }
    } else if (!comp.chart) {
      if (++tries < 200) setTimeout(bind, 50);
    }
  };

  bind();
};
</script>
"""


def _bucket_text(seconds):
    """A short plain name for a bucket size: "5 s", "1 min", "6 h", "2 d"."""
    try:
        seconds = int(seconds)
    except (TypeError, ValueError, OverflowError):
        return "1 min"

    if seconds <= 0:
        return "1 min"

    if seconds < 60:
        return f"{seconds} s"

    if seconds < 3600 and seconds % 60 == 0:
        return f"{seconds // 60} min"

    if seconds < 86400 and seconds % 3600 == 0:
        return f"{seconds // 3600} h"

    if seconds % 86400 == 0:
        return f"{seconds // 86400} d"

    return f"{seconds} s"


class ChartPanel:
    """The Timeline tab of one browser tab: widgets, data and click-through."""

    def __init__(self, page):
        self.page = page
        self.service = TimelineService(page.session)
        self.container = None
        self.summary = None
        self.chart = None
        self.note = None
        self.refresh_button = None
        self.reset_button = None
        self._seq = 0  # numbers refresh calls; only the newest may draw

    # ---- building ---------------------------------------------------------

    def build(self, container=None):
        """Create the panel (inside the drawer's Timeline tab when given)."""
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
            .mark("chart-panel")
        )
        self.container.chart_panel = self

        with self.container:
            with ui.row().classes(
                "w-full items-center no-wrap gap-2 pb-1"
            ).style("min-height: 0;"):
                self.summary = (
                    ui.label("No timeline yet.")
                    .classes("text-xs lv-muted grow")
                    .mark("chart-summary")
                )
                self.refresh_button = (
                    ui.button(
                        "Refresh",
                        icon="refresh",
                        on_click=self.refresh_clicked,
                    )
                    .props("flat dense no-caps size=sm")
                    .mark("chart-refresh")
                    .tooltip("Read the timeline again")
                )
                self.reset_button = (
                    ui.button(
                        "Reset time range",
                        icon="restart_alt",
                        on_click=self.reset_clicked,
                    )
                    .props("flat dense no-caps size=sm")
                    .mark("chart-reset-zoom")
                    .tooltip("Clear the From and To times")
                )

            self.chart = (
                ui.echart(build_echarts_option([], {}, dark=self._dark()))
                .classes("w-full grow")
                .style("min-height: 140px;")
                .mark("timeline-chart")
            )
            self.chart.chart_panel = self

            self.note = (
                ui.label("")
                .classes("text-xs lv-muted")
                .mark("chart-note")
            )
            self.note.set_visibility(False)

        ui.add_body_html(_TIMELINE_JS)
        ui.on("lv-chart-click", self._browser_click)
        ui.on("lv-chart-brush", self._browser_brush)

        try:
            self.chart.client.run_javascript(
                f"window.__lvTimelineBind({self.chart.id})"
            )
        except Exception:  # never let browser plumbing break the page
            pass

    # ---- state ------------------------------------------------------------

    def is_active(self):
        """True while the inspector drawer is open on the Timeline tab."""
        drawer = getattr(self.page, "bottom_drawer", None)

        if drawer is None or not getattr(drawer, "visible", False):
            return False

        tabs = getattr(drawer, "tabs", None)

        if tabs is not None:
            return tabs.value == "chart"

        state = getattr(self.page, "settings_state", None)

        return getattr(state, "drawer_tab", None) == "chart"

    def _dark(self):
        """The chart's colour mode (the saved dark / light choice)."""
        theme = getattr(self.page, "theme", None)

        if theme is None:
            return False

        if getattr(theme, "mode", "system") == "dark":
            return True

        return getattr(getattr(theme, "dark", None), "value", None) is True

    # ---- refreshing -------------------------------------------------------

    def schedule_refresh(self):
        """Ask for a fresh read; only while the Timeline tab is showing.

        Any read still running is cancelled first, and only the newest answer
        is drawn (a filter changed twice quickly shows the last result).
        """
        if not self.is_active() or self.chart is None:
            self.service.cancel()
            return

        self.service.cancel()
        self._seq += 1
        seq = self._seq
        background_tasks.create(self._scheduled(seq), name="timeline refresh")

    async def _scheduled(self, seq):
        filter_text = getattr(self.page.log_grid, "filter", "")

        try:
            result = await run.io_bound(self.service.query, filter_text)
        except Exception:
            if seq == self._seq:
                self._show_problem("The timeline could not be read. Try again.")
            return

        if seq != self._seq:
            return  # a newer refresh decides

        if result.cancelled:
            return

        self.render(result)

    async def refresh(self):
        """Read the timeline now and draw it (the Refresh button and tests)."""
        if self.chart is None:
            return

        self.service.cancel()
        self._seq += 1
        seq = self._seq
        filter_text = getattr(self.page.log_grid, "filter", "")

        try:
            result = await run.io_bound(self.service.query, filter_text)
        except Exception:
            if seq == self._seq:
                self._show_problem("The timeline could not be read. Try again.")
            return

        if seq != self._seq or result.cancelled:
            return

        self.render(result)

    async def refresh_clicked(self, _event=None):
        await self.refresh()

    # ---- drawing -----------------------------------------------------------

    def _empty_option(self):
        return build_echarts_option([], {}, dark=self._dark())

    def _show_problem(self, text):
        self.summary.set_text("The timeline is not available.")
        self.note.set_text(text)
        self.note.set_visibility(True)
        self.chart._props["options"] = self._empty_option()
        self.chart.update()

    def render(self, result):
        """Draw one ``TimelineResult`` (empty, error or real buckets)."""
        if self.chart is None or self.summary is None:
            return

        if result.cancelled:
            return

        if result.error:
            self._show_problem(result.error)
            return

        if result.total_timed:
            self.summary.set_text(
                f"{result.total_timed:,} timed rows · "
                f"{_bucket_text(result.bucket_seconds)} buckets"
            )
            self.note.set_text("")
            self.note.set_visibility(False)
        else:
            self.summary.set_text("No timed rows in this view.")
            self.note.set_text(
                "No rows with a time match the current filter. "
                "Rows without a time are not drawn."
            )
            self.note.set_visibility(True)

        options = build_echarts_option(
            result.buckets, result.series, dark=self._dark()
        )
        self.chart._props["options"] = options
        self.chart.update()

    # ---- click-through and brush ------------------------------------------

    async def handle_bar_click(self, bucket):
        """Click a bar: jump the grid to that bucket's time (and pin it)."""
        bucket = str(bucket or "").strip()

        if not bucket:
            return

        jump_input = getattr(self.page, "jump_input", None)

        if jump_input is not None and not getattr(jump_input, "is_deleted", False):
            jump_input.set_value(bucket)

        await self.page.jump_to_time_text(bucket)

    async def handle_range_select(self, start, end):
        """Brush a range: fill From / To and apply the filter."""
        start = str(start or "").strip()
        end = str(end or "").strip()

        if not start or not end:
            return

        if start > end:
            start, end = end, start

        self.page.from_input.set_value(start)
        self.page.to_input.set_value(end)
        await self.page.apply_filter()

    async def reset_clicked(self, _event=None):
        """Clear the From / To boxes and show the whole time span again."""
        self.page.from_input.set_value("")
        self.page.to_input.set_value("")
        await self.page.apply_filter()

    # ---- browser events ----------------------------------------------------

    async def _browser_click(self, event):
        args = event.args if isinstance(event.args, dict) else {}
        bucket = args.get("bucket")

        if isinstance(bucket, str) and bucket.strip():
            await self.handle_bar_click(bucket)

    async def _browser_brush(self, event):
        args = event.args if isinstance(event.args, dict) else {}
        start = args.get("start")
        end = args.get("end")

        if isinstance(start, str) and isinstance(end, str):
            await self.handle_range_select(start, end)


__all__ = ["ChartPanel", "TimelineResult", "TimelineService"]
