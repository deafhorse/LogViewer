# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The auto-saved Workspace file (``workspace.json``), without any UI."""

import json
import os
import threading
from pathlib import Path

from logview.services import workspace as workspace_mod
from logview.services.workspace import (
    SCHEMA_VERSION,
    STATUS_CHANGED,
    STATUS_MISSING,
    STATUS_UNCHANGED,
    SourceStatus,
    WorkspaceSource,
    WorkspaceState,
    WorkspaceStore,
    check_source_status,
    check_sources,
    snapshot_source,
    workspace_file,
)

SAMPLE = WorkspaceState(
    sources=[
        WorkspaceSource("C:\\logs\\a.log", "Auto Detect", 1234, 987654321),
        WorkspaceSource("/var/log/b.log", "Syslog", 99, None),
    ],
    filter_text='level=ERROR AND source=*asterisk*',
    from_time="2026-12-02 10:00",
    to_time="2026-12-02 11:00",
    level_chips={"mode": "only", "items": ["error", "info"]},
    file_chips={"mode": "hide", "items": ["d:/logs/b.log"]},
    extras=['message="*needle*"'],
    saved_active={"Errors": False, "Warn": True},
    saved_mode="any",
    context=5,
    order="asc",
)


def test_round_trip_save_load_and_clear(tmp_path):
    app = tmp_path / "app"
    source = app / "sample.log"
    app.mkdir()
    source.write_text("one\ntwo\n", encoding="utf-8")
    state = WorkspaceState(
        sources=[snapshot_source(source, "Auto Detect")],
        filter_text=SAMPLE.filter_text,
        from_time=SAMPLE.from_time,
        to_time=SAMPLE.to_time,
        level_chips=SAMPLE.level_chips,
        file_chips=SAMPLE.file_chips,
        extras=SAMPLE.extras,
        saved_active=SAMPLE.saved_active,
        saved_mode=SAMPLE.saved_mode,
        context=SAMPLE.context,
        order=SAMPLE.order,
    )
    store = WorkspaceStore(app)

    saved = store.save(state)
    assert saved.notice == ""
    assert store.load() == state
    assert store.load().sources[0].size == source.stat().st_size
    assert store.load().sources[0].mtime_ns == source.stat().st_mtime_ns

    raw = json.loads(workspace_file(app).read_text(encoding="utf-8"))

    assert raw["version"] == SCHEMA_VERSION
    assert raw["filter_text"] == SAMPLE.filter_text
    assert raw["saved_mode"] == "any"
    assert raw["context"] == 5
    assert raw["order"] == "asc"
    assert "notice" not in raw

    cleared = store.clear()

    assert cleared == WorkspaceState()
    assert store.load() == WorkspaceState()
    assert workspace_file(app).is_file()  # an empty workspace file is written


def test_check_source_status_classifies_unchanged_changed_and_missing(tmp_path):
    path = tmp_path / "asterisk.log"
    path.write_text("one\ntwo\n", encoding="utf-8")
    snapshot = snapshot_source(path, "Asterisk")

    unchanged = check_source_status(snapshot)

    assert isinstance(unchanged, SourceStatus)
    assert unchanged.source is snapshot
    assert unchanged.status == STATUS_UNCHANGED
    assert unchanged.unchanged and not unchanged.changed and not unchanged.missing

    # grew (a line was appended)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("three\n")

    assert check_source_status(snapshot).status == STATUS_CHANGED

    # shrank / rotated: the snapshot is from the bigger file
    snapshot = snapshot_source(path, "Asterisk")
    path.write_text("new\n", encoding="utf-8")

    changed = check_source_status(snapshot)

    assert changed.status == STATUS_CHANGED and changed.changed
    assert changed.path == str(path)

    # same size, only the modification time moved (a rewrite in place)
    snapshot = snapshot_source(path, "Asterisk")
    info = os.stat(path)
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
    assert check_source_status(snapshot).status == STATUS_CHANGED

    # deleted
    path.unlink()
    missing = check_source_status(snapshot)

    assert missing.status == STATUS_MISSING and missing.missing


def test_check_source_status_never_raises_for_odd_paths(tmp_path):
    present = tmp_path / "present.log"
    present.write_text("x\n", encoding="utf-8")

    # the snapshot had no numbers: the file exists, so nothing changed
    unknown = WorkspaceSource(str(present), "Auto Detect", None, None)
    assert check_source_status(unknown).status == STATUS_UNCHANGED

    # a file used as a folder (NotADirectoryError) cannot exist
    top = tmp_path / "top.log"
    top.write_text("x\n", encoding="utf-8")
    nested = WorkspaceSource(str(top / "inside.log"), "Auto Detect", 1, 1)
    assert check_source_status(nested).status == STATUS_MISSING

    # a path JSON can hold but the disk cannot: no exception may escape
    odd = WorkspaceSource(str(tmp_path / "a") + "\x00b.log", "Auto Detect", 1, 1)
    assert check_source_status(odd).status == STATUS_MISSING

    # unusable entries are skipped, the order of the rest is kept
    statuses = check_sources([unknown, "not a source", nested])

    assert [item.path for item in statuses] == [str(present), str(top / "inside.log")]
    assert [item.status for item in statuses] == [STATUS_UNCHANGED, STATUS_MISSING]


def test_snapshot_source_captures_size_and_mtime_and_survives_missing_files(tmp_path):
    path = tmp_path / "a.log"
    path.write_bytes(b"hello\n")

    entry = snapshot_source(path, "Syslog")

    assert entry == WorkspaceSource(
        str(path), "Syslog", path.stat().st_size, path.stat().st_mtime_ns
    )
    assert entry.size == 6
    assert entry.mtime_ns == os.stat(path).st_mtime_ns
    alias = WorkspaceStore(tmp_path).snapshot_source(path)  # the same helper

    assert alias.parser == "Auto Detect" and alias.size == 6

    missing = snapshot_source(tmp_path / "gone.log", "Auto Detect")

    assert missing.path.endswith("gone.log")
    assert missing.size is None and missing.mtime_ns is None


def test_save_is_atomic_and_a_write_error_keeps_the_old_file(tmp_path, monkeypatch):
    app = tmp_path / "app"
    store = WorkspaceStore(app)
    old = WorkspaceState(filter_text="level=INFO", order="desc")
    store.save(old)
    old_bytes = store.path.read_bytes()

    def failing_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(workspace_mod.os, "replace", failing_replace)
    failed = store.save(WorkspaceState(filter_text="level=ERROR", order="asc"))

    assert "could not be saved" in failed.notice
    assert store.path.read_bytes() == old_bytes
    assert not list(app.glob("workspace.json.*.tmp"))
    assert store.load().filter_text == "level=INFO"


def test_unknown_top_level_keys_are_preserved(tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    path = workspace_file(app)
    path.write_text(
        json.dumps(
            {
                "version": SCHEMA_VERSION,
                "filter_text": "",
                "sources": [],
                "future_feature": {"keep": [1, 2, 3]},
                "another": "value",
            }
        ),
        encoding="utf-8",
    )
    store = WorkspaceStore(app)

    assert store.load().filter_text == ""

    store.save(WorkspaceState(filter_text="level=ERROR"))

    raw = json.loads(path.read_text(encoding="utf-8"))

    assert raw["future_feature"] == {"keep": [1, 2, 3]}
    assert raw["another"] == "value"
    assert raw["filter_text"] == "level=ERROR"


def test_damaged_json_is_backed_up_and_gives_a_plain_notice(tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    path = workspace_file(app)
    path.write_text("{this is not json", encoding="utf-8")
    store = WorkspaceStore(app)

    loaded = store.load()

    assert loaded == WorkspaceState(notice=loaded.notice)
    assert "workspace could not be read" in loaded.notice
    assert "workspace.json is damaged" in loaded.notice
    assert "damaged-<time>" in loaded.notice
    assert path.read_text(encoding="utf-8") == "{this is not json"  # left alone

    saved = store.save(WorkspaceState(filter_text="level=ERROR"))

    assert saved.notice == ""
    backups = list(app.glob("workspace.json.damaged-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{this is not json"
    assert store.load().filter_text == "level=ERROR"


def test_a_newer_schema_is_not_overwritten(tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    path = workspace_file(app)
    payload = json.dumps(
        {"version": SCHEMA_VERSION + 1, "filter_text": "from the future"}
    )
    path.write_text(payload, encoding="utf-8")
    store = WorkspaceStore(app)

    loaded = store.load()

    assert "newer version" in loaded.notice
    saved = store.save(WorkspaceState(filter_text="level=ERROR"))

    assert "newer version" in saved.notice
    assert path.read_text(encoding="utf-8") == payload


def test_same_path_shares_one_lock_and_concurrent_saves_stay_valid(tmp_path):
    app = tmp_path / "app"
    first = WorkspaceStore(app)
    second = WorkspaceStore(app)

    assert first._lock is second._lock

    def save(number):
        WorkspaceStore(app).save(
            WorkspaceState(filter_text=f"level=ERROR AND message={number}")
        )

    threads = [threading.Thread(target=save, args=(n,)) for n in range(24)]

    for thread in threads:
        thread.start()

    for thread in threads:
        thread.join()

    loaded = first.load()

    assert loaded.notice == ""
    assert loaded.filter_text in {
        f"level=ERROR AND message={n}" for n in range(24)
    }
    assert not list(app.glob("workspace.json.*.tmp"))
    json.loads(first.path.read_text(encoding="utf-8"))  # still one valid document


def test_values_are_clamped_and_older_chip_shapes_are_understood(tmp_path):
    store = WorkspaceStore(tmp_path / "app")

    state = store.save(
        WorkspaceState(
            filter_text="x" * 10_000,
            from_time="y" * 10_000,
            level_chips={"hidden": ["DEBUG", "", 3, "DEBUG"]},
            file_chips={"only": ["a.log"]},
            extras=["ok", 4, "also ok"],
            saved_mode="sideways",
            context=7,
            order="newest",
        )
    )

    assert len(state.filter_text) == 4000
    assert len(state.from_time) == 200
    assert state.level_chips == {"mode": "hide", "items": ["DEBUG", ""]}
    assert state.file_chips == {"mode": "only", "items": ["a.log"]}
    assert state.extras == ["ok", "also ok"]
    assert state.saved_mode == "all"
    assert state.context == 0
    assert state.order == "desc"


def test_a_lone_surrogate_is_replaced_so_the_file_still_writes(tmp_path):
    store = WorkspaceStore(tmp_path / "app")

    state = store.save(
        WorkspaceState(
            filter_text="level=ERROR \ud800",
            extras=["message=\ud800"],
            level_chips={"mode": "hide", "items": ["\ud800"]},
        )
    )

    assert state.notice == ""
    assert state.filter_text == "level=ERROR \ufffd"
    assert state.extras == ["message=\ufffd"]
    assert state.level_chips == {"mode": "hide", "items": ["\ufffd"]}
    assert store.load() == state


def test_damaged_file_larger_than_the_limit_is_not_read(tmp_path, monkeypatch):
    app = tmp_path / "app"
    app.mkdir()
    path = workspace_file(app)
    path.write_text("x", encoding="utf-8")
    monkeypatch.setattr(workspace_mod, "MAX_FILE_BYTES", 0)

    loaded = WorkspaceStore(app).load()

    assert "damaged" in loaded.notice
    assert Path(app, "workspace.json").read_text(encoding="utf-8") == "x"
