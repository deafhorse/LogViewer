# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""LogSession: folders, the persistent Log Store, and the resumed Workspace."""

from pathlib import Path

from logview.services.saved_filters import SavedFilterStore
from logview.services.session import LogSession
from logview.services.workspace import WorkspaceState


def _snapshot(folder):
    return sorted(p.relative_to(folder).as_posix() for p in Path(folder).rglob("*"))


def test_session_creates_its_folders_only_in_app_dir_and_closes(tmp_path, test_home):
    before = _snapshot(test_home)
    app_dir = tmp_path / "appdata"

    session = LogSession(app_dir)

    assert session.app_dir == app_dir
    assert (app_dir / "parsers").is_dir()
    assert (app_dir / "logp.db").is_file()
    assert session.highlight_rules == []
    assert session.ingest.sources == []
    assert session.workspace is None  # the plain session has no Workspace yet
    assert "Auto Detect" in session.parsers.names()
    assert session.db.query("SELECT COUNT(*) FROM logs")[1][0][0] == 0

    session.close()

    assert session.ingest.cancel_event.is_set()
    assert _snapshot(test_home) == before  # nothing created in the (temp) home folder
    assert _snapshot(tmp_path) == ["appdata", "appdata/logp.db", "appdata/parsers"]


def test_for_app_reopens_the_log_store_and_restores_the_workspace(tmp_path):
    app_dir = tmp_path / "app"
    log = tmp_path / "investigate.log"
    log.write_bytes(
        b"2026-12-02 10:00:00 INFO alpha\n"
        b"2026-12-02 10:00:01 ERROR needle one\n"
        b"2026-12-02 10:00:02 WARNING beta\n"
        b"2026-12-02 10:00:03 ERROR needle two\n"
    )

    # The old Tk app's database in the same folder must never be touched.
    legacy = LogSession(app_dir)
    legacy.db.insert(
        [("2026-12-02 09:00:00.000", "INFO", "/logs/old.log", "legacy row")]
    )
    legacy.close()
    logp_bytes = (app_dir / "logp.db").read_bytes()

    first = LogSession.for_app(app_dir)
    first.ingest.add([str(log)], "Auto Detect")
    assert first.ingest.wait_idle(10)
    assert first.count("").total == 4
    assert [entry.path for entry in first.workspace_state.sources] == [str(log)]
    assert first.workspace_state.sources[0].size == log.stat().st_size
    assert first.workspace_state.sources[0].mtime_ns == log.stat().st_mtime_ns
    first.save_workspace()
    first.close()

    # The Global Library is separate and must survive the Workspace.
    filters = SavedFilterStore(app_dir)
    filters.save("Errors", "level=ERROR")
    filters_bytes = (app_dir / "filters.json").read_bytes()

    second = LogSession.for_app(app_dir)

    try:
        # The rows are there at once: no re-parse was needed.
        assert second.count("").total == 4
        assert second.ingest.sources == [str(log)]
        assert second.ingest.is_open(str(log))

        result = second.search("needle")
        assert result.ok
        messages = sorted(row["message"] for row in result.rows)
        assert len(messages) == 2 and all("needle" in text for text in messages)
        assert second.count("needle").total == 2
        assert second.db.fts_hint() is None  # no stale index from the last run

        facets = second.facets()
        assert facets.ok
        assert dict(facets.levels) == {"ERROR": 2, "INFO": 1, "WARNING": 1}
        assert facets.files == [(str(log), 4)]

        restored = second.workspace.load()
        assert [entry.path for entry in restored.sources] == [str(log)]
        assert restored.sources[0].size == log.stat().st_size
        assert restored.sources[0].mtime_ns == log.stat().st_mtime_ns

        # Opening the already loaded file again must not add its rows twice.
        second.ingest.add([str(log)], "Auto Detect")
        assert second.ingest.wait_idle(5)
        assert second.count("").total == 4
        assert second.ingest.sources == [str(log)]

        # Clear / New Workspace empties both, and only both.
        cleared = second.clear()
        assert cleared.sources == []
        assert second.count("").total == 0
        assert second.search("").rows == []
        assert second.ingest.sources == []
        assert second.workspace.load() == WorkspaceState()

        # a slow background save from before Clear must not refill it
        second.save_workspace(restored, stamp=1)
        assert second.workspace.load() == WorkspaceState()

        assert (app_dir / "filters.json").read_bytes() == filters_bytes
        assert (app_dir / "logp.db").read_bytes() == logp_bytes
    finally:
        second.close()
