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

import io
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from itertools import islice
from time import monotonic as _monotonic

from logview.core.parsers import timestamps
from logview.core.parsers.base import plain_text_row
from logview.core.paths import COMPRESSED
from logview.core.readers import SourceReader, plain_file_encoding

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

TAIL_READ_BYTES = 16 * 1024 * 1024
"""One tail pass reads at most this much of a file at a time."""

DEFAULT_PARSER = "Auto Detect"


def mtime_reference(path):
    """The file's modification time as a local datetime (None if it cannot
    be read): the "now" for dates without a year."""
    try:
        return datetime.fromtimestamp(os.path.getmtime(path))
    except (OSError, ValueError, OverflowError):
        return None


file_reference_time = mtime_reference
"""``(path) -> datetime or None``: the "now" used to read year-less dates in
that file.  A module variable so tests can replace it."""


def _lines(count):
    return "1 line" if count == 1 else f"{count:,} lines"


def bad_lines_text(source, bad=0, repaired=0):
    """The one-per-file notice: ``bad`` lines the parser could not read (kept
    as plain text), ``repaired`` rows whose characters or values the database
    could not take (stored with replacements)."""
    name = os.path.basename(str(source)) or str(source)
    parts = []

    if bad:
        verb = "was" if bad == 1 else "were"
        parts.append(
            f"{_lines(bad)} could not be read and {verb} kept as plain text"
        )

    if repaired:
        verb = "was" if repaired == 1 else "were"
        parts.append(
            f"{_lines(repaired)} could not be read fully and {verb} "
            "stored with replacements"
        )

    return f"{name}: " + "; ".join(parts) + "."


def _source_key(path):
    """What makes two spellings of a path the same file: case (on Windows),
    slashes, relative or absolute."""
    return os.path.normcase(os.path.abspath(str(path)))


def _well_formed(row):
    try:
        return len(row) == 4
    except TypeError:
        return False


def _parse_each(parser, lines, source, on_bad_line):
    """Rows for parsers that only have ``parse``: a line that makes the
    parser raise, or a row that is not 4 values, becomes a plain INFO row
    instead of ending the file."""
    parse = parser.parse

    for line in lines:
        try:
            row = parse(line, source)
        except Exception:
            row = plain_text_row(line, source)
            on_bad_line()
        else:
            if row and not _well_formed(row):
                row = plain_text_row(line, source)
                on_bad_line()

        if row:
            yield row


class _ReaderFailed(Exception):
    """The file could not be read (not a parser problem); wraps the cause."""


def _parse_lines_guarded(parser, lines, source, on_bad_line):
    """Rows from a plugin's ``parse_lines`` that may raise on one line.  The
    line that was being read when it raised becomes a plain INFO row and the
    rest of the file goes through ``parser.parse`` line by line.  A failure of
    the file reader itself still ends the load (with its own error)."""
    iterator = iter(lines)
    last = [None]

    def tracked():
        while True:
            try:
                line = next(iterator)
            except StopIteration:
                return
            except Exception as exc:
                raise _ReaderFailed() from exc

            last[0] = line
            yield line

    try:
        for row in parser.parse_lines(tracked(), source):
            if row and not _well_formed(row):
                row = plain_text_row(str(last[0] or row), source)
                on_bad_line()

            if row:
                yield row

        return
    except _ReaderFailed as failed:
        raise failed.__cause__
    except Exception:
        row = plain_text_row(last[0], source) if last[0] else None
        on_bad_line()

        if row:
            yield row

    yield from _parse_each(parser, iterator, source, on_bad_line)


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
    on_notice        ``(text)`` - worker thread, at most once per file: some
                     of its lines could not be read and were kept as plain
                     text (``bad_lines_text``)

    Rules (3.5b):

    * One bad line never aborts a file: a line whose parser raises becomes an
      INFO row without time holding the raw text; a row SQLite cannot store
      is repaired by ``Database.insert`` (also counted as a bad line).
    * No duplicate rows (B1, B14): ``add`` loads only sources that are not
      in the list yet (two spellings of one path - case, slashes, relative -
      are the same source; the first spelling is kept for display); a listed
      source that was cut short or failed is reloaded by ``add``; ``load`` of
      a listed source (a reload) first deletes that source's old rows, then
      reads it again.
    * Text encoding follows the BOM (UTF-8, UTF-16 LE/BE), otherwise UTF-8
      with replacement characters; the same for compressed files and tail.
    * Year-less dates (syslog, Asterisk) use the file's modification time as
      "now".
    * A plain load stores a last line without a newline as a row (like
      logp.py) and saves as tail position the number of bytes it actually
      read (not the file size afterwards: nothing is skipped), so a line that
      is still being written when the file is loaded is not completed by
      tail later (its rest arrives as a separate row).  Tail itself never
      reads past the last newline: an unfinished last line waits in the file
      until its newline is there.
    * Tail only reads files that have a saved position.  A file that was cut
      short (Cancel) or failed has none (it would be read from 0 and
      duplicate its rows); ``add`` of it reloads it, and a finished reload
      makes it tail-able.  Files that are queued or being loaded are not
      tailed either; tail and the loader never work on a file at the same
      time (``_io_lock``).
    * A file that became smaller than its saved position (rotation) is read
      from 0.
    * Only one tail loop runs: ``tail()`` returns at once when one is running.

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
        on_notice=_noop,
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
        self.on_notice = on_notice
        self.cancel_event = threading.Event()
        self.sources = []
        self.parsers = {}
        self.positions = {}

        self._cut = set()  # cut short or failed: ``add`` reloads them
        self._seen = set()  # sources a load was started for (rows may exist)
        self._io_lock = threading.Lock()  # tail pass / loader start per file
        self._pending = {}  # source -> times queued or loading
        self._tail_running = threading.Lock()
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

    def is_open(self, path):
        """True if ``path`` (any spelling of it) is in the source list and
        loaded completely; a cut-short or failed file is not "open": ``add``
        reads it again."""
        key = _source_key(path)

        with self._state:
            for source in self.sources:
                if _source_key(source) == key:
                    return source not in self._cut

        return False

    def add(self, sources, parser_name):
        added = []
        reload = []

        with self._state:  # shared with ``_drop_unstarted``
            listed = {_source_key(source): source for source in self.sources}

            for source in sources:
                key = _source_key(source)
                existing = listed.get(key)

                if existing is None:
                    self.sources.append(source)
                    self.parsers[source] = parser_name
                    listed[key] = source
                    added.append(source)
                elif existing in self._cut and existing not in reload:
                    self.parsers[existing] = parser_name
                    reload.append(existing)

            # marked before anything else can run: tail leaves them alone
            for source in added + reload:
                self._pending[source] = self._pending.get(source, 0) + 1

        for source in added:
            self.on_source_added(source, parser_name)

        # B1/B14: a source that is already listed has its rows already
        if added or reload:
            self._enqueue(added + reload, marked=True)
        elif sources:
            self.on_status("These files are already open - nothing was loaded again.")

    def remove_all(self):
        self.sources.clear()
        self.parsers.clear()
        self.positions.clear()
        self._cut.clear()

        self.on_sources_cleared()

    def load(self, sources):
        """Read listed sources (again): a reload replaces their old rows."""
        with self._state:
            listed = {_source_key(source): source for source in self.sources}

        self._enqueue([listed.get(_source_key(s), s) for s in sources])

    def _enqueue(self, sources, marked=False):
        sources = list(sources)

        self.on_status(
            f"Loading {len(sources)} source(s)..."
        )

        with self._state:
            self._jobs.append(sources)
            self._files_total += len(sources)
            self._busy = True

            if not marked:
                for source in sources:
                    self._pending[source] = self._pending.get(source, 0) + 1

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
        self._pending.clear()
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
            written = [0, 0, 0]  # rows written, lines kept as plain text, rows repaired

            try:
                try:
                    cut = self._load_file(source, written)
                finally:
                    self._file_finished(source, written[1], written[2])

                total += written[0]

                if cut:
                    cancelled = True
                    cut_source = source
                    cut_rows = written[0]
                    self._cut.add(source)
                    # no row of it written: it is as good as never opened, so it
                    # leaves the list and can be opened again
                    not_started = self._drop_unstarted(
                        sources[index + 1:],
                        forget=[] if cut_rows else [source],
                    )

                    break

                self._cut.discard(source)
                self.save_position(source)

                with self._state:
                    self._files_done += 1

            except Exception as exc:
                total += written[0]
                self._cut.add(source)  # no position: tail must not re-read it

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

    def _file_finished(self, source, bad_lines, repaired=0):
        """A file is done (or stopped, or failed): it can be tailed again
        (unless it is cut), and its one notice about unreadable lines goes
        out."""
        with self._state:
            left = self._pending.get(source, 0) - 1

            if left > 0:
                self._pending[source] = left
            else:
                self._pending.pop(source, None)

        if bad_lines or repaired:
            try:
                self.on_notice(bad_lines_text(source, bad_lines, repaired))
            except Exception:
                pass  # a broken callback must not stop the load

    def _drop_unstarted(self, rest, forget=()):
        """The load was stopped: files that never started, and the jobs queued
        behind this one, leave the source list (they have no rows, so
        opening them again later must not be refused).  Clears the cancel
        flag.  ``forget`` are finished files that leave the list too (they are
        not counted).  Returns how many files were dropped."""
        with self._state:
            for job in self._jobs:
                rest = [*rest, *job]
                self._files_total -= len(job)

            for source in rest:
                left = self._pending.get(source, 0) - 1

                if left > 0:
                    self._pending[source] = left
                else:
                    self._pending.pop(source, None)

                self._cut.discard(source)

            self._jobs.clear()
            self._load_cancel.clear()
            count = len(rest)
            rest = [*rest, *forget]

            for source in rest:
                self._cut.discard(source)

                if source in self.sources:
                    self.sources.remove(source)

                self.parsers.pop(source, None)
                self.positions.pop(source, None)

        return count

    def _notify_progress(self):
        now = _monotonic()

        if now - self._last_progress < PROGRESS_INTERVAL:
            return

        self._last_progress = now
        self.on_progress(self.progress())

    def _load_file(self, source, written):
        """Read, parse and store one file.  ``written[0]`` counts the rows
        written to the database, ``written[1]`` the lines that were kept as
        plain text (both also when an error follows).  Returns True when the
        load was stopped half way through the file."""
        parser = self.parser_registry.get(
            self.parsers.get(
                source,
                DEFAULT_PARSER,
            )
        )

        # B1/B14: reading a file again replaces its old rows.  Under the lock
        # that tail holds for a pass over this file, and the position goes
        # first, so tail cannot read the file from 0 in between.
        with self._io_lock:
            self.positions.pop(source, None)

            if source in self._seen:
                self.db.delete_source(source)

            self._seen.add(source)

        self.reader_end_forget(source)

        def bad_line():
            written[1] += 1

        with timestamps.reference_time(file_reference_time(source)):
            lines = self.reader.lines(source)

            if callable(getattr(parser, "parse_lines", None)):
                if getattr(parser, "handles_bad_lines", False):
                    rows = parser.parse_lines(
                        lines,
                        source,
                        on_bad_line=bad_line,
                    )
                else:
                    rows = _parse_lines_guarded(parser, lines, source, bad_line)
            else:
                rows = _parse_each(parser, lines, source, bad_line)

            return self._store(rows, written)

    def _store(self, rows, written):
        batch = []
        last_flush = _monotonic()
        rows = iter(rows)

        while True:
            if self._stopping():
                # rows not written yet are dropped: the database then holds
                # exactly the batches written before the stop
                return True

            chunk = []

            try:
                chunk.extend(islice(rows, CHUNK_SIZE))
            except Exception:
                # the file could not be read to its end (e.g. a damaged .gz):
                # what was read before the error is kept
                batch.extend([row for row in chunk if row])
                self._write(batch, written)
                raise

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

        repaired = self.db.insert(batch)
        written[0] += len(batch)

        if isinstance(repaired, int):  # rows SQLite could not take as they were
            written[2] += repaired

        with self._state:
            self._rows += len(batch)

    def reader_end_forget(self, source):
        ends = getattr(self.reader, "read_end", None)

        if isinstance(ends, dict):
            ends.pop(source, None)

    def save_position(self, source):
        """The tail position of a file that was loaded completely: the bytes
        the reader actually read (the file size if the reader does not say)."""
        if source.endswith(COMPRESSED):
            return

        ends = getattr(self.reader, "read_end", None)
        end = ends.pop(source, None) if isinstance(ends, dict) else None

        if end is None:
            try:
                end = os.path.getsize(source)
            except OSError:
                return

        self.positions[source] = end

    def tail(self):
        """Poll the plain files for new lines while ``live_tail()`` is true
        (blocking: the caller runs it in its own thread).  Only one loop runs
        at a time: a second call returns at once, and if the first loop was
        just about to stop it picks the work up again."""
        while True:
            if not self._tail_running.acquire(blocking=False):
                return  # the running loop sees live_tail() again by itself

            try:
                self._tail_loop()
            finally:
                self._tail_running.release()

            # tail was switched off and on again while the old loop was
            # leaving: that second call returned at once, so go on here
            if not (self.live_tail() and not self.cancel_event.is_set()):
                return

    def _tail_loop(self):
        while self.live_tail() and not self.cancel_event.is_set():
            added = 0

            for source in list(self.sources):
                if self.cancel_event.is_set():
                    break

                if source.endswith(COMPRESSED):
                    continue

                try:
                    added += self._tail_source(source)
                except Exception:
                    continue

            if added:
                self.schedule(self.on_refresh)

            time.sleep(TAIL_INTERVAL)

    def _tail_source(self, source):
        """Read what was appended to one plain file since the saved position
        and store it.  Only complete lines are taken; the position moves to
        just after the last newline, so an unfinished line is read again once
        its newline is there.  Returns the number of rows added.  Does
        nothing for a file that is queued or loading, or has no saved position
        (never loaded, cut short, failed)."""
        with self._io_lock:
            return self._tail_locked(source)

    def _tail_locked(self, source):
        with self._state:
            if source in self._pending:
                return 0

        if source not in self.positions:
            return 0

        size = os.path.getsize(source)
        position = self.positions[source]

        if size < position:
            position = 0  # the file became smaller: rotated, read from the start
            self.positions[source] = 0

        if size == position:
            return 0

        parser = self.parser_registry.get(
            self.parsers.get(
                source,
                DEFAULT_PARSER,
            )
        )

        codec, offset = plain_file_encoding(source)
        position = max(position, offset)
        step = 2 if codec.startswith("utf-16") else 1
        position -= (position - offset) % step  # UTF-16: whole characters
        newline = chr(10).encode(codec)
        added = 0
        bad = 0

        with open(source, "rb") as file, timestamps.reference_time(
            file_reference_time(source)
        ):
            while position < size:
                file.seek(position)
                data = file.read(min(size - position, TAIL_READ_BYTES))
                end = _last_newline_end(data, newline, step)

                if end == 0:
                    if len(data) < TAIL_READ_BYTES:
                        break  # an unfinished last line: wait for its newline

                    end = len(data) - len(data) % step  # one giant line: cut it

                text = data[:end].decode(codec, errors="replace")
                rows = []

                for line in io.StringIO(text, newline=None):
                    try:
                        row = parser.parse(line, source)
                    except Exception:
                        row = plain_text_row(line, source)
                        bad += 1

                    if row:
                        rows.append(row)

                repaired = self.db.insert(rows)
                added += len(rows)
                position += end
                self.positions[source] = position

                if isinstance(repaired, int):
                    bad += repaired

        if bad:
            # on its own (a status line): not a note of some later load
            try:
                self.on_status(bad_lines_text(source, bad))
            except Exception:
                pass

        return added


def _last_newline_end(data, newline, step):
    """Index just after the last newline of ``data`` (0 if there is none);
    in UTF-16 only a newline on a 2-byte boundary counts."""
    end = data.rfind(newline)

    while end != -1 and end % step:
        end = data.rfind(newline, 0, end)

    return 0 if end == -1 else end + len(newline)
