# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""LogSession.count and paging in the app's fast mode (logview only)."""

import threading

import pytest

from logview.services.session import MAX_PAGE_SIZE, LogSession

TOTAL = 12_345


@pytest.fixture
def app_session(tmp_path):
    s = LogSession.for_app(tmp_path / "app")
    s.db.insert(
        [
            (
                f"2026-12-02 {i // 3600 % 24:02d}:{i // 60 % 60:02d}:{i % 60:02d}.000",
                "ERROR" if i % 10 == 0 else "INFO",
                "/var/log/a.log",
                f"message {i}",
            )
            for i in range(TOTAL)
        ]
    )
    yield s
    s.close()


def test_for_app_uses_fast_storage(app_session):
    assert app_session.db.fast
    assert app_session.db.read_db is not None


def test_count_good_filters(app_session):
    assert app_session.count("").total == TOTAL
    assert app_session.count(None).total == TOTAL
    errors = app_session.count("level=ERROR")
    assert errors.ok and errors.total == len(range(0, TOTAL, 10))
    assert app_session.count("level=NOSUCH").total == 0


def test_count_matches_the_search(app_session):
    for text in ("level=ERROR", "message 12", "level=INFO AND message=*99*"):
        found = 0
        offset = 0

        while True:
            rows = app_session.search(text, offset=offset, limit=MAX_PAGE_SIZE).rows
            found += len(rows)
            offset += MAX_PAGE_SIZE

            if len(rows) < MAX_PAGE_SIZE:
                break

        assert app_session.count(text).total == found


@pytest.mark.parametrize(
    "text",
    ["level=ERROR AND", "(level=ERROR", "AND OR", "level=ERROR OR OR x",
     '"open quote', "level>=WARNNG", "NOT", "(", "id>1", "\ud800"],
)
def test_count_bad_filter_never_raises(app_session, text):
    result = app_session.count(text)
    assert not result.ok
    assert result.error and result.total == 0


def test_count_after_close_does_not_raise(tmp_path):
    s = LogSession.for_app(tmp_path / "app")
    s.close()
    result = s.count("")
    assert not result.ok and result.error


def test_count_with_odd_filter_types_does_not_raise(app_session):
    result = app_session.count(12345)  # a number is read as text to find
    assert result.ok and result.total == 0


def test_pages_are_disjoint_ordered_and_complete(app_session):
    size = 5000
    pages = [
        app_session.search("", offset=p * size, limit=size).rows
        for p in range(4)
    ]
    assert [len(p) for p in pages] == [5000, 5000, 2345, 0]
    ids = [r["id"] for page in pages for r in page]
    assert len(ids) == len(set(ids)) == TOTAL
    keys = [(r["time"], r["id"]) for page in pages for r in page]
    assert keys == sorted(keys, reverse=True)


def test_ten_thousand_cap_is_gone_in_the_app(app_session):
    # the last page lies beyond row 10,000 and is reachable
    rows = app_session.search("", offset=10_000, limit=5000).rows
    assert len(rows) == TOTAL - 10_000
    # the page size itself is limited to the sane maximum
    assert len(app_session.search("", limit=1_000_000).rows) == MAX_PAGE_SIZE


def test_search_does_not_wait_for_the_writer_lock(app_session):
    holding = threading.Event()
    release = threading.Event()
    done = {}

    def hold():
        with app_session.db.lock:
            holding.set()
            release.wait(timeout=30)

    def run():
        done["search"] = app_session.search("level=ERROR", limit=20)
        done["count"] = app_session.count("level=ERROR")

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert holding.wait(timeout=10)

    try:
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(timeout=10)
        assert not worker.is_alive(), "search/count waited for the writer lock"
        assert done["search"].ok and len(done["search"].rows) == 20
        assert done["count"].ok and done["count"].total > 0
    finally:
        release.set()
        holder.join(timeout=10)


def test_search_while_another_thread_inserts(app_session):
    stop = threading.Event()
    errors = []

    def insert():
        for n in range(30):
            app_session.db.insert(
                [("2026-12-03 00:00:00.000", "INFO", "b.log", f"x{n}-{i}") for i in range(200)]
            )

        stop.set()

    writer = threading.Thread(target=insert, daemon=True)
    writer.start()

    while not stop.is_set():
        result = app_session.search("", limit=100)
        count = app_session.count("")

        if not (result.ok and count.ok):
            errors.append((result.error, count.error))

    writer.join(timeout=30)
    assert not errors
    assert app_session.count("").total == TOTAL + 6000


def test_count_does_not_block_a_search(app_session):
    holding = threading.Event()
    release = threading.Event()
    done = {}

    def hold():
        with app_session.db.count_lock:
            holding.set()
            release.wait(timeout=30)

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert holding.wait(timeout=10)

    def run():
        done["search"] = app_session.search("", limit=10)

    try:
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(timeout=10)
        assert not worker.is_alive(), "search waited for the count lock"
        assert len(done["search"].rows) == 10
    finally:
        release.set()
        holder.join(timeout=10)


def test_interrupted_count_is_cancelled_not_an_error(app_session, monkeypatch):
    real = app_session.db.count_query

    def interrupted(sql, params=()):
        import sqlite3

        raise sqlite3.OperationalError("interrupted")

    monkeypatch.setattr(app_session.db, "count_query", interrupted)
    result = app_session.count("level=ERROR")
    assert result.cancelled and not result.ok
    assert result.error is None
    monkeypatch.setattr(app_session.db, "count_query", real)
    assert app_session.count("level=ERROR").ok


def test_interrupt_count_stops_a_running_count(app_session):
    started = threading.Event()
    done = {}
    conn = app_session.db.count_db

    # a long recursive query on the count connection; interrupt from outside
    sql = (
        "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r "
        "WHERE n < 2000000000) SELECT COUNT(*) FROM r"
    )

    def run():
        import sqlite3

        started.set()

        try:
            app_session.db.count_query(sql)
            done["result"] = "finished"
        except sqlite3.OperationalError as exc:
            done["result"] = str(exc)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    assert started.wait(timeout=10)

    for _ in range(200):  # the interrupt only hits a statement that runs
        app_session.interrupt_count()
        worker.join(timeout=0.05)

        if not worker.is_alive():
            break

    assert not worker.is_alive()
    assert "interrupted" in done["result"]
    assert conn is app_session.db.count_db
    assert app_session.count("").total == TOTAL  # connection still usable


def test_checkpoint_shrinks_the_wal(app_session):
    wal = app_session.app_dir / "logview.db-wal"
    app_session.db.checkpoint()
    assert not wal.exists() or wal.stat().st_size == 0


def test_fresh_db_keeps_main_file_when_wal_cannot_be_deleted(tmp_path, monkeypatch):
    from pathlib import Path

    from logview.services import session as session_module

    db_path = tmp_path / "logview.db"
    db_path.write_bytes(b"old")
    wal = tmp_path / "logview.db-wal"
    wal.write_bytes(b"old wal")
    calls = []
    real_unlink = Path.unlink

    def fake_unlink(self, missing_ok=False):
        calls.append(self.name)

        if self.name.endswith("-wal"):
            raise PermissionError("in use")

        return real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", fake_unlink)
    session_module._empty_database_file(db_path)

    assert db_path.exists() and wal.exists()
    assert calls[0].endswith("-wal")
    assert "logview.db" not in calls  # main file never attempted


def test_fresh_db_deletes_everything_when_possible(tmp_path):
    from logview.services import session as session_module

    db_path = tmp_path / "logview.db"

    for suffix in ("", "-wal", "-shm", "-journal"):
        (tmp_path / ("logview.db" + suffix)).write_bytes(b"x")

    session_module._empty_database_file(db_path)
    assert list(tmp_path.iterdir()) == []
