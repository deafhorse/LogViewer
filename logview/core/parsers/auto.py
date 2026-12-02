# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Auto-detecting parser: JSON for lines starting with '{', otherwise text."""

from .jsonlog import JSONLogParser
from .text import TextLogParser


class AutoParser:
    name = "Auto Detect"

    def __init__(self):
        self.json = JSONLogParser()
        self.text = TextLogParser()

    def parse(self, line, source):
        if line.lstrip().startswith("{"):
            result = self.json.parse(line, source)

            if result:
                return result

        return self.text.parse(line, source)
