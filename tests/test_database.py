"""Protects the SQLite storage layer (Database): schema, insert, query, clear, close."""

import sqlite3

import pytest

pytestmark = pytest.mark.dual

ROWS = [
    ("2026-12-02 10:15:03", "INFO", "a.log", "first message"),
    ("2026-12-02 10:15:04", "ERROR", "a.log", "second message"),
    (None, "WARNING", "b.log", "third message"),
]


def count(db):
    return db.query("SELECT COUNT(*) FROM logs")[1][0][0]


def test_schema_columns(db):
    columns, rows = db.query("PRAGMA table_info(logs)")
    info = [(r["cid"], r["name"], r["type"], r["notnull"], r["pk"]) for r in rows]
    assert info == [
        (0, "id", "INTEGER", 0, 1),
        (1, "timestamp", "TEXT", 0, 0),
        (2, "level", "TEXT", 0, 0),
        (3, "source", "TEXT", 0, 0),
        (4, "message", "TEXT", 0, 0),
    ]


def test_schema_uses_autoincrement(db):
    sql = db.query("SELECT sql FROM sqlite_master WHERE name = 'logs'")[1][0][0]
    assert "AUTOINCREMENT" in sql


def test_schema_indexes(db):
    _, rows = db.query(
        "SELECT name, tbl_name FROM sqlite_master WHERE type = 'index' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )
    assert [(r["name"], r["tbl_name"]) for r in rows] == [
        ("idx_logs_level", "logs"),
        ("idx_logs_source", "logs"),
        ("idx_logs_timestamp", "logs"),
    ]


def test_index_columns(db):
    for index, column in [
        ("idx_logs_timestamp", "timestamp"),
        ("idx_logs_level", "level"),
        ("idx_logs_source", "source"),
    ]:
        _, rows = db.query(f"PRAGMA index_info({index})")
        assert [r["name"] for r in rows] == [column]


def test_new_database_is_empty(db):
    assert count(db) == 0


def test_insert_and_query_roundtrip(db):
    db.insert(ROWS)
    description, rows = db.query("SELECT * FROM logs ORDER BY id")
    assert [col[0] for col in description] == ["id", "timestamp", "level", "source", "message"]
    assert [tuple(r) for r in rows] == [
        (1, "2026-12-02 10:15:03", "INFO", "a.log", "first message"),
        (2, "2026-12-02 10:15:04", "ERROR", "a.log", "second message"),
        (3, None, "WARNING", "b.log", "third message"),
    ]


def test_rows_are_dict_like(db):
    db.insert(ROWS[:1])
    _, rows = db.query("SELECT id, timestamp, level, source, message FROM logs")
    row = rows[0]
    assert isinstance(row, sqlite3.Row)
    assert row["level"] == "INFO"
    assert row["message"] == "first message"
    assert row.keys() == ["id", "timestamp", "level", "source", "message"]


def test_insert_empty_list_is_noop(db):
    db.insert([])
    db.insert(None)
    assert count(db) == 0


def test_insert_accepts_generator_batches_twice(db):
    db.insert(list(ROWS))
    db.insert(list(ROWS))
    assert count(db) == 6


def test_insert_wrong_row_length_raises(db, is_new):
    if is_new:
        pytest.skip("logview keeps such a row as text: see ..._is_kept_as_text")

    with pytest.raises(sqlite3.Error):
        db.insert([("only", "three", "values")])


def test_insert_wrong_row_length_is_kept_as_text(db, is_new):
    if not is_new:
        pytest.skip("logp.py raises")
    # 3.5b: a row of the wrong shape (a plugin parser) is kept as a plain
    # INFO row with its text, and its source, instead of losing the batch
    db.insert([("only", "three", "src")])
    _, rows = db.query("SELECT level, source, message FROM logs")
    assert [tuple(r) for r in rows] == [("INFO", "src", "('only', 'three', 'src')")]


def test_insert_accepts_a_generator_and_loses_nothing_on_the_fallback(db, is_new):
    if not is_new:
        pytest.skip("logview only")
    rows = (r for r in [("t", "INFO", "s", "a"), ("t", "INFO", "s", "bad \ud800"), ("t", "INFO", "s", "c")])
    assert db.insert(rows) == 1
    assert [r["message"] for r in db.query("SELECT message FROM logs ORDER BY id")[1]] == [
        "a", "bad \ufffd", "c"]


def test_numeric_timestamp_is_stored_as_text(db):
    # JSON logs may give an int timestamp; the TEXT column converts it
    db.insert([(1764670508, "INFO", "s", "m")])
    _, rows = db.query("SELECT timestamp, typeof(timestamp) AS t FROM logs")
    assert (rows[0]["timestamp"], rows[0]["t"]) == ("1764670508", "text")


def test_query_with_params(db):
    db.insert(ROWS)
    _, rows = db.query("SELECT message FROM logs WHERE level = ?", ("ERROR",))
    assert [r["message"] for r in rows] == ["second message"]


def test_query_wrong_parameter_count_raises(db):
    with pytest.raises(sqlite3.Error):
        db.query("SELECT * FROM logs WHERE level = ?", ())


def test_ids_keep_increasing_after_clear(db):
    db.insert(ROWS)
    db.clear()
    assert count(db) == 0
    db.insert(ROWS[:1])
    _, rows = db.query("SELECT id FROM logs")
    assert rows[0]["id"] == 4  # AUTOINCREMENT does not restart after DELETE


def test_clear_empty_database_is_fine(db):
    db.clear()
    assert count(db) == 0


def test_close_makes_further_queries_fail(logp, tmp_path):
    database = logp.Database(tmp_path / "c.db")
    database.close()
    with pytest.raises(sqlite3.ProgrammingError):
        database.query("SELECT 1")


def test_data_persists_in_the_file_between_instances(logp, tmp_path):
    # current behaviour, bug B7 in HANDOFF.md (old rows survive) - will change in Phase 3
    path = tmp_path / "persist.db"
    first = logp.Database(path)
    first.insert(ROWS)
    first.close()
    second = logp.Database(path)
    try:
        assert count(second) == 3
    finally:
        second.close()


def test_schema_creation_is_idempotent(logp, tmp_path):
    path = tmp_path / "idem.db"
    logp.Database(path).close()
    second = logp.Database(path)
    try:
        _, rows = second.query("SELECT COUNT(*) FROM sqlite_master WHERE type = 'index' AND name LIKE 'idx_logs_%'")
        assert rows[0][0] == 3
    finally:
        second.close()


def test_query_allows_any_sql_including_destructive(db):
    # current behaviour, bug B3 in HANDOFF.md (SQL tab is not read-only) - will change in Phase 3
    db.insert(ROWS)
    db.query("DROP TABLE logs")
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        db.query("SELECT * FROM logs")


def test_unicode_roundtrip(db):
    db.insert([("2026-12-02 10:16:03", "INFO", "s", "Grüße für Müller, 5 € (ä ö ü)")])
    _, rows = db.query("SELECT message FROM logs")
    assert rows[0]["message"] == "Grüße für Müller, 5 € (ä ö ü)"


def test_database_can_be_used_from_another_thread(db):
    import threading

    errors = []

    def work():
        try:
            db.insert(ROWS)
        except Exception as exc:  # pragma: no cover - would fail the assert below
            errors.append(exc)

    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
    assert errors == []
    assert count(db) == 3
