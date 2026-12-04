# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Chart numbers: log rows -> per-minute buckets of level counts + highlight overlays.

Faithful copy of logp.py's ChartData. In logp.py the level colours live in the
UI class LineGraph.COLORS; here they are the module constant LEVEL_COLORS
(same values) so that the core does not depend on any UI code.
"""

import math
import re
from datetime import datetime

from .levels import rank_of

LEVEL_COLORS = {
    "TRACE": "#9b59b6",
    "DEBUG": "#3498db",
    "INFO": "#2ecc71",
    "VERBOSE": "#95a5a6",  # Phase 3.1 (Asterisk)
    "NOTICE": "#1abc9c",
    "SECURITY": "#d35400",  # Phase 3.1 (Asterisk)
    "WARN": "#f39c12",
    "WARNING": "#f39c12",
    "ERROR": "#e74c3c",
    "CRITICAL": "#c0392b",
    "FATAL": "#8e0000",
}


class ChartData:
    TIME_RE = re.compile(
        r"(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d)"
    )

    def __init__(self, rows, highlights=None, filters=None):
        self.rows = rows
        self.highlights = highlights or []
        self.filters = filters

    def build(self):
        result = {}

        active = [
            rule
            for rule in self.highlights
            if rule.get("enabled")
        ]

        parsed = {}

        for rule in active:
            try:
                parsed[id(rule)] = self.filters.parse(
                    rule["expression"]
                )
            except Exception:
                continue

        for row in self.rows:
            match = self.TIME_RE.match(
                str(row["timestamp"] or "")
            )

            if not match:
                continue

            bucket = (
                f"{match.group(1)} "
                f"{match.group(2)}"
            )

            result.setdefault(bucket, {})

            # Always draw the normal level series.
            level = (row["level"] or "INFO").upper()

            key = (
                "level",
                level,
                level,
                LEVEL_COLORS.get(
                    level,
                    "#607d8b",
                ),
            )

            result[bucket][key] = (
                result[bucket].get(key, 0) + 1
            )

            # Overlay matching highlights.
            if self.filters:
                for index, rule in enumerate(active):
                    ast = parsed.get(id(rule))

                    if ast is None:
                        continue

                    if self.filters.matches(ast, row):
                        key = (
                            "highlight",
                            index,
                            rule["expression"],
                            rule["color"],
                        )

                        result[bucket][key] = (
                            result[bucket].get(key, 0) + 1
                        )

        return result


MAX_TIMELINE_BUCKETS = 2000
"""Largest number of bars the timeline targets; a wider span takes bigger steps."""

BUCKET_STEPS = (1, 5, 10, 30, 60, 300, 900, 3600, 21600, 86400)
"""Bucket sizes offered to the timeline, in seconds (1 s .. 1 day)."""

_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
_SHORT_TIME_FORMAT = "%Y-%m-%d %H:%M"
_DATE_FORMAT = "%Y-%m-%d"


def _parse_time_prefix(value):
    """The date-time at the start of a stored timestamp, or None.

    Stored times are ``YYYY-MM-DD HH:MM:SS.mmm``; an ISO ``T`` separator is
    accepted too.  A date alone is read as midnight.
    """
    if not isinstance(value, str):
        return None

    text = value.strip().replace("T", " ")

    for fmt, size in (
        (_TIME_FORMAT, 19),
        (_SHORT_TIME_FORMAT, 16),
        (_DATE_FORMAT, 10),
    ):
        try:
            return datetime.strptime(text[:size], fmt)
        except ValueError:
            continue

    return None


def choose_bucket_seconds(min_ts, max_ts, max_buckets=MAX_TIMELINE_BUCKETS):
    """The smallest bucket size that keeps a span at or under ``max_buckets``.

    The span is read from the canonical prefixes of ``min_ts`` and ``max_ts``.
    A span that is empty, reversed or cannot be read uses one minute (60 s),
    the size a small log usually looks best with.  Very wide spans (several
    years) take a whole multiple of one day.
    """
    start = _parse_time_prefix(min_ts)
    end = _parse_time_prefix(max_ts)

    if start is None or end is None:
        return 60

    try:
        limit = int(max_buckets)
    except (TypeError, ValueError, OverflowError):
        limit = MAX_TIMELINE_BUCKETS

    if limit <= 0:
        limit = MAX_TIMELINE_BUCKETS

    span = (end - start).total_seconds()

    if span <= 0:
        return 60

    for step in BUCKET_STEPS:
        if span / step <= limit:
            return step

    days = math.ceil(span / limit / 86400)

    return max(days, 1) * 86400


def bucket_sql_expr(bucket_seconds):
    """A pure SQLite expression that maps ``timestamp`` to a bucket label.

    Every label is sortable text: ``YYYY-MM-DD HH:MM:SS`` for sub-minute and
    minute-multiple steps, ``YYYY-MM-DD HH:MM`` for one minute, and
    ``YYYY-MM-DD`` for whole days (the first day of the bucket).  Only
    SQLite's own ``substr`` / ``strftime`` / ``CAST`` are used, so the same
    text works on every supported SQLite build.
    """
    try:
        step = int(bucket_seconds)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(
            "The bucket size must be a whole number of seconds."
        ) from None

    if step <= 0:
        raise ValueError("The bucket size must be more than zero seconds.")

    if step == 1:
        return "substr(timestamp, 1, 19)"

    if step == 60:
        return "substr(timestamp, 1, 16)"

    if step == 3600:
        return "substr(timestamp, 1, 13) || ':00'"

    if step == 86400:
        return "substr(timestamp, 1, 10)"

    if step % 86400 == 0:
        return (
            "strftime('%Y-%m-%d', (CAST(strftime('%s', "
            "substr(timestamp, 1, 10) || ' 00:00:00') AS INTEGER) / "
            f"{step}) * {step}, 'unixepoch')"
        )

    return (
        "strftime('%Y-%m-%d %H:%M:%S', (CAST(strftime('%s', "
        "substr(timestamp, 1, 19)) AS INTEGER) / "
        f"{step}) * {step}, 'unixepoch')"
    )


_CHART_COLORS = {
    False: {
        "text": "#1c2733",
        "muted": "#5d6b78",
        "split": "#d5dde5",
        "tooltip_bg": "#ffffff",
        "tooltip_border": "#d5dde5",
    },
    True: {
        "text": "#e6edf3",
        "muted": "#9aa8b5",
        "split": "#2d3945",
        "tooltip_bg": "#171f27",
        "tooltip_border": "#2d3945",
    },
}
_DEFAULT_LEVEL_COLOR = "#607d8b"


def _series_order(name):
    """Least severe first: the most severe levels sit on top of the stack."""
    return (rank_of(str(name)), str(name))


def build_echarts_option(buckets, series_by_level, dark=False):
    """The ECharts option of the timeline: one stacked bar series per level.

    ``series_by_level`` maps a level to one count per bucket.  The series are
    ordered by severity (least severe at the bottom of the stack, so ERROR and
    FATAL stay visible at the top) and coloured with ``LEVEL_COLORS``.  The
    option carries a tooltip, a legend, a zoomed slider plus mouse-wheel zoom
    and a brush tool for dragging a time range on the x-axis.  ``dark`` picks
    text, split-line and tooltip colours that read on the dark theme.
    """
    buckets = [str(bucket) for bucket in (buckets or [])]
    palette = _CHART_COLORS[bool(dark)]
    raw_series = series_by_level or {}
    ordered = sorted(raw_series.items(), key=lambda item: _series_order(item[0]))

    series = []

    for name, values in ordered:
        counts = [0] * len(buckets)
        values = list(values or [])

        for index, value in enumerate(values[: len(buckets)]):
            try:
                counts[index] = int(value)
            except (TypeError, ValueError, OverflowError):
                counts[index] = 0

        series.append(
            {
                "name": str(name),
                "type": "bar",
                "stack": "total",
                "emphasis": {"focus": "series"},
                "itemStyle": {
                    "color": LEVEL_COLORS.get(
                        str(name).upper(), _DEFAULT_LEVEL_COLOR
                    )
                },
                "barMaxWidth": 30,
                "data": counts,
            }
        )

    return {
        "backgroundColor": "transparent",
        "animation": False,
        "tooltip": {
            "trigger": "axis",
            "axisPointer": {"type": "shadow"},
            "backgroundColor": palette["tooltip_bg"],
            "borderColor": palette["tooltip_border"],
            "textStyle": {"color": palette["text"]},
        },
        "legend": {
            "type": "scroll",
            "top": 0,
            "data": [item["name"] for item in series],
            "textStyle": {"color": palette["muted"]},
        },
        "grid": {
            "left": 12,
            "right": 18,
            "top": 34,
            "bottom": 58,
            "containLabel": True,
        },
        "xAxis": {
            "type": "category",
            "data": buckets,
            "boundaryGap": True,
            "axisTick": {"alignWithLabel": True},
            "axisLine": {"lineStyle": {"color": palette["split"]}},
            "axisLabel": {"hideOverlap": True, "color": palette["muted"]},
        },
        "yAxis": {
            "type": "value",
            "minInterval": 1,
            "axisLabel": {"color": palette["muted"]},
            "splitLine": {"lineStyle": {"color": palette["split"]}},
        },
        "dataZoom": [
            {"type": "inside", "xAxisIndex": 0, "filterMode": "none"},
            {
                "type": "slider",
                "xAxisIndex": 0,
                "filterMode": "none",
                "height": 18,
                "bottom": 6,
                "borderColor": palette["split"],
                "textStyle": {"color": palette["muted"]},
                "dataBackground": {
                    "lineStyle": {"color": palette["muted"]},
                    "areaStyle": {"color": palette["split"]},
                },
            },
        ],
        "toolbox": {
            "right": 8,
            "top": 0,
            "iconStyle": {"borderColor": palette["muted"]},
            "feature": {
                "brush": {
                    "type": ["rect", "clear"],
                    "xAxisIndex": "all",
                    "brushMode": "single",
                    "title": {
                        "rect": "Select a time range",
                        "clear": "Clear the selection",
                    },
                }
            },
        },
        "series": series,
    }
