# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""JSON-lines log parser (named jsonlog to avoid shadowing the stdlib json module)."""

import json
import math

from . import timestamps


_INT64 = 2 ** 63


def _storable_timestamp(value):
    """``(timestamp, unusable)``.  Text, a 64-bit integer and a finite float
    are kept.  Anything else (an object, a list, a boolean, a number too big
    for 64 bits, NaN, infinity) is no time: the timestamp is None (it must not
    sort above every real date) and ``unusable`` is the original value as
    text, for the message."""
    if value is None or isinstance(value, str):
        return value, None

    if isinstance(value, float):
        if math.isfinite(value):
            return value, None

        return None, str(value)

    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and -_INT64 <= value < _INT64
    ):
        return value, None

    try:
        return None, str(value)
    except ValueError:  # e.g. an int with thousands of digits
        return None, "(unreadable value)"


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
        timestamp, unusable = _storable_timestamp(
            timestamps.normalize_or_keep(timestamp, self.now)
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

        if unusable is not None:
            # not a time the database can sort: keep the value visible
            message = f"{message} [time: {unusable}]"

        return timestamp, level, source, message
