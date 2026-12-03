# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""App filter tree -> (SQL where-clause, bound parameters).

Every piece is two-valued (1 or 0, never NULL): an empty field is treated as
the empty text, so ``NOT`` and ``!=`` also keep rows where the field is empty.
Values are always bound parameters; column names come from ``lang.FIELDS``
and ``lang.BARE_COLUMNS`` (a whitelist).  ``lang_match.matches`` gives the
same answer in Python.
"""

import operator as _op

from logview.core import levels

from . import textmatch
from .timevalue import DATE_GLOB
from .lang import BARE_COLUMNS, COMPARE_OPS, FIELDS

_TEXT_COLUMNS = ("timestamp", "level", "source", "message")
_COMPARE = {">": _op.gt, ">=": _op.ge, "<": _op.lt, "<=": _op.le}
LIKE = "LIKE ? ESCAPE '\\'"


def level_group(column, pattern):
    """For ``level=WARN`` / ``level=WARNING`` (no wildcard): all spellings
    that mean the same level (``("WARN", "WARNING")``), else None."""
    if column == "level" and "*" not in pattern and "?" not in pattern:
        return levels.alias_group(pattern)

    return None


def _value_sql(column, unicode_needle):
    if column in _TEXT_COLUMNS:
        text = f"COALESCE({column}, '')"
    else:  # line, id: numbers
        text = f"COALESCE(CAST({column} AS TEXT), '')"

    if unicode_needle:
        return f"{textmatch.FOLD_FUNCTION}({text})"

    return text


def text_condition(columns, needle, anchored):
    """``(sql, params)``: one of ``columns`` matches the needle."""
    unicode_needle = textmatch.is_unicode_needle(needle)
    folded = textmatch.fold_needle(needle)
    pattern = textmatch.like_pattern(folded, anchored)
    parts = [f"{_value_sql(c, unicode_needle)} {LIKE}" for c in columns]
    sql = parts[0] if len(parts) == 1 else "(" + " OR ".join(parts) + ")"

    return sql, [pattern] * len(parts)


def level_condition(op, value):
    """``(sql, params)`` for ``level>=WARNING`` and the like, by rank."""
    target = levels.RANKS[levels.ascii_upper(value.strip())]
    compare = _COMPARE[op]
    inside = sorted(w for w, r in levels.RANKS.items() if compare(r, target))
    outside = sorted(w for w, r in levels.RANKS.items() if not compare(r, target))
    column = "COALESCE(UPPER(level), '')"

    if compare(levels.INFO_RANK, target):
        # an unknown or empty level ranks like INFO, so it is inside too
        if not outside:
            return "1", []

        marks = ", ".join("?" * len(outside))

        return f"{column} NOT IN ({marks})", outside

    if not inside:
        return "0", []

    marks = ", ".join("?" * len(inside))

    return f"{column} IN ({marks})", inside


def time_condition(op, value):
    """``(sql, params)`` for ``time>="2026-12-02 10:00:00.000"`` and the like:
    a text comparison of the stored time.  A row without a time (or whose
    time does not start with a date) never matches; the test is written on
    the bare column (not ``COALESCE``) so the timestamp index can serve it,
    and it is still two-valued: a NULL time makes the first part 0.  ``op``
    is one of the four compare operators (a fixed list, never user text).

    Times are compared as text, so only the canonical form
    ``YYYY-MM-DD HH:MM:SS.mmm`` (what every built-in parser writes) compares
    right; a time stored without milliseconds or with a ``T`` may be placed
    wrongly by a few milliseconds."""
    return (
        f"(timestamp IS NOT NULL AND timestamp GLOB '{DATE_GLOB}' "
        f"AND timestamp {op} ?)",
        [value],
    )


def compile_node(node):
    kind = node[0]

    if kind == "COND":
        return compile_condition(node)

    if kind == "NOT":
        sql, params = compile_node(node[1])

        return f"(NOT {sql})", params

    left_sql, left_params = compile_node(node[1])
    right_sql, right_params = compile_node(node[2])

    return f"({left_sql} {kind} {right_sql})", left_params + right_params


def compile_condition(node):
    _, field, operator, pattern = node
    pattern = str(pattern)

    if field is None:
        return text_condition(BARE_COLUMNS, pattern, False)

    column = FIELDS.get(field)

    if not column:
        raise ValueError(f"Unknown filter field: {field}")

    if operator in COMPARE_OPS:
        if column == "timestamp":
            return time_condition(operator, pattern)

        return level_condition(operator, pattern)

    group = level_group(column, pattern)

    if group:
        marks = ", ".join("?" * len(group))
        sql, params = (
            f"COALESCE(level, '') COLLATE NOCASE IN ({marks})", list(group)
        )
    else:
        sql, params = text_condition((column,), pattern, True)

    if operator == "!=":
        return f"(NOT {sql})", params

    return sql, params
