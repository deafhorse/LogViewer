# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Thread bridge: worker threads drop events in, the screen picks them up.

Plain-English picture: loading a log runs on a background thread.  That thread
must never touch the screen.  Instead it drops small "event" notes into a
mailbox (``EventQueue``).  A timer on the page (the UI thread) empties the
mailbox every fraction of a second with ``drain()`` and updates the screen.

Every open browser tab gets its own mailbox from the ``EventHub``; the hub
hands each event to all mailboxes, so a second tab does not steal events from
the first.  A tab that is closed calls ``unregister``; the others carry on.

How ``Ingest`` uses the callbacks (see ``logview.services.ingest``):

    on_source_added(source, parser_name)   caller's thread
    on_sources_cleared()                   caller's thread
    on_status(text)                        caller's thread
    on_error(title, message)               worker thread
    on_loaded(total)                       via ``schedule``, worker thread
    on_refresh()                           via ``schedule``, worker thread
    on_tail_batch(source, count)           worker thread
    on_progress(LoadProgress)              worker thread, at most 4 per second
    on_cancelled(LoadResult)               via ``schedule``, worker thread
    on_notice(text)                        worker thread, once per file
    schedule(fn, *args)                    "run fn on the UI thread"

``ingest_callbacks(sink)`` returns keyword arguments for ``Ingest`` /
``LogSession`` in which every callback only puts an event into ``sink`` and
``schedule`` just calls the function right away (that function only enqueues,
so running it on the worker thread is safe).  Nothing ingest does through
these callbacks touches the UI.

WARNING: ``schedule(fn, *args)`` here runs ``fn`` ON THE WORKER THREAD, not on
the UI thread.  So these callbacks must never be mixed with callbacks that
touch UI elements: do not pass your own UI function as ``on_loaded`` etc.
Put an event in and let the page's timer handle it.

Memory is bounded: a mailbox holds at most ``max_events`` events (default
1000).  Consecutive "status" events replace each other, a "refresh" is not
queued twice while one is still waiting (they carry no data), and
"tail_batch" events are added up per source, so a tail storm does not fill
the mailbox.  If a tab stops draining and the mailbox is still full, the
oldest status/refresh/tail_batch event (or, failing that, the oldest event)
is dropped and counted; the next ``drain()`` starts with a ``dropped`` event
telling how many were lost.
"""

import threading
from collections import deque
from dataclasses import dataclass

DEFAULT_MAX_EVENTS = 1000

KINDS = (
    "status",
    "error",
    "loaded",
    "source_added",
    "refresh",
    "sources_cleared",
    "dropped",
    "progress",
    "cancelled",
    "notice",
    "open_paths",
    "open_workspace",
    "tail_batch",
)

_DISPOSABLE = ("status", "refresh", "progress", "tail_batch")


@dataclass(frozen=True)
class Event:
    """One note from a worker thread.  Immutable; only the fields that fit
    the ``kind`` are filled in.

    kind     one of KINDS
    text     status text, the error message, or the notice
    title    error title
    source   source path (source_added)
    parser   parser name (source_added)
    total    rows loaded (loaded), rows so far (progress), rows written by
             the stopped job (cancelled) or number of lost events (dropped)
    files_done / files_total   progress: files finished / files in this load
    source   (also) progress: the file being read; cancelled: the file that
             was cut short ("" if none); tail_batch: the file that grew
    count    cancelled: rows of the cut file that were written;
             tail_batch: rows just added to that file
    skipped  cancelled: files that were never started
    paths    open_paths: files and folders to open through the normal checks
    text     (also) open_workspace: the name of the Workspace to activate
    """

    kind: str
    text: str = ""
    title: str = ""
    source: str = ""
    parser: str = ""
    total: int = 0
    files_done: int = 0
    files_total: int = 0
    count: int = 0
    skipped: int = 0
    paths: tuple = ()

    def __post_init__(self):
        # ``Event("open_paths", paths)`` is the short spelling used by the
        # hand-off code; accept it as well as ``paths=`` and keep the event
        # immutable.
        if self.kind == "open_paths" and not self.paths and isinstance(
            self.text, (list, tuple)
        ):
            object.__setattr__(self, "paths", tuple(self.text))
            object.__setattr__(self, "text", "")


class EventQueue:
    """A bounded, thread-safe mailbox for one browser tab."""

    def __init__(self, max_events=DEFAULT_MAX_EVENTS):
        if max_events < 1:
            raise ValueError("max_events must be at least 1")

        self.max_events = max_events
        self._lock = threading.Lock()
        self._events = deque()
        self._dropped = 0
        self._dropped_total = 0
        self._closed = False

    def put(self, event):
        """Add an event (any thread).  Ignored after ``close()``."""
        with self._lock:
            if self._closed:
                return

            events = self._events

            if event.kind == "tail_batch":
                # A tail storm is many small notes for the same file: add
                # them up instead of filling the mailbox (and never lose the
                # rows that were counted).
                for index, queued in enumerate(events):
                    if queued.kind == "tail_batch" and queued.source == event.source:
                        events[index] = Event(
                            "tail_batch",
                            source=queued.source,
                            count=queued.count + event.count,
                        )
                        return

            if events:
                last = events[-1]

                if event.kind in ("status", "progress") and last.kind == event.kind:
                    events[-1] = event
                    return

                if event.kind == "refresh" and any(
                    e.kind == "refresh" for e in events
                ):
                    return

            if len(events) >= self.max_events:
                self._drop_one()

            events.append(event)

    def _drop_one(self):
        # called with the lock held
        for index, queued in enumerate(self._events):
            if queued.kind in _DISPOSABLE:
                del self._events[index]
                break
        else:
            self._events.popleft()

        self._dropped += 1
        self._dropped_total += 1

    def drain(self, max_items=None):
        """Take pending events out, oldest first (never blocks).

        ``max_items`` limits how many are returned; the rest stay queued.
        If events were dropped since the last drain, the list starts with an
        ``Event("dropped", total=N)``.
        """
        with self._lock:
            result = []

            if self._dropped:
                result.append(Event("dropped", total=self._dropped))
                self._dropped = 0

            count = len(self._events)

            if max_items is not None:
                count = min(count, max(0, max_items))

            for _ in range(count):
                result.append(self._events.popleft())

            return result

    def __len__(self):
        with self._lock:
            return len(self._events)

    def close(self):
        """Stop accepting events and forget the pending ones."""
        with self._lock:
            self._closed = True
            self._events.clear()
            self._dropped = 0

    @property
    def closed(self):
        return self._closed

    @property
    def dropped_count(self):
        """How many events this mailbox has lost since it was created.

        ``drain()`` reports each loss once; this counter never resets, so the
        Status Bar can keep a tail storm visible."""
        with self._lock:
            return self._dropped_total


class EventHub:
    """Hands every event to the mailbox of every registered tab."""

    def __init__(self, max_events=DEFAULT_MAX_EVENTS):
        self.max_events = max_events
        self._lock = threading.Lock()
        self._queues = []

    def register(self):
        """A tab opens: returns its own new mailbox."""
        queue = EventQueue(self.max_events)

        with self._lock:
            self._queues.append(queue)

        return queue

    def unregister(self, queue):
        """A tab closes: its mailbox is closed and removed; others unaffected."""
        with self._lock:
            if queue in self._queues:
                self._queues.remove(queue)

        queue.close()

    def put(self, event):
        with self._lock:
            queues = list(self._queues)

        for queue in queues:
            queue.put(event)

    def __len__(self):
        with self._lock:
            return len(self._queues)

    def callbacks(self):
        """Keyword arguments for ``LogSession`` / ``Ingest`` feeding this hub.

        WARNING: their ``schedule`` runs on the worker thread; never mix
        these with callbacks that touch the UI (see ``ingest_callbacks``).
        """
        return ingest_callbacks(self)


def ingest_callbacks(sink):
    """Ingest callback keyword arguments that only put events into ``sink``
    (anything with a ``put(event)`` method: an EventQueue or an EventHub)."""

    def on_source_added(source, parser_name):
        sink.put(Event("source_added", source=str(source), parser=str(parser_name)))

    def on_sources_cleared():
        sink.put(Event("sources_cleared"))

    def on_status(text):
        sink.put(Event("status", text=str(text)))

    def on_error(title, message):
        sink.put(Event("error", title=str(title), text=str(message)))

    def on_loaded(total):
        sink.put(Event("loaded", total=int(total)))

    def on_refresh():
        sink.put(Event("refresh"))

    def on_progress(progress):
        sink.put(
            Event(
                "progress",
                source=str(progress.current),
                total=int(progress.rows),
                files_done=int(progress.files_done),
                files_total=int(progress.files_total),
            )
        )

    def on_notice(text):
        sink.put(Event("notice", text=str(text)))

    def on_tail_batch(source, count):
        sink.put(Event("tail_batch", source=str(source), count=int(count)))

    def on_cancelled(result):
        sink.put(
            Event(
                "cancelled",
                source=str(result.cut_source),
                total=int(result.total),
                count=int(result.cut_rows),
                skipped=int(result.not_started),
            )
        )

    def schedule(fn, *args):
        # fn is one of the callbacks above: it only enqueues, so calling it
        # on the worker thread is safe.
        fn(*args)

    return {
        "on_progress": on_progress,
        "on_cancelled": on_cancelled,
        "on_notice": on_notice,
        "on_source_added": on_source_added,
        "on_sources_cleared": on_sources_cleared,
        "on_status": on_status,
        "on_error": on_error,
        "on_loaded": on_loaded,
        "on_refresh": on_refresh,
        "on_tail_batch": on_tail_batch,
        "schedule": schedule,
    }
