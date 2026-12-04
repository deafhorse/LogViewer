# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The pure part of the read-only SQL console: validation and CTE injection.

Why a CTE and not a temporary view, in plain words
--------------------------------------------------
SQLite refuses bound parameters inside a view ("parameters are not allowed
in views").  The console must never paste filter values into SQL text, so the
active filter cannot be baked into a temporary view.  Instead the user's
query runs against ``current_view``, a common table expression whose body is
``SELECT ... FROM logs WHERE <active filter>``: the filter's own placeholders
(``?``) stay bound parameters, and the user's query is spliced after it.

Safety rules for the user text
------------------------------
* one statement only (a single trailing ``;`` is dropped, anything else is a
  second statement and is refused);
* no parameter tokens (``?``, ``:name``, ``@name``, ``$name``) so a user query
  can never shift or collide with the filter's bound values;
* only ``SELECT``, ``WITH`` and ``EXPLAIN [QUERY PLAN]`` of a SELECT / WITH;
* ``current_view`` is a reserved name: a user CTE may not redefine it.

This module is stdlib only and knows nothing about NiceGUI or SQLite
connections; ``services/sql_console.py`` adds the read-only execution and the
defence layers.
"""

from dataclasses import dataclass

__all__ = [
    "STARTER_RECIPES",
    "SqlRecipe",
    "SqlValidationError",
    "inject_current_view",
    "validate_user_sql",
]


class SqlValidationError(ValueError):
    """The typed SQL is not a single, safe, read-only SELECT query."""


@dataclass(frozen=True)
class SqlRecipe:
    """One click-first starter query shown as a chip above the editor."""

    id: str
    title: str
    description: str
    sql: str


STARTER_RECIPES = (
    SqlRecipe(
        id="errors-by-file",
        title="Errors by file",
        description="Errors and warnings grouped by file and level.",
        sql=(
            "SELECT source AS file, level, COUNT(*) AS entries\n"
            "FROM current_view\n"
            "WHERE level IN ('ERROR', 'CRITICAL', 'WARNING')\n"
            "GROUP BY source, level\n"
            "ORDER BY entries DESC"
        ),
    ),
    SqlRecipe(
        id="per-minute",
        title="Entries per minute",
        description="The busiest 200 minutes in the current filter.",
        sql=(
            "SELECT substr(timestamp, 1, 16) AS minute, COUNT(*) AS entries\n"
            "FROM current_view\n"
            "WHERE timestamp IS NOT NULL AND timestamp != ''\n"
            "GROUP BY minute\n"
            "ORDER BY entries DESC\n"
            "LIMIT 200"
        ),
    ),
    SqlRecipe(
        id="level-counts",
        title="Level counts",
        description="Row counts by log level, largest group first.",
        sql=(
            "SELECT COALESCE(NULLIF(level, ''), '(no level)') AS level,\n"
            "       COUNT(*) AS entries\n"
            "FROM current_view\n"
            "GROUP BY level\n"
            "ORDER BY entries DESC"
        ),
    ),
    SqlRecipe(
        id="recent-errors",
        title="Recent errors",
        description=(
            "The latest 100 ERROR / CRITICAL rows. Click a result row to jump "
            "to the entry in the log grid."
        ),
        sql=(
            "SELECT id, timestamp, level, source AS file, message\n"
            "FROM current_view\n"
            "WHERE level IN ('ERROR', 'CRITICAL')\n"
            "ORDER BY timestamp DESC, id DESC\n"
            "LIMIT 100"
        ),
    ),
    SqlRecipe(
        id="long-messages",
        title="Longest messages",
        description="The 50 longest messages - stack traces and dumps first.",
        sql=(
            "SELECT id, length(message) AS chars, timestamp, level,\n"
            "       source AS file, substr(message, 1, 200) AS preview\n"
            "FROM current_view\n"
            "ORDER BY length(message) DESC\n"
            "LIMIT 50"
        ),
    ),
)

RESERVED_VIEW = "current_view"
"""The CTE name the console provides; a user CTE may not shadow it."""


@dataclass(frozen=True)
class _Token:
    """One lexical piece of the user's SQL.

    ``kind`` is ``word`` (bare keyword or identifier), ``ident`` (quoted
    identifier: ``"..."``, ``[...]`` or ```...```), ``string``, ``comment``,
    ``param`` or ``punct``.  ``value`` is the text without the identifier
    quoting; ``start`` / ``end`` index the original string, so injection can
    cut it without re-printing anything.
    """

    kind: str
    text: str
    value: str
    start: int
    end: int


def _tokenize(sql):
    """Split SQL into tokens, respecting strings, quoted names and comments."""
    tokens = []
    length = len(sql)
    i = 0

    while i < length:
        char = sql[i]

        if char.isspace():
            i += 1
            continue

        if sql.startswith("--", i):
            end = sql.find("\n", i)
            end = length if end < 0 else end + 1
            tokens.append(_Token("comment", sql[i:end], sql[i:end], i, end))
            i = end
            continue

        if sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            end = length if end < 0 else end + 2
            tokens.append(_Token("comment", sql[i:end], sql[i:end], i, end))
            i = end
            continue

        if char in ("'", '"', "`"):
            quote = char
            end = i + 1
            closed = False

            while end < length:
                if sql[end] == quote:
                    if end + 1 < length and sql[end + 1] == quote:
                        end += 2  # a doubled quote stands for itself
                        continue

                    end += 1
                    closed = True
                    break

                end += 1

            text = sql[i:end]
            inner = text[1:-1] if closed else text[1:]
            kind = "string" if quote == "'" else "ident"
            tokens.append(_Token(kind, text, inner, i, end))
            i = end
            continue

        if char == "[":
            end = sql.find("]", i + 1)
            closed = end >= 0
            end = length if end < 0 else end + 1
            text = sql[i:end]
            inner = text[1:-1] if closed else text[1:]
            tokens.append(_Token("ident", text, inner, i, end))
            i = end
            continue

        if char in "?:@$":
            end = i + 1

            if char == "?":
                while end < length and sql[end].isdigit():
                    end += 1
            else:
                while end < length and (
                    sql[end].isalnum() or sql[end] in "_$"
                ):
                    end += 1

            tokens.append(_Token("param", sql[i:end], sql[i:end], i, end))
            i = end
            continue

        if char.isalpha() or char == "_":
            end = i + 1

            while end < length and (
                sql[end].isalnum() or sql[end] in "_$"
            ):
                end += 1

            tokens.append(_Token("word", sql[i:end], sql[i:end], i, end))
            i = end
            continue

        tokens.append(_Token("punct", char, char, i, i + 1))
        i += 1

    return tokens


def _meaningful(tokens):
    return [token for token in tokens if token.kind != "comment"]


def _is_word(token, word):
    return token.kind == "word" and token.value.upper() == word


def _expect_explain_target(meaningful):
    """Index of the SELECT / WITH behind ``EXPLAIN [QUERY PLAN]``."""
    index = 1

    if index < len(meaningful) and _is_word(meaningful[index], "QUERY"):
        index += 1

        if index < len(meaningful) and _is_word(meaningful[index], "PLAN"):
            index += 1

    if index >= len(meaningful):
        raise SqlValidationError(
            "EXPLAIN must be followed by a SELECT query, for example "
            "'EXPLAIN QUERY PLAN SELECT * FROM current_view'."
        )

    target = meaningful[index]

    if not (target.kind == "word" and target.value.upper() in ("SELECT", "WITH")):
        raise SqlValidationError(
            "EXPLAIN is only allowed in front of a SELECT or WITH query."
        )

    return index


def validate_user_sql(sql):
    """Check one user query; return it without a single trailing semicolon.

    Raises ``SqlValidationError`` with a plain-language message otherwise.
    """
    if not isinstance(sql, str):
        raise SqlValidationError("The query must be text.")

    text = sql.strip()

    if not text:
        raise SqlValidationError(
            "Type a SELECT query first, for example "
            "'SELECT * FROM current_view LIMIT 100'."
        )

    tokens = _tokenize(text)
    meaningful = _meaningful(tokens)

    if not meaningful:
        raise SqlValidationError(
            "The editor holds only comments. Type a SELECT query, for "
            "example 'SELECT * FROM current_view LIMIT 100'."
        )

    for token in meaningful:
        if token.kind == "param":
            raise SqlValidationError(
                "Parameters (?, :name, @name, $name) are not allowed in the "
                "SQL console: the active filter already supplies its own "
                "values. Write the value directly instead."
            )

    semicolons = [
        index
        for index, token in enumerate(meaningful)
        if token.kind == "punct" and token.text == ";"
    ]

    if semicolons:
        if len(semicolons) > 1 or semicolons[0] != len(meaningful) - 1:
            raise SqlValidationError("Run one SELECT query at a time.")

        semicolon = meaningful[semicolons[0]]
        text = (text[:semicolon.start] + text[semicolon.end:]).strip()

        if not text:
            raise SqlValidationError(
                "The query is empty. Type a SELECT query, for example "
                "'SELECT * FROM current_view LIMIT 100'."
            )

    first = meaningful[0]

    if first.kind != "word" or first.value.upper() not in (
        "SELECT",
        "WITH",
        "EXPLAIN",
    ):
        raise SqlValidationError(
            "Only read-only SELECT queries can run here. Start with SELECT "
            "or WITH; the data changes only through the app itself."
        )

    if _is_word(first, "EXPLAIN"):
        target_index = _expect_explain_target(meaningful)

        if _is_word(meaningful[target_index], "WITH"):
            _require_select_after_ctes(
                meaningful,
                _scan_ctes(
                    meaningful, _cte_start(meaningful, target_index)
                ),
            )
    elif _is_word(first, "WITH"):
        _require_select_after_ctes(
            meaningful, _scan_ctes(meaningful, _cte_start(meaningful, 0))
        )

    return text


def _current_view_cte(where_sql="", has_records=True):
    """The CTE text that exposes the active filter as ``current_view``."""
    columns = "id, timestamp, level, source"

    if has_records:
        columns += ", line, message, extra"
    else:
        columns += ", message"

    where = where_sql.strip() if isinstance(where_sql, str) else ""

    body = f"SELECT {columns} FROM logs"

    if where:
        body += f" WHERE {where}"

    return f"{RESERVED_VIEW}({columns}) AS ({body})"


def _skip_group(tokens, index):
    """Index just after the ``)`` that closes the ``(`` at ``index``."""
    depth = 0

    while index < len(tokens):
        token = tokens[index]

        if token.kind == "punct" and token.text == "(":
            depth += 1
        elif token.kind == "punct" and token.text == ")":
            depth -= 1

            if depth == 0:
                return index + 1

        index += 1

    raise SqlValidationError(
        "The query has a bracket that is never closed. Add the missing ')'."
    )


def _scan_ctes(meaningful, index):
    """Walk the user's CTE list; refuse a ``current_view`` redefinition.

    Returns the index of the first token after the CTE list (the main
    statement), so the caller can insist that it is a SELECT.
    """
    while index < len(meaningful):
        name = meaningful[index]

        if name.kind not in ("word", "ident"):
            raise SqlValidationError(
                "The WITH clause could not be read. Check its brackets and "
                "commas, or start again with SELECT."
            )

        if name.value.casefold() == RESERVED_VIEW:
            raise SqlValidationError(
                f"'{RESERVED_VIEW}' is reserved: the console already makes it "
                "from the loaded rows and the active filter. Use another name "
                "for your own WITH query."
            )

        index += 1

        if (
            index < len(meaningful)
            and meaningful[index].kind == "punct"
            and meaningful[index].text == "("
        ):
            index = _skip_group(meaningful, index)  # the column list

        if index >= len(meaningful) or not _is_word(meaningful[index], "AS"):
            raise SqlValidationError(
                "The WITH clause could not be read: a name must be followed "
                "by AS ( ... ). Check the query."
            )

        index += 1

        if index < len(meaningful) and _is_word(
            meaningful[index], "NOT"
        ):
            index += 1

        if index < len(meaningful) and _is_word(
            meaningful[index], "MATERIALIZED"
        ):
            index += 1

        if (
            index >= len(meaningful)
            or meaningful[index].kind != "punct"
            or meaningful[index].text != "("
        ):
            raise SqlValidationError(
                "The WITH clause could not be read: AS must be followed by "
                "the query in brackets."
            )

        index = _skip_group(meaningful, index)

        if (
            index < len(meaningful)
            and meaningful[index].kind == "punct"
            and meaningful[index].text == ","
        ):
            index += 1
            continue

        break

    return index


def _require_select_after_ctes(meaningful, index):
    """The statement after a WITH's CTE list must be a plain SELECT."""
    if index >= len(meaningful) or not _is_word(meaningful[index], "SELECT"):
        raise SqlValidationError(
            "A WITH query must end in a SELECT here. Write the read-only part "
            "as the main statement."
        )


def _cte_start(meaningful, with_index):
    """Index of the first CTE name after ``WITH [RECURSIVE]``."""
    start = with_index + 1

    if start < len(meaningful) and _is_word(meaningful[start], "RECURSIVE"):
        return start + 1

    return start


def inject_current_view(user_sql, where_sql="", has_records=True):
    """Put the ``current_view`` CTE in front of one SELECT / WITH / EXPLAIN.

    ``where_sql`` is the compiled active filter (with its own ``?``
    placeholders); it is copied, never interpolated with values.  ``user_sql``
    must already have passed ``validate_user_sql`` (it is checked again here
    for the statement shape, so a direct caller cannot splice junk).
    """
    if not isinstance(user_sql, str) or not user_sql.strip():
        raise SqlValidationError(
            "Type a SELECT query first, for example "
            "'SELECT * FROM current_view LIMIT 100'."
        )

    tokens = _tokenize(user_sql)
    meaningful = _meaningful(tokens)

    if not meaningful:
        raise SqlValidationError(
            "The editor holds only comments. Type a SELECT query first."
        )

    first = meaningful[0]
    keyword = first.value.upper() if first.kind == "word" else ""

    if keyword == "EXPLAIN":
        target_index = _expect_explain_target(meaningful)
        target = meaningful[target_index]
        prefix = user_sql[: target.start]

        return prefix + inject_current_view(
            user_sql[target.start:], where_sql, has_records
        )

    if keyword == "SELECT":
        cte = _current_view_cte(where_sql, has_records)

        return f"WITH {cte} {user_sql}"

    if keyword == "WITH":
        if len(meaningful) < 2:
            raise SqlValidationError(
                "The WITH clause is incomplete. Add a query after it."
            )

        recursive = _is_word(meaningful[1], "RECURSIVE")
        index = 2 if recursive else 1

        if index >= len(meaningful):
            raise SqlValidationError(
                "The WITH clause is incomplete. Add a query after it."
            )

        main = _scan_ctes(meaningful, index)
        _require_select_after_ctes(meaningful, main)
        cte = _current_view_cte(where_sql, has_records)
        head = user_sql[: first.start]
        rest = user_sql[meaningful[index].start:]
        prefix = "WITH RECURSIVE" if recursive else "WITH"

        return f"{head}{prefix} {cte}, {rest}"

    raise SqlValidationError(
        "Only read-only SELECT queries can run here. Start with SELECT or "
        "WITH; the data changes only through the app itself."
    )
