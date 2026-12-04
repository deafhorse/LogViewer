# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Fingerprints, mute-rule safety, pattern grouping, diffs and the service."""

import sqlite3
import threading

import pytest

from logview.core.filter import AppFilterEngine
from logview.core.patterns import (
    DEFAULT_SCAN_LIMIT,
    MAX_TEMPLATES,
    MIN_MUTE_LITERAL_LEN,
    OTHER_TEMPLATE,
    PatternAggregator,
    PatternGroup,
    compare_patterns,
    filter_clause_for,
    fingerprint,
    template_to_wildcard,
)
from logview.services.patterns import PatternsResult, PatternsService
from logview.services.session import LogSession


@pytest.fixture
def session(tmp_path):
    app = LogSession(
        tmp_path / "app",
        db_name="patterns.db",
        fast=True,
        records=True,
    )
    yield app
    app.close()


# ---- fingerprint ------------------------------------------------------------


def test_fingerprint_masks_volatile_parts_and_is_deterministic():
    message = (
        "2026-12-02 10:15:03.123 host app[123]: Call-ID: 5f2c1a9b8e7d4c3a "
        "from 192.0.2.10:5060 to 2001:db8::1 "
        "id 3f2504e0-4f89-11d3-9a0c-0305e82c3301 count 42"
    )

    first = fingerprint(message)
    second = fingerprint(message)

    assert first == second
    assert "<TIME>" in first
    assert "<ID>" in first
    assert "<IP>:<PORT>" in first
    assert "<IPV6>" in first
    assert "<UUID>" in first
    assert "<NUM>" in first
    assert "192.0.2.10" not in first
    assert "5f2c1a9b8e7d4c3a" not in first
    assert "3f2504e0" not in first


@pytest.mark.parametrize(
    "message",
    [
        "SIP/2.0 486 Busy Here",
        "HTTP/1.1 503 Service Unavailable",
        "HTTP/2 404 Not Found",
        "status=404 code=503",
    ],
)
def test_status_codes_survive_masking(message):
    assert fingerprint(message) == message


def test_other_numbers_are_masked():
    assert fingerprint("failed after 3 tries") == "failed after <NUM> tries"
    assert fingerprint("status=5030 is not a status") == "status=<NUM> is not a status"


def test_first_non_empty_line_and_length_cap():
    assert fingerprint("\n\n   first line  \nsecond line") == "first line"
    assert fingerprint("   ") == ""
    assert fingerprint(None) == ""
    assert len(fingerprint("z" * 1000)) == 240


# ---- mute rules -------------------------------------------------------------


def test_template_to_wildcard_and_quality_guard():
    wildcard, reason = template_to_wildcard(
        "Connection to <IP>:<PORT> failed after <NUM> tries"
    )
    assert reason == ""
    assert wildcard == "Connection to *:* failed after * tries"

    for generic in ("OK", "<NUM>", "<TIME>", "a", "!!"):
        wildcard, reason = template_to_wildcard(generic)
        assert wildcard is None
        assert "too generic to mute safely" in reason

    assert MIN_MUTE_LITERAL_LEN == 8


def test_filter_clauses_compile_and_match_real_rows():
    engine = AppFilterEngine()
    cases = [
        (
            "Connection to <IP>:<PORT> failed after <NUM> tries",
            "Connection to 192.0.2.10:5060 failed after 3 tries",
            "User 1001 logged in",
        ),
        (
            'User "bob" from <IP> failed',
            'User "bob" from 192.0.2.1 failed',
            'User "alice" from 192.0.2.1 failed',
        ),
    ]

    for template, matching, other in cases:
        wildcard, reason = template_to_wildcard(template)
        assert reason == ""
        assert wildcard is not None

        positive = filter_clause_for(wildcard)
        negative = filter_clause_for(wildcard, negate=True)

        for clause in (positive, negative):
            where, params = engine.compile(clause)
            assert where and params
            assert clause.startswith('message="') or clause.startswith(
                'message!="'
            )

        ast = engine.parse(positive)
        assert engine.matches(ast, {"message": matching})
        assert not engine.matches(ast, {"message": other})

        ast = engine.parse(negative)
        assert not engine.matches(ast, {"message": matching})
        assert engine.matches(ast, {"message": other})


# ---- aggregator -------------------------------------------------------------


def test_aggregator_counts_groups_levels_times_and_sample():
    aggregator = PatternAggregator()

    aggregator.add(10, "2026-12-02 10:00:05.000", "ERROR", "database boom 1")
    aggregator.add(11, "2026-12-02 10:00:01.000", "error", "database boom 2")
    aggregator.add(12, "2026-12-02 10:00:03.000", None, "database boom 3")
    aggregator.add(13, "2026-12-02 10:00:02.000", "INFO", "quiet")

    groups = aggregator.groups()
    boom = next(
        group for group in groups if group.template == "database boom <NUM>"
    )

    assert boom.count == 3
    assert boom.levels == {"ERROR": 2, "INFO": 1}
    assert boom.first_seen == "2026-12-02 10:00:01.000"
    assert boom.last_seen == "2026-12-02 10:00:05.000"
    assert boom.sample_id == 10
    assert boom.sample_message == "database boom 1"
    assert boom.can_mute is True
    assert boom.wildcard == "database boom *"
    assert boom.pct == pytest.approx(75.0, abs=0.01)

    assert [group.count for group in groups] == [3, 1]
    assert aggregator.total_rows == 4


def test_aggregator_overflow_is_one_unmutable_bucket():
    aggregator = PatternAggregator(max_templates=5)

    for index in range(12):
        aggregator.add(
            index,
            f"2026-12-02 10:00:{index:02d}.000",
            "INFO",
            f"very distinct event {chr(65 + index)} unique marker",
        )

    groups = aggregator.groups()

    assert len(groups) == 6  # five kept templates + one overflow bucket
    assert aggregator.distinct_templates == 5
    assert aggregator.overflow_count == 7

    overflow = next(group for group in groups if group.template == OTHER_TEMPLATE)
    assert overflow.count == 7
    assert overflow.can_mute is False
    assert overflow.wildcard is None
    assert overflow.mute_reason
    assert overflow.pct == pytest.approx(100.0 * 7 / 12, abs=0.01)

    assert sum(group.count for group in groups) == 12
    assert MAX_TEMPLATES >= 5_000


def test_groups_sort_by_count_then_template_and_honour_top_n():
    aggregator = PatternAggregator()
    aggregator.add(1, "2026-12-02 10:00:01.000", "INFO", "beta marker 1")
    aggregator.add(2, "2026-12-02 10:00:02.000", "INFO", "alpha marker 1")
    aggregator.add(3, "2026-12-02 10:00:03.000", "INFO", "alpha marker 2")

    groups = aggregator.groups()
    assert [group.template for group in groups] == [
        "alpha marker <NUM>",
        "beta marker <NUM>",
    ]

    assert len(aggregator.groups(top_n=1)) == 1
    assert len(aggregator.groups(top_n=None)) == 2


# ---- compare_patterns -------------------------------------------------------


def make_group(template, count, sample_id=None):
    return PatternGroup(
        template=template,
        count=count,
        sample_id=sample_id,
        can_mute=True,
        wildcard=template.replace("<NUM>", "*"),
    )


def test_compare_patterns_finds_new_spiking_disappeared():
    baseline = [
        make_group("alpha event happened", 10, 1),
        make_group("beta event happened", 10, 2),
        make_group("gone event happened", 5, 3),
        make_group(OTHER_TEMPLATE, 3),
    ]
    target = [
        make_group("alpha event happened", 30, 11),
        make_group("beta event happened", 10, 12),
        make_group("brand new event happened", 6, 13),
        make_group(OTHER_TEMPLATE, 2),
    ]

    diff = compare_patterns(baseline, target, 28, 48)

    assert [(entry.template, entry.status) for entry in diff.new] == [
        ("brand new event happened", "new")
    ]
    assert diff.new[0].baseline_count == 0
    assert diff.new[0].target_count == 6
    assert diff.new[0].ratio is None

    assert [(entry.template, entry.status) for entry in diff.spiking] == [
        ("alpha event happened", "spiking")
    ]
    assert diff.spiking[0].baseline_count == 10
    assert diff.spiking[0].target_count == 30
    assert diff.spiking[0].ratio == pytest.approx(3.0)

    assert [(entry.template, entry.status) for entry in diff.disappeared] == [
        ("gone event happened", "disappeared")
    ]
    assert diff.disappeared[0].baseline_count == 5
    assert diff.disappeared[0].target_count == 0

    assert all(
        entry.template != OTHER_TEMPLATE
        for entry in diff.new + diff.spiking + diff.disappeared
    )


def test_compare_patterns_thresholds_and_ranking():
    baseline = [
        make_group("small gone event", 4),
        make_group("big gone event", 20),
        make_group("flat event", 10),
        make_group("medium spike", 5),
        make_group("huge spike", 5),
    ]
    target = [
        make_group("flat event", 10),
        make_group("medium spike", 20),
        make_group("huge spike", 40),
        make_group("new small", 1),
        make_group("new big", 9),
    ]

    diff = compare_patterns(baseline, target, 44, 80)

    assert [entry.template for entry in diff.new] == ["new big", "new small"]
    assert [entry.template for entry in diff.spiking] == [
        "huge spike",
        "medium spike",
    ]
    assert [entry.template for entry in diff.disappeared] == ["big gone event"]
    assert diff.disappeared[0].template != "small gone event"


# ---- the service ------------------------------------------------------------


ROWS = [
    ("2026-12-02 10:00:00.000", "ERROR", "a.log", "connection to 192.0.2.10:5060 failed after 3 tries"),
    ("2026-12-02 10:00:01.000", "ERROR", "a.log", "connection to 192.0.2.11:5061 failed after 4 tries"),
    ("2026-12-02 10:00:02.000", "ERROR", "a.log", "connection to 192.0.2.12:5062 failed after 5 tries"),
    ("2026-12-02 10:01:00.000", "INFO", "a.log", "user 1001 logged in"),
    ("2026-12-02 10:01:01.000", "INFO", "a.log", "user 1002 logged in"),
    ("2026-12-02 10:02:00.000", "WARNING", "a.log", "old task finished"),
    ("2026-12-02 10:03:00.000", "INFO", "b.log", "heartbeat ok from 198.51.100.7"),
]


def test_analyze_streams_and_groups(session):
    session.db.insert(ROWS)
    result = PatternsService(session).analyze()

    assert isinstance(result, PatternsResult)
    assert result.ok, result.error
    assert result.scanned_rows == len(ROWS)
    assert result.total_matching == len(ROWS)
    assert result.capped is False

    counts = {group.template: group.count for group in result.groups}
    assert counts == {
        "connection to <IP>:<PORT> failed after <NUM> tries": 3,
        "user <NUM> logged in": 2,
        "old task finished": 1,
        "heartbeat ok from <IP>": 1,
    }
    assert all(group.can_mute for group in result.groups)


def test_analyze_uses_the_grid_filter(session):
    session.db.insert(ROWS)
    result = PatternsService(session).analyze("level=ERROR")

    assert result.ok, result.error
    assert result.scanned_rows == 3
    assert [group.template for group in result.groups] == [
        "connection to <IP>:<PORT> failed after <NUM> tries"
    ]


def test_analyze_caps_at_scan_limit_and_knows_more_rows_exist(session):
    session.db.insert(ROWS)
    service = PatternsService(session)

    result = service.analyze(scan_limit=5)

    assert result.ok, result.error
    assert result.scanned_rows == 5
    assert result.total_matching is None
    assert result.capped is True
    assert sum(group.count for group in result.groups) == 5

    full = service.analyze(scan_limit=None)
    assert full.capped is False
    assert full.scanned_rows == len(ROWS)

    exact = service.analyze(scan_limit=len(ROWS))
    assert exact.capped is False
    assert exact.scanned_rows == len(ROWS)
    assert exact.total_matching == len(ROWS)


def test_analyze_bad_filter_is_a_plain_error(session):
    result = PatternsService(session).analyze("level=ERROR AND")

    assert not result.ok
    assert "ends with AND" in result.error
    assert result.groups == []


def test_analyze_cancel_interrupts_a_running_scan(session):
    started = threading.Event()
    interrupted = threading.Event()
    closed = threading.Event()

    class BlockingConnection:
        def execute(self, sql, params=()):
            assert "FROM logs" in sql
            started.set()
            interrupted.wait(5)
            raise sqlite3.OperationalError("interrupted")

        def interrupt(self):
            interrupted.set()

        def close(self):
            closed.set()

    service = PatternsService(session)
    fake = BlockingConnection()
    service._open = lambda: fake
    answer = {}

    worker = threading.Thread(
        target=lambda: answer.setdefault("result", service.analyze())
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


WINDOW_ROWS = [
    ("2026-12-02 09:00:00.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 09:00:10.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 09:00:20.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 09:00:30.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 09:00:40.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 09:01:00.000", "INFO", "a.log", "old task finished"),
    ("2026-12-02 09:01:10.000", "INFO", "a.log", "old task finished"),
    ("2026-12-02 09:01:20.000", "INFO", "a.log", "old task finished"),
    ("2026-12-02 09:01:30.000", "INFO", "a.log", "old task finished"),
    ("2026-12-02 09:01:40.000", "INFO", "a.log", "old task finished"),
    ("2026-12-02 09:02:00.000", "ERROR", "a.log", "an error outside the info filter"),
    ("2026-12-02 10:30:00.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 10:30:01.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 10:30:02.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 10:30:03.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 10:30:04.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 10:30:05.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 10:30:06.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 10:30:07.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 10:30:08.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 10:30:09.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 10:30:10.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 10:30:11.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 10:30:12.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 10:30:13.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 10:30:14.000", "INFO", "a.log", "heartbeat from 192.0.2.5 ok"),
    ("2026-12-02 10:31:00.000", "INFO", "a.log", "brand new event with marker 7"),
    ("2026-12-02 10:31:01.000", "INFO", "a.log", "brand new event with marker 8"),
    ("2026-12-02 10:31:02.000", "INFO", "a.log", "brand new event with marker 9"),
    ("2026-12-02 10:31:03.000", "INFO", "a.log", "brand new event with marker 10"),
    ("2026-12-02 10:31:04.000", "INFO", "a.log", "brand new event with marker 11"),
    ("2026-12-02 10:31:05.000", "INFO", "a.log", "brand new event with marker 12"),
]


def test_compare_windows_time_split(session):
    session.db.insert(WINDOW_ROWS)
    service = PatternsService(session)

    diff, error = service.compare_windows(
        filter_text="level=INFO", split_time="2026-12-02 10:30"
    )

    assert error is None
    assert diff is not None

    assert [(entry.template, entry.target_count) for entry in diff.new] == [
        ("brand new event with marker <NUM>", 6)
    ]

    assert len(diff.spiking) == 1
    spiking = diff.spiking[0]
    assert spiking.template == "heartbeat from <IP> ok"
    assert spiking.baseline_count == 5
    assert spiking.target_count == 15
    assert spiking.ratio == pytest.approx(3.0)
    assert spiking.can_mute is True

    assert [entry.template for entry in diff.disappeared] == [
        "old task finished"
    ]
    assert diff.disappeared[0].baseline_count == 5

    # a time without a date uses the newest row's date
    timed, error = service.compare_windows(
        filter_text="level=INFO", split_time="10:30"
    )
    assert error is None
    assert [entry.template for entry in timed.spiking] == [
        "heartbeat from <IP> ok"
    ]


def test_compare_windows_file_a_and_file_b(session):
    session.db.insert(
        [
            ("2026-12-02 09:00:00.000", "INFO", "a.log", "alpha event happened"),
            ("2026-12-02 09:00:01.000", "INFO", "a.log", "alpha event happened"),
            ("2026-12-02 09:00:02.000", "INFO", "a.log", "alpha event happened"),
            ("2026-12-02 09:00:03.000", "INFO", "a.log", "alpha event happened"),
            ("2026-12-02 09:00:04.000", "INFO", "a.log", "alpha event happened"),
            ("2026-12-02 09:00:05.000", "INFO", "a.log", "gone event happened"),
            ("2026-12-02 09:00:06.000", "INFO", "a.log", "gone event happened"),
            ("2026-12-02 09:00:07.000", "INFO", "a.log", "gone event happened"),
            ("2026-12-02 09:00:08.000", "INFO", "a.log", "gone event happened"),
            ("2026-12-02 09:00:09.000", "INFO", "a.log", "gone event happened"),
            ("2026-12-02 10:00:00.000", "INFO", "b.log", "alpha event happened"),
            ("2026-12-02 10:00:01.000", "INFO", "b.log", "alpha event happened"),
            ("2026-12-02 10:00:02.000", "INFO", "b.log", "alpha event happened"),
            ("2026-12-02 10:00:03.000", "INFO", "b.log", "alpha event happened"),
            ("2026-12-02 10:00:04.000", "INFO", "b.log", "alpha event happened"),
            ("2026-12-02 10:00:05.000", "INFO", "b.log", "alpha event happened"),
            ("2026-12-02 10:00:06.000", "INFO", "b.log", "alpha event happened"),
            ("2026-12-02 10:00:07.000", "INFO", "b.log", "alpha event happened"),
            ("2026-12-02 10:00:08.000", "INFO", "b.log", "alpha event happened"),
            ("2026-12-02 10:00:09.000", "INFO", "b.log", "alpha event happened"),
            ("2026-12-02 10:00:10.000", "INFO", "b.log", "alpha event happened"),
            ("2026-12-02 10:00:11.000", "INFO", "b.log", "alpha event happened"),
            ("2026-12-02 10:00:12.000", "INFO", "b.log", "alpha event happened"),
            ("2026-12-02 10:00:13.000", "INFO", "b.log", "alpha event happened"),
            ("2026-12-02 10:00:14.000", "INFO", "b.log", "alpha event happened"),
            ("2026-12-02 10:00:15.000", "INFO", "b.log", "brand new event happened"),
            ("2026-12-02 10:00:16.000", "INFO", "b.log", "brand new event happened"),
            ("2026-12-02 10:00:17.000", "INFO", "b.log", "brand new event happened"),
            ("2026-12-02 10:00:18.000", "INFO", "b.log", "brand new event happened"),
            ("2026-12-02 10:00:19.000", "INFO", "b.log", "brand new event happened"),
            ("2026-12-02 10:00:20.000", "INFO", "b.log", "brand new event happened"),
        ]
    )

    diff, error = PatternsService(session).compare_windows(
        source_a="a.log", source_b="b.log"
    )

    assert error is None
    assert diff is not None
    assert [entry.template for entry in diff.new] == [
        "brand new event happened"
    ]
    assert [(entry.template, entry.ratio) for entry in diff.spiking] == [
        ("alpha event happened", pytest.approx(3.0))
    ]
    assert [entry.template for entry in diff.disappeared] == [
        "gone event happened"
    ]


def test_compare_windows_plain_errors(session):
    service = PatternsService(session)

    diff, error = service.compare_windows()
    assert diff is None and "Choose a before time" in error

    session.db.insert(ROWS)
    diff, error = service.compare_windows(split_time="yesterday")
    assert diff is None and "not a time" in error

    diff, error = service.compare_windows(
        filter_text="level=ERROR AND", split_time="10:30"
    )
    assert diff is None and "ends with AND" in error

    diff, error = service.compare_windows(source_a="a.log")
    assert diff is None and "File A and File B" in error


def test_service_cancel_without_a_read_is_safe(session):
    service = PatternsService(session)
    service.cancel()

    assert service.analyze().ok
    assert DEFAULT_SCAN_LIMIT == 250_000
