# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""LogSession: the attach point that wires core pieces and ingest together.

A minimal shell for now (no logic of its own).  The NiceGUI screens will hold
one LogSession and pass their callbacks in through ``ingest_callbacks``
(``on_source_added``, ``on_status``, ``on_error``, ``on_loaded``,
``on_refresh``, ``on_sources_cleared``, ``schedule``, ``live_tail``).

Creating a session creates the application folders (``ensure_dirs``) inside
``app_dir`` and opens the database there; nothing outside ``app_dir`` is
touched.
"""

from logview.core import paths
from logview.core.filter import FilterEngine
from logview.core.parsers import ParserRegistry
from logview.core.storage import Database
from logview.services.ingest import Ingest


class LogSession:
    def __init__(self, app_dir=None, **ingest_callbacks):
        self.app_dir = paths.ensure_dirs(app_dir)
        self.db = Database(paths.db_file(self.app_dir))
        self.parsers = ParserRegistry(paths.parser_dir(self.app_dir))
        self.filters = FilterEngine()
        self.highlight_rules = []
        self.ingest = Ingest(
            self.db,
            self.parsers,
            **ingest_callbacks,
        )

    def close(self):
        """Stop background jobs and close the database."""
        self.ingest.cancel()
        self.db.close()
