# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The final SQL for the log window and the chart (plain functions, no UI).

Faithful copy of LogP.build_sql_query and the graph query in LogP.refresh.
Both silently cap the result at 10000 rows (bug B4); the chart query ignores
the filter and takes the OLDEST rows.
"""

ROW_LIMIT = 10000


def build_sql_query(filters, expression):
    """Log window query: filter + ORDER BY newest first + LIMIT.

    filters is an object with compile(expression) -> (where, params), e.g.
    logview.core.filter.FilterEngine(). Returns (sql, params).
    """
    where, params = filters.compile(
        expression
    )

    sql = """
            SELECT id, timestamp, level, source, message
            FROM logs
        """

    if where:
        sql += f" WHERE {where}"

    sql += f"""
            ORDER BY timestamp DESC, id DESC
            LIMIT {ROW_LIMIT}
        """

    return " ".join(sql.split()), params


def build_graph_query():
    """Chart query: all rows (no filter), oldest first, capped. Returns sql."""
    return f"""
                SELECT id, timestamp, level, source, message
                FROM logs
                ORDER BY timestamp ASC, id ASC
                LIMIT {ROW_LIMIT}
            """
