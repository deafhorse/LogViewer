# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Filter tree + one row -> True/False (Python-side matching).

Faithful copy of logp.py's FilterEngine.matches. Uses the regex wildcard
rule (see wildcard.to_regex), which differs from the SQL rule (bug B6).
"""

import re

from .syntax import FIELDS
from .wildcard import to_regex


def matches(ast, row):
    if ast is None:
        return True

    if ast[0] == "AND":
        return (
            matches(ast[1], row)
            and matches(ast[2], row)
        )

    if ast[0] == "OR":
        return (
            matches(ast[1], row)
            or matches(ast[2], row)
        )

    _, field, operator, pattern = ast

    pattern = str(pattern)

    def match_value(value):
        value = str(value or "")

        try:
            return bool(
                re.search(
                    to_regex(pattern),
                    value,
                    re.I,
                )
            )
        except re.error:
            return False

    if field is None:
        return any(
            match_value(row[column])
            for column in (
                "timestamp",
                "level",
                "source",
                "message",
            )
        )

    column = FIELDS.get(field)

    if not column:
        return False

    result = match_value(row[column])

    if operator == "!=":
        return not result

    return result
