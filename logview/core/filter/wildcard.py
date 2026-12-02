# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Wildcard helpers for the filter language ('*' = any text, '?' = one character).

logp.py has TWO different wildcard behaviours, kept here exactly as they are
(Phase 2 moves code, it does not change it). Unifying them is Phase 3.3.

1. to_like_pattern()  - used by the SQL side (to_sql.py).
   Builds a SQL LIKE pattern. A value without '*' or '?' is wrapped in '%...%'
   by the caller (substring match); a value WITH a wildcard is NOT wrapped, so
   it must match the WHOLE column value (anchored at both ends).
   LIKE is case-insensitive for ASCII letters only.

2. to_regex()         - used by the Python side (match.py).
   Builds a regular expression that is applied with re.search(..., re.I), i.e.
   UNANCHORED: 'a*b' matches anywhere inside the value, with or without
   wildcards. Case-insensitive for all of Unicode.

Consequence (bug B6): the same filter can match different rows in SQL and in
matches(), e.g. 'source=*sip' and 'source=sip*' are anchored in SQL but not in
matches(); and non-ASCII letters fold case only in matches() (B12).
"""

import re


def has_wildcard(pattern):
    """True if the pattern contains '*' or '?'."""
    return "*" in pattern or "?" in pattern


def to_like_pattern(value):
    """SQL side: escape LIKE specials, then map '*' -> '%' and '?' -> '_'.

    The result is meant for ``LIKE ? ESCAPE '\\'``. No '%' wrapping is done
    here; the caller adds '%...%' only when the value has no wildcard.
    """
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
        .replace("*", "%")
        .replace("?", "_")
    )


def to_regex(pattern):
    """Python side: regex source for ``re.search(regex, text, re.I)``.

    With a wildcard: '*' -> '.*', '?' -> '.', every other character escaped
    one by one. Without a wildcard: the whole pattern escaped. Never anchored
    (unlike to_like_pattern), and '.' does not match a newline.
    """
    if has_wildcard(pattern):
        parts = []

        for char in pattern:
            if char == "*":
                parts.append(".*")
            elif char == "?":
                parts.append(".")
            else:
                parts.append(re.escape(char))

        return "".join(parts)

    return re.escape(pattern)
