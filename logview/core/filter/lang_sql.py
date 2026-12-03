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

from . import fts as fts_mod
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


def _fts_query(columns, needle, fts):
    """The index query for a text condition, or None when the index cannot
    or should not be used for it (see ``fts.py``)."""
    if (
        fts is None
        or textmatch.is_unicode_needle(needle)
        or not set(columns) <= set(fts_mod.INDEXED_COLUMNS)
    ):
        return None

    query = fts_mod.match_query(textmatch.fold_needle(needle))

    if query is None or not fts.selective(query):
        return None

    return query


def _with_prefilter(sql, params, query, fts):
    """``sql`` narrowed to the rows the index names (plus every row it has
    not seen yet).  The exact ``sql`` still decides, so the rows are the
    same; only fewer are looked at.  A second ``UNION ALL`` branch lists the
    unindexed ids (a range of the primary key: empty and free when the index
    is complete)."""
    table = fts_mod.TABLE

    return (
        f"(id IN (SELECT rowid FROM {table} WHERE {table} MATCH ? "
        f"UNION ALL SELECT id FROM logs WHERE id > ?) AND {sql})",
        [query, fts.upto, *params],
    )


def _covers(node, fts, memo):
    """True if the node can only be true for rows the index names (so a
    prefilter inside it narrows the whole filter).  AND needs one such part,
    OR needs every branch to have one, NOT never does."""
    key = id(node)

    if key in memo:
        return memo[key]

    kind = node[0]

    if kind == "COND":
        _, field, operator, pattern = node
        column = BARE_COLUMNS if field is None else (FIELDS.get(field),)
        text = field is None or (
            operator not in COMPARE_OPS
            and operator != "!="
            and level_group(column[0], str(pattern)) is None
        )
        answer = bool(
            text and _fts_query(column, str(pattern), fts) is not None
        )
    elif kind == "NOT":
        answer = False
    elif kind == "AND":
        left = _covers(node[1], fts, memo)
        right = _covers(node[2], fts, memo)
        answer = left or right
    else:  # OR
        left = _covers(node[1], fts, memo)
        right = _covers(node[2], fts, memo)
        answer = left and right

    memo[key] = answer

    return answer


def compile_node(node, fts=None):
    """``(sql, params)`` of a filter tree.  ``fts`` (an ``FtsHint``) lets text
    conditions use the full-text index as a pre-filter; the rows are the same
    with or without it."""
    memo = {}

    if fts is not None:
        _covers(node, fts, memo)

    return _node(node, fts, memo)


def _node(node, fts, memo):
    kind = node[0]

    if kind == "COND":
        return _condition(node, fts)

    if kind == "NOT":
        sql, params = _node(node[1], None, memo)  # a negation scans anyway

        return f"(NOT {sql})", params

    # an OR is only faster when every branch is: else none of them looks up
    use = fts if fts is not None and (kind == "AND" or memo.get(id(node))) else None
    left_sql, left_params = _node(node[1], use, memo)
    right_sql, right_params = _node(node[2], use, memo)

    return f"({left_sql} {kind} {right_sql})", left_params + right_params


def compile_condition(node, fts=None):
    return _condition(node, fts)


def _condition(node, fts):
    _, field, operator, pattern = node
    pattern = str(pattern)

    if field is None:
        return _text(BARE_COLUMNS, pattern, False, fts)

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
    elif operator == "!=":
        sql, params = text_condition((column,), pattern, True)
    else:
        return _text((column,), pattern, True, fts)

    if operator == "!=":
        return f"(NOT {sql})", params

    return sql, params


def _text(columns, pattern, anchored, fts):
    sql, params = text_condition(columns, pattern, anchored)
    query = _fts_query(columns, pattern, fts)

    if query is None:
        return sql, params

    return _with_prefilter(sql, params, query, fts)
