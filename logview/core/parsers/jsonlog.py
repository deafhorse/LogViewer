# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""JSON-lines log parser (named jsonlog to avoid shadowing the stdlib json module)."""

import json


class JSONLogParser:
    name = "JSON"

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
