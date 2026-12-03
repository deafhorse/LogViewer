# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Step 3.5a: busy state, progress events and a Cancel that works.

A "gated" parser stops at a known row until the test lets it go on, so the
tests can cancel at an exact moment without depending on timing.
"""

import threading
import time

import pytest

from logview.core.storage import Database
from logview.services import ingest as ingest_mod
from logview.services.events import EventQueue, ingest_callbacks
from logview.services.ingest import (
    BATCH_SIZE,
    CHUNK_SIZE,
    Ingest,
    LoadProgress,
    LoadResult,
)
from logview.services.session import LogSession

WAIT = 15


class GatedParser:
    """Yields ``total`` rows; before row ``stop_at`` it waits for ``gate``."""

    name = "Gated"

    def __init__(self, total=30000, stop_at=None):
        self.total = total
        self.stop_at = stop_at
        self.reached = threading.Event()
        self.gate = threading.Event()

        if stop_at is None:
            self.gate.set()

    def parse(self, line, source):  # the registry wants one
        return ("2026-12-02 10:00:00.000", "INFO", source, line)

    def parse_lines(self, lines, source):
        for number in range(self.total):
            if number == self.stop_at:
                self.reached.set()
                self.gate.wait(WAIT)

            yield ("2026-12-02 10:00:00.000", "INFO", source, f"row {number}")


class Registry:
    def __init__(self, parser):
        self.parser = parser

    def get(self, name):
        return self.parser


class Recorder:
    """Callback keyword arguments for Ingest that remember everything."""

    def __init__(self):
        self.progress = []
        self.cancelled = []
        self.loaded = []
        self.errors = []
        self.statuses = []
        self.done = threading.Event()
        self.loaded_count = threading.Semaphore(0)

    def kwargs(self):
        def on_loaded(total):
            self.loaded.append(total)
            self.done.set()
            self.loaded_count.release()

        return dict(
            on_progress=self.progress.append,
            on_cancelled=self.cancelled.append,
            on_loaded=on_loaded,
            on_error=lambda title, message: self.errors.append((title, message)),
            on_status=self.statuses.append,
        )

    def wait_loaded(self, times=1):
        for _ in range(times):
            assert self.loaded_count.acquire(timeout=WAIT), "load did not finish"


def make_files(tmp_path, count):
    paths = []

    for number in range(count):
        path = tmp_path / f"file{number}.log"
        path.write_text("a line\n" * 3, encoding="utf-8")
        paths.append(str(path))

    return paths


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "t.db")
    yield database
    database.close()


def total_rows(db):
    return db.query("SELECT COUNT(*) FROM logs")[1][0][0]


def wait_until(check, seconds=WAIT):
    end = time.monotonic() + seconds

    while time.monotonic() < end:
        if check():
            return True

        time.sleep(0.01)

    return check()


# ---------------------------------------------------------------------------
# busy state and progress
# ---------------------------------------------------------------------------


def test_idle_state_before_any_load(db):
    ingest = Ingest(db, Registry(GatedParser()))

    assert ingest.busy is False
    assert ingest.progress() == LoadProgress()
    assert ingest.cancel_load() is False  # nothing to cancel


def test_busy_from_the_moment_of_add_until_the_load_is_over(db, tmp_path):
    parser = GatedParser(total=2500, stop_at=1500)
    rec = Recorder()
    ingest = Ingest(db, Registry(parser), **rec.kwargs())
    files = make_files(tmp_path, 1)

    ingest.add(files, "Gated")

    assert ingest.busy is True  # at once, not only when the thread has started
    assert parser.reached.wait(WAIT)
    snapshot = ingest.progress()
    assert snapshot.busy and snapshot.files_total == 1 and snapshot.files_done == 0
    assert snapshot.current == files[0]

    parser.gate.set()
    rec.wait_loaded()

    assert wait_until(lambda: not ingest.busy)
    final = ingest.progress()
    assert (final.busy, final.files_done, final.files_total, final.rows) == (False, 1, 1, 2500)
    assert final.current == ""
    assert rec.loaded == [2500] and rec.cancelled == [] and rec.errors == []
    assert total_rows(db) == 2500


def test_progress_reports_files_and_rows(db, tmp_path):
    parser = GatedParser(total=1200)
    rec = Recorder()
    ingest = Ingest(db, Registry(parser), **rec.kwargs())
    files = make_files(tmp_path, 3)

    ingest.add(files, "Gated")
    rec.wait_loaded()

    assert rec.progress, "the first report is never held back"
    first = rec.progress[0]
    assert isinstance(first, LoadProgress)
    assert first.files_total == 3 and first.current == files[0] and first.busy
    assert all(p.files_total == 3 for p in rec.progress)
    assert [p.rows for p in rec.progress] == sorted(p.rows for p in rec.progress)
    assert ingest.progress().rows == 3600


def test_progress_reports_are_at_most_four_per_second(db, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(ingest_mod, "_monotonic", lambda: clock[0])
    reports = []
    ingest = Ingest(db, Registry(GatedParser()), on_progress=reports.append)

    for _ in range(300):  # 3 seconds of "chunks", 10 ms apart
        clock[0] += 0.01
        ingest._notify_progress()

    assert 11 <= len(reports) <= 13  # 3 s x 4 per second


def test_progress_events_reach_every_tab_through_the_hub(db, tmp_path):
    parser = GatedParser(total=1200)
    first_tab, second_tab = EventQueue(), EventQueue()

    class Both:
        def put(self, event):
            first_tab.put(event)
            second_tab.put(event)

    ingest = Ingest(db, Registry(parser), **ingest_callbacks(Both()))
    ingest.add(make_files(tmp_path, 2), "Gated")

    assert wait_until(lambda: not ingest.busy)

    for tab in (first_tab, second_tab):
        events = tab.drain()
        progress = [e for e in events if e.kind == "progress"]
        assert progress and progress[0].files_total == 2 and progress[0].source.endswith(".log")
        assert events[-1].kind == "loaded" and events[-1].total == 2400


def test_progress_events_replace_each_other_in_a_full_mailbox():
    from logview.services.events import Event

    q = EventQueue(max_events=3)

    for number in range(50):
        q.put(Event("progress", total=number, files_total=1))

    assert [e.total for e in q.drain()] == [49]  # only the newest is kept

    q.put(Event("loaded", total=1))
    q.put(Event("progress", total=1))
    q.put(Event("error", title="t", text="x"))
    q.put(Event("cancelled", total=5))  # full: the progress note makes room
    assert [e.kind for e in q.drain()] == ["dropped", "loaded", "error", "cancelled"]


def test_a_second_add_while_loading_is_queued_behind_the_first(db, tmp_path):
    parser = GatedParser(total=2500, stop_at=1500)
    rec = Recorder()
    ingest = Ingest(db, Registry(parser), **rec.kwargs())
    first, second = make_files(tmp_path, 2)

    ingest.add([first], "Gated")
    assert parser.reached.wait(WAIT)
    ingest.add([second], "Gated")
    assert ingest.progress().files_total == 2  # "1 of 2", not two separate loads

    parser.gate.set()
    rec.wait_loaded(2)

    assert rec.loaded == [2500, 2500]  # one note per add, in order
    assert total_rows(db) == 5000
    assert wait_until(lambda: not ingest.busy)


# ---------------------------------------------------------------------------
# cancel
# ---------------------------------------------------------------------------


def cancel_mid_file(db, tmp_path, count=1, stop_at=25000):
    parser = GatedParser(total=60000, stop_at=stop_at)
    rec = Recorder()
    ingest = Ingest(db, Registry(parser), **rec.kwargs())
    files = make_files(tmp_path, count)

    ingest.add(files, "Gated")
    assert parser.reached.wait(WAIT)
    assert ingest.cancel_load() is True
    parser.gate.set()
    rec.wait_loaded()
    assert wait_until(lambda: not ingest.busy)

    return ingest, parser, rec, files


def test_cancel_stops_within_a_bounded_number_of_rows(db, tmp_path):
    ingest, parser, rec, files = cancel_mid_file(db, tmp_path)

    rows = total_rows(db)
    # rows already written stay; after the stop at most one more chunk is read
    assert 0 < rows <= 25000 + CHUNK_SIZE
    assert rows < 60000
    assert rows >= BATCH_SIZE  # whole batches were written before the stop
    assert rec.loaded == [rows]


def test_cancel_marks_the_cut_file_and_saves_no_position(db, tmp_path):
    ingest, parser, rec, files = cancel_mid_file(db, tmp_path)

    assert files[0] not in ingest.positions  # a later tail must not skip rows
    assert files[0] in ingest.sources  # it holds rows, so it stays listed
    assert len(rec.cancelled) == 1
    result = rec.cancelled[0]
    assert isinstance(result, LoadResult)
    assert result.cancelled and result.cut_source == files[0]
    assert result.cut_rows == result.total == total_rows(db)
    assert result.not_started == 0
    assert rec.errors == []


def test_cancel_drops_files_that_never_started(db, tmp_path):
    ingest, parser, rec, files = cancel_mid_file(db, tmp_path, count=3)

    result = rec.cancelled[0]
    assert result.cut_source == files[0] and result.not_started == 2
    assert ingest.sources == [files[0]]  # the other two can be opened again
    assert files[1] not in ingest.parsers and files[2] not in ingest.parsers


def test_cancel_before_the_first_batch_leaves_no_trace_of_the_file(db, tmp_path, monkeypatch):
    # every chunk is "due" for writing at once: only the stop check after
    # reading the chunk keeps the rows of the cancelled chunk out
    monkeypatch.setattr(ingest_mod, "FLUSH_SECONDS", 0)
    ingest, parser, rec, files = cancel_mid_file(db, tmp_path, stop_at=500)

    assert total_rows(db) == 0
    result = rec.cancelled[0]
    assert result.cut_source == files[0] and result.cut_rows == 0
    assert ingest.sources == []  # nothing loaded: open it again to retry
    assert result.not_started == 0


def test_the_next_load_works_after_a_cancel(db, tmp_path):
    ingest, parser, rec, files = cancel_mid_file(db, tmp_path)
    before = total_rows(db)

    assert not ingest._load_cancel.is_set()  # the flag cleared itself

    other = make_files(tmp_path, 1)[0].replace("file0", "again")
    open(other, "w").write("x\n")
    parser.total = 1000
    parser.stop_at = None
    ingest.add([other], "Gated")
    rec.wait_loaded()

    assert total_rows(db) == before + 1000
    assert rec.loaded[-1] == 1000
    assert len(rec.cancelled) == 1  # the second load was not cancelled
    assert other in ingest.positions  # a finished file gets its end position


def test_cancel_when_nothing_is_loading_does_not_poison_the_next_load(db, tmp_path):
    parser = GatedParser(total=100)
    rec = Recorder()
    ingest = Ingest(db, Registry(parser), **rec.kwargs())

    assert ingest.cancel_load() is False
    ingest.add(make_files(tmp_path, 1), "Gated")
    rec.wait_loaded()

    assert total_rows(db) == 100 and rec.cancelled == []


def test_cancel_also_drops_loads_queued_behind(db, tmp_path):
    parser = GatedParser(total=60000, stop_at=25000)
    rec = Recorder()
    ingest = Ingest(db, Registry(parser), **rec.kwargs())
    first, second = make_files(tmp_path, 2)

    ingest.add([first], "Gated")
    assert parser.reached.wait(WAIT)
    ingest.add([second], "Gated")
    ingest.cancel_load()
    parser.gate.set()
    rec.wait_loaded()

    assert wait_until(lambda: not ingest.busy)
    assert rec.cancelled[0].not_started == 1
    assert second not in ingest.sources
    assert len(rec.loaded) == 1  # the queued load never ran


def test_cancel_during_a_slow_stretch_does_not_wait_for_the_whole_file(db, tmp_path):
    """A parser that is slow per row: the stop still comes within one chunk."""

    class Slow(GatedParser):
        def parse_lines(self, lines, source):
            for number in range(100000):
                if number % 100 == 0:
                    time.sleep(0.005)

                yield ("2026-12-02 10:00:00.000", "INFO", source, "x")

    rec = Recorder()
    ingest = Ingest(db, Registry(Slow()), **rec.kwargs())
    ingest.add(make_files(tmp_path, 1), "Gated")

    assert wait_until(lambda: ingest.progress().rows >= BATCH_SIZE)
    started = time.monotonic()
    ingest.cancel_load()
    rec.wait_loaded()

    assert time.monotonic() - started < 3  # a full load would take about 5 s
    assert total_rows(db) < 100000


def test_a_failing_file_does_not_stop_the_others_or_save_a_position(db, tmp_path):
    # 3.5b: a parser that raises no longer fails the file (that line becomes a
    # plain row); a file that cannot be READ still fails, and what was read
    # before the error is kept
    class Breaks(GatedParser):
        def parse_lines(self, lines, source):
            if source.endswith("file0.log"):
                for line in lines:
                    yield ("2026-12-02 10:00:00.000", "INFO", source, "before")

                return

            yield from super().parse_lines(lines, source)

    class BrokenReader:
        def lines(self, source):
            if source.endswith("file0.log"):
                yield "first\n"
                raise OSError("bad data")

            yield from ()

    rec = Recorder()
    ingest = Ingest(db, Registry(Breaks(total=50)), reader=BrokenReader(), **rec.kwargs())
    files = make_files(tmp_path, 2)
    ingest.add(files, "Gated")
    rec.wait_loaded()

    assert len(rec.errors) == 1 and "bad data" in rec.errors[0][1]
    assert files[0] not in ingest.positions and files[1] in ingest.positions
    assert rec.loaded == [51]  # the row read before the error is kept
    assert ingest.progress().files_done == 1


# ---------------------------------------------------------------------------
# close waits for the worker
# ---------------------------------------------------------------------------


def test_wait_idle_times_out_while_the_worker_is_stuck(db, tmp_path):
    parser = GatedParser(total=100, stop_at=10)
    ingest = Ingest(db, Registry(parser))
    ingest.add(make_files(tmp_path, 1), "Gated")
    assert parser.reached.wait(WAIT)

    started = time.monotonic()
    assert ingest.wait_idle(0.2) is False
    assert time.monotonic() - started < 2

    parser.gate.set()
    assert ingest.wait_idle(WAIT) is True


def test_session_close_waits_for_the_loader_before_closing_the_database(tmp_path):
    parser = GatedParser(total=30000, stop_at=5000)
    errors = []
    session = LogSession(
        tmp_path / "app",
        db_name="t.db",
        on_error=lambda title, message: errors.append(message),
    )
    session.parsers.register(parser)
    path = make_files(tmp_path, 1)[0]
    session.ingest.add([path], "Gated")
    assert parser.reached.wait(WAIT)

    threading.Timer(0.3, parser.gate.set).start()
    started = time.monotonic()
    session.close()  # blocks until the loader has stopped (about 0.3 s)

    assert time.monotonic() - started >= 0.25
    assert session.ingest.busy is False and session.ingest._thread is None
    assert errors == []  # nothing wrote into a closed database
    assert session.ingest.cancel_event.is_set()


# ---------------------------------------------------------------------------
# a broken callback must not leave the loader stuck
# ---------------------------------------------------------------------------


def test_a_raising_callback_does_not_leave_the_loader_busy(db, tmp_path):
    parser = GatedParser(total=50)
    rec = Recorder()
    kwargs = rec.kwargs()
    calls = []

    def bad_loaded(total):
        calls.append(total)
        raise RuntimeError("callback broke")

    def bad_error(title, message):
        raise RuntimeError("error callback broke")

    ingest = Ingest(db, Registry(parser), **{**kwargs, "on_loaded": bad_loaded, "on_error": bad_error})
    ingest.add(make_files(tmp_path, 1), "Gated")

    assert wait_until(lambda: not ingest.busy)  # went idle despite the exception
    assert ingest._thread is None and calls == [50]

    ingest.on_loaded = kwargs["on_loaded"]
    ingest.load(make_files(tmp_path, 1)[0:1])  # already listed: a reload
    rec.wait_loaded()
    assert wait_until(lambda: not ingest.busy)
    assert ingest.wait_idle(1) is True


def test_an_escaping_base_exception_resets_the_state(db, tmp_path, monkeypatch):
    ingest = Ingest(db, Registry(GatedParser(total=10)))

    def boom(sources):
        raise KeyboardInterrupt

    monkeypatch.setattr(ingest, "_run_job", boom)
    monkeypatch.setattr(threading, "excepthook", lambda args: None)
    ingest.add(make_files(tmp_path, 1), "Gated")

    assert wait_until(lambda: not ingest.busy)
    assert ingest._thread is None and not ingest._load_cancel.is_set()
    monkeypatch.undo()
    ingest.load(make_files(tmp_path, 1))  # a new load still starts (reload: 3.5b)
    assert wait_until(lambda: total_rows(db) == 10)


def test_cancel_reduces_the_file_total_by_the_dropped_queued_loads(db, tmp_path):
    parser = GatedParser(total=60000, stop_at=25000)
    ingest = Ingest(db, Registry(parser))
    first, second, third = make_files(tmp_path, 3)

    ingest.add([first], "Gated")
    assert parser.reached.wait(WAIT)
    ingest.add([second, third], "Gated")
    assert ingest.progress().files_total == 3
    ingest.cancel_load()
    parser.gate.set()

    assert wait_until(lambda: not ingest.busy)
    assert ingest.progress().files_total == 1


def test_progress_starts_with_an_immediate_report(db, monkeypatch):
    monkeypatch.setattr(ingest_mod, "_monotonic", lambda: 0.0)  # clock at zero
    reports = []
    ingest = Ingest(db, Registry(GatedParser()), on_progress=reports.append)
    ingest._notify_progress()

    assert len(reports) == 1
