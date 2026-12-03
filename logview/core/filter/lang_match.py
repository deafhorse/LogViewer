# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""App filter tree + one row -> True/False (the Python twin of lang_sql).

``row`` is anything with ``row["timestamp"]`` style access (a dict or an
``sqlite3.Row``); a missing key or a None value counts as an empty field.
``tests/test_filter_lang.py`` checks that this and the SQL give the same rows.
"""

import operator as _op

from logview.core import levels

from . import textmatch
from .lang import BARE_COLUMNS, COMPARE_OPS, FIELDS
from .lang_sql import level_group
from .timevalue import DATE_START

_COMPARE = {">": _op.gt, ">=": _op.ge, "<": _op.lt, "<=": _op.le}


def _field(row, column):
    try:
        return row[column]
    except (KeyError, IndexError):
        return None


def matches(ast, row):
    if ast is None:
        return True

    kind = ast[0]

    if kind == "AND":
        return matches(ast[1], row) and matches(ast[2], row)

    if kind == "OR":
        return matches(ast[1], row) or matches(ast[2], row)

    if kind == "NOT":
        return not matches(ast[1], row)

    _, field, operator, pattern = ast
    pattern = str(pattern)

    if field is None:
        return any(
            textmatch.text_matches(_field(row, c), pattern, False)
            for c in BARE_COLUMNS
        )

    column = FIELDS.get(field)

    if not column:
        return False

    if operator in COMPARE_OPS and column == "timestamp":
        stamp = _field(row, "timestamp")

        if not isinstance(stamp, str) or not DATE_START.match(stamp):
            return False  # no time (or no date in it): never matches

        return _COMPARE[operator](stamp, pattern)

    if operator in COMPARE_OPS:
        target = levels.RANKS[levels.ascii_upper(pattern.strip())]

        return _COMPARE[operator](levels.rank_of(_field(row, "level")), target)

    group = level_group(column, pattern)

    if group:
        value = _field(row, column)
        found = isinstance(value, str) and levels.ascii_upper(value) in group
    else:
        found = textmatch.text_matches(_field(row, column), pattern, True)

    return (not found) if operator == "!=" else found
