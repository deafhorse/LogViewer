# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Spec #2 / Lane E, ticket S10: per-file non-destructive clock-skew offsets.

Synthetic data only: the timestamps, paths and messages below are invented.
The tests cover the pure shift helpers, the storage transaction (including
the hybrid FTS5 sync) and the live-tail / Workspace wiring.
"""

import json
import threading

import pytest

from logview.core import storage
from logview.core.storage import Database
from logview.core.time_offset import (
    MAX_OFFSET_MS,
    format_offset_short,
    offset_between,
    parse_offset_text,
    shift_canonical_timestamp,
)
from logview.services.session import LogSession
from logview.services.workspace import WorkspaceState, WorkspaceStore

A = "/logs/a.log"
B = "/logs/b.log"

needs_fts = pytest.mark.skipif(
    not storage.fts_supported(), reason="this SQLite has no FTS5 trigram"
)


# ---- pure helpers ---------------------------------------------------------


def test_shift_canonical_timestamp_is_pure_wall_clock_and_reversible():
    stamp = "2026-12-02 10:00:00.250"

    assert shift_canonical_timestamp(stamp, 0) == stamp
    assert shift_canonical_timestamp(stamp, None) == stamp
    assert shift_canonical_timestamp(None, 3500) is None
    assert shift_canonical_timestamp("", 3500) == ""
    assert shift_canonical_timestamp("not a time", 3500) == "not a time"

    # without milliseconds: accepted, comes back canonical
    assert (
        shift_canonical_timestamp("2026-12-02 10:00:00", 500)
        == "2026-12-02 10:00:00.500"
    )
    assert (
        shift_canonical_timestamp(stamp, -500)
        == "2026-12-02 09:59:59.750"
    )

    # midnight, month and leap-year rollovers
    assert (
        shift_canonical_timestamp("2026-12-31 23:59:59.999", 1)
        == "2027-01-01 00:00:00.000"
    )
    assert (
        shift_canonical_timestamp("2026-03-01 00:00:00.000", -1000)
        == "2026-02-28 23:59:59.000"
    )
    assert (
        shift_canonical_timestamp("2024-03-01 00:00:00.000", -1000)
        == "2024-02-29 23:59:59.000"
    )

    shifted = shift_canonical_timestamp(stamp, 3_723_456)

    assert shift_canonical_timestamp(shifted, -3_723_456) == stamp


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0", 0),
        ("+0", 0),
        ("-0", 0),
        ("+3.5s", 3500),
        ("-500ms", -500),
        ("+2m", 120_000),
        ("-1h", -3_600_000),
        ("+1h 30m", 5_400_000),
        ("1h30m", 5_400_000),
        ("+01:00:00", 3_600_000),
        ("-00:00:03.200", -3200),
        ("+2d", 172_800_000),
        ("1.5h", 5_400_000),
        (f"+{MAX_OFFSET_MS / 86_400_000:.0f}d", MAX_OFFSET_MS),
    ],
)
def test_parse_offset_text_accepts_the_human_forms(text, expected):
    assert parse_offset_text(text) == expected


@pytest.mark.parametrize(
    "text",
    ["", "abc", "3.5", "+3x", "1:2", "+01:00:00:00", "--5s", "1h -30m"],
)
def test_parse_offset_text_rejects_what_it_cannot_read(text):
    with pytest.raises(ValueError) as caught:
        parse_offset_text(text)

    assert str(caught.value)


def test_parse_offset_text_refuses_more_than_a_year():
    with pytest.raises(ValueError, match="365 days"):
        parse_offset_text("+366d")

    with pytest.raises(ValueError, match="365 days"):
        parse_offset_text("+100000:00:00")


def test_format_offset_short_badge_text():
    assert format_offset_short(0) == ""
    assert format_offset_short(3200) == "+3.2s"
    assert format_offset_short(-500) == "-500ms"
    assert format_offset_short(3_600_000) == "+1h"
    assert format_offset_short(-5_400_000) == "-01:30:00"
    assert format_offset_short(120_000) == "+2m"
    assert format_offset_short(-1500) == "-1.5s"


def test_offset_between_uses_the_same_canonical_form():
    assert (
        offset_between(
            "2026-12-02 10:00:00.000", "2026-12-02 10:00:03.500"
        )
        == 3500
    )
    assert (
        offset_between(
            "2026-12-02 10:00:03.500", "2026-12-02 10:00:00.000"
        )
        == -3500
    )
    assert (
        offset_between(
            "2026-02-28 23:59:59.000", "2026-03-01 00:00:00.000"
        )
        == 1000
    )
    assert (
        offset_between("2026-12-02 10:00:00", "2026-12-02 10:00:00.250")
        == 250
    )

    with pytest.raises(ValueError, match="Both timestamps"):
        offset_between("not a time", "2026-12-02 10:00:00.000")


# ---- storage: the shift and its revert ------------------------------------


def _rows(source, count, start_hour=10):
    return [
        (
            f"2026-12-02 {start_hour:02d}:00:{i:02d}.000",
            "INFO",
            source,
            f"row {i}",
            i + 1,
            None,
        )
        for i in range(count)
    ]


def _source_rows(db, source):
    return [
        tuple(row)
        for row in db.query(
            "SELECT timestamp, raw_timestamp FROM logs "
            "WHERE source = ? ORDER BY id",
            (source,),
        )[1]
    ]


def test_set_source_offset_shifts_keeps_raw_and_reverts(tmp_path):
    db = Database(tmp_path / "t.db", fast=True, records=True)

    try:
        db.insert(_rows(A, 5) + _rows(B, 3, start_hour=11))
        before_a = _source_rows(db, A)
        before_b = _source_rows(db, B)

        assert before_a[0] == ("2026-12-02 10:00:00.000", None)

        result = db.set_source_offset(A, 5000)

        assert result == {
            "updated": 5,
            "needs_fts_rebuild": False,
            "cancelled": False,
        }
        after_a = _source_rows(db, A)
        assert [row[0] for row in after_a] == [
            "2026-12-02 10:00:05.000",
            "2026-12-02 10:00:06.000",
            "2026-12-02 10:00:07.000",
            "2026-12-02 10:00:08.000",
            "2026-12-02 10:00:09.000",
        ]
        assert [row[1] for row in after_a] == [row[0] for row in before_a]
        assert _source_rows(db, B) == before_b  # other files untouched

        # Another offset starts from the file's own time, never from the
        # already shifted one.
        db.set_source_offset(A, -2000)
        assert [row[0] for row in _source_rows(db, A)] == [
            "2026-12-02 09:59:58.000",
            "2026-12-02 09:59:59.000",
            "2026-12-02 10:00:00.000",
            "2026-12-02 10:00:01.000",
            "2026-12-02 10:00:02.000",
        ]

        # Revert: the original times are restored and raw_timestamp is NULL
        # again ("same as timestamp").
        result = db.set_source_offset(A, 0)

        assert result["updated"] == 5 and result["cancelled"] is False
        assert _source_rows(db, A) == before_a
        assert all(row[1] is None for row in _source_rows(db, A))
    finally:
        db.close()


def test_insert_accepts_six_and_seven_value_rows(tmp_path):
    db = Database(tmp_path / "t.db", fast=True, records=True)

    try:
        repaired = db.insert(
            [
                ("2026-12-02 10:00:00.000", "INFO", A, "plain", 1, None),
                (
                    "2026-12-02 10:00:05.000",
                    "INFO",
                    A,
                    "shifted",
                    2,
                    None,
                    "2026-12-02 10:00:00.000",
                ),
            ]
        )

        assert repaired == 0
        rows = [
            tuple(row)
            for row in db.query(
                "SELECT message, raw_timestamp FROM logs ORDER BY id"
            )[1]
        ]
        assert rows == [("plain", None), ("shifted", "2026-12-02 10:00:00.000")]
    finally:
        db.close()


def test_set_source_offset_cancel_rolls_back_everything(tmp_path):
    db = Database(tmp_path / "t.db", fast=True, records=True)

    try:
        db.insert(_rows(A, 20))
        before = _source_rows(db, A)
        cancel = threading.Event()
        cancel.set()

        result = db.set_source_offset(A, 5000, cancel_event=cancel)

        assert result == {
            "updated": 0,
            "needs_fts_rebuild": False,
            "cancelled": True,
        }
        assert _source_rows(db, A) == before
    finally:
        db.close()


def test_cancel_after_the_first_chunk_rolls_back_the_work(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "FTS_CHUNK", 5)
    db = Database(tmp_path / "t.db", fast=True, records=True)

    try:
        db.insert(_rows(A, 17))
        before = _source_rows(db, A)
        cancel = threading.Event()

        def progress(done, total):
            assert total == 17

            if done >= 5:
                cancel.set()

        result = db.set_source_offset(
            A, 5000, cancel_event=cancel, on_progress=progress
        )

        assert result["cancelled"] is True
        assert result["updated"] == 0
        assert _source_rows(db, A) == before
    finally:
        db.close()


# ---- FTS5 stays in agreement with the exact filter ------------------------


def _ids(session, text):
    result = session.search(text, 0, 5000, "asc", 0)

    assert result.ok, (text, result.error)

    return [row["id"] for row in result.rows]


def _agree_with_and_without_fts(session, queries):
    """The same rows with the index on and off; returns the ``on`` answer."""
    on = {text: _ids(session, text) for text in queries}

    session.db.use_fts = False

    try:
        off = {text: _ids(session, text) for text in queries}
    finally:
        session.db.use_fts = True

    assert on == off

    return on


def _session_with_rows(tmp_path, name="app", rows=None):
    session = LogSession.for_app(tmp_path / name)
    session.db.insert(rows or (_rows(A, 150) + _rows(B, 20, start_hour=11)))

    return session


@needs_fts
def test_small_source_offset_keeps_the_fts_index_in_step(tmp_path):
    session = _session_with_rows(tmp_path)

    try:
        session.db.fts_build_all()
        assert session.db._fts_created and session.db.fts_upto > 0
        assert session.db.fts_hint() is not None

        result = session.set_source_offset(A, 3200)

        assert result["needs_fts_rebuild"] is False
        assert session.db.fts_upto > 0  # the index was not thrown away

        shifted = session.db.query(
            "SELECT timestamp, raw_timestamp FROM logs "
            "WHERE source = ? ORDER BY id LIMIT 1",
            (A,),
        )[1][0]
        assert tuple(shifted) == (
            "2026-12-02 10:00:03.200",
            "2026-12-02 10:00:00.000",
        )

        queries = [
            "2026-12-02 10:00:03.200",  # the new, shifted timestamp
            "2026-12-02 10:00:00.000",  # the old one must be gone
            "row 7",
            "level=INFO",
        ]
        answers = _agree_with_and_without_fts(session, queries)

        assert answers["2026-12-02 10:00:03.200"]
        assert answers["2026-12-02 10:00:00.000"] == []

        # The external-content index itself agrees with the rows (no stale
        # or duplicated entries after the in-place delete + re-insert).
        session.db.query("INSERT INTO logs_fts(logs_fts) VALUES ('integrity-check')")

        # Reverting keeps the index consistent too.
        result = session.set_source_offset(A, 0)

        assert result["needs_fts_rebuild"] is False
        restored = session.db.query(
            "SELECT timestamp, raw_timestamp FROM logs "
            "WHERE source = ? ORDER BY id LIMIT 1",
            (A,),
        )[1][0]
        assert tuple(restored) == ("2026-12-02 10:00:00.000", None)

        answers = _agree_with_and_without_fts(session, queries)
        assert answers["2026-12-02 10:00:00.000"]
        assert answers["2026-12-02 10:00:03.200"] == []
    finally:
        session.close()


@needs_fts
def test_large_source_offset_drops_the_index_then_rebuilds_in_agreement(
    tmp_path,
):
    session = _session_with_rows(
        tmp_path, "large", _rows(A, 400) + _rows(B, 10, start_hour=11)
    )

    try:
        session.db.fts_build_all()
        assert session.db.fts_upto > 0

        result = session.db.set_source_offset(A, 3200, fts_threshold=100)

        assert result == {
            "updated": 400,
            "needs_fts_rebuild": True,
            "cancelled": False,
        }
        assert session.db.fts_upto == 0  # the index was dropped once

        queries = [
            "2026-12-02 10:00:03.200",
            "2026-12-02 10:00:00.000",
            "row 3",
        ]

        # Even with an empty index the rows are correct (ids above fts_upto
        # are always candidates); this is what the user sees until the
        # background build has caught up.
        answers = _agree_with_and_without_fts(session, queries)
        assert answers["2026-12-02 10:00:03.200"]
        assert answers["2026-12-02 10:00:00.000"] == []

        session.db.fts_build_all()
        assert session.db.fts_upto > 0
        answers = _agree_with_and_without_fts(session, queries)
        assert answers["2026-12-02 10:00:03.200"]
        assert answers["2026-12-02 10:00:00.000"] == []

        result = session.db.set_source_offset(A, 0, fts_threshold=100)

        assert result["needs_fts_rebuild"] is True
        session.db.fts_build_all()

        answers = _agree_with_and_without_fts(session, queries)
        assert answers["2026-12-02 10:00:00.000"]
        assert answers["2026-12-02 10:00:03.200"] == []
    finally:
        session.close()


# ---- sorting and live tail ------------------------------------------------


def test_shifted_file_interleaves_with_the_others(tmp_path):
    session = LogSession.for_app(tmp_path / "merge")

    try:
        session.db.insert(
            [
                (
                    "2026-12-02 10:00:00.000",
                    "INFO",
                    A,
                    "a zero",
                    1,
                    None,
                ),
                (
                    "2026-12-02 10:00:10.000",
                    "INFO",
                    A,
                    "a ten",
                    2,
                    None,
                ),
                (
                    "2026-12-02 10:00:03.000",
                    "INFO",
                    B,
                    "b three",
                    1,
                    None,
                ),
                (
                    "2026-12-02 10:00:13.000",
                    "INFO",
                    B,
                    "b thirteen",
                    2,
                    None,
                ),
            ]
        )

        session.set_source_offset(B, 5000)

        ascending = session.search("", 0, 50, "asc")
        assert ascending.ok
        assert [row["message"] for row in ascending.rows] == [
            "a zero",
            "b three",
            "a ten",
            "b thirteen",
        ]
        assert [row["time"] for row in ascending.rows] == [
            "2026-12-02 10:00:00.000",
            "2026-12-02 10:00:08.000",
            "2026-12-02 10:00:10.000",
            "2026-12-02 10:00:18.000",
        ]

        _, plan = session.db.read_query(
            "EXPLAIN QUERY PLAN SELECT id FROM logs "
            "ORDER BY timestamp ASC, id ASC LIMIT 10"
        )
        text = " ".join(str(tuple(row)) for row in plan)

        assert "idx_logs_timestamp_id" in text
    finally:
        session.close()


def _line(stamp, level, message):
    return f"{stamp} {level} {message}\n"


def test_live_tail_and_reload_shift_new_rows_and_keep_the_raw_time(tmp_path):
    app_dir = tmp_path / "app"
    log = tmp_path / "logs" / "a.log"
    log.parent.mkdir(parents=True)
    log.write_text(
        _line("2026-12-02 10:00:00.000", "INFO", "first")
        + _line("2026-12-02 10:00:01.000", "ERROR", "second"),
        encoding="utf-8",
        newline="",
    )
    session = LogSession.for_app(app_dir)

    try:
        # The Workspace remembers the offset; the loader applies it.
        session.workspace_state.file_offsets = {str(log): 5000}
        session.ingest.add([str(log)], "Auto Detect")
        assert session.ingest.wait_idle(10)

        stored = [
            tuple(row)
            for row in session.db.query(
                "SELECT timestamp, raw_timestamp, level FROM logs ORDER BY id"
            )[1]
        ]
        assert stored == [
            ("2026-12-02 10:00:05.000", "2026-12-02 10:00:00.000", "INFO"),
            ("2026-12-02 10:00:06.000", "2026-12-02 10:00:01.000", "ERROR"),
        ]

        # A path with the other slash style is the same source.
        assert session.source_offset_ms(log.as_posix()) == 5000

        # Tail reads only the appended line and shifts it the same way.
        with open(log, "a", encoding="utf-8", newline="") as handle:
            handle.write(_line("2026-12-02 10:00:02.000", "WARNING", "third"))

        assert session.ingest._tail_source(str(log)) == 1

        last = tuple(
            session.db.query(
                "SELECT timestamp, raw_timestamp, level FROM logs ORDER BY id DESC "
                "LIMIT 1"
            )[1][0]
        )
        assert last == (
            "2026-12-02 10:00:07.000",
            "2026-12-02 10:00:02.000",
            "WARNING",
        )

        # A reload replaces the rows and shifts them again, never twice.
        session.ingest.load([str(log)])
        assert session.ingest.wait_idle(10)

        stored = [
            tuple(row)
            for row in session.db.query(
                "SELECT timestamp, raw_timestamp FROM logs ORDER BY id"
            )[1]
        ]
        assert len(stored) == 3
        assert [row[0] for row in stored] == [
            "2026-12-02 10:00:05.000",
            "2026-12-02 10:00:06.000",
            "2026-12-02 10:00:07.000",
        ]
        assert [row[1] for row in stored] == [
            "2026-12-02 10:00:00.000",
            "2026-12-02 10:00:01.000",
            "2026-12-02 10:00:02.000",
        ]
    finally:
        session.close()


# ---- the Workspace file ---------------------------------------------------


def test_workspace_file_offsets_round_trip_and_v1_compatibility(tmp_path):
    app_dir = tmp_path / "app"
    store = WorkspaceStore(app_dir)
    state = WorkspaceState(
        file_offsets={
            A: 3200,
            "/logs/zero.log": 0,
            "/logs/text.log": "nope",
            "/logs/huge.log": MAX_OFFSET_MS + 1,
            "/logs/bool.log": True,
        }
    )

    saved = store.save(state)

    assert saved.file_offsets == {A: 3200}
    assert store.load().file_offsets == {A: 3200}

    # A v1 Workspace written before S10 has no key at all: it still loads.
    legacy = {
        "version": 1,
        "sources": [],
        "filter_text": "",
        "level_chips": {"mode": "hide", "items": []},
    }
    (app_dir / "workspace.json").write_text(
        json.dumps(legacy), encoding="utf-8"
    )

    loaded = store.load()

    assert loaded.notice == ""
    assert loaded.file_offsets == {}
