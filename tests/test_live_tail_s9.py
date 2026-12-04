# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Lane E / S9: Live Tail state, resume seeding, tail batches and the UI.

Synthetic log files in ``tmp_path`` only.  The regression the committee
caught: a Workspace resumed from disk has no tail positions, so the old
``_tail_locked`` skipped every source.  ``LogSession.set_live_tail(True)``
seeds them from the saved snapshot (and the Log Store's last line number).
"""

import threading

import pytest

from logview.core.parsers import ParserRegistry
from logview.core.storage import Database
from logview.services import ingest as ingest_mod
from logview.services.events import Event, EventHub, EventQueue, ingest_callbacks
from logview.services.ingest import Ingest
from logview.services.session import LogSession
from logview.ui.tail_controls import TailState

WAIT = 15


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "t.db", records=True)
    yield database
    database.close()


@pytest.fixture
def registry(tmp_path):
    return ParserRegistry(tmp_path / "plugins")


def write_lines(path, lines, mode="w"):
    with open(path, mode, encoding="utf-8", newline="") as handle:
        handle.write("\n".join(lines) + "\n")

    return path


def tail_pass(ingest, monkeypatch):
    """Run exactly one polling pass of ``tail`` (no sleeping)."""
    state = {"on": True}

    def stop(_seconds):
        state["on"] = False

    monkeypatch.setattr(
        ingest_mod, "time", type("T", (), {"sleep": staticmethod(stop)})
    )
    ingest.live_tail = lambda: state["on"]
    ingest.tail()


def sample_lines(prefix="row", count=4):
    return [
        f"2026-12-02 10:00:{index:02d}.000 INFO {prefix} {index}"
        for index in range(1, count + 1)
    ]


# ---------------------------------------------------------------------------
# 1. the pure follow / pause state machine
# ---------------------------------------------------------------------------


def test_tail_state_transitions_pending_and_off():
    state = TailState()
    assert state.state == TailState.OFF
    assert state.enabled is False

    state.enable()
    assert state.state == TailState.FOLLOWING
    assert state.enabled is True

    state.on_new_rows("/logs/a.log", 5)
    assert state.pending_rows == 0  # following: no pill to count for

    state.user_scrolled_away()
    assert state.state == TailState.PAUSED_FOLLOW

    state.on_new_rows("/logs/a.log", 3)
    state.on_new_rows("/logs/a.log", 2)
    assert state.pending_rows == 5

    state.resume_follow()
    assert state.state == TailState.FOLLOWING
    assert state.pending_rows == 0

    state.user_scrolled_away()
    state.on_new_rows("/logs/a.log", 7)
    state.disable()
    assert state.state == TailState.OFF
    assert state.enabled is False
    assert state.pending_rows == 0

    # a scroll while off never moves the state
    state.user_scrolled_away()
    assert state.state == TailState.OFF


def test_tail_state_source_pulse_window_is_30_seconds():
    state = TailState()
    now = 1000.0
    state.on_new_rows("/logs/a.log", 1, now=now)

    assert state.is_source_pulsing("/logs/a.log", now=now)
    assert state.is_source_pulsing("/logs/a.log", now=now + 29.9)
    assert not state.is_source_pulsing("/logs/a.log", now=now + 30.01)
    assert not state.is_source_pulsing("/logs/b.log", now=now)

    assert state.status_text() == "Tail: Off"

    state.enable()
    assert state.status_text() == "Tail: Following"
    state.user_scrolled_away()
    state.on_new_rows("/logs/a.log", 2, now=now)
    assert state.status_text() == "Tail: Paused (+2 new)"

    state.disable()
    assert state.status_text() == "Tail: Off"
    assert state.status_text(dropped=3) == "Tail: Off · 3 events lost"


# ---------------------------------------------------------------------------
# 2. Ingest reports tail batches through the optional callback
# ---------------------------------------------------------------------------


def test_ingest_on_tail_batch_reports_the_rows_it_added(
    db, registry, tmp_path, monkeypatch
):
    calls = []
    ingest = Ingest(
        db, registry, on_tail_batch=lambda source, count: calls.append((source, count))
    )
    path = write_lines(tmp_path / "grow.log", sample_lines())

    ingest.add([str(path)], "Auto Detect")
    assert ingest.wait_idle(WAIT)
    assert calls == []  # a load is not a tail batch

    write_lines(
        tmp_path / "grow.log",
        sample_lines("late", 2),
        mode="a",
    )
    tail_pass(ingest, monkeypatch)

    assert calls == [(str(path), 2)]
    assert db.query("SELECT COUNT(*) FROM logs")[1][0][0] == 6


def test_ingest_without_on_tail_batch_stays_unchanged(db, registry, tmp_path, monkeypatch):
    ingest = Ingest(db, registry)  # the old call shape, no new callback
    path = write_lines(tmp_path / "plain.log", sample_lines())

    ingest.add([str(path)], "Auto Detect")
    assert ingest.wait_idle(WAIT)
    write_lines(tmp_path / "plain.log", sample_lines("more", 1), mode="a")

    tail_pass(ingest, monkeypatch)

    assert db.query("SELECT COUNT(*) FROM logs")[1][0][0] == 5


# ---------------------------------------------------------------------------
# 3. EventQueue: tail bursts coalesce, the bound and the drop counter hold
# ---------------------------------------------------------------------------


def test_tail_batch_events_coalesce_per_source():
    queue = EventQueue()
    queue.put(Event("tail_batch", source="a.log", count=2))
    queue.put(Event("tail_batch", source="b.log", count=1))
    queue.put(Event("tail_batch", source="a.log", count=3))

    assert queue.drain() == [
        Event("tail_batch", source="a.log", count=5),
        Event("tail_batch", source="b.log", count=1),
    ]
    assert queue.dropped_count == 0


def test_tail_storm_is_bounded_and_the_dropped_counter_stays_visible():
    queue = EventQueue(max_events=3)

    for index in range(10):
        queue.put(Event("tail_batch", source=f"s{index}.log", count=1))

    assert len(queue) == 3
    assert queue.dropped_count == 7

    events = queue.drain()
    assert events[0] == Event("dropped", total=7)
    assert [event.kind for event in events[1:]] == ["tail_batch"] * 3

    # the lifetime counter is not reset by drain (the Status Bar keeps it)
    assert queue.dropped_count == 7


def test_hub_callbacks_forward_a_tail_batch():
    queue = EventQueue()
    callbacks = ingest_callbacks(queue)

    callbacks["on_tail_batch"]("/logs/a.log", 4)
    callbacks["on_tail_batch"]("/logs/a.log", 2)

    assert queue.drain() == [Event("tail_batch", source="/logs/a.log", count=6)]


# ---------------------------------------------------------------------------
# 4. the resume-seeding regression (the committee's catch)
# ---------------------------------------------------------------------------


def reopened_session(app_dir, monkeypatch):
    """A fresh app session whose tail thread is not started: one pass by hand."""
    session = LogSession.for_app(app_dir)
    monkeypatch.setattr(session.ingest, "start_tail", lambda: None)

    return session


def test_resume_seeds_positions_and_tail_continues_line_numbers(tmp_path, monkeypatch):
    app_dir = tmp_path / "app"
    log = write_lines(tmp_path / "live.log", sample_lines())

    first = LogSession.for_app(app_dir)

    try:
        first.ingest.add([str(log)], "Auto Detect")
        assert first.ingest.wait_idle(WAIT)
        assert first.count("").total == 4
        first.save_workspace()
    finally:
        first.close()

    second = reopened_session(app_dir, monkeypatch)

    try:
        # The rows are resumed from disk, but this process never loaded the
        # file: without the fix, positions is empty and tail skips it.
        assert second.ingest.sources == [str(log)]
        assert second.ingest.positions == {}
        assert second.count("").total == 4

        result = second.set_live_tail(True)

        assert result == {"enabled": True, "seeded": 1, "stale": []}
        assert second.live_tail_enabled is True
        assert second.ingest.positions[str(log)] == log.stat().st_size
        assert second.ingest.line_counts[str(log)] == 4

        write_lines(log, sample_lines("new", 3), mode="a")
        tail_pass(second.ingest, monkeypatch)

        # exactly the three appended rows were added (no duplicates)
        assert second.count("").total == 7
        rows = second.search("", 0, 20, "asc").rows
        by_line = {row["line"]: row["message"] for row in rows}
        assert sorted(by_line) == [1, 2, 3, 4, 5, 6, 7]
        assert [by_line[line] for line in (5, 6, 7)] == [
            "2026-12-02 10:00:01.000 INFO new 1",
            "2026-12-02 10:00:02.000 INFO new 2",
            "2026-12-02 10:00:03.000 INFO new 3",
        ]

        # the tail position moved on; a second pass adds nothing
        tail_pass(second.ingest, monkeypatch)
        assert second.count("").total == 7
    finally:
        second.close()


def test_resume_marks_a_shrunk_source_stale_and_does_not_re_tail_it(
    tmp_path, monkeypatch
):
    app_dir = tmp_path / "app"
    log = write_lines(tmp_path / "rotate.log", sample_lines())

    first = LogSession.for_app(app_dir)

    try:
        first.ingest.add([str(log)], "Auto Detect")
        assert first.ingest.wait_idle(WAIT)
        first.save_workspace()
    finally:
        first.close()

    write_lines(log, sample_lines("rotated", 1))  # shorter than the snapshot

    second = reopened_session(app_dir, monkeypatch)

    try:
        result = second.set_live_tail(True)

        assert result["enabled"] is True
        assert result["seeded"] == 0
        assert result["stale"] == [str(log)]
        assert str(log) not in second.ingest.positions
    finally:
        second.close()


def test_set_live_tail_off_returns_the_plain_result(tmp_path, monkeypatch):
    app_dir = tmp_path / "app"
    session = reopened_session(app_dir, monkeypatch)

    try:
        assert session.live_tail_enabled is False
        assert session.set_live_tail(False) == {
            "enabled": False,
            "seeded": 0,
            "stale": [],
        }
        assert session.live_tail_enabled is False

        session.set_live_tail(True)
        assert session.live_tail_enabled is True

        session.set_live_tail(False)
        assert session.live_tail_enabled is False
    finally:
        session.close()


def test_tail_batch_events_reach_the_hub_during_a_real_tail(tmp_path, monkeypatch):
    hub = EventHub()
    tab = hub.register()
    app_dir = tmp_path / "app"
    log = write_lines(tmp_path / "hub.log", sample_lines())

    first = LogSession.for_app(app_dir, **hub.callbacks())

    try:
        first.ingest.add([str(log)], "Auto Detect")
        assert first.ingest.wait_idle(WAIT)
        monkeypatch.setattr(first.ingest, "start_tail", lambda: None)
        first.set_live_tail(True)

        write_lines(log, sample_lines("hub", 2), mode="a")
        tail_pass(first.ingest, monkeypatch)

        batches = [event for event in tab.drain() if event.kind == "tail_batch"]
        assert batches == [Event("tail_batch", source=str(log), count=2)]
    finally:
        first.close()


def test_start_tail_keeps_one_thread(tmp_path):
    app_dir = tmp_path / "app"
    session = LogSession.for_app(app_dir)
    release = threading.Event()
    thread = None

    try:
        session.ingest.live_tail = lambda: release.is_set()
        session.ingest.tail = lambda: release.wait(5)

        session.set_live_tail(True)
        thread = session.ingest._tail_thread
        assert thread is not None and thread.is_alive()

        session.ingest.start_tail()  # the guard sees the running loop
        assert session.ingest._tail_thread is thread
    finally:
        release.set()
        session.set_live_tail(False)

        if thread is not None:
            thread.join(2)

        session.close()

