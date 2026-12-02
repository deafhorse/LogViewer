# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Asterisk log lines: ``[<time>] LEVEL[pid][C-xxxxxxxx] file.c: message``.

<time> is ISO (``2026-12-02 10:15:03``) or syslog style (``Dec  2 10:15:03``),
optionally with a fraction.  The level is a known upper-case level word right
after ``] `` with ``[`` straight after it (DEBUG, VERBOSE, NOTICE, WARNING,
ERROR, SECURITY, DTMF and the shared text levels).  Any other word
(``GET[/index]``) is not Asterisk.  The message is the whole raw line.
"""

import re

from . import timestamps
from .text import LEVEL_WORDS, TextLogParser

# Known levels only, upper-case, with "[" straight after the word.
ASTERISK_LEVELS = ("DEBUG", "VERBOSE", "NOTICE", "WARNING", "ERROR",
                   "SECURITY", "DTMF") + tuple(
    word for word in LEVEL_WORDS
    if word not in ("DEBUG", "VERBOSE", "NOTICE", "WARNING", "ERROR"))

ASTERISK_RE = re.compile(
    r"\[(?P<timestamp>" + timestamps.TIMESTAMP_PATTERN + r")\] +"
    r"(?P<level>(?-i:" + "|".join(ASTERISK_LEVELS) + r"))\[",
    re.I,
)


class AsteriskParser:
    name = "Asterisk"

    def __init__(self, now=None):
        self.now = now
        self.fallback = TextLogParser(now)

    def detect(self, line):
        """Cheap test: does this line look like an Asterisk log line?"""
        return ASTERISK_RE.match(line) is not None

    def parse_strict(self, line, source):
        """Row for an Asterisk line, or None if the line is not one."""
        match = ASTERISK_RE.match(line)

        if not match:
            return None

        return (
            timestamps.from_match(match, self.now),
            match.group("level").upper(),
            source,
            line.rstrip("\r\n"),
        )

    def parse(self, line, source):
        return self.parse_strict(line, source) or self.fallback.parse(line, source)
