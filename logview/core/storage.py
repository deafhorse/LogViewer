# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""SQLite storage for parsed log rows (faithful copy of logp.py's Database).

Unlike logp.py there is no import-time default: the database path is a
required argument (see logview.core.paths.db_file).
"""

import sqlite3
import threading


class Database:
    def __init__(self, path):
        self.lock = threading.RLock()

        self.db = sqlite3.connect(
            path,
            check_same_thread=False,
        )

        self.db.row_factory = sqlite3.Row
        self.create_schema()

    def create_schema(self):
        with self.lock:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT,
                    level TEXT,
                    source TEXT,
                    message TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_logs_timestamp
                    ON logs(timestamp);

                CREATE INDEX IF NOT EXISTS idx_logs_level
                    ON logs(level);

                CREATE INDEX IF NOT EXISTS idx_logs_source
                    ON logs(source);
            """)

            self.db.commit()

    def insert(self, rows):
        if not rows:
            return

        with self.lock:
            self.db.executemany(
                """
                INSERT INTO logs
                    (timestamp, level, source, message)
                VALUES (?, ?, ?, ?)
                """,
                rows,
            )

            self.db.commit()

    def query(self, sql, params=()):
        with self.lock:
            cur = self.db.execute(sql, params)
            return cur.description, cur.fetchall()

    def clear(self):
        with self.lock:
            self.db.execute("DELETE FROM logs")
            self.db.commit()

    def close(self):
        with self.lock:
            self.db.close()
