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

from logview.core.paths import COMPRESSED
from logview.core.readers import SourceReader

BATCH_SIZE = 5000
"""Rows collected before they are written to the database during a load."""

TAIL_INTERVAL = 1
"""Seconds between two polling passes of the tail loop."""

DEFAULT_PARSER = "Auto Detect"


def _noop(*args, **kwargs):
    return None


def _call_directly(fn, *args):
    return fn(*args)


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

    Cancel slot: ``cancel_event`` (a ``threading.Event``) and ``cancel()``.
    The load loop checks it before every row and between sources, the tail
    loop before every source and at the top of each tick.  It is new in
    logview (logp.py cannot stop a job); while it is never set, behaviour is
    identical to logp.py.  It only becomes meaningful in Phase 3.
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
        self.cancel_event = threading.Event()
        self.sources = []
        self.parsers = {}
        self.positions = {}

    def cancel(self):
        """Ask running load / tail jobs to stop at their next check."""
        self.cancel_event.set()

    def add(self, sources, parser_name):
        for source in sources:
            if source in self.sources:
                continue

            self.sources.append(source)
            self.parsers[source] = parser_name

            self.on_source_added(source, parser_name)

        if sources:
            self.load(sources)

    def remove_all(self):
        self.sources.clear()
        self.parsers.clear()
        self.positions.clear()

        self.on_sources_cleared()

    def load(self, sources):
        def worker():
            total = 0

            for source in sources:
                if self.cancel_event.is_set():
                    break

                try:
                    parser = self.parser_registry.get(
                        self.parsers.get(
                            source,
                            DEFAULT_PARSER,
                        )
                    )

                    batch = []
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

                    for row in rows:
                        if self.cancel_event.is_set():
                            break

                        if not row:
                            continue

                        batch.append(row)

                        if len(batch) >= BATCH_SIZE:
                            self.db.insert(batch)
                            total += len(batch)
                            batch.clear()

                    self.db.insert(batch)
                    total += len(batch)

                    self.save_position(source)

                except Exception as exc:
                    self.on_error(
                        "Load Error",
                        f"{source}\n\n"
                        f"Parser: "
                        f"{self.parsers.get(source)}\n\n"
                        f"{exc}",
                    )

            self.schedule(self.on_loaded, total)

        self.on_status(
            f"Loading {len(sources)} source(s)..."
        )

        threading.Thread(
            target=worker,
            daemon=True,
        ).start()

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
