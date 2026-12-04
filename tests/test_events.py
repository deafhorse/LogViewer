# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Thread bridge: events from worker threads reach the UI side, bounded."""

import dataclasses
import threading

import pytest

from logview.services.events import (
    Event,
    EventHub,
    EventQueue,
    ingest_callbacks,
)


def test_put_and_drain_in_order_and_non_blocking():
    q = EventQueue()
    assert q.drain() == []  # empty: returns at once

    q.put(Event("source_added", source="a.log", parser="Auto Detect"))
    q.put(Event("loaded", total=3))

    events = q.drain()
    assert [e.kind for e in events] == ["source_added", "loaded"]
    assert q.drain() == []


def test_events_are_immutable():
    e = Event("status", text="x")
    with pytest.raises(dataclasses.FrozenInstanceError):
        e.text = "y"


def test_drain_max_items_leaves_the_rest():
    q = EventQueue()
    for i in range(5):
        q.put(Event("loaded", total=i))

    assert [e.total for e in q.drain(max_items=2)] == [0, 1]
    assert [e.total for e in q.drain()] == [2, 3, 4]


def test_many_threads_put_nothing_lost():
    q = EventQueue(max_events=100_000)
    threads = 8
    per_thread = 500

    def work(n):
        for i in range(per_thread):
            q.put(Event("loaded", total=n * 10_000 + i))

    pool = [threading.Thread(target=work, args=(n,)) for n in range(threads)]
    for t in pool:
        t.start()
    for t in pool:
        t.join()

    totals = [e.total for e in q.drain()]
    assert len(totals) == threads * per_thread
    assert len(set(totals)) == threads * per_thread


def test_concurrent_put_and_drain_loses_nothing():
    q = EventQueue(max_events=100_000)
    got = []
    done = threading.Event()

    def producer(n):
        for i in range(300):
            q.put(Event("loaded", total=n * 1000 + i))

    def consumer():
        while not done.is_set():
            got.extend(q.drain())

    c = threading.Thread(target=consumer)
    c.start()
    pool = [threading.Thread(target=producer, args=(n,)) for n in range(4)]
    for t in pool:
        t.start()
    for t in pool:
        t.join()
    done.set()
    c.join()
    got.extend(q.drain())

    assert len(got) == 1200


def test_bound_drops_oldest_and_reports_it():
    q = EventQueue(max_events=3)
    for i in range(10):
        q.put(Event("loaded", total=i))

    assert len(q) == 3
    events = q.drain()
    assert events[0] == Event("dropped", total=7)
    assert [e.total for e in events[1:]] == [7, 8, 9]
    # reported once only
    q.put(Event("loaded", total=1))
    assert [e.kind for e in q.drain()] == ["loaded"]


def test_full_queue_drops_status_before_other_events():
    q = EventQueue(max_events=3)
    q.put(Event("status", text="s1"))
    q.put(Event("error", title="t", text="m"))
    q.put(Event("loaded", total=1))
    q.put(Event("source_added", source="x"))  # full: the status goes

    kinds = [e.kind for e in q.drain()]
    assert kinds == ["dropped", "error", "loaded", "source_added"]


def test_status_events_are_coalesced():
    q = EventQueue(max_events=5)
    for i in range(1000):
        q.put(Event("status", text=f"row {i}"))

    events = q.drain()
    assert len(events) == 1
    assert events[0].text == "row 999"


def test_refresh_not_queued_twice():
    q = EventQueue()
    q.put(Event("refresh"))
    q.put(Event("status", text="a"))
    q.put(Event("refresh"))
    assert [e.kind for e in q.drain()] == ["refresh", "status"]


def test_bad_bound_rejected():
    with pytest.raises(ValueError):
        EventQueue(max_events=0)


def test_hub_gives_each_tab_its_own_queue():
    hub = EventHub()
    a = hub.register()
    b = hub.register()

    hub.put(Event("loaded", total=1))
    assert [e.total for e in a.drain()] == [1]  # a draining ...
    assert [e.total for e in b.drain()] == [1]  # ... does not steal from b

    hub.put(Event("loaded", total=2))
    assert [e.total for e in a.drain()] == [2]
    assert [e.total for e in b.drain()] == [2]


def test_unregister_affects_only_that_tab():
    hub = EventHub()
    a = hub.register()
    b = hub.register()
    assert len(hub) == 2

    hub.unregister(a)
    hub.unregister(a)  # twice is harmless
    assert len(hub) == 1

    hub.put(Event("loaded", total=5))
    assert a.drain() == []
    assert a.closed
    assert [e.total for e in b.drain()] == [5]


def test_closed_queue_ignores_puts():
    q = EventQueue()
    q.put(Event("refresh"))
    q.close()
    q.put(Event("refresh"))
    assert q.drain() == []


def test_hub_with_no_tabs_drops_silently():
    EventHub().put(Event("loaded", total=1))


def test_callbacks_only_enqueue_with_the_ingest_signatures():
    q = EventQueue()
    cb = ingest_callbacks(q)

    assert set(cb) == {
        "on_source_added",
        "on_sources_cleared",
        "on_status",
        "on_error",
        "on_loaded",
        "on_refresh",
        "on_tail_batch",
        "on_progress",
        "on_cancelled",
        "on_notice",
        "schedule",
    }

    cb["on_source_added"]("/x/a.log", "Auto Detect")
    cb["on_sources_cleared"]()
    cb["on_status"]("Loading 1 source(s)...")
    cb["on_error"]("Load Error", "boom")
    cb["schedule"](cb["on_loaded"], 42)
    cb["schedule"](cb["on_refresh"])

    assert q.drain() == [
        Event("source_added", source="/x/a.log", parser="Auto Detect"),
        Event("sources_cleared"),
        Event("status", text="Loading 1 source(s)..."),
        Event("error", title="Load Error", text="boom"),
        Event("loaded", total=42),
        Event("refresh"),
    ]


def test_real_ingest_load_reports_through_the_hub(tmp_path):
    from logview.services.session import LogSession

    log = tmp_path / "a.log"
    log.write_text(
        "2026-12-02 10:00:00 ERROR something failed for 192.0.2.5\n"
        "2026-12-02 10:00:01 INFO all good\n",
        encoding="utf-8",
    )
    hub = EventHub()
    tab = hub.register()
    session = LogSession(tmp_path / "app", db_name="t.db", **hub.callbacks())
    try:
        session.ingest.add([str(log)], "Auto Detect")
        loaded = None
        for _ in range(200):
            events = tab.drain()
            loaded = next((e for e in events if e.kind == "loaded"), None)
            if loaded:
                break
            threading.Event().wait(0.05)
        assert loaded is not None and loaded.total == 2
    finally:
        session.close()
