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

            if not pattern:
                continue

            compiled = regex(pattern)

            if not compiled:
                continue

            for match in compiled.finditer(text):
                if match.start() == match.end():
                    continue

                result.append(
                    (match.start(), match.end(), rule)
                )

    return result
