# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Loading and tailing log sources in the background (no UI knowledge).

Moved from logp.py's ``SourceManager`` with identical behaviour, bugs included
(B1 duplicate rows, B14 re-load of an already listed source, load/tail race,
partial last line in tail, a blanket ``except Exception`` in tail that
silently skips a failing source).  Where logp.py reached
into the window (``app.source_tree``, ``app.status``, ``app.root.after`` ...)
this class calls a callback that its owner passes in.

Threading model is the same as logp.py: ``load`` starts one daemon thread,
``tail`` is a blocking loop that the caller runs in its own daemon thread.
Callbacks ``on_error`` (and the load worker's work) run on the worker thread;
``on_loaded`` and ``on_refresh`` are handed to ``schedule`` so the owner can
run them on its UI thread.
"""

import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from itertools import islice
from time import monotonic as _monotonic

from logview.core.paths import COMPRESSED
from logview.core.readers import SourceReader

BATCH_SIZE = 10000
"""Rows collected before they are written to the database during a load."""

FLUSH_SECONDS = 0.5
"""A load writes what it has at least this often, so the screen fills up
progressively even when parsing is slow."""

CHUNK_SIZE = 1000
"""Rows parsed between two checks of the cancel flag, the clock and the
progress report (the flag is checked per chunk, never per row)."""

PROGRESS_INTERVAL = 0.25
"""At most one progress report per this many seconds (4 per second)."""

CLOSE_TIMEOUT = 5.0
"""How long ``wait_idle`` (and so ``LogSession.close``) waits for the loader."""

TAIL_INTERVAL = 1
"""Seconds between two polling passes of the tail loop."""

DEFAULT_PARSER = "Auto Detect"


def _noop(*args, **kwargs):
    return None


def _call_directly(fn, *args):
    return fn(*args)


@dataclass(frozen=True)
class LoadProgress:
    """A snapshot of what the loader is doing (all loads together).

    busy         a load is queued or running
    files_total  files in this busy period (every ``add`` while busy adds)
    files_done   files finished (a file that failed or was cut short does not
                 count as done)
    current      path of the file being read ("" when idle)
    rows         rows written to the database so far in this busy period
    """

    busy: bool = False
    files_total: int = 0
    files_done: int = 0
    current: str = ""
    rows: int = 0


@dataclass(frozen=True)
class LoadResult:
    """How a load job ended (sent with ``on_cancelled`` when it was stopped).

    total       rows written by this job
    cancelled   the job was stopped before it was finished
    cut_source  the file that was stopped half way ("" if none); its rows up
                to the last written batch stay in the database, and it has no
                saved end position (it stays in the source list, unless no
                row of it was written: then it leaves the list)
    cut_rows    rows of ``cut_source`` that were written
    not_started files that were never started (dropped from the source list)
    """

    total: int = 0
    cancelled: bool = False
    cut_source: str = ""
    cut_rows: int = 0
    not_started: int = 0


class Ingest:
    """Sources, their parsers, read positions, and the load / tail jobs.

    Dependencies (all passed in; nothing is looked up globally):

    db               a ``logview.core.storage.Database``
    parser_registry  a ``ParserRegistry`` (``get(name)`` returns a parser)
    reader           a SourceReader; default: a new ``SourceReader()``
    on_source_added  ``(source, parser_name)`` - a source was listed
                     (logp.py 1855: ``app.source_tree.insert``)
    on_sources_cleared ``()`` - the source list was emptied
                     (logp.py 1869-1870: ``app.source_tree.delete`` loop)
    on_status        ``(text)`` - status line text (1932: ``app.status.set``)
    on_error         ``(title, message)`` - a source failed to load
                     (1919: ``app.error``); called on the worker thread
    on_loaded        ``(total)`` - load finished (1929: ``app.loaded``);
                     handed to ``schedule``
    on_refresh       ``()`` - tail added rows (2008: ``app.refresh``);
                     handed to ``schedule``
    schedule         ``(fn, *args)`` - run fn on the UI thread
                     (1927/2006: ``app.root.after(0, ...)``);
                     default: call it directly
    live_tail        ``() -> bool`` - keep tailing while true
                     (1951: ``app.live_tail``); default: always false

    Additive callbacks (logp.py has no equivalent; default: do nothing):

    on_progress      ``(LoadProgress)`` - worker thread, at most 4 per second
    on_cancelled     ``(LoadResult)`` - a load was stopped; called (via
                     ``schedule``) just before ``on_loaded``

    Stopping: ``cancel()`` (sets ``cancel_event``) stops everything for good;
    ``LogSession.close`` uses it.  ``cancel_load()`` is the Cancel button: it
    stops the running load at the next chunk of rows, and the flag clears
    itself, so the next load works.  The tail loop checks ``cancel_event``
    before every source and at the top of each tick.

    Loads run one after the other on one background thread (a second ``add``
    while loading is queued behind the first).  (A second thread that writes
    the batches while the first parses was measured: no gain, the GIL ties
    the two together.)  ``busy`` / ``progress()`` tell every caller what is
    going on.  Loads that Cancel drops from the queue get no ``on_loaded`` of
    their own: the job that was running reports for all of them
    (``LoadResult.not_started``).
    """

    def __init__(
        self,
        db,
        parser_registry,
        reader=None,
        on_source_added=_noop,
        on_sources_cleared=_noop,
        on_status=_noop,
        on_error=_noop,
        on_loaded=_noop,
        on_refresh=_noop,
        schedule=_call_directly,
        live_tail=lambda: False,
        on_progress=_noop,
        on_cancelled=_noop,
    ):
        self.db = db
        self.parser_registry = parser_registry
        self.reader = reader if reader is not None else SourceReader()
        self.on_source_added = on_source_added
        self.on_sources_cleared = on_sources_cleared
        self.on_status = on_status
        self.on_error = on_error
        self.on_loaded = on_loaded
        self.on_refresh = on_refresh
        self.schedule = schedule
        self.live_tail = live_tail
        self.on_progress = on_progress
        self.on_cancelled = on_cancelled
        self.cancel_event = threading.Event()
        self.sources = []
        self.parsers = {}
        self.positions = {}

        self._state = threading.Lock()
        self._load_cancel = threading.Event()
        self._jobs = deque()
        self._thread = None
        self._busy = False
        self._files_total = 0
        self._files_done = 0
        self._current = ""
        self._rows = 0
        self._last_progress = float("-inf")

    def cancel(self):
        """Ask running load / tail jobs to stop at their next check, for
        good (``cancel_event`` stays set).  The Cancel button uses
        ``cancel_load`` instead."""
        self.cancel_event.set()

    # ---- busy state -------------------------------------------------------

    @property
    def busy(self):
        """True while a load is queued or running."""
        return self._busy

    def progress(self):
        """A thread-safe snapshot of the loader (see ``LoadProgress``)."""
        with self._state:
            return LoadProgress(
                busy=self._busy,
                files_total=self._files_total,
                files_done=self._files_done,
                current=self._current,
                rows=self._rows,
            )

    def cancel_load(self):
        """Stop the running load (and the loads queued behind it) at the
        next chunk of rows.  Rows already written stay; the file that was cut
        short gets no saved end position.  The flag clears itself when the
        loader has stopped.  Returns False when nothing was loading."""
        with self._state:
            if not self._busy:
                return False

            self._load_cancel.set()

            return True

    def wait_idle(self, timeout=CLOSE_TIMEOUT):
        """Wait until the loader thread has stopped; True if it has."""
        thread = self._thread

        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

        return not self._busy

    def _stopping(self):
        return self.cancel_event.is_set() or self._load_cancel.is_set()

    def add(self, sources, parser_name):
        added = []

        with self._state:  # shared with ``_drop_unstarted``
            for source in sources:
                if source in self.sources:
                    continue

                self.sources.append(source)
                self.parsers[source] = parser_name
                added.append(source)

        for source in added:
            self.on_source_added(source, parser_name)

        if sources:
            self.load(sources)

    def remove_all(self):
        self.sources.clear()
        self.parsers.clear()
        self.positions.clear()

        self.on_sources_cleared()

    def load(self, sources):
        sources = list(sources)

        self.on_status(
            f"Loading {len(sources)} source(s)..."
        )

        with self._state:
            self._jobs.append(sources)
            self._files_total += len(sources)
            self._busy = True

            if self._thread is None:
                self._files_total = len(sources)
                self._files_done = 0
                self._rows = 0
                self._current = ""
                self._last_progress = float("-inf")
                self._thread = threading.Thread(
                    target=self._run,
                    daemon=True,
                )
                self._thread.start()

    # ---- the loader thread ---------------------------------------------

    def _run(self):
        """Work through the queued load jobs, one after the other."""
        finished = False

        try:
            while True:
                with self._state:
                    if not self._jobs:
                        finished = True
                        self._reset_idle()
                        return

                    job = self._jobs.popleft()

                try:
                    self._run_job(job)
                except Exception as exc:  # never let the thread die silently
                    try:
                        self.on_error("Load Error", str(exc))
                    except Exception:
                        pass  # a broken callback must not stop the loader
        finally:
            if not finished:
                # abnormal exit: never leave the loader "busy" for ever
                with self._state:
                    self._jobs.clear()
                    self._reset_idle()

    def _reset_idle(self):
        """Back to idle (call with ``_state`` held)."""
        self._thread = None
        self._busy = False
        self._current = ""
        self._load_cancel.clear()

    def _run_job(self, sources):
        total = 0
        cut_source = ""
        cut_rows = 0
        not_started = 0
        cancelled = False

        for index, source in enumerate(sources):
            if self._stopping():
                cancelled = True
                not_started = self._drop_unstarted(sources[index:])
                break

            self._current = source
            self._notify_progress()
            written = [0]

            try:
                cut = self._load_file(source, written)

                total += written[0]

                if cut:
                    cancelled = True
                    cut_source = source
                    cut_rows = written[0]
                    rest = sources[index + 1:]

                    if not cut_rows:
                        # no row of it was written: it is as good as never
                        # opened, so it leaves the list and can be opened again
                        rest = [source, *rest]

                    not_started = self._drop_unstarted(rest)

                    if not cut_rows:
                        not_started -= 1

                    break

                self.save_position(source)

                with self._state:
                    self._files_done += 1

            except Exception as exc:
                total += written[0]

                try:
                    self.on_error(
                        "Load Error",
                        f"{source}\n\n"
                        f"Parser: "
                        f"{self.parsers.get(source)}\n\n"
                        f"{exc}",
                    )
                except Exception:
                    pass  # a broken callback must not stop the load

        if cancelled:
            self.schedule(
                self.on_cancelled,
                LoadResult(
                    total=total,
                    cancelled=True,
                    cut_source=cut_source,
                    cut_rows=cut_rows,
                    not_started=not_started,
                ),
            )

        self.schedule(self.on_loaded, total)

    def _drop_unstarted(self, rest):
        """The load was stopped: files that never started, and the jobs queued
        behind this one, leave the source list (they have no rows, so
        opening them again later must not be refused).  Clears the cancel
        flag.  Returns how many files were dropped."""
        with self._state:
            for job in self._jobs:
                rest = [*rest, *job]
                self._files_total -= len(job)

            self._jobs.clear()
            self._load_cancel.clear()

            for source in rest:
                if source in self.sources:
                    self.sources.remove(source)

                self.parsers.pop(source, None)
                self.positions.pop(source, None)

        return len(rest)

    def _notify_progress(self):
        now = _monotonic()

        if now - self._last_progress < PROGRESS_INTERVAL:
            return

        self._last_progress = now
        self.on_progress(self.progress())

    def _load_file(self, source, written):
        """Read, parse and store one file.  ``written[0]`` counts the rows
        written to the database (also when an error follows).  Returns True
        when the load was stopped half way through the file."""
        parser = self.parser_registry.get(
            self.parsers.get(
                source,
                DEFAULT_PARSER,
            )
        )

        lines = self.reader.lines(source)

        if callable(
            getattr(parser, "parse_lines", None)
        ):
            rows = parser.parse_lines(
                lines,
                source,
            )
        else:
            rows = (
                parser.parse(line, source)
                for line in lines
            )

        batch = []
        last_flush = _monotonic()
        rows = iter(rows)

        while True:
            if self._stopping():
                # rows not written yet are dropped: the database then holds
                # exactly the batches written before the stop
                return True

            chunk = list(islice(rows, CHUNK_SIZE))

            if not chunk:
                break

            if self._stopping():  # stopped while this chunk was read
                return True

            batch.extend([row for row in chunk if row])
            self._notify_progress()
            now = _monotonic()

            if len(batch) >= BATCH_SIZE or (
                batch and now - last_flush >= FLUSH_SECONDS
            ):
                self._write(batch, written)
                batch = []
                last_flush = now

        if self._stopping():
            return True

        self._write(batch, written)

        return False

    def _write(self, batch, written):
        if not batch:
            return

        self.db.insert(batch)
        written[0] += len(batch)

        with self._state:
            self._rows += len(batch)

    def save_position(self, source):
        if source.endswith(COMPRESSED):
            return

        try:
            self.positions[source] = os.path.getsize(source)
        except OSError:
            pass

    def tail(self):
        while self.live_tail() and not self.cancel_event.is_set():
            added = 0

            for source in self.sources:
                if self.cancel_event.is_set():
                    break

                if source.endswith(COMPRESSED):
                    continue

                try:
                    size = os.path.getsize(source)

                    position = self.positions.get(
                        source,
                        0,
                    )

                    if size < position:
                        position = 0

                    if size == position:
                        continue

                    parser = self.parser_registry.get(
                        self.parsers.get(
                            source,
                            DEFAULT_PARSER,
                        )
                    )

                    rows = []

                    with open(
                        source,
                        encoding="utf-8",
                        errors="replace",
                    ) as file:
                        file.seek(position)

                        for line in file:
                            row = parser.parse(
                                line,
                                source,
                            )

                            if row:
                                rows.append(row)

                        self.positions[source] = file.tell()

                    self.db.insert(rows)
                    added += len(rows)

                except Exception:
                    continue

            if added:
                self.schedule(self.on_refresh)

            time.sleep(TAIL_INTERVAL)
