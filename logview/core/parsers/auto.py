# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Auto-detecting parser, decided per line:
JSON (line starts with '{' and parses) -> Asterisk -> Syslog -> plain text.

Speed: the detection stays per line (so a mixed file gives exactly the same
rows as before), but a line only reaches a parser when a cheap test says the
parser could possibly accept it: the JSON parser needs a first non-blank
character '{', the Asterisk expression starts with '['.  Everything else goes
straight on, so a plain text line costs one syslog test and the text parser.
"""

from .asterisk import AsteriskParser
from .base import plain_text_row
from .jsonlog import JSONLogParser
from .syslog import SyslogParser
from .text import TextLogParser

# Exact set of first characters that can start a Syslog month name under re.I
# (ASCII month initials in both cases plus U+017F LATIN SMALL LETTER LONG S).
_SYSLOG_FIRST = frozenset("JFMASONDjfmasond\u017f")


class AutoParser:
    name = "Auto Detect"

    def __init__(self, now=None):
        self.json = JSONLogParser(now)
        self.asterisk = AsteriskParser(now)
        self.syslog = SyslogParser(now)
        self.text = TextLogParser(now)

    def parse(self, line, source):
        first = line[:1]

        # str.lstrip() strips exactly the characters for which isspace() is true
        if first == "{" or (first.isspace() and line.lstrip().startswith("{")):
            result = self.json.parse(line, source)

            if result:
                return result

        if first == "[":
            result = self.asterisk.parse_strict(line, source)

            if result:
                return result

        if first in _SYSLOG_FIRST:
            result = self.syslog.parse_strict(line, source)

            if result:
                return result

        return self.text.parse(line, source)

    def parse_record(self, line, source):
        """Records mode (the loader only): ``(row, extra, structured)``.
        ``structured`` is True for a JSON line (a complete record of its own,
        with ``extra`` = its other fields); for every other line ``extra`` is
        None.  Text order of detection is the same as in ``parse``; the only
        difference is the JSON epoch time (see ``JSONLogParser.parse_record``)."""
        first = line[:1]

        if first == "{" or (first.isspace() and line.lstrip().startswith("{")):
            result = self.json.parse_record(line, source)

            if result[0]:
                return result

        if first == "[":
            row = self.asterisk.parse_strict(line, source)

            if row:
                return row, None, False

        if first in _SYSLOG_FIRST:
            row = self.syslog.parse_strict(line, source, True)

            if row:
                return row, None, False

        return self.text.parse(line, source), None, False

    handles_bad_lines = True
    """``parse_lines`` accepts ``on_bad_line`` (see below); the loader checks
    this attribute."""

    def parse_lines(self, lines, source, on_bad_line=None):
        """Rows for many lines (blank lines give no row).  Same rows as
        calling ``parse`` per line; it only saves the call overhead in the
        loader.  A line that makes ``parse`` raise does not stop the file: it
        becomes a plain INFO row without time (``plain_text_row``) and
        ``on_bad_line()`` (if given) is called once for it."""
        parse = self.parse

        for line in lines:
            try:
                row = parse(line, source)
            except Exception:
                row = plain_text_row(line, source)

                if on_bad_line is not None:
                    on_bad_line()

            if row:
                yield row
