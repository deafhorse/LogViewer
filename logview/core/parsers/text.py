# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Plain-text log parser.

A line is read as:  [whitespace] [ "[" ] [time stamp] [ "]" ] words...
Level rule: the level is the first known level word among the first 4 words
after the time stamp (or the first 4 words of the line when there is no time
stamp).  The first word may be in any case; words 2-4 count only when fully
UPPER-case (so "connection error from peer" stays INFO, while
"2026-12-02 10:15:03,123 [main] ERROR com.x" is ERROR).  A word may be wrapped
in "[ ]" or end with ":"; separators like "-" and "|" are not words.  A level
word further right does not count (B9).  The time stamp is kept even when
there is no level (B2).  The message is always the whole raw line.

The scan is a bounded token loop (at most 4 words are looked at), so very long
lines cost linear time.
"""

import re

from . import timestamps

LEVEL_WORDS = (
    "TRACE", "DEBUG", "VERBOSE", "INFO", "NOTICE",
    "WARNING", "WARN", "ERROR", "CRITICAL", "FATAL",
)

# Kept for plugin compatibility, not used by the built-in parsers.
# Old logp.py regex with its old semantics: use LOG_RE.search(line); the level
# is any level word anywhere in the line.
LOG_RE = re.compile(
    r"(?P<timestamp>\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d"
    r"(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d)?)?"
    r".*?\b(?P<level>TRACE|DEBUG|INFO|NOTICE|WARN|WARNING|"
    r"ERROR|CRITICAL|FATAL)\b",
    re.I,
)

# Use as _LEAD_RE.match(line, pos) with pos = index of the first non-blank
# character (the parser skips the leading whitespace itself: a "\s*" here
# could backtrack quadratically on very long blank lines).
_LEAD_RE = re.compile(
    r"(?:\[[ \t]*)?"
    r"(?P<timestamp>" + timestamps.TIMESTAMP_PATTERN + r")(?:[ \t]*\])?",
    re.I,
)

_WORD_RE = re.compile(r"[^\s|]+")
# The word inside a token: "[ERROR]", "ERROR:", "WARNING[1]" -> the name part.
_NAME_RE = re.compile(r"\w+")
_LEVEL_SET = frozenset(LEVEL_WORDS)
_MAX_WORDS = 4


def find_level(text, start=0):
    """The level word (upper-case) among the first 4 words of ``text`` (read
    from index ``start``), or None."""
    count = 0

    for token in _WORD_RE.finditer(text, start):
        chunk = token.group()

        if chunk.isalnum():
            word = chunk                  # the common case: the token is the word
        else:
            found = _NAME_RE.search(chunk)

            if not found:
                continue                  # separators ("-", "[", "|") are no words

            word = found.group()

        count += 1

        if word in _LEVEL_SET:
            return word

        if count == 1:
            upper = word.upper()
            if upper in _LEVEL_SET:
                return upper

        if count >= _MAX_WORDS:
            break

    return None


class TextLogParser:
    name = "Text"

    def __init__(self, now=None):
        self.now = now

    def parse(self, line, source):
        line = line.rstrip("\r\n")

        if not line:
            return None

        fast = timestamps.fast_iso_prefix(line)

        if fast is not None:
            timestamp, pos = fast
            # line[pos] is guaranteed to be ' '; check for an immediate level token
            start = pos + 1
            end = line.find(" ", start, start + 10)
            if end != -1:
                word = line[start:end]
                if word in _LEVEL_SET:
                    return timestamp, word, source, line
            elif len(line) - start <= 8:
                word = line[start:]
                if word in _LEVEL_SET:
                    return timestamp, word, source, line
            return timestamp, find_level(line, pos) or "INFO", source, line

        # most lines start with a non-blank: no stripped copy of the line
        pos = len(line) - len(line.lstrip()) if line[0].isspace() else 0
        match = _LEAD_RE.match(line, pos)

        timestamp = None

        if match:
            timestamp = timestamps.from_match(match, self.now)
            pos = match.end()

        return timestamp, find_level(line, pos) or "INFO", source, line
