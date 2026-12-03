# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Syslog lines: ``Mon dd HH:MM:SS host prog[pid]: message``.

``[pid]`` is optional.  The host must not be a level word (``Dec  2 10:15:03
ERROR something: x`` is a plain text line, not syslog).  The level is a level
word at the very start of the message followed by ``:`` (``ERROR: ...``,
``debug: ...``), upper-cased; without one the level is INFO.  The message is
the whole raw line.
"""

import re

from . import timestamps
from .text import LEVEL_WORDS, TextLogParser

SYSLOG_RE = re.compile(
    r"(?P<timestamp>" + timestamps.SYSLOG_PATTERN + r")[ \t]+"
    r"(?!(?:" + "|".join(LEVEL_WORDS) + r")[ \t])"
    r"(?P<host>[^\s:]+)[ \t]+"
    r"(?P<prog>[^\s:\[]+)(?:\[\d+\])?:(?P<msg>.*)",
    re.I,
)

MSG_LEVEL_RE = re.compile(
    r"\s*(?P<level>" + "|".join(LEVEL_WORDS) + r")[ \t]*:",
    re.I,
)


# Records mode (the app) also reads the short syslog severity names.
MSG_LEVEL_EXT_RE = re.compile(
    r"\s*(?P<level>" + "|".join(LEVEL_WORDS + ("ERR", "CRIT", "EMERG", "ALERT"))
    + r")[ \t]*:",
    re.I,
)


class SyslogParser:
    name = "Syslog"

    def __init__(self, now=None):
        self.now = now
        self.fallback = TextLogParser(now)

    def detect(self, line):
        """Cheap test: does this line look like a syslog line?"""
        return SYSLOG_RE.match(line) is not None

    def parse_strict(self, line, source, short_levels=False):
        """Row for a syslog line, or None if the line is not one.
        ``short_levels`` (records mode, see ``parse_record``): ``err:``,
        ``crit:``, ``emerg:`` and ``alert:`` at the start of the message are
        levels too (``ERR`` and ``CRIT`` are written out by the loader)."""
        match = SYSLOG_RE.match(line)

        if not match:
            return None

        level_match = (MSG_LEVEL_EXT_RE if short_levels else MSG_LEVEL_RE).match(
            match.group("msg")
        )
        level = level_match.group("level").upper() if level_match else "INFO"

        return (
            timestamps.from_match(match, self.now),
            level,
            source,
            line.rstrip("\r\n"),
        )

    def parse(self, line, source):
        return self.parse_strict(line, source) or self.fallback.parse(line, source)

    def parse_record(self, line, source):
        """Records mode (the loader only): ``(row, extra, structured)`` with
        the short syslog level names recognised (see ``parse_strict``)."""
        row = self.parse_strict(line, source, True) or self.fallback.parse(
            line, source
        )

        return row, None, False
