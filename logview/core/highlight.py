# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Highlight rules without any window code.

Moved out of logp.py's HighlightManager. What stays in the UI: the colour
picker, Tk tag ids ("tag" / "tree_id" in logp.py's rule dicts) and turning the
spans below into text-widget tags.

The rule is a dict-compatible object: ``rule["expression"]``, ``rule["color"]``
and ``rule["enabled"]`` work like on logp.py's plain dict. Plain dicts are
accepted everywhere too (logp.py's rules carry an extra "tag" key).
"""

import re
from dataclasses import dataclass
from functools import lru_cache


@dataclass
class HighlightRule:
    """One highlight rule (no Tk ids). Dict-style read access for compatibility."""

    expression: str
    color: str
    enabled: bool = True

    def __getitem__(self, key):
        if key in ("expression", "color", "enabled"):
            return getattr(self, key)
        raise KeyError(key)

    def __setitem__(self, key, value):
        if key not in ("expression", "color", "enabled"):
            raise KeyError(key)
        setattr(self, key, value)

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default


def conditions(node):
    """All ("COND", field, operator, pattern) leaves of a filter tree, in expression order."""
    if node is None:
        return []

    if node[0] == "COND":
        return [node]

    if node[0] == "NOT":  # app filter language: a left-out text is not coloured
        return []

    return (
        conditions(node[1])
        + conditions(node[2])
    )


def regex(pattern):
    """Compiled, case-insensitive regex for a highlight pattern, or None.

    Not the same as logview.core.filter.wildcard.to_regex: that returns regex
    *source* text (not compiled), expects a str (this one converts with str()),
    and does not catch re.error (this one returns None). Output text is the same
    for strings, but the contract differs, so the two are kept separate.
    '*' -> '.*', '?' -> '.', everything else escaped.
    """
    parts = []

    for char in str(pattern):
        if char == "*":
            parts.append(".*")
        elif char == "?":
            parts.append(".")
        else:
            parts.append(re.escape(char))

    try:
        return re.compile(
            "".join(parts),
            re.I,
        )
    except re.error:
        return None


@lru_cache(maxsize=512)
def _piece(piece):
    """Regex for a part of a pattern without '*' ('?' = one character)."""
    return re.compile(
        "".join("." if c == "?" else re.escape(c) for c in piece), re.I
    )


def wildcard_spans(text, pattern):
    """The matches of a pattern that has a '*', as (start, end) pairs: the
    same matches as ``regex(pattern).finditer(text)`` (leftmost, longest
    within a line, none across a line break), found in linear time.  The
    regex ``a.*a.*a.*b`` backtracks for ages on a long line; this cuts the
    pattern at '*' and looks for the pieces one after the other."""
    pieces = pattern.split("*")
    first, last = pieces[0], pieces[-1]
    middle = [p for p in pieces[1:-1] if p]
    found = []
    base = 0

    for line in text.split("\n"):
        line_end = base + len(line)
        pos = base

        while pos <= line_end:
            if first:
                match = _piece(first).search(text, pos, line_end)

                if not match:
                    break

                start, cur = match.start(), match.end()
            else:
                start = cur = pos

            for piece in middle:
                match = _piece(piece).search(text, cur, line_end)

                if not match:
                    break

                cur = match.end()
            else:
                if last:
                    size = len(last)
                    end = -1

                    for at in range(line_end - size, cur - 1, -1):
                        if _piece(last).match(text, at, at + size):
                            end = at + size
                            break
                else:
                    end = line_end

                if end >= 0:
                    if end > start:
                        found.append((start, end))
                        pos = end
                    else:
                        pos = start + 1

                    continue

            break

        base = line_end + 1

    return found


def contrast(color):
    """Black or white text colour for a "#rrggbb" background."""
    try:
        color = color.lstrip("#")

        r = int(color[0:2], 16)
        g = int(color[2:4], 16)
        b = int(color[4:6], 16)

        brightness = (
            0.299 * r
            + 0.587 * g
            + 0.114 * b
        )

        return (
            "#000000"
            if brightness > 150
            else "#ffffff"
        )

    except Exception:
        return "#ffffff"


def spans(text, rules, filters):
    """What HighlightManager.apply colours: a list of (start, end, rule).

    start/end are character offsets into text. Order is exactly the order in
    which apply() adds tag ranges: rule by rule, condition by condition (in
    expression order), match by match. Disabled rules, rules whose expression
    does not parse and empty matches are skipped.

    Kept as in logp.py (bugs included): field names and '!=' are ignored - the
    pattern of every condition is highlighted anywhere in the text (B15).
    filters is an object with parse(expression), e.g. FilterEngine().
    """
    result = []

    for rule in rules:
        if not rule["enabled"]:
            continue

        try:
            ast = filters.parse(
                rule["expression"]
            )
        except Exception:
            continue

        for condition in conditions(ast):
            pattern = condition[3]

            if not pattern or condition[2] in ("<", "<=", ">", ">="):
                continue  # level>=WARNING has no text to colour

            text_pattern = str(pattern)

            if "*" in text_pattern and "\n" not in text_pattern:
                found = wildcard_spans(text, text_pattern)
            else:
                compiled = regex(pattern)

                if not compiled:
                    continue

                found = [
                    (m.start(), m.end())
                    for m in compiled.finditer(text)
                    if m.start() != m.end()
                ]

            for start, end in found:
                result.append((start, end, rule))

    return result
