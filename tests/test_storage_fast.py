# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Fast storage mode (WAL, (timestamp, id) index, read-only connection).

logview only: logp.py has no such mode, so none of this is dual-run.
"""

import sqlite3
import threading

import pytest

from logview.core.storage import Database

ROWS = [
    (f"2026-12-02 10:00:{i % 60:02d}.000", "INFO", "a.log", f"message {i}")
    for i in range(50)
]

PAGE_SQL = (
    "SELECT id, timestamp FROM logs "
    "ORDER BY timestamp DESC, id DESC LIMIT ? OFFSET ?"
)


@pytest.fixture
def fast_db(tmp_path):
    db = Database(tmp_path / "fast.db", fast=True)
    yield db

    try:
        db.close()
    except sqlite3.Error:
        pass


def first_value(db, sql):
    return db.query(sql)[1][0][0]


def test_fast_sets_wal_and_normal_sync(fast_db):
    assert first_value(fast_db, "PRAGMA journal_mode").lower() == "wal"
    assert first_value(fast_db, "PRAGMA synchronous") == 1  # NORMAL


def test_default_is_unchanged(tmp_path):
    db = Database(tmp_path / "plain.db")

    try:
        assert first_value(db, "PRAGMA journal_mode").lower() == "delete"
        assert db.read_db is None
        assert not db.fast
        names = {
            r["name"]
            for r in db.query(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )[1]
        }
        assert "idx_logs_timestamp" in names
        assert "idx_logs_timestamp_id" not in names
        # without fast mode read_query just uses the normal connection
        db.insert(ROWS)
        assert db.read_query("SELECT COUNT(*) FROM logs")[1][0][0] == 50
    finally:
        db.close()


def test_index_exists_and_serves_newest_first_paging(fast_db):
    fast_db.insert(ROWS)
    plan = " ".join(
        str(r["detail"])
        for r in fast_db.query("EXPLAIN QUERY PLAN " + PAGE_SQL, (10, 20))[1]
    )
    assert "idx_logs_timestamp_id" in plan
    assert "TEMP B-TREE" not in plan.upper()  # no extra sort step


def test_read_connection_sees_committed_rows(fast_db):
    assert fast_db.read_query("SELECT COUNT(*) FROM logs")[1][0][0] == 0
    fast_db.insert(ROWS)
    assert fast_db.read_query("SELECT COUNT(*) FROM logs")[1][0][0] == 50
    fast_db.insert(ROWS[:5])
    assert fast_db.read_query("SELECT COUNT(*) FROM logs")[1][0][0] == 55


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO logs (timestamp, level, source, message) "
        "VALUES ('t', 'INFO', 's', 'm')",
        "DELETE FROM logs",
        "DROP TABLE logs",
        "CREATE TABLE evil (x)",
        "PRAGMA query_only=OFF",
    ],
)
def test_read_connection_cannot_write(fast_db, sql):
    fast_db.insert(ROWS)

    try:
        fast_db.read_query(sql)
    except sqlite3.Error:
        pass

    # even a PRAGMA that "works" must not have opened the door
    with pytest.raises(sqlite3.Error):
        fast_db.read_query("DELETE FROM logs")

    assert fast_db.read_query("SELECT COUNT(*) FROM logs")[1][0][0] == 50

    # no stuck transaction: later writes by the loader are visible
    assert not fast_db.read_db.in_transaction
    fast_db.insert(ROWS[:7])
    assert fast_db.read_query("SELECT COUNT(*) FROM logs")[1][0][0] == 57
    assert not fast_db.read_db.in_transaction


def test_explicit_begin_does_not_freeze_the_snapshot(fast_db):
    fast_db.insert(ROWS)
    fast_db.read_query("BEGIN")
    assert not fast_db.read_db.in_transaction  # rolled back at once
    fast_db.insert(ROWS[:3])
    assert fast_db.read_query("SELECT COUNT(*) FROM logs")[1][0][0] == 53
    fast_db.count_query("BEGIN")
    assert not fast_db.count_db.in_transaction
    fast_db.insert(ROWS[:2])
    assert fast_db.count_query("SELECT COUNT(*) FROM logs")[1][0][0] == 55


def test_attach_fails_and_creates_no_file(fast_db, tmp_path):
    target = tmp_path / "evil.db"

    for run in (fast_db.read_query, fast_db.count_query):
        with pytest.raises(sqlite3.Error):
            run(f"ATTACH DATABASE '{target.as_posix()}' AS evil")

    assert not target.exists()


def test_count_connection_is_separate_and_read_only(fast_db):
    fast_db.insert(ROWS)
    assert fast_db.count_db is not fast_db.read_db
    assert fast_db.count_query("SELECT COUNT(*) FROM logs")[1][0][0] == 50

    with pytest.raises(sqlite3.Error):
        fast_db.count_query("DELETE FROM logs")


def test_checkpoint_truncates_the_wal(tmp_path):
    db = Database(tmp_path / "w.db", fast=True)

    try:
        for _ in range(20):
            db.insert(ROWS * 20)

        wal = tmp_path / "w.db-wal"
        assert wal.exists() and wal.stat().st_size > 0
        db.checkpoint()
        assert wal.stat().st_size == 0
        assert db.read_query("SELECT COUNT(*) FROM logs")[1][0][0] == 20_000
    finally:
        db.close()


def test_checkpoint_without_fast_mode_does_nothing(tmp_path):
    db = Database(tmp_path / "p.db")

    try:
        db.checkpoint()
    finally:
        db.close()


@pytest.mark.parametrize("name", ["with space.db", "hash#name.db", "per%cent.db"])
def test_odd_file_names_work(tmp_path, name):
    folder = tmp_path / "dir with #1 and 50%"
    folder.mkdir()
    db = Database(folder / name, fast=True)

    try:
        db.insert(ROWS)
        assert db.read_query("SELECT COUNT(*) FROM logs")[1][0][0] == 50
    finally:
        db.close()


def test_read_only_uri_builder():
    from logview.core.storage import uri_from_posix_path as uri

    assert uri("C:/Logs/a.db") == "file:/C:/Logs/a.db?mode=ro"
    assert uri("C:/My Logs/a#1 %.db") == "file:/C:/My%20Logs/a%231%20%25.db?mode=ro"
    assert uri("/home/me/a b.db") == "file:/home/me/a%20b.db?mode=ro"
    assert uri("//server/share/C$/x y.db") == "file:////server/share/C%24/x%20y.db?mode=ro"


def test_failed_reader_open_closes_the_writer(tmp_path, monkeypatch):
    opened = []
    real_connect = sqlite3.connect

    def spy(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        opened.append(conn)
        return conn

    def boom(path):
        raise sqlite3.OperationalError("cannot open")

    monkeypatch.setattr(sqlite3, "connect", spy)
    monkeypatch.setattr(Database, "_open_read_connection", staticmethod(boom))

    with pytest.raises(sqlite3.OperationalError):
        Database(tmp_path / "x.db", fast=True)

    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute("SELECT 1")  # the writer connection is closed


def test_clear_is_seen_by_the_read_connection(fast_db):
    fast_db.insert(ROWS)
    assert fast_db.read_query("SELECT COUNT(*) FROM logs")[1][0][0] == 50
    fast_db.clear()
    assert fast_db.read_query("SELECT COUNT(*) FROM logs")[1][0][0] == 0
    fast_db.insert(ROWS[:3])
    assert fast_db.read_query("SELECT COUNT(*) FROM logs")[1][0][0] == 3


def test_close_closes_both_connections(tmp_path):
    db = Database(tmp_path / "c.db", fast=True)
    db.close()

    with pytest.raises(sqlite3.ProgrammingError):
        db.query("SELECT 1")

    with pytest.raises(sqlite3.ProgrammingError):
        db.read_query("SELECT 1")


def test_read_query_does_not_wait_for_the_writer_lock(fast_db):
    fast_db.insert(ROWS)
    holding = threading.Event()
    release = threading.Event()
    answer = {}

    def hold_writer_lock():
        with fast_db.lock:
            holding.set()
            release.wait(timeout=30)

    def reader():
        answer["rows"] = fast_db.read_query(PAGE_SQL, (10, 0))[1]

    holder = threading.Thread(target=hold_writer_lock, daemon=True)
    holder.start()
    assert holding.wait(timeout=10)

    try:
        worker = threading.Thread(target=reader, daemon=True)
        worker.start()
        worker.join(timeout=10)  # a hang would show here, not a flaky time
        assert not worker.is_alive(), "read waited for the writer lock"
        assert len(answer["rows"]) == 10
    finally:
        release.set()
        holder.join(timeout=10)


def test_reads_work_while_a_writer_transaction_is_open(fast_db):
    """WAL: a reader sees the last commit while the writer is mid-batch."""
    fast_db.insert(ROWS)
    in_transaction = threading.Event()
    release = threading.Event()
    answer = {}

    def writer():
        with fast_db.lock:
            fast_db.db.executemany(
                "INSERT INTO logs (timestamp, level, source, message) "
                "VALUES (?, ?, ?, ?)",
                ROWS,
            )  # not committed yet
            in_transaction.set()
            release.wait(timeout=30)
            fast_db.db.commit()

    thread = threading.Thread(target=writer, daemon=True)
    thread.start()
    assert in_transaction.wait(timeout=10)

    def reader():
        answer["n"] = fast_db.read_query("SELECT COUNT(*) FROM logs")[1][0][0]

    worker = threading.Thread(target=reader, daemon=True)
    worker.start()
    worker.join(timeout=10)

    try:
        assert not worker.is_alive()
        assert answer["n"] == 50  # the uncommitted batch is not visible
    finally:
        release.set()
        thread.join(timeout=10)

    assert fast_db.read_query("SELECT COUNT(*) FROM logs")[1][0][0] == 100
