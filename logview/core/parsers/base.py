# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The parser contract.

A parser is any object with:

    name                      optional str shown in the parser list
                              (default: the class name)
    parse(line, source)       required; returns (timestamp, level, source, message)
                              or None to skip the line
    parse_lines(lines, source)  optional hook used by the source manager;
                              yields rows for a whole iterable of lines at once
                              (for multi-line formats)

Plugins need not inherit from anything; this Protocol only documents the contract.
"""

from typing import Protocol, runtime_checkable


@runtime_checkable
class LogParser(Protocol):
    """Required interface of a log parser (parse_lines is optional)."""

    def parse(self, line, source):
        """Return (timestamp, level, source, message) or None."""
        ...


def plain_text_row(line, source):
    """The row for a line that its parser could not read: no time, level
    INFO, the raw text as the message (made safe for the database).  None for
    a blank line."""
    from logview.core.storage import sanitize_text

    text = sanitize_text(line.rstrip("\r\n"))

    if not text:
        return None

    return None, "INFO", source, text
