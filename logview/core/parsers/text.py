# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Plain-text log parser and the regex it uses."""

import re

LOG_RE = re.compile(
    r"(?P<timestamp>\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d"
    r"(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d)?)?"
    r".*?\b(?P<level>TRACE|DEBUG|INFO|NOTICE|WARN|WARNING|"
    r"ERROR|CRITICAL|FATAL)\b",
    re.I,
)


class TextLogParser:
    name = "Text"

    def parse(self, line, source):
        line = line.rstrip("\r\n")

        if not line:
            return None

        match = LOG_RE.search(line)

        timestamp = match.group("timestamp") if match else None
        level = match.group("level").upper() if match else "INFO"

        return timestamp, level, source, line
