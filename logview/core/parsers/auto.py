# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Auto-detecting parser, decided per line:
JSON (line starts with '{' and parses) -> Asterisk -> Syslog -> plain text."""

from .asterisk import AsteriskParser
from .jsonlog import JSONLogParser
from .syslog import SyslogParser
from .text import TextLogParser


class AutoParser:
    name = "Auto Detect"

    def __init__(self, now=None):
        self.json = JSONLogParser(now)
        self.asterisk = AsteriskParser(now)
        self.syslog = SyslogParser(now)
        self.text = TextLogParser(now)

    def parse(self, line, source):
        if line.lstrip().startswith("{"):
            result = self.json.parse(line, source)

            if result:
                return result

        result = self.asterisk.parse_strict(line, source)

        if result:
            return result

        result = self.syslog.parse_strict(line, source)

        if result:
            return result

        return self.text.parse(line, source)
