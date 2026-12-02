# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Filter tree -> (SQL where-clause, bound parameters).

Faithful copy of logp.py's FilterEngine.compile / compile_node /
compile_condition. Values are always bound parameters; column names come
from the FIELDS whitelist.
"""

from .syntax import FIELDS
from .wildcard import has_wildcard, to_like_pattern


def compile_node(node):
    if node[0] == "COND":
        return compile_condition(node)

    left_sql, left_params = compile_node(node[1])
    right_sql, right_params = compile_node(node[2])

    return (
        f"({left_sql} {node[0]} {right_sql})",
        left_params + right_params,
    )


def compile_condition(node):
    _, field, operator, pattern = node

    pattern = str(pattern)
    value = to_like_pattern(pattern)

    if not has_wildcard(pattern):
        value = f"%{value}%"

    if field is None:
        sql = """
                CAST(timestamp AS TEXT) LIKE ? ESCAPE '\\'
                OR CAST(level AS TEXT) LIKE ? ESCAPE '\\'
                OR CAST(source AS TEXT) LIKE ? ESCAPE '\\'
                OR CAST(message AS TEXT) LIKE ? ESCAPE '\\'
            """

        return f"({sql})", [value] * 4

    column = FIELDS.get(field)

    if not column:
        raise ValueError(
            f"Unknown filter field: {field}"
        )

    if operator == "!=":
        return (
            f"CAST({column} AS TEXT) "
            "NOT LIKE ? ESCAPE '\\'",
            [value],
        )

    return (
        f"CAST({column} AS TEXT) "
        "LIKE ? ESCAPE '\\'",
        [value],
    )
