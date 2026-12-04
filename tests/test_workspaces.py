# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""S2: data-dir override, file colours, named Workspaces and Log Store switch."""

import json
import sqlite3
import sys
from pathlib import Path

import pytest

from logview.core import colors, paths
from logview.services.session import LogSession
from logview.services.workspace import (
    MAX_COLUMNS,
    MAX_LENSES,
    SCHEMA_VERSION,
    WorkspaceSource,
    WorkspaceState,
    WorkspaceStore,
    workspace_file,
)
from logview.services.workspaces import (
    NamedWorkspaceStore,
    format_bytes,
)


# ---- the data folder override ----------------------------------------------


def test_data_dir_env_overrides_the_default_folder(tmp_path, monkeypatch):
    data_dir = tmp_path / "portable data"
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(data_dir))

    assert paths.default_app_dir() == data_dir
    assert paths.workspaces_dir() == data_dir / "workspaces"
    assert paths.workspaces_dir(tmp_path / "other") == (
        tmp_path / "other" / "workspaces"
    )


def test_blank_data_dir_env_keeps_the_normal_folder(monkeypatch):
    monkeypatch.setenv(paths.DATA_DIR_ENV, "   ")

    assert paths.default_app_dir() == Path.home() / ".local" / "share" / "logp"


def test_missing_data_dir_env_keeps_the_normal_folder(monkeypatch):
    monkeypatch.delenv(paths.DATA_DIR_ENV, raising=False)

    assert paths.default_app_dir() == Path.home() / ".local" / "share" / "logp"


def test_for_app_respects_the_data_dir_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "env data"
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(data_dir))
    session = LogSession.for_app()

    try:
        assert session.app_dir == data_dir
        assert session.db_path == data_dir / "logview.db"
        assert data_dir.is_dir()
    finally:
        session.close()


# ---- deterministic per-file colours ----------------------------------------


def test_file_color_palette_is_valid_and_unique():
    assert len(colors.FILE_COLOR_PALETTE) == 10
    assert len(set(colors.FILE_COLOR_PALETTE)) == 10

    for color in colors.FILE_COLOR_PALETTE:
        assert colors.is_valid_hex_color(color)


def test_is_valid_hex_color_is_strict():
    for good in ("#2563eb", "#ABCDEF", "#000000"):
        assert colors.is_valid_hex_color(good)

    for bad in ("2563eb", "#fff", "#1234567", "#12345g", None, 123, ""):
        assert not colors.is_valid_hex_color(bad)


def test_file_color_is_stable_for_the_same_path():
    first = colors.file_color("C:/logs/sip.log")
    second = colors.file_color("C:/logs/sip.log")

    assert first == second
    assert first in colors.FILE_COLOR_PALETTE


def test_file_color_normalizes_the_path_on_windows():
    if sys.platform != "win32":
        pytest.skip("path case folding is a Windows rule")

    assert colors.file_color("C:/Logs/A.LOG") == colors.file_color("c:/logs/a.log")


def test_a_valid_override_wins_and_an_invalid_one_is_ignored():
    overrides = {
        "C:/logs/a.log": "#7C3AED",
        "C:/logs/b.log": "#12345z",
    }

    assert colors.file_color("C:/logs/a.log", overrides) == "#7C3AED"
    assert colors.file_color("C:/logs/b.log", overrides) in colors.FILE_COLOR_PALETTE
    assert colors.file_color("C:/logs/a.log", {"C:/LOGS/A.LOG": "#059669"}) in (
        "#059669",
        colors.file_color("C:/logs/a.log"),
    )


def test_override_lookup_uses_the_normalized_spelling():
    if sys.platform != "win32":
        pytest.skip("path case folding is a Windows rule")

    overrides = {"C:/LOGS/A.LOG": "#db2777"}

    assert colors.file_color("c:/logs/a.log", overrides) == "#db2777"


def test_next_file_color_cycles_and_wraps():
    for index, color in enumerate(colors.FILE_COLOR_PALETTE):
        assert colors.next_file_color(color) == colors.FILE_COLOR_PALETTE[
            (index + 1) % len(colors.FILE_COLOR_PALETTE)
        ]

    assert colors.next_file_color("not a colour") == colors.FILE_COLOR_PALETTE[0]
    assert colors.next_file_color(colors.FILE_COLOR_PALETTE[-1]) == (
        colors.FILE_COLOR_PALETTE[0]
    )


# ---- WorkspaceState: optional S2 fields on a v1 file -----------------------


def test_a_v1_workspace_without_s2_fields_loads_with_defaults(tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    workspace_file(app).write_text(
        json.dumps(
            {
                "version": SCHEMA_VERSION,
                "sources": [{"path": "C:/logs/a.log", "parser": "Auto Detect"}],
                "filter_text": "level=ERROR",
                "future_feature": {"keep": True},
            }
        ),
        encoding="utf-8",
    )

    state = WorkspaceStore(app).load()

    assert state.filter_text == "level=ERROR"
    assert state.name == ""
    assert state.workspace_id == ""
    assert state.lenses == []
    assert state.file_colors == {}
    assert state.column_state == []


def test_s2_fields_round_trip_through_workspace_json(tmp_path):
    app = tmp_path / "app"
    state = WorkspaceState(
        name="SIP trace",
        workspace_id="sip-trace-1234",
        sources=[WorkspaceSource("C:/logs/a.log", "Auto Detect", 10, 20)],
        filter_text="level=ERROR",
        lenses=[
            {"id": "lens-1", "name": "Errors", "filter_text": 'level="ERROR"'},
            {"id": "lens-2", "name": "SIP", "filter_text": "source=*sip*"},
        ],
        file_colors={"C:/logs/a.log": "#2563EB", "C:/logs/b.log": "nope"},
        column_state=[
            {"colId": "message", "width": 600, "hide": False, "pinned": "left"}
        ],
    )
    store = WorkspaceStore(app)

    saved = store.save(state)

    assert saved.notice == ""
    assert saved.name == "SIP trace"
    assert saved.workspace_id == "sip-trace-1234"
    assert saved.lenses == state.lenses
    assert saved.file_colors == {"C:/logs/a.log": "#2563eb"}
    assert saved.column_state == state.column_state

    raw = json.loads(workspace_file(app).read_text(encoding="utf-8"))

    assert raw["version"] == SCHEMA_VERSION
    assert raw["name"] == "SIP trace"
    assert raw["workspace_id"] == "sip-trace-1234"
    assert raw["lenses"] == state.lenses
    assert raw["file_colors"] == {"C:/logs/a.log": "#2563eb"}
    assert raw["column_state"] == state.column_state

    assert store.load() == saved


def test_lenses_file_colors_and_column_state_are_validated_and_capped(tmp_path):
    app = tmp_path / "app"
    store = WorkspaceStore(app)
    lenses = [
        {
            "id": f"lens-{index}",
            "name": f"Lens {index}",
            "filter_text": f"message={index}",
        }
        for index in range(MAX_LENSES + 4)
    ]
    lenses.insert(
        1,
        {"id": "bad id!", "name": "", "filter_text": "level=ERROR"},
    )
    lenses.append({"id": "empty", "name": "Empty", "filter_text": "   "})
    colors_map = {
        f"C:/logs/{index}.log": "#2563eb" if index % 2 else "not-a-colour"
        for index in range(20)
    }
    columns = [
        {"colId": "message", "width": 999999, "hide": "yes", "pinned": "top"}
    ] + [
        {"colId": f"col-{index}", "width": 100, "hide": False, "pinned": ""}
        for index in range(MAX_COLUMNS + 10)
    ]

    saved = store.save(
        WorkspaceState(
            lenses=lenses,
            file_colors=colors_map,
            column_state=columns,
        )
    )

    assert len(saved.lenses) == MAX_LENSES
    assert all(set(lens) == {"id", "name", "filter_text"} for lens in saved.lenses)
    assert all(lens["filter_text"].strip() for lens in saved.lenses)
    assert saved.file_colors == {
        f"C:/logs/{index}.log": "#2563eb" for index in range(1, 20, 2)
    }
    assert len(saved.column_state) == MAX_COLUMNS
    assert all(
        set(column) == {"colId", "width", "hide", "pinned"}
        for column in saved.column_state
    )
    message = next(
        column for column in saved.column_state if column["colId"] == "message"
    )
    assert message == {
        "colId": "message",
        "width": 2000,
        "hide": False,
        "pinned": "",
    }


# ---- the named Workspaces store -------------------------------------------


def _insert_rows(session, source, count=5):
    session.db.insert(
        [
            (f"2026-12-02 10:00:{index:02d}.000", "INFO", source, f"row {index}")
            for index in range(count)
        ]
    )


def test_named_store_saves_lists_loads_renames_and_deletes(tmp_path):
    app = tmp_path / "app"
    session = LogSession(app, db_name="logview.db")
    store = NamedWorkspaceStore(app)
    _insert_rows(session, "C:/logs/a.log")
    state = WorkspaceState(
        sources=[WorkspaceSource("C:/logs/a.log", "Auto Detect", 100, 200)],
        filter_text="level=INFO",
        lenses=[{"id": "lens-1", "name": "Info", "filter_text": "level=INFO"}],
        file_colors={"C:/logs/a.log": "#059669"},
    )

    try:
        summary = store.save_workspace("My Investigation", state, session.db.db)
    finally:
        session.close()

    assert summary is not None
    assert summary.name == "My Investigation"
    assert summary.source_count == 1
    assert summary.id
    assert summary.db_bytes > 0
    assert (app / "workspaces" / f"{summary.id}.json").is_file()
    assert (app / "workspaces" / f"{summary.id}.db").is_file()

    listed = store.list_workspaces()

    assert [item.id for item in listed] == [summary.id]
    assert listed[0].db_bytes > 0

    loaded = store.load_workspace(summary.id)

    assert loaded is not None
    loaded_state, db_path = loaded
    assert loaded_state.name == "My Investigation"
    assert loaded_state.workspace_id == summary.id
    assert loaded_state.filter_text == "level=INFO"
    assert loaded_state.lenses == state.lenses
    assert loaded_state.file_colors == state.file_colors

    connection = sqlite3.connect(str(db_path))

    try:
        assert connection.execute("SELECT COUNT(*) FROM logs").fetchone()[0] == 5
    finally:
        connection.close()

    renamed = store.rename_workspace(summary.id, "Renamed Investigation")

    assert renamed is not None and renamed.name == "Renamed Investigation"
    assert store.load_workspace(summary.id)[0].name == "Renamed Investigation"
    assert store.list_workspaces()[0].name == "Renamed Investigation"

    assert store.delete_workspace(summary.id) is True
    assert store.list_workspaces() == []
    assert store.load_workspace(summary.id) is None
    assert not (app / "workspaces" / f"{summary.id}.json").exists()
    assert not (app / "workspaces" / f"{summary.id}.db").exists()


def test_named_store_rejects_bad_names_and_unsafe_ids(tmp_path):
    app = tmp_path / "app"
    session = LogSession(app, db_name="logview.db")
    store = NamedWorkspaceStore(app)

    try:
        assert store.save_workspace("", WorkspaceState(), session.db.db) is None
        assert store.save_workspace("   ", WorkspaceState(), session.db.db) is None
        assert (
            store.save_workspace("x" * 81, WorkspaceState(), session.db.db) is None
        )
    finally:
        session.close()

    assert store.load_workspace("../escape") is None
    assert store.delete_workspace("../../escape") is False
    assert store.delete_workspace("no-such-workspace") is False


def test_named_store_backup_contains_rows_still_in_the_wal(tmp_path):
    app = tmp_path / "app"
    session = LogSession(app, db_name="logview.db", fast=True)
    store = NamedWorkspaceStore(app)
    _insert_rows(session, "C:/logs/a.log", count=17)

    try:
        assert (app / "logview.db-wal").exists()
        summary = store.save_workspace("Wal copy", WorkspaceState(), session.db.db)
    finally:
        session.close()

    assert summary is not None
    _, db_path = store.load_workspace(summary.id)

    with sqlite3.connect(str(db_path)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM logs").fetchone()[0] == 17


def test_a_damaged_index_is_copied_aside_and_never_blocks_saving(tmp_path):
    app = tmp_path / "app"
    index = app / "workspaces" / "index.json"
    index.parent.mkdir(parents=True)
    index.write_text("{not json", encoding="utf-8")
    session = LogSession(app, db_name="logview.db")
    store = NamedWorkspaceStore(app)

    try:
        assert store.list_workspaces() == []
        summary = store.save_workspace("Fresh", WorkspaceState(), session.db.db)
    finally:
        session.close()

    assert summary is not None
    backups = list(index.parent.glob("index.json.damaged-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{not json"
    assert store.list_workspaces()[0].name == "Fresh"


def test_format_bytes_is_human_readable():
    assert format_bytes(0) == "0 B"
    assert format_bytes(1024) == "1.0 KB"
    assert format_bytes(int(1.2 * 1024 * 1024)) == "1.2 MB"
    assert format_bytes("bad") == "0 B"


# ---- LogSession: backup and switch the active Log Store --------------------


def test_switch_log_store_restores_rows_and_sources(tmp_path):
    app = tmp_path / "app"
    session = LogSession.for_app(app)
    store = NamedWorkspaceStore(app)
    _insert_rows(session, "C:/logs/saved.log", count=3)

    try:
        state = WorkspaceState(
            sources=[WorkspaceSource("C:/logs/saved.log", "Auto Detect", 10, 20)],
            filter_text="level=INFO",
        )
        summary = store.save_workspace("Saved rows", state, session.db.db)
        assert summary is not None

        # The active store changes after the snapshot: it must not leak in.
        _insert_rows(session, "C:/logs/active.log", count=4)

        loaded = store.load_workspace(summary.id)
        assert loaded is not None
        named_state, db_path = loaded

        assert session.switch_log_store(db_path, named_state) is True
        assert session.db_path == db_path
        assert session.ingest.db is session.db
        assert [entry.path for entry in session.workspace_sources()] == [
            "C:/logs/saved.log"
        ]

        result = session.search("", 0, 50, "desc", 0)

        assert result.ok
        assert len(result.rows) == 3
        assert {row["source"] for row in result.rows} == {"C:/logs/saved.log"}

        backup = tmp_path / "nested" / "copy.db"
        session.backup_log_store(backup)

        with sqlite3.connect(str(backup)) as connection:
            assert connection.execute("SELECT COUNT(*) FROM logs").fetchone()[0] == 3

        # The active workspace.json now points at the named store, so a
        # restart resumes the same rows.
        saved_workspace = WorkspaceStore(app).load()

        assert saved_workspace.workspace_id == summary.id
        assert saved_workspace.name == "Saved rows"
    finally:
        session.close()

    restarted = LogSession.for_app(app)

    try:
        assert restarted.db_path == app / "workspaces" / f"{summary.id}.db"
        result = restarted.search("", 0, 50, "desc", 0)
        assert len(result.rows) == 3
    finally:
        restarted.close()


def test_switch_log_store_to_a_missing_file_returns_false(tmp_path):
    app = tmp_path / "app"
    session = LogSession(app, db_name="logview.db")

    try:
        assert session.switch_log_store(tmp_path / "missing" / "nowhere.db") is False
    finally:
        session.close()
