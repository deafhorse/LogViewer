# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Timeline bucketing, the read-only timeline service and the ECharts option."""

import sqlite3
import threading
from datetime import datetime, timezone

import pytest

from logview.core.chartdata import (
    BUCKET_STEPS,
    LEVEL_COLORS,
    MAX_TIMELINE_BUCKETS,
    bucket_sql_expr,
    build_echarts_option,
    choose_bucket_seconds,
)
from logview.services.session import LogSession
from logview.services.timeline import TimelineResult, TimelineService


@pytest.fixture
def session(tmp_path):
    app = LogSession(
        tmp_path / "app",
        db_name="timeline.db",
        fast=True,
        records=True,
    )
    yield app
    app.close()


SAMPLE_ROWS = [
    ("2026-12-02 10:00:00.000", "INFO", "a.log", "service start"),
    ("2026-12-02 10:00:00.500", "ERROR", "a.log", "connection timeout"),
    ("2026-12-02 10:00:01.000", "WARNING", "a.log", "slow timeout warning"),
    ("2026-12-02 10:01:30.000", "INFO", "b.log", "quiet"),
    ("2026-12-02 10:04:59.999", "ERROR", "b.log", "last timeout"),
    ("2026-12-02 10:05:00.000", "INFO", "b.log", "next minute"),
    (None, "ERROR", "b.log", "no time"),
    ("", "INFO", "b.log", "empty time"),
]


def sql_value(step, stamp):
    """Run one bucket expression against SQLite on a single timestamp."""
    conn = sqlite3.connect(":memory:")

    try:
        return conn.execute(
            f"SELECT {bucket_sql_expr(step)} FROM (SELECT ? AS timestamp)",
            [stamp],
        ).fetchone()[0]
    finally:
        conn.close()


def brute_buckets(rows, step=1):
    """The expected buckets / series from the rows the grid would show."""
    buckets = []
    index = {}
    series = {}

    for row in rows:
        stamp = row["time"] if "time" in row else row["timestamp"]

        if stamp is None or stamp == "":
            continue

        moment = datetime.strptime(stamp[:19], "%Y-%m-%d %H:%M:%S")
        start = int(moment.replace(tzinfo=timezone.utc).timestamp()) // step * step
        bucket = datetime.fromtimestamp(start, timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        level = (row.get("level") or "INFO").upper()

        if bucket not in index:
            index[bucket] = len(buckets)
            buckets.append(bucket)

            for values in series.values():
                values.append(0)

        if level not in series:
            series[level] = [0] * len(buckets)

        series[level][index[bucket]] += 1

    order = sorted(range(len(buckets)), key=lambda position: buckets[position])
    buckets = [buckets[position] for position in order]
    series = {
        level: [values[position] for position in order]
        for level, values in series.items()
    }

    return buckets, series


# ---- choosing a bucket size ------------------------------------------------


@pytest.mark.parametrize(
    "first,last",
    [
        ("2026-12-02 10:00:00", "2026-12-02 10:00:05"),  # 5 s
        ("2026-12-02 10:00:00", "2026-12-02 10:10:00"),  # 10 min
        ("2026-12-02 08:00:00", "2026-12-02 10:00:00"),  # 2 h
        ("2026-12-01 00:00:00", "2026-12-04 00:00:00"),  # 3 d
        ("2024-12-02 00:00:00", "2026-12-02 00:00:00"),  # 2 y
    ],
)
def test_choose_bucket_keeps_the_span_under_the_limit(first, last):
    step = choose_bucket_seconds(first, last)
    span = (
        datetime.strptime(last, "%Y-%m-%d %H:%M:%S")
        - datetime.strptime(first, "%Y-%m-%d %H:%M:%S")
    ).total_seconds()

    assert step in BUCKET_STEPS or step % 86400 == 0
    assert span / step <= MAX_TIMELINE_BUCKETS


def test_choose_bucket_small_spans():
    assert choose_bucket_seconds(
        "2026-12-02 10:00:00", "2026-12-02 10:00:05"
    ) == 1
    assert choose_bucket_seconds(
        "2026-12-02 10:00:00", "2026-12-02 10:00:00"
    ) == 60  # empty span


def test_choose_bucket_very_wide_span_takes_whole_days():
    first, last = "1900-01-01 00:00:00", "2026-12-02 00:00:00"
    step = choose_bucket_seconds(first, last)
    span = (
        datetime.strptime(last, "%Y-%m-%d %H:%M:%S")
        - datetime.strptime(first, "%Y-%m-%d %H:%M:%S")
    ).total_seconds()

    assert step % 86400 == 0
    assert span / step <= MAX_TIMELINE_BUCKETS


@pytest.mark.parametrize(
    "first,last",
    [
        (None, "2026-12-02 10:00:00"),
        ("garbage", "2026-12-02 10:00:00"),
        ("2026-12-02 10:00:00", ""),
        ("2026-12-02 10:00:00", "2026-12-02 09:00:00"),  # reversed
    ],
)
def test_choose_bucket_defaults_to_one_minute(first, last):
    assert choose_bucket_seconds(first, last) == 60


# ---- the SQL bucket expression --------------------------------------------


@pytest.mark.parametrize(
    "step,stamp,expected",
    [
        (1, "2026-12-02 10:00:07.999", "2026-12-02 10:00:07"),
        (60, "2026-12-02 10:00:59.999", "2026-12-02 10:00"),
        (3600, "2026-12-02 10:59:59.999", "2026-12-02 10:00"),
        (86400, "2026-12-02 23:59:59.999", "2026-12-02"),
        (5, "2026-12-02 10:00:04.999", "2026-12-02 10:00:00"),
        (5, "2026-12-02 10:00:05.000", "2026-12-02 10:00:05"),
        (10, "2026-12-02 10:00:09.999", "2026-12-02 10:00:00"),
        (10, "2026-12-02 10:00:10.000", "2026-12-02 10:00:10"),
        (30, "2026-12-02 10:00:45.000", "2026-12-02 10:00:30"),
        (300, "2026-12-02 10:04:59.999", "2026-12-02 10:00:00"),
        (300, "2026-12-02 10:05:00.000", "2026-12-02 10:05:00"),
        (900, "2026-12-02 10:14:59.999", "2026-12-02 10:00:00"),
        (900, "2026-12-02 10:15:00.000", "2026-12-02 10:15:00"),
        (21600, "2026-12-02 05:59:59.999", "2026-12-02 00:00:00"),
        (21600, "2026-12-02 06:00:00.000", "2026-12-02 06:00:00"),
    ],
)
def test_bucket_expression_edge_cases(step, stamp, expected):
    assert sql_value(step, stamp) == expected


def test_every_offered_step_runs_on_sqlite():
    for step in BUCKET_STEPS:
        assert sql_value(step, "2026-12-02 10:00:00.000")


def test_multi_day_expression_is_sortable_and_whole_days():
    stamp = "2026-12-02 12:00:00.000"
    got = sql_value(172800, stamp)
    midnight = datetime.strptime(stamp[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    start = int(midnight.timestamp()) // 172800 * 172800
    expected = datetime.fromtimestamp(start, timezone.utc).strftime("%Y-%m-%d")

    assert got == expected
    assert sql_value(172800, "2026-12-03 01:00:00.000") != got


def test_bucket_expression_rejects_bad_sizes():
    with pytest.raises(ValueError):
        bucket_sql_expr(0)

    with pytest.raises(ValueError):
        bucket_sql_expr(-5)

    with pytest.raises(ValueError):
        bucket_sql_expr("soon")


# ---- the timeline service ---------------------------------------------------


def test_empty_database_gives_an_empty_result(session):
    result = TimelineService(session).query()

    assert isinstance(result, TimelineResult)
    assert result.ok
    assert result.buckets == [] and result.series == {}
    assert result.total_timed == 0
    assert result.bucket_seconds == 60
    assert result.min_ts is None and result.max_ts is None


def test_only_rows_without_a_time_give_an_empty_timeline(session):
    session.db.insert(
        [
            (None, "ERROR", "a.log", "no time"),
            ("", "INFO", "a.log", "empty time"),
        ]
    )
    result = TimelineService(session).query()

    assert result.ok
    assert result.buckets == [] and result.series == {}
    assert result.total_timed == 0
    assert result.min_ts is None and result.max_ts is None


def test_unfiltered_query_matches_brute_force(session):
    session.db.insert(SAMPLE_ROWS)
    result = TimelineService(session).query()

    assert result.ok, result.error
    assert result.bucket_seconds == 1  # 5 minutes of data: one-second buckets
    assert result.total_timed == 6  # the two rows without a time are skipped
    assert result.min_ts == "2026-12-02 10:00:00.000"
    assert result.max_ts == "2026-12-02 10:05:00.000"

    rows = session.search("", limit=10_000).rows
    buckets, series = brute_buckets(rows)

    assert result.buckets == buckets
    assert result.series == series
    assert sum(sum(values) for values in result.series.values()) == 6


def test_level_filter_agrees_with_the_grid(session):
    session.db.insert(SAMPLE_ROWS)
    result = TimelineService(session).query("level=ERROR")

    assert result.ok, result.error
    rows = session.search("level=ERROR", limit=10_000).rows
    buckets, series = brute_buckets(rows)

    assert result.buckets == buckets
    assert result.series == series
    assert result.total_timed == 2  # one ERROR row has no time


def test_text_filter_agrees_with_the_grid(session):
    session.db.insert(SAMPLE_ROWS)
    result = TimelineService(session).query("timeout")

    assert result.ok, result.error
    rows = session.search("timeout", limit=10_000).rows
    buckets, series = brute_buckets(rows)

    assert result.buckets == buckets
    assert result.series == series
    assert result.total_timed == 3
    assert set(result.series) == {"WARNING", "ERROR"}


def test_series_are_ordered_by_severity(session):
    session.db.insert(
        [
            ("2026-12-02 10:00:00.000", "ERROR", "a.log", "e"),
            ("2026-12-02 10:00:01.000", "INFO", "a.log", "i"),
            ("2026-12-02 10:00:02.000", "DEBUG", "a.log", "d"),
            ("2026-12-02 10:00:03.000", "", "a.log", "no level"),
        ]
    )
    result = TimelineService(session).query()

    assert list(result.series) == ["DEBUG", "INFO", "ERROR"]


def test_bad_filter_is_a_plain_error(session):
    result = TimelineService(session).query("level=ERROR AND")

    assert not result.ok
    assert result.cancelled is False
    assert result.error and "filter" in result.error.lower()
    assert result.buckets == [] and result.series == {}


def test_query_stays_under_the_bucket_limit(session):
    session.db.insert(
        [
            ("2020-01-01 00:00:00.000", "INFO", "a.log", "first"),
            ("2120-01-01 00:00:00.000", "INFO", "a.log", "last"),
        ]
    )
    result = TimelineService(session).query()

    assert result.ok, result.error
    assert 0 < len(result.buckets) <= MAX_TIMELINE_BUCKETS


# ---- cancellation -----------------------------------------------------------


def test_cancel_without_a_query_is_safe(session):
    service = TimelineService(session)
    service.cancel()
    result = service.query()

    assert result.ok


def test_cancel_interrupts_a_running_read(session):
    started = threading.Event()
    interrupted = threading.Event()
    closed = threading.Event()

    class BlockingConnection:
        def execute(self, sql, params=()):
            assert "MIN(timestamp)" in sql
            started.set()
            interrupted.wait(5)
            raise sqlite3.OperationalError("interrupted")

        def interrupt(self):
            interrupted.set()

        def close(self):
            closed.set()

    service = TimelineService(session)
    fake = BlockingConnection()
    service._open = lambda: fake
    answer = {}

    worker = threading.Thread(
        target=lambda: answer.setdefault("result", service.query(""))
    )
    worker.start()

    try:
        assert started.wait(5)
        service.cancel()
        worker.join(5)
    finally:
        interrupted.set()
        worker.join(5)

    result = answer["result"]
    assert result.cancelled is True
    assert result.error is None
    assert closed.is_set()


# ---- the ECharts option -----------------------------------------------------


def test_option_structure_light():
    buckets = ["2026-12-02 10:00", "2026-12-02 10:01"]
    option = build_echarts_option(
        buckets,
        {"INFO": [1, 2], "ERROR": [0, 3], "DEBUG": [4, 0]},
    )

    assert option["xAxis"]["type"] == "category"
    assert option["xAxis"]["data"] == buckets
    assert option["tooltip"]["trigger"] == "axis"
    assert option["yAxis"]["minInterval"] == 1

    names = [series["name"] for series in option["series"]]
    assert names == ["DEBUG", "INFO", "ERROR"]  # least severe first
    assert option["legend"]["data"] == names
    assert all(series["type"] == "bar" for series in option["series"])
    assert {series["stack"] for series in option["series"]} == {"total"}

    by_name = {series["name"]: series for series in option["series"]}
    assert by_name["INFO"]["data"] == [1, 2]
    assert by_name["ERROR"]["data"] == [0, 3]
    assert by_name["INFO"]["itemStyle"]["color"] == LEVEL_COLORS["INFO"]
    assert by_name["ERROR"]["itemStyle"]["color"] == LEVEL_COLORS["ERROR"]

    zooms = {item["type"] for item in option["dataZoom"]}
    assert zooms == {"inside", "slider"}
    assert "brush" in option["toolbox"]["feature"]
    assert option["toolbox"]["feature"]["brush"]["xAxisIndex"] == "all"

    assert option["xAxis"]["axisLabel"]["color"] == "#5d6b78"
    assert option["yAxis"]["splitLine"]["lineStyle"]["color"] == "#d5dde5"
    assert option["tooltip"]["backgroundColor"] == "#ffffff"


def test_option_structure_dark():
    option = build_echarts_option(
        ["2026-12-02 10:00"], {"INFO": [1]}, dark=True
    )

    assert option["xAxis"]["axisLabel"]["color"] == "#9aa8b5"
    assert option["yAxis"]["splitLine"]["lineStyle"]["color"] == "#2d3945"
    assert option["tooltip"]["backgroundColor"] == "#171f27"
    assert option["tooltip"]["textStyle"]["color"] == "#e6edf3"
    assert option["legend"]["textStyle"]["color"] == "#9aa8b5"


def test_option_pads_short_series_and_colours_unknown_levels():
    option = build_echarts_option(
        ["a", "b", "c"],
        {"warn": [2], "weird": [1, 1, 1]},
    )
    by_name = {series["name"]: series for series in option["series"]}

    assert by_name["warn"]["data"] == [2, 0, 0]
    assert by_name["warn"]["itemStyle"]["color"] == LEVEL_COLORS["WARNING"]
    assert by_name["weird"]["itemStyle"]["color"] == "#607d8b"


def test_option_is_clean_with_no_series():
    option = build_echarts_option([], {})

    assert option["series"] == []
    assert option["legend"]["data"] == []
    assert option["xAxis"]["data"] == []
