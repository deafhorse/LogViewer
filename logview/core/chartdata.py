# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Chart numbers: log rows -> per-minute buckets of level counts + highlight overlays.

Faithful copy of logp.py's ChartData. In logp.py the level colours live in the
UI class LineGraph.COLORS; here they are the module constant LEVEL_COLORS
(same values) so that the core does not depend on any UI code.
"""

import re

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
