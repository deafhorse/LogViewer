# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""LogSession: folders, the persistent Log Store, and the resumed Workspace."""

from pathlib import Path

from logview.core.filter import fts as fts_mod
from logview.services.saved_filters import SavedFilterStore
from logview.services.session import LogSession
from logview.services.workspace import STATUS_CHANGED, STATUS_MISSING, WorkspaceState

A_ROWS = [
    "2026-12-02 10:00:00.000 INFO alpha one",
    "2026-12-02 10:00:01.000 ERROR alpha oldneedle",
    "2026-12-02 10:00:02.000 WARNING alpha two",
]
B_ROWS = [
    "2026-12-02 10:00:03.000 INFO bravo one",
    "2026-12-02 10:00:04.000 ERROR bravo needle",
]


def _write(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _open(session, paths):
    session.ingest.add([str(path) for path in paths], "Auto Detect")
    assert session.ingest.wait_idle(10)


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


def test_check_workspace_sources_and_reload_only_the_changed_file(tmp_path):
    app_dir = tmp_path / "app"
    first_file = tmp_path / "a.log"
    second_file = tmp_path / "b.log"
    _write(first_file, A_ROWS)
    _write(second_file, B_ROWS)

    session = LogSession.for_app(app_dir)

    try:
        _open(session, [first_file, second_file])
        assert session.count("").total == 5
        session.db.fts_build_all()
        second_ids = {
            row["id"] for row in session.search("").rows
            if row["source"] == str(second_file)
        }
        assert [item.status for item in session.check_workspace_sources()] == [
            "unchanged",
            "unchanged",
        ]

        # the file is rotated: the same name, other content and another size
        _write(
            first_file,
            [
                "2026-12-02 10:00:00.000 INFO rotated alpha",
                "2026-12-02 10:00:01.000 ERROR rotated needle",
            ],
        )

        statuses = session.check_workspace_sources()

        assert [(item.path, item.status) for item in statuses] == [
            (str(first_file), STATUS_CHANGED),
            (str(second_file), "unchanged"),
        ]

        reloaded = session.reload_sources([str(first_file)])

        assert reloaded == [str(first_file)]
        # only the rotated file's rows were replaced, the other file is intact
        assert session.count("").total == 4
        assert session.count("oldneedle").total == 0
        assert session.search("oldneedle").rows == []
        assert session.count("rotated").total == 2
        assert session.count("bravo").total == 2
        assert {
            row["id"] for row in session.search("").rows
            if row["source"] == str(second_file)
        } == second_ids

        # the snapshot follows the file and is written to workspace.json
        entry = next(
            item for item in session.workspace_sources()
            if item.path == str(first_file)
        )
        assert entry.size == first_file.stat().st_size
        assert entry.mtime_ns == first_file.stat().st_mtime_ns
        saved = session.workspace.load()
        saved_entry = next(
            item for item in saved.sources if item.path == str(first_file)
        )
        assert saved_entry.size == first_file.stat().st_size
        assert saved_entry.mtime_ns == first_file.stat().st_mtime_ns
        # the next check has nothing left to report
        assert [item.status for item in session.check_workspace_sources()] == [
            "unchanged",
            "unchanged",
        ]

        # exact search and the full-text index agree: no stale posting stays
        session.db.fts_build_all()

        if session.db.fts_capable:
            assert session.db.fts_hint() is not None
            _, stale = session.db.read_query(
                "SELECT COUNT(*) FROM logs_fts WHERE logs_fts MATCH ?",
                (fts_mod.match_query("oldneedle"),),
            )
            _, fresh = session.db.read_query(
                "SELECT COUNT(*) FROM logs_fts WHERE logs_fts MATCH ?",
                (fts_mod.match_query("rotated"),),
            )
            assert stale[0][0] == 0
            assert fresh[0][0] == 2
    finally:
        session.close()


def test_remove_missing_source_removes_only_its_rows_and_entry(tmp_path):
    app_dir = tmp_path / "app"
    kept_file = tmp_path / "a.log"
    gone_file = tmp_path / "b.log"
    _write(kept_file, A_ROWS)
    _write(gone_file, B_ROWS)

    session = LogSession.for_app(app_dir)

    try:
        _open(session, [kept_file, gone_file])
        session.db.fts_build_all()
        kept_ids = {
            row["id"] for row in session.search("").rows
            if row["source"] == str(kept_file)
        }

        gone_file.unlink()
        statuses = session.check_workspace_sources()

        assert [(item.path, item.status) for item in statuses] == [
            (str(kept_file), "unchanged"),
            (str(gone_file), STATUS_MISSING),
        ]
        assert session.remove_source(str(gone_file)) is True
        # the deleted file's rows are gone, the other file's rows are intact
        assert session.count("").total == 3
        assert session.count("bravo").total == 0
        assert session.search("bravo").rows == []
        assert {
            row["id"] for row in session.search("").rows
            if row["source"] == str(kept_file)
        } == kept_ids
        # the loader forgot it completely
        assert str(gone_file) not in session.ingest.sources
        assert str(gone_file) not in session.ingest.parsers
        assert str(gone_file) not in session.ingest._seen
        # and so did the Workspace file
        assert [item.path for item in session.workspace_sources()] == [str(kept_file)]
        assert [item.path for item in session.workspace.load().sources] == [
            str(kept_file)
        ]
        # removing it a second time changes nothing
        assert session.remove_source(str(gone_file)) is False
        assert session.count("").total == 3

        if session.db.fts_capable:
            _, stale = session.db.read_query(
                "SELECT COUNT(*) FROM logs_fts WHERE logs_fts MATCH ?",
                (fts_mod.match_query("bravo"),),
            )
            assert stale[0][0] == 0
    finally:
        session.close()


def test_check_workspace_sources_is_empty_without_a_workspace(tmp_path):
    session = LogSession(tmp_path / "plain")

    try:
        assert session.check_workspace_sources() == []
        assert session.reload_sources([str(tmp_path / "nothing.log")]) == []
        assert session.remove_source(str(tmp_path / "nothing.log")) is False
    finally:
        session.close()
