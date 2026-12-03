# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Row order (newest/oldest first) and "jump to time" of LogSession (step 3.4b)."""

import pytest

from logview.services.session import LogSession, parse_jump_time

TOTAL = 3000


def stamp(i, day="2026-12-02"):
    return f"{day} {i // 3600 % 24:02d}:{i // 60 % 60:02d}:{i % 60:02d}.000"


@pytest.fixture
def app_session(tmp_path):
    s = LogSession.for_app(tmp_path / "app")
    s.db.insert(
        [
            (stamp(i), "ERROR" if i % 10 == 0 else "INFO", "/v/a.log", f"message {i}")
            for i in range(TOTAL)
        ]
    )
    yield s
    s.close()


def messages(result):
    return [r["message"] for r in result.rows]


# ---- order ---------------------------------------------------------------


def test_default_is_newest_first(app_session):
    rows = app_session.search("", 0, 3).rows
    assert [r["message"] for r in rows] == ["message 2999", "message 2998", "message 2997"]
    assert app_session.search("", 0, 3, "desc").rows == rows


def test_oldest_first(app_session):
    assert messages(app_session.search("", 0, 3, "asc")) == [
        "message 0", "message 1", "message 2",
    ]


def test_asc_and_desc_are_mirror_images(app_session):
    # (a page is at most 5000 rows in fast mode, so TOTAL fits in one page)
    asc = app_session.search("", 0, TOTAL, "asc").rows
    desc = app_session.search("", 0, TOTAL, "desc").rows
    assert len(asc) == len(desc) == TOTAL
    assert [r["id"] for r in asc] == [r["id"] for r in reversed(desc)]


def test_pages_in_both_orders(app_session):
    assert messages(app_session.search("", 100, 2, "asc")) == ["message 100", "message 101"]
    assert messages(app_session.search("", 100, 2, "desc")) == ["message 2899", "message 2898"]
    # last page is short
    assert messages(app_session.search("", TOTAL - 1, 5, "asc")) == ["message 2999"]
    assert messages(app_session.search("", TOTAL - 1, 5, "desc")) == ["message 0"]


def test_order_with_a_filter(app_session):
    asc = messages(app_session.search("level=ERROR", 0, 3, "asc"))
    desc = messages(app_session.search("level=ERROR", 0, 3, "desc"))
    assert asc == ["message 0", "message 10", "message 20"]
    assert desc == ["message 2990", "message 2980", "message 2970"]


def test_equal_times_keep_a_stable_order(tmp_path):
    s = LogSession.for_app(tmp_path / "app")
    try:
        s.db.insert([("2026-12-02 10:00:00.000", "INFO", "/v/a.log", f"m{i}") for i in range(5)])
        assert messages(s.search("", 0, 10, "asc")) == ["m0", "m1", "m2", "m3", "m4"]
        assert messages(s.search("", 0, 10, "desc")) == ["m4", "m3", "m2", "m1", "m0"]
    finally:
        s.close()


@pytest.mark.parametrize(
    "bad",
    ["", "ASC", "DESC", "up", None, 1, "desc; DROP TABLE logs", "asc, id DESC", "timestamp"],
)
def test_bad_order_is_an_error_not_sql(app_session, bad):
    result = app_session.search("", 0, 10, bad)
    assert not result.ok
    assert result.rows == []
    assert "order" in result.error
    assert app_session.count("").total == TOTAL  # table untouched


@pytest.mark.parametrize("order", ["asc", "desc"])
def test_both_orders_use_the_timestamp_index(app_session, order):
    direction = "ASC" if order == "asc" else "DESC"
    sql = (
        "EXPLAIN QUERY PLAN SELECT id, timestamp, level, source, message FROM logs "
        f"ORDER BY timestamp {direction}, id {direction} LIMIT ? OFFSET ?"
    )
    plan = " | ".join(str(r[3]) for r in app_session.db.read_query(sql, (10, 20))[1])
    assert "idx_logs_timestamp_id" in plan
    assert "TEMP B-TREE" not in plan.upper()


# ---- parse_jump_time -------------------------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [
        ("10:30", (None, "10:30:00.000", "10:30:59.999")),
        ("9:05", (None, "09:05:00.000", "09:05:59.999")),
        ("10:30:15", (None, "10:30:15.000", "10:30:15.999")),
        ("10:30:15.5", (None, "10:30:15.500", "10:30:15.500")),
        ("10:30:15,123", (None, "10:30:15.123", "10:30:15.123")),
        ("2026-12-02 10:30", ("2026-12-02", "10:30:00.000", "10:30:59.999")),
        ("2026-12-02 10:30:15", ("2026-12-02", "10:30:15.000", "10:30:15.999")),
        ("2026-12-02T10:30:15", ("2026-12-02", "10:30:15.000", "10:30:15.999")),
        ("  2026-12-02   10:30  ", ("2026-12-02", "10:30:00.000", "10:30:59.999")),
        ("2026-12-02", ("2026-12-02", "00:00:00.000", "23:59:59.999")),
        ("23:59:59", (None, "23:59:59.000", "23:59:59.999")),
        ("00:00", (None, "00:00:00.000", "00:00:59.999")),
    ],
)
def test_parse_jump_time_good(text, expected):
    assert parse_jump_time(text) == expected


@pytest.mark.parametrize(
    "text",
    ["", "   ", None, "abc", "25:00", "10:60", "10:30:61", "2026-13-01 10:00",
     "2026-02-30", "10", "10:3", "2026-12-02 10", "10:30:15.1234", "' OR 1=1 --",
     "10:30; DROP TABLE logs"],
)
def test_parse_jump_time_bad(text):
    with pytest.raises(ValueError) as info:
        parse_jump_time(text)

    assert "time" in str(info.value) or "date" in str(info.value)


# ---- position_of_time ------------------------------------------------------


def test_position_newest_first(app_session):
    # 00:10:00 is message 600; newer rows are those after it
    result = app_session.position_of_time("", "2026-12-02 00:10:00", "desc")
    assert result.ok
    # first row at or before 00:10:00.999 is message 600 -> 2399 rows are newer
    assert result.index == TOTAL - 1 - 600
    row = app_session.search("", result.index, 1, "desc").rows[0]
    assert row["message"] == "message 600"
    assert result.target == "2026-12-02 00:10:00.999"


def test_position_oldest_first(app_session):
    result = app_session.position_of_time("", "2026-12-02 00:10:00", "asc")
    assert result.ok and result.index == 600
    assert app_session.search("", result.index, 1, "asc").rows[0]["message"] == "message 600"
    assert result.target == "2026-12-02 00:10:00.000"


def test_position_minute_precision(app_session):
    # minute 00:10 holds messages 600..659
    asc = app_session.position_of_time("", "00:10", "asc")
    desc = app_session.position_of_time("", "00:10", "desc")
    assert app_session.search("", asc.index, 1, "asc").rows[0]["message"] == "message 600"
    assert app_session.search("", desc.index, 1, "desc").rows[0]["message"] == "message 659"


def test_time_only_uses_the_date_of_the_newest_row(tmp_path):
    s = LogSession.for_app(tmp_path / "app")
    try:
        s.db.insert(
            [(stamp(i, "2026-12-01"), "INFO", "/v/a.log", f"old {i}") for i in range(100)]
            + [(stamp(i, "2026-12-02"), "INFO", "/v/a.log", f"new {i}") for i in range(100)]
        )
        result = s.position_of_time("", "00:00:30", "asc")
        assert result.ok
        assert result.target.startswith("2026-12-02")
        assert result.index == 100 + 30
        explicit = s.position_of_time("", "2026-12-01 00:00:30", "asc")
        assert explicit.index == 30
    finally:
        s.close()


def test_position_with_a_filter(app_session):
    # ERROR rows are every 10th message; with the filter the position counts
    # only matching rows
    result = app_session.position_of_time("level=ERROR", "2026-12-02 00:10:00", "asc")
    assert result.ok and result.index == 60  # messages 0,10,...,590 are older
    row = app_session.search("level=ERROR", result.index, 1, "asc").rows[0]
    assert row["message"] == "message 600"


def test_position_beyond_the_ends(app_session):
    assert app_session.position_of_time("", "2025-01-01 00:00", "asc").index == 0
    assert app_session.position_of_time("", "2027-01-01 00:00", "desc").index == 0
    # beyond the far end: index equals the row count (the caller clamps)
    assert app_session.position_of_time("", "2027-01-01 00:00", "asc").index == TOTAL
    assert app_session.position_of_time("", "2025-01-01 00:00", "desc").index == TOTAL


@pytest.mark.parametrize("order", ["asc", "desc"])
def test_position_never_raises(app_session, order):
    for text in ("", "nonsense", "25:99", None, "10:30; DROP TABLE logs", "2026-02-30"):
        result = app_session.position_of_time("", text, order)
        assert not result.ok and result.index is None and result.error

    bad_filter = app_session.position_of_time("level=ERROR AND", "10:30", order)
    # app mode: the new filter language speaks for itself (3.3a)
    assert not bad_filter.ok and "ends with AND" in bad_filter.error
    assert not app_session.position_of_time("", "10:30", "sideways").ok
    assert app_session.count("").total == TOTAL


def test_position_in_an_empty_database(tmp_path):
    s = LogSession.for_app(tmp_path / "app")
    try:
        assert not s.position_of_time("", "10:30", "desc").ok  # time only: no date known
        result = s.position_of_time("", "2026-12-02 10:30", "desc")
        assert result.ok and result.index == 0
    finally:
        s.close()


def test_position_uses_bound_parameters(tmp_path):
    # a filter value full of quotes / SQL words is data, never SQL
    s = LogSession.for_app(tmp_path / "app")
    try:
        s.db.insert(
            [
                ("2026-12-02 10:00:00.000", "INFO", "/v/a.log", "x'; DROP TABLE logs; --"),
                ("2026-12-02 10:00:10.000", "INFO", "/v/a.log", "plain"),
                ("2026-12-02 10:00:20.000", "INFO", "/v/a.log", "x'; DROP TABLE logs; --"),
            ]
        )
        text = "message=\"x'; DROP TABLE logs; --\""
        assert s.count(text).total == 2
        result = s.position_of_time(text, "2026-12-02 10:00:15", "asc")
        assert result.ok and result.index == 1
        assert s.count("").total == 3  # table still there
    finally:
        s.close()


def test_position_with_rows_without_a_time(tmp_path):
    # time-less rows (text parser) sort first when oldest first, last when
    # newest first; the position must count them the same way
    s = LogSession.for_app(tmp_path / "app")
    try:
        s.db.insert(
            [(None, "INFO", "/v/a.log", f"none{i}") for i in range(4)]
            + [(stamp(i), "INFO", "/v/a.log", f"t{i}") for i in range(10)]
            + [(None, "ERROR", "/v/a.log", "none-error")]
        )
        asc = s.position_of_time("", "2026-12-02 00:00:05", "asc")
        rows = s.search("", asc.index, 1, "asc").rows
        assert rows[0]["message"] == "t5"
        desc = s.position_of_time("", "2026-12-02 00:00:05", "desc")
        rows = s.search("", desc.index, 1, "desc").rows
        assert rows[0]["message"] == "t5"
        # with a filter that keeps some time-less rows
        asc = s.position_of_time("level=ERROR OR message=t*", "2026-12-02 00:00:05", "asc")
        rows = s.search("level=ERROR OR message=t*", asc.index, 1, "asc").rows
        assert rows[0]["message"] == "t5"
        assert asc.index == 1 + 5  # the one time-less ERROR row + t0..t4
    finally:
        s.close()


def test_time_only_ignores_times_that_are_not_dates(tmp_path):
    s = LogSession.for_app(tmp_path / "app")
    try:
        s.db.insert(
            [
                ("zzz-unknown", "INFO", "/v/a.log", "weird"),
                ("2026-12-02 10:00:00.000", "INFO", "/v/a.log", "ok"),
            ]
        )
        result = s.position_of_time("", "10:00", "asc")
        assert result.ok and result.target.startswith("2026-12-02")
        only_weird = s.position_of_time("message=weird", "10:00", "asc")
        assert not only_weird.ok and "date" in only_weird.error
    finally:
        s.close()


def test_position_uses_the_page_connection_not_the_count_connection(app_session):
    # a count holding its own connection must not block or stop a jump
    with app_session.db.count_lock:
        result = app_session.position_of_time("", "2026-12-02 00:10:00", "asc")

    assert result.ok and result.index == 600
    app_session.interrupt_count()
    assert app_session.position_of_time("", "2026-12-02 00:10:00", "asc").ok


# ---- position_of_row (keep the same row on screen while rows arrive) --------


@pytest.mark.parametrize("order", ["asc", "desc"])
def test_position_of_row_matches_the_search(app_session, order):
    page = app_session.search("", 1234, 3, order).rows

    for offset, row in enumerate(page):
        result = app_session.position_of_row("", order, row["time"], row["id"])
        assert result.ok and result.index == 1234 + offset


@pytest.mark.parametrize("order", ["asc", "desc"])
def test_position_of_row_with_a_filter_and_equal_times(tmp_path, order):
    s = LogSession.for_app(tmp_path / "app")
    try:
        s.db.insert(
            [("2026-12-02 10:00:00.000", "ERROR" if i % 2 else "INFO", "/v/a.log", f"m{i}") for i in range(10)]
        )
        rows = s.search("level=ERROR", 0, 10, order).rows
        assert len(rows) == 5

        for index, row in enumerate(rows):
            assert s.position_of_row("level=ERROR", order, row["time"], row["id"]).index == index
    finally:
        s.close()


def test_position_of_row_bad_input_never_raises(app_session):
    assert not app_session.position_of_row("", "sideways", "2026-12-02 00:00:00.000", 1).ok
    assert not app_session.position_of_row("", "asc", None, 1).ok
    assert not app_session.position_of_row("", "asc", "", 1).ok
    assert not app_session.position_of_row("", "asc", "2026-12-02 00:00:00.000", "x").ok
    assert not app_session.position_of_row("level=ERROR AND", "asc", "2026-12-02 00:00:00.000", 1).ok
    assert app_session.count("").total == TOTAL


def test_position_of_row_follows_rows_added_before_it(app_session):
    row = app_session.search("", 10, 1, "desc").rows[0]
    before = app_session.position_of_row("", "desc", row["time"], row["id"]).index
    # newer rows arrive: the same row moves down by that many places
    app_session.db.insert([("2027-01-01 00:00:00.000", "INFO", "/v/a.log", f"n{i}") for i in range(7)])
    after = app_session.position_of_row("", "desc", row["time"], row["id"]).index
    assert (before, after) == (10, 17)
