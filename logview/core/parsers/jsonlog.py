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


_CONSUMED = frozenset((
    "timestamp", "@timestamp", "time", "level", "severity", "message", "msg",
))
"""Keys the parser already shows as time, level and message."""


def _extra_json(obj):
    """Compact JSON text of the fields that are not time / level / message,
    or None when there are none (or they cannot be written)."""
    extra = {k: v for k, v in obj.items() if k not in _CONSUMED}

    if not extra:
        return None

    try:
        text = json.dumps(extra, separators=(",", ":"), ensure_ascii=False)
    except Exception:
        return None

    if text.isascii():
        return text

    from logview.core.storage import sanitize_text

    return sanitize_text(text)


class JSONLogParser:
    name = "JSON"

    def __init__(self, now=None):
        self.now = now

    def parse(self, line, source):
        return self._build(line, source, False)[0]

    def parse_record(self, line, source):
        """Records mode (used by the loader only): ``(row, extra, True)`` or
        ``(None, None, False)`` for a line that is no JSON object.  Differs
        from ``parse`` in two ways: a number of seconds / ms / us / ns since
        1970 in the time field becomes a canonical local time (years 2000-2100
        only), and ``extra`` is the compact JSON text of the other fields (None
        when there are none).  ``parse`` keeps its old output."""
        row, extra = self._build(line, source, True)

        return row, extra, row is not None

    def _build(self, line, source, records):
        line = line.rstrip("\r\n")

        if not line:
            return None, None

        try:
            obj = json.loads(line)
        except Exception:
            return None, None

        if not isinstance(obj, dict):
            return None, None

        timestamp = (
            obj.get("timestamp")
            or obj.get("@timestamp")
            or obj.get("time")
        )

        if records:
            converted = timestamps.epoch_to_canonical(timestamp)

            if converted is not None:
                timestamp = converted

        # A recognised time string is stored in the canonical format; anything
        # else (other numbers, unknown formats) is kept unchanged.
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

        extra = _extra_json(obj) if records else None

        return (timestamp, level, source, message), extra
