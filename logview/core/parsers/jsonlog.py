# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""JSON-lines log parser (named jsonlog to avoid shadowing the stdlib json module)."""

import json

from . import timestamps


class JSONLogParser:
    name = "JSON"

    def __init__(self, now=None):
        self.now = now

    def parse(self, line, source):
        line = line.rstrip("\r\n")

        if not line:
            return None

        try:
            obj = json.loads(line)
        except Exception:
            return None

        if not isinstance(obj, dict):
            return None

        timestamp = (
            obj.get("timestamp")
            or obj.get("@timestamp")
            or obj.get("time")
        )

        # A recognised time string is stored in the canonical format; anything
        # else (numbers, unknown formats) is kept unchanged (epoch: step 3.2).
        timestamp = timestamps.normalize_or_keep(timestamp, self.now)

        level = str(
            obj.get("level")
            or obj.get("severity")
            or "INFO"
        ).upper()

        message = str(
            obj.get("message")
            or obj.get("msg")
            or line
        )

        return timestamp, level, source, message
