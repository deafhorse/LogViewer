# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The SQL console: validation, read-only execution and the current_view CTE.

All data here is synthetic (RFC 5737 addresses, invented file names); nothing
touches a real log.  The tests play the part of a hostile user: every write,
DDL, PRAGMA and parameter trick must be refused without one byte changing,
while the five starter recipes and simple SELECTs must keep working.
"""

import sqlite3
import threading
import time

import pytest

from logview.core.sql_console import (
    STARTER_RECIPES,
    SqlValidationError,
    inject_current_view,
    validate_user_sql,
)
from logview.services.session import LogSession
from logview.services.sql_console import (
    DEFAULT_ROW_CAP,
    MAX_CELL_CHARS,
    MAX_ROW_CAP,
    SqlConsoleService,
)

LONG_MESSAGE = "trace " + ("x" * (MAX_CELL_CHARS + 500))

ROWS = [
    ("2026-12-02 10:00:00.000", "INFO", "synthetic-alpha.log", "service started", 1, None),
    ("2026-12-02 10:00:01.000", "ERROR", "synthetic-alpha.log", "timeout while connecting", 2, '{"worker": "one"}'),
    ("2026-12-02 10:00:02.000", "WARNING", "synthetic-beta.log", "slow response from 192.0.2.10", 1, None),
    ("2026-12-02 10:01:03.000", "ERROR", "synthetic-beta.log", "timeout again on retry", 2, None),
    ("2026-12-02 10:01:04.000", "CRITICAL", "synthetic-beta.log", "disk full on /exports", 3, None),
    ("2026-12-02 10:02:05.000", "INFO", "synthetic-alpha.log", "shutting down", 3, None),
    ("2026-12-02 10:03:06.000", "INFO", "synthetic-alpha.log", LONG_MESSAGE, 4, None),
]
LONG_ID = len(ROWS)


def make_session(app_dir, *, records=True, fast=True):
    session = LogSession(
        app_dir,
        db_name="logview.db",
        records=records,
        fast=fast,
    )

    if records:
        session.db.insert(ROWS)
    else:
        session.db.insert([row[:4] for row in ROWS])

    session.db.fts_build_all()
    return session


@pytest.fixture
def session(tmp_path):
    opened = make_session(tmp_path / "app")

    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture
def service(session):
    return SqlConsoleService(session)


def count_rows(session):
    return session.db.query("SELECT COUNT(*) FROM logs")[1][0][0]


def journal_mode(session):
    return session.db.query("PRAGMA journal_mode")[1][0][0]


# ---- validation ---------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    ["", "   ", "\n\t", "-- only a comment\n", "/* a block comment */"],
)
def test_validate_rejects_empty_and_comment_only_sql(sql):
    with pytest.raises(SqlValidationError) as caught:
        validate_user_sql(sql)

    assert "SELECT" in str(caught.value)


def test_validate_rejects_non_text():
    with pytest.raises(SqlValidationError):
        validate_user_sql(None)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1; DROP TABLE logs",
        "SELECT 1; SELECT 2",
        "SELECT 1; -- then\nDELETE FROM logs",
    ],
)
def test_validate_rejects_multiple_statements(sql):
    with pytest.raises(SqlValidationError) as caught:
        validate_user_sql(sql)

    assert str(caught.value) == "Run one SELECT query at a time."


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM current_view WHERE message = ?",
        "SELECT * FROM current_view WHERE id = ?1",
        "SELECT * FROM current_view WHERE level = :level",
        "SELECT * FROM current_view WHERE level = @level",
        "SELECT * FROM current_view WHERE level = $level",
        "SELECT ':not_a_parameter' AS text, ? AS smuggled",
    ],
)
def test_validate_rejects_bound_parameter_tokens(sql):
    with pytest.raises(SqlValidationError) as caught:
        validate_user_sql(sql)

    message = str(caught.value)
    assert "Parameters" in message
    assert "filter" in message


def test_validate_allows_parameter_lookalikes_inside_strings_and_comments():
    with_semicolon = "SELECT ';' AS semi"
    assert validate_user_sql(with_semicolon) == with_semicolon

    in_comment = "SELECT 1 -- ; DROP TABLE logs\n"
    assert validate_user_sql(in_comment) == in_comment.strip()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1;",
        "SELECT 1 ;",
        "SELECT 1; -- done\n",
        "SELECT 1;\n/* done */",
    ],
)
def test_validate_strips_one_trailing_semicolon(sql):
    cleaned = validate_user_sql(sql)
    assert cleaned.startswith("SELECT 1")
    assert cleaned.count(";") == 0


@pytest.mark.parametrize(
    "sql",
    [
        "PRAGMA journal_mode=DELETE",
        "DELETE FROM logs",
        "UPDATE logs SET message = 'changed'",
        "INSERT INTO logs(message) VALUES ('x')",
        "DROP TABLE logs",
        "CREATE TABLE evil (x)",
        "ALTER TABLE logs ADD COLUMN evil",
        "ATTACH DATABASE 'evil.db' AS evil",
        "VACUUM",
        "BEGIN",
        "EXPLAIN PRAGMA journal_mode",
        "EXPLAIN DELETE FROM logs",
    ],
)
def test_validate_rejects_anything_but_select_with_explain(sql):
    with pytest.raises(SqlValidationError) as caught:
        validate_user_sql(sql)

    assert str(caught.value)


@pytest.mark.parametrize(
    "sql",
    [
        "WITH x AS (SELECT 1) INSERT INTO logs(message) VALUES ('x')",
        "WITH x AS (SELECT 1) UPDATE logs SET message = 'x'",
        "WITH x AS (SELECT 1) DELETE FROM logs",
        "EXPLAIN QUERY PLAN WITH x AS (SELECT 1) DELETE FROM logs",
    ],
)
def test_validate_rejects_a_write_after_a_with_clause(sql):
    with pytest.raises(SqlValidationError) as caught:
        validate_user_sql(sql)

    assert "SELECT" in str(caught.value)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "select 1",
        "  -- leading comment\nSELECT 1",
        "WITH x AS (SELECT 1) SELECT * FROM x",
        "WITH RECURSIVE x(a) AS (SELECT 1) SELECT * FROM x",
        'WITH "x" AS NOT MATERIALIZED (SELECT 1) SELECT * FROM "x"',
        "EXPLAIN SELECT 1",
        "EXPLAIN QUERY PLAN SELECT 1",
        "EXPLAIN QUERY PLAN WITH x AS (SELECT 1) SELECT * FROM x",
    ],
)
def test_validate_accepts_the_supported_shapes(sql):
    assert validate_user_sql(sql).strip()


def test_validate_rejects_a_bare_semicolon():
    with pytest.raises(SqlValidationError):
        validate_user_sql(";")


def test_validate_rejects_values_without_a_final_select():
    with pytest.raises(SqlValidationError):
        validate_user_sql("WITH x AS (SELECT 1) VALUES (1)")


# ---- CTE injection ------------------------------------------------------


def test_inject_select_puts_the_cte_in_front():
    final = inject_current_view("SELECT * FROM current_view LIMIT 2")

    assert final.startswith(
        "WITH current_view(id, timestamp, level, source, line, message, extra) "
        "AS (SELECT id, timestamp, level, source, line, message, extra FROM logs)"
    )
    assert final.endswith("SELECT * FROM current_view LIMIT 2")


def test_inject_copies_the_filter_placeholders_untouched():
    final = inject_current_view(
        "SELECT * FROM current_view", "level = ? AND message LIKE ?"
    )

    assert "FROM logs WHERE level = ? AND message LIKE ?)" in final
    assert "ERROR" not in final  # no value is ever interpolated


def test_inject_with_splices_after_the_users_ctes():
    final = inject_current_view(
        "WITH x AS (SELECT 1 AS n) SELECT * FROM x"
    )

    assert final.startswith(
        "WITH current_view(id, timestamp, level, source, line, message, extra) "
        "AS (...) "
    ) or "current_view" in final
    assert final.index("current_view") < final.index("x AS (SELECT 1 AS n)")
    assert final.count("WITH") == 1


def test_inject_with_recursive_keeps_recursive():
    final = inject_current_view(
        "WITH RECURSIVE x(a) AS (SELECT 1 UNION ALL SELECT a + 1 FROM x) "
        "SELECT * FROM x"
    )

    assert final.startswith("WITH RECURSIVE current_view(")
    assert ", x(a) AS (" in final


def test_inject_keeps_quoted_and_materialized_ctes():
    final = inject_current_view(
        'WITH "x" AS NOT MATERIALIZED (SELECT 1 AS n) SELECT * FROM "x"'
    )

    assert final.startswith("WITH current_view(")
    assert ', "x" AS NOT MATERIALIZED (SELECT 1 AS n) SELECT * FROM "x"' in final


def test_inject_explain_query_plan_wraps_only_the_inner_select():
    final = inject_current_view(
        "EXPLAIN QUERY PLAN SELECT * FROM current_view"
    )

    assert final == (
        "EXPLAIN QUERY PLAN WITH current_view(id, timestamp, level, source, "
        "line, message, extra) AS (SELECT id, timestamp, level, source, line, "
        "message, extra FROM logs) SELECT * FROM current_view"
    )


def test_inject_plain_explain_wraps_only_the_inner_select():
    final = inject_current_view("EXPLAIN SELECT 1")

    assert final.startswith("EXPLAIN WITH current_view(")


def test_inject_respects_leading_comments():
    final = inject_current_view("-- why\nSELECT 1")

    assert final.startswith("WITH current_view(")
    assert "-- why\nSELECT 1" in final


@pytest.mark.parametrize(
    "sql",
    [
        "WITH current_view AS (SELECT 1) SELECT * FROM current_view",
        'WITH "current_view" AS (SELECT 1) SELECT * FROM "current_view"',
        "WITH [current_view] AS (SELECT 1) SELECT * FROM [current_view]",
        "WITH safe AS (SELECT 1), current_view AS (SELECT 2) "
        "SELECT * FROM safe",
        "WITH RECURSIVE current_view(n) AS (SELECT 1) SELECT * FROM current_view",
        "EXPLAIN QUERY PLAN WITH current_view AS (SELECT 1) SELECT 1",
    ],
)
def test_inject_refuses_to_shadow_current_view(sql):
    with pytest.raises(SqlValidationError) as caught:
        inject_current_view(sql)

    assert "reserved" in str(caught.value)


def test_inject_without_records_mode_has_no_line_or_extra():
    final = inject_current_view("SELECT * FROM current_view", has_records=False)

    assert final.startswith(
        "WITH current_view(id, timestamp, level, source, message) AS "
        "(SELECT id, timestamp, level, source, message FROM logs)"
    )
    assert "line" not in final
    assert "extra" not in final


# ---- read-only execution: hostile statements ---------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "ATTACH DATABASE '{evil}' AS evil",
        "PRAGMA journal_mode=DELETE",
        "PRAGMA writable_schema=ON",
        "DROP TABLE logs",
        "DELETE FROM logs",
        "INSERT INTO logs(timestamp, level, source, message) "
        "VALUES ('2026-01-01', 'X', 'x', 'x')",
        "UPDATE logs SET message = 'changed'",
        "CREATE TABLE evil (x)",
        "CREATE INDEX evil_idx ON logs(level)",
        "CREATE TEMP TABLE evil (x)",
        "ALTER TABLE logs ADD COLUMN evil",
        "REINDEX",
        "VACUUM",
        "ANALYZE",
        "BEGIN",
        "SAVEPOINT one",
    ],
)
def test_write_ddl_and_pragma_statements_change_nothing(
    service, session, tmp_path, sql
):
    evil = tmp_path / "evil.db"
    statement = sql.format(evil=evil.as_posix())
    before = count_rows(session)
    schema_before = session.db.query("PRAGMA table_info(logs)")[1]

    result = service.execute(statement)

    assert result.error
    assert result.rows == []
    assert count_rows(session) == before
    assert session.db.query("PRAGMA table_info(logs)")[1] == schema_before
    assert journal_mode(session) == "wal"
    assert not evil.exists()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT load_extension('x')",
        "EXPLAIN QUERY PLAN SELECT load_extension('x')",
        "WITH x AS (SELECT 1) SELECT load_extension('x')",
        "SELECT fts5('x')",
        "SELECT * FROM sqlite_master",
        "WITH x AS (SELECT 1) SELECT * FROM pragma_database_list",
        "SELECT * FROM pragma_journal_mode",
    ],
)
def test_blocked_sqlite_features_are_refused_by_the_authorizer(service, session, sql):
    before = count_rows(session)

    result = service.execute(sql)

    assert result.error
    assert result.rows == []
    assert count_rows(session) == before


def test_comment_cannot_hide_a_write_statement(service, session):
    before = count_rows(session)

    result = service.execute("-- harmless\n/* still harmless */ DELETE FROM logs")

    assert result.error
    assert count_rows(session) == before


def test_string_literal_cannot_smuggle_a_second_statement(service, session):
    before = count_rows(session)

    result = service.execute("SELECT '; DROP TABLE logs' AS text")

    assert result.error is None
    assert result.rows == [["; DROP TABLE logs"]]
    assert count_rows(session) == before
    assert journal_mode(session) == "wal"


def test_attach_statement_is_refused(service):
    result = service.execute(
        "ATTACH DATABASE 'C:/Temp/never-created.db' AS extra"
    )

    assert result.error


def test_the_execution_connection_itself_refuses_attach_and_writes(
    service, session, tmp_path
):
    """Defence in depth: even SQL that skipped validation cannot get out."""
    evil = tmp_path / "evil-direct.db"
    connection = service._connect(session.app_dir / "logview.db")

    try:
        with pytest.raises(sqlite3.Error):
            connection.execute(
                "ATTACH DATABASE ? AS evil", (evil.as_posix(),)
            )

        with pytest.raises(sqlite3.Error):
            connection.execute("DELETE FROM logs")

        # PRAGMA query_only alone would not stop ATTACH: the limit and the
        # authorizer do, and no file may appear.
        assert not evil.exists()
    finally:
        connection.close()

    assert count_rows(session) == len(ROWS)


# ---- resource guards ----------------------------------------------------


def test_row_cap_truncates_and_flags(service):
    result = service.execute(
        "SELECT id FROM current_view ORDER BY id", row_cap=3
    )

    assert result.error is None
    assert len(result.rows) == 3
    assert result.truncated is True


def test_own_limit_is_not_called_truncation(service):
    result = service.execute(
        "SELECT id FROM current_view ORDER BY id LIMIT 2", row_cap=5
    )

    assert result.error is None
    assert len(result.rows) == 2
    assert result.truncated is False


@pytest.mark.parametrize("row_cap", [None, "many", 0, -5])
def test_bad_row_caps_fall_back_to_the_default(service, row_cap):
    result = service.execute("SELECT id FROM current_view", row_cap=row_cap)

    assert result.error is None
    assert len(result.rows) == len(ROWS)
    assert len(result.rows) <= DEFAULT_ROW_CAP


def test_row_cap_is_clamped_to_the_maximum(service):
    result = service.execute("SELECT id FROM current_view", row_cap=10**9)

    assert result.error is None
    assert len(result.rows) == len(ROWS) < MAX_ROW_CAP


def test_cell_text_is_cut_at_the_limit(service):
    result = service.execute(
        f"SELECT message FROM current_view WHERE id = {LONG_ID}"
    )

    assert result.error is None
    assert len(result.rows) == 1
    assert len(result.rows[0][0]) == MAX_CELL_CHARS
    assert result.rows[0][0].startswith("trace xxx")


def test_infinite_recursive_query_is_stopped_by_the_time_limit(service):
    started = time.monotonic()

    result = service.execute(
        "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) "
        "SELECT COUNT(*) FROM c",
        timeout_s=0.25,
    )
    passed = time.monotonic() - started

    assert result.cancelled is False
    assert result.error
    assert "stopped" in result.error
    assert passed < 10.0


def test_cancel_stops_a_running_query(service):
    box = {}

    def work():
        box["result"] = service.execute(
            "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) "
            "SELECT COUNT(*) FROM c",
            timeout_s=30,
        )

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    time.sleep(0.4)
    service.cancel()
    worker.join(10)

    assert not worker.is_alive()
    assert box["result"].cancelled is True
    assert box["result"].error is None


# ---- current_view: the active filter stays bound ------------------------


def test_current_view_has_the_filtered_rows(service):
    result = service.execute(
        "SELECT id, level, message FROM current_view ORDER BY id",
        filter_text="level=ERROR AND message=*timeout*",
    )

    assert result.error is None
    assert [row[1] for row in result.rows] == ["ERROR", "ERROR"]
    assert all("timeout" in row[2] for row in result.rows)


def test_current_view_count_matches_the_session_filter(service, session):
    for filter_text in ("level=ERROR", "level>=WARNING", "message=*timeout*"):
        expected = session.count(filter_text).total
        result = service.execute(
            "SELECT COUNT(*) AS n FROM current_view", filter_text=filter_text
        )

        assert result.error is None, (filter_text, result.error)
        assert result.rows == [[expected]], filter_text


def test_full_text_prefilter_and_bound_values_agree(service, session):
    hint = session.db.fts_hint()

    if hint is None:
        pytest.skip("the full-text index is not available on this SQLite")

    filtered = service.execute(
        "SELECT id FROM current_view ORDER BY id",
        filter_text="message=*timeout*",
    )
    expected = session.search("message=*timeout*").rows

    assert filtered.error is None
    assert [row[0] for row in filtered.rows] == sorted(
        row["id"] for row in expected
    )


def test_bad_filter_gives_a_plain_error_without_running(service):
    result = service.execute("SELECT 1", filter_text="level=ERROR AND")

    assert result.error
    assert "filter" in result.error.casefold()


def test_current_view_columns_are_complete(service):
    result = service.execute("SELECT * FROM current_view LIMIT 1")

    assert result.error is None
    assert result.columns == [
        "id",
        "timestamp",
        "level",
        "source",
        "line",
        "message",
        "extra",
    ]


def test_user_with_query_runs_after_the_injected_cte(service):
    result = service.execute(
        "WITH errors AS (SELECT id FROM current_view WHERE level = 'ERROR') "
        "SELECT COUNT(*) FROM errors"
    )

    assert result.error is None
    assert result.rows == [[2]]


def test_user_recursive_query_runs_after_the_injected_cte(service):
    result = service.execute(
        "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n "
        "WHERE x < 5) SELECT COUNT(*) FROM n"
    )

    assert result.error is None
    assert result.rows == [[5]]


def test_explain_query_plan_runs(service):
    result = service.execute("EXPLAIN QUERY PLAN SELECT * FROM current_view")

    assert result.error is None
    assert result.columns == ["id", "parent", "notused", "detail"]
    assert result.rows


def test_plain_session_without_records_columns(tmp_path):
    plain = make_session(tmp_path / "plain", records=False, fast=False)

    try:
        result = SqlConsoleService(plain).execute(
            "SELECT id, message FROM current_view ORDER BY id"
        )
    finally:
        plain.close()

    assert result.error is None
    assert len(result.rows) == len(ROWS)
    assert result.columns == ["id", "message"]


# ---- the five starter recipes ------------------------------------------


def test_starter_recipes_are_click_first_and_cover_the_contract():
    ids = [recipe.id for recipe in STARTER_RECIPES]

    assert len(STARTER_RECIPES) >= 5
    assert ids == [
        "errors-by-file",
        "per-minute",
        "level-counts",
        "recent-errors",
        "long-messages",
    ]
    assert all("current_view" in recipe.sql for recipe in STARTER_RECIPES)
    assert all(recipe.title and recipe.description for recipe in STARTER_RECIPES)
    assert "id" in STARTER_RECIPES[3].sql  # click-through demo
    assert "id" in STARTER_RECIPES[4].sql
    assert "length(message)" in STARTER_RECIPES[4].sql


@pytest.mark.parametrize("recipe", STARTER_RECIPES, ids=lambda r: r.id)
def test_every_starter_recipe_runs_cleanly(service, recipe):
    result = service.execute(recipe.sql)

    assert result.error is None, (recipe.id, result.error)
    assert result.columns
    assert result.rows


def test_recent_errors_recipe_returns_error_rows_with_ids(service):
    recipe = next(r for r in STARTER_RECIPES if r.id == "recent-errors")
    result = service.execute(recipe.sql)

    assert result.error is None
    assert result.columns[0] == "id"
    assert result.rows
    assert {row[2] for row in result.rows} <= {"ERROR", "CRITICAL"}
