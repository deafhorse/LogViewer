# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Storage of the Global Library settings (recent folders and preferences)."""

import codecs
import json
import sys
import threading
from pathlib import Path

import pytest

from logview.services import settings as settings_mod
from logview.services.settings import (
    DEFAULT_DENSITY,
    DENSITIES,
    DRAWER_MAX_HEIGHT,
    DRAWER_MIN_HEIGHT,
    DRAWER_TABS,
    MAX_FILE_BYTES,
    MAX_PATH,
    MAX_RECENT_FILES,
    MAX_RECENT_FOLDERS,
    SCHEMA_VERSION,
    SIDEBAR_MAX_WIDTH,
    SIDEBAR_MIN_WIDTH,
    THEMES,
    SettingsState,
    SettingsStore,
)


@pytest.fixture
def store(tmp_path):
    return SettingsStore(tmp_path / "app")


def test_file_lives_in_the_app_folder(tmp_path):
    store = SettingsStore(tmp_path)
    assert store.path == tmp_path / "settings.json"
    assert settings_mod.settings_file(tmp_path) == store.path


def test_missing_file_is_defaults_without_a_notice(store):
    state = store.load()
    assert state == SettingsState()
    assert (
        state.recent_folders,
        state.sidebar_visible,
        state.sort_order,
        state.last_dialog_dir,
        state.theme,
        state.sidebar_width,
        state.drawer_height,
        state.drawer_tab,
        state.recent_files,
        state.density,
        state.show_delta,
        state.notice,
    ) == ([], True, "desc", "", "system", 280, 260, "detail", [], "normal", False, "")
    assert not store.path.exists()  # reading never creates the file


def test_round_trip_all_fields(store):
    store.add_recent_folder("C:/logs/one")
    store.add_recent_folder("C:/logs/two")
    store.set_sidebar_visible(False)
    store.set_sort_order("asc")
    store.set_last_dialog_dir("C:/logs/two")
    store.set_theme("dark")
    store.set_sidebar_width(320)
    store.set_drawer_height(300)
    store.set_drawer_tab("sql")
    store.add_recent_file("C:/logs/two/a.log")
    store.set_density("preview")
    store.set_show_delta(True)

    state = SettingsStore(store.path.parent).load()  # a fresh object reads the disk
    assert state.recent_folders == ["C:/logs/two", "C:/logs/one"]
    assert state.sidebar_visible is False
    assert state.sort_order == "asc"
    assert state.last_dialog_dir == "C:/logs/two"
    assert state.theme == "dark"
    assert state.sidebar_width == 320
    assert state.drawer_height == 300
    assert state.drawer_tab == "sql"
    assert state.recent_files == ["C:/logs/two/a.log"]
    assert state.density == "preview"
    assert state.show_delta is True
    assert state.notice == ""

    data = json.loads(store.path.read_text(encoding="utf-8"))
    assert data["version"] == SCHEMA_VERSION
    assert set(data) == {
        "version",
        "recent_folders",
        "recent_files",
        "sidebar_visible",
        "sort_order",
        "last_dialog_dir",
        "theme",
        "sidebar_width",
        "drawer_height",
        "drawer_tab",
        "density",
        "show_delta",
    }
    assert "notice" not in data  # the notice is never stored


def test_recent_folders_are_newest_first_without_duplicates(store):
    for path in ["C:/logs/a", "C:/logs/b", "C:/logs/c", "C:/logs/a"]:
        store.add_recent_folder(path)

    assert store.load().recent_folders == ["C:/logs/a", "C:/logs/c", "C:/logs/b"]

    if sys.platform == "win32":  # folder names that differ only in case are one
        store.add_recent_folder("c:/logs/A")
        recent = store.load().recent_folders
        assert recent[0] == "c:/logs/A"
        assert len([p for p in recent if p.casefold() == "c:/logs/a"]) == 1


def test_recent_folders_stop_at_the_cap(store):
    for i in range(20):
        store.add_recent_folder(f"C:/logs/f{i}")

    recent = store.load().recent_folders
    assert len(recent) == MAX_RECENT_FOLDERS == 8
    assert recent[0] == "C:/logs/f19"
    assert recent[-1] == "C:/logs/f12"


def test_recent_files_are_newest_first_without_duplicates(store):
    for path in ["C:/logs/a.log", "C:/logs/b.log", "C:/logs/c.log", "C:/logs/a.log"]:
        store.add_recent_file(path)

    assert store.load().recent_files == [
        "C:/logs/a.log",
        "C:/logs/c.log",
        "C:/logs/b.log",
    ]

    if sys.platform == "win32":  # file names that differ only in case are one
        store.add_recent_file("c:/logs/A.LOG")
        recent = store.load().recent_files
        assert recent[0] == "c:/logs/A.LOG"
        assert len([p for p in recent if p.casefold() == "c:/logs/a.log"]) == 1


def test_recent_files_stop_at_the_cap(store):
    for i in range(20):
        store.add_recent_file(f"C:/logs/f{i}.log")

    recent = store.load().recent_files
    assert len(recent) == MAX_RECENT_FILES == 12
    assert recent[0] == "C:/logs/f19.log"
    assert recent[-1] == "C:/logs/f8.log"


@pytest.mark.parametrize("bad", ["", "   ", None, 7, "x\x00y", "p" * (MAX_PATH + 1)])
def test_unusable_file_paths_are_ignored(store, bad):
    assert store.add_recent_file(bad).recent_files == []
    assert not store.path.exists()


def test_theme_only_accepts_the_three_modes(store):
    assert store.set_theme("sepia").theme == "system"
    assert not store.path.exists()

    for mode in THEMES:
        assert store.set_theme(mode).theme == mode
        assert store.load().theme == mode

    assert store.set_theme(None).theme == "dark"
    assert store.set_theme("LIGHT").theme == "dark"


def test_sidebar_width_is_validated_and_clamped(store):
    assert store.set_sidebar_width(170).sidebar_width == SIDEBAR_MIN_WIDTH
    assert store.set_sidebar_width(999).sidebar_width == SIDEBAR_MAX_WIDTH
    assert store.set_sidebar_width(320).sidebar_width == 320
    assert store.load().sidebar_width == 320
    assert store.set_sidebar_width("wide").sidebar_width == 320
    assert store.set_sidebar_width(True).sidebar_width == 320
    assert store.set_sidebar_width(None).sidebar_width == 320


def test_drawer_height_is_validated_and_clamped(store):
    assert store.set_drawer_height(100).drawer_height == DRAWER_MIN_HEIGHT
    assert store.set_drawer_height(999).drawer_height == DRAWER_MAX_HEIGHT
    assert store.set_drawer_height(360).drawer_height == 360
    assert store.load().drawer_height == 360
    assert store.set_drawer_height("tall").drawer_height == 360
    assert store.set_drawer_height(False).drawer_height == 360


def test_drawer_tab_only_accepts_the_four_tabs(store):
    assert store.set_drawer_tab("bogus").drawer_tab == "detail"
    assert not store.path.exists()

    for tab in DRAWER_TABS:
        assert store.set_drawer_tab(tab).drawer_tab == tab
        assert store.load().drawer_tab == tab

    assert store.set_drawer_tab(None).drawer_tab == "sql"
    assert store.set_drawer_tab("Detail").drawer_tab == "sql"


def test_density_and_show_delta_are_validated_and_kept(store):
    assert store.load().density == DEFAULT_DENSITY == "normal"
    assert store.load().show_delta is False

    assert store.set_density("huge").density == "normal"
    assert not store.path.exists()

    for density in DENSITIES:
        assert store.set_density(density).density == density
        assert store.load().density == density

    assert store.set_show_delta(True).show_delta is True
    assert store.load().show_delta is True
    assert store.set_show_delta(False).show_delta is False
    assert store.set_show_delta(0).show_delta is False
    assert store.set_show_delta("yes").show_delta is True
    assert store.set_density(None).density == "preview"


def test_a_v1_file_without_the_new_keys_loads_with_defaults(store):
    store.path.parent.mkdir(parents=True)
    store.path.write_text(
        json.dumps(
            {
                "version": 1,
                "recent_folders": ["C:/logs/old"],
                "sidebar_visible": False,
                "sort_order": "asc",
                "last_dialog_dir": "C:/logs/old",
            }
        ),
        encoding="utf-8",
    )

    state = store.load()
    assert state.notice == ""  # a valid older file, not damage
    assert state.recent_folders == ["C:/logs/old"]
    assert state.theme == "system"
    assert state.sidebar_width == 280
    assert state.drawer_height == 260
    assert state.drawer_tab == "detail"
    assert state.recent_files == []
    assert state.density == "normal"
    assert state.show_delta is False

    store.set_theme("light")
    data = json.loads(store.path.read_text(encoding="utf-8"))
    assert data["version"] == SCHEMA_VERSION
    assert data["recent_folders"] == ["C:/logs/old"]
    assert data["theme"] == "light"
    assert data["recent_files"] == []
    assert data["sidebar_width"] == 280 and data["drawer_height"] == 260


@pytest.mark.parametrize(
    "bad", ["", "   ", None, 7, "x\x00y", "p" * (MAX_PATH + 1)]
)
def test_unusable_folder_paths_are_ignored(store, bad):
    assert store.add_recent_folder(bad).recent_folders == []
    assert not store.path.exists()


def test_last_dialog_dir_can_be_cleared(store):
    assert store.set_last_dialog_dir("C:/logs").last_dialog_dir == "C:/logs"
    assert store.set_last_dialog_dir("").last_dialog_dir == ""
    assert store.load().last_dialog_dir == ""


def test_sort_order_only_accepts_desc_and_asc(store):
    assert store.set_sort_order("sideways").sort_order == "desc"
    assert not store.path.exists()
    assert store.set_sort_order("asc").sort_order == "asc"
    assert store.set_sort_order(None).sort_order == "asc"
    assert store.set_sort_order("DESC").sort_order == "asc"
    assert store.load().sort_order == "asc"


def test_unchanged_values_do_not_rewrite_the_file(store, monkeypatch):
    store.add_recent_folder("C:/logs")
    store.add_recent_file("C:/logs/a.log")
    calls = []
    real = settings_mod.os.replace

    def spy(src, dst):
        calls.append(dst)
        return real(src, dst)

    monkeypatch.setattr(settings_mod.os, "replace", spy)
    store.add_recent_folder("C:/logs")
    store.add_recent_file("C:/logs/a.log")
    store.set_sidebar_visible(True)
    store.set_sort_order("desc")
    store.set_last_dialog_dir("")
    store.set_theme("system")
    store.set_sidebar_width(280)
    store.set_drawer_height(260)
    store.set_drawer_tab("detail")

    assert calls == []


def test_write_is_atomic_and_leaves_no_temp_files(store, monkeypatch):
    store.add_recent_folder("C:/logs/one")
    calls = []
    real = settings_mod.os.replace

    def spy(src, dst):
        calls.append((src, dst))
        return real(src, dst)

    monkeypatch.setattr(settings_mod.os, "replace", spy)
    store.add_recent_folder("C:/logs/two")

    assert calls and Path(calls[-1][1]) == store.path
    assert all(Path(src).parent == store.path.parent for src, _ in calls)
    assert all(Path(src) != store.path for src, _ in calls)
    assert [p.name for p in store.path.parent.iterdir()] == ["settings.json"]


def test_failed_replace_keeps_the_old_file_and_a_notice(store, monkeypatch):
    store.add_recent_folder("C:/logs/one")
    before = store.path.read_text(encoding="utf-8")

    def boom(src, dst):
        raise OSError(5, "denied")  # not PermissionError: no retry loop

    monkeypatch.setattr(settings_mod.os, "replace", boom)
    state = store.add_recent_folder("C:/logs/two")

    assert "could not be written" in state.notice
    assert store.path.read_text(encoding="utf-8") == before
    assert [p.name for p in store.path.parent.iterdir()] == ["settings.json"]


def test_permission_error_says_the_file_is_in_use(store, monkeypatch):
    monkeypatch.setattr(settings_mod, "_RETRY_WAIT", 0)

    def denied(src, dst):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(settings_mod.os, "replace", denied)
    state = store.add_recent_folder("C:/logs")

    assert "in use by another program" in state.notice
    assert not store.path.exists()


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        "",
        "[]",
        '{"version": true}',
        '{"version": 0}',
        '{"version": "1"}',
        '{"version": 1} extra',
        "\x00\x01\x02",
    ],
)
def test_damaged_file_is_kept_and_reported(store, content):
    store.path.parent.mkdir(parents=True)
    store.path.write_text(content, encoding="utf-8")

    state = store.load()
    assert state.recent_folders == [] and state.sidebar_visible is True
    assert "settings.json is damaged" in state.notice
    assert "defaults" in state.notice and "left as it is" in state.notice
    assert ".damaged-<time>" in state.notice
    assert store.path.read_text(encoding="utf-8") == content  # untouched by reading


def test_undecodable_file_is_damaged_not_a_crash(store):
    store.path.parent.mkdir(parents=True)
    store.path.write_bytes(b"\xff\xfe\x00bad")
    assert "damaged" in store.load().notice


def test_the_first_change_after_damage_keeps_a_copy(store):
    store.path.parent.mkdir(parents=True)
    store.path.write_text("{broken", encoding="utf-8")

    state = store.add_recent_folder("C:/logs")
    copies = [p for p in store.path.parent.iterdir() if ".damaged-" in p.name]

    assert state.notice == "" and state.recent_folders == ["C:/logs"]
    assert len(copies) == 1 and copies[0].read_text(encoding="utf-8") == "{broken"
    assert store.load().notice == ""
    assert store.load().recent_folders == ["C:/logs"]


def test_an_unchanged_value_does_not_replace_a_damaged_file(store):
    store.path.parent.mkdir(parents=True)
    store.path.write_text("{broken", encoding="utf-8")

    state = store.add_recent_folder("")  # nothing to remember

    assert "damaged" in state.notice
    assert store.path.read_text(encoding="utf-8") == "{broken"
    assert not [p for p in store.path.parent.iterdir() if ".damaged-" in p.name]


def test_an_oversized_file_is_not_read(store):
    store.path.parent.mkdir(parents=True)
    big = b"x" * (MAX_FILE_BYTES + 1)
    store.path.write_bytes(big)

    state = store.load()

    assert "settings.json is damaged" in state.notice
    assert store.path.read_bytes() == big  # untouched by reading


def test_an_oversized_file_is_backed_up_before_it_is_replaced(store):
    store.path.parent.mkdir(parents=True)
    big = b"x" * (MAX_FILE_BYTES + 1)
    store.path.write_bytes(big)

    store.add_recent_folder("C:/logs")
    copies = [p for p in store.path.parent.iterdir() if ".damaged-" in p.name]

    assert len(copies) == 1 and copies[0].stat().st_size > MAX_FILE_BYTES
    assert store.load().recent_folders == ["C:/logs"]


def test_a_newer_version_is_read_only_and_never_written(store):
    content = json.dumps(
        {
            "version": SCHEMA_VERSION + 1,
            "recent_folders": ["C:/future"],
            "future": 1,
        }
    )
    store.path.parent.mkdir(parents=True)
    store.path.write_text(content, encoding="utf-8")

    state = store.load()
    assert state.recent_folders == []
    assert "newer version" in state.notice and "read-only" in state.notice

    for change in (
        lambda: store.add_recent_folder("C:/logs"),
        lambda: store.add_recent_file("C:/logs/a.log"),
        lambda: store.set_sidebar_visible(False),
        lambda: store.set_sort_order("asc"),
        lambda: store.set_last_dialog_dir("C:/logs"),
        lambda: store.set_theme("dark"),
        lambda: store.set_sidebar_width(300),
        lambda: store.set_drawer_height(300),
        lambda: store.set_drawer_tab("sql"),
    ):
        assert "newer version" in change().notice

    assert store.path.read_text(encoding="utf-8") == content
    assert [p.name for p in store.path.parent.iterdir()] == ["settings.json"]


def test_unknown_top_level_keys_are_written_back_unchanged(store):
    store.path.parent.mkdir(parents=True)
    store.path.write_text(
        json.dumps(
            {
                "version": 1,
                "recent_folders": ["C:/logs/a"],
                "sidebar_visible": True,
                "sort_order": "desc",
                "last_dialog_dir": "",
                "future_key": {"a": [1, 2]},
            }
        ),
        encoding="utf-8",
    )

    assert store.load().recent_folders == ["C:/logs/a"]
    store.add_recent_folder("C:/logs/b")
    store.set_sort_order("asc")

    data = json.loads(store.path.read_text(encoding="utf-8"))
    assert data["future_key"] == {"a": [1, 2]}
    assert data["recent_folders"] == ["C:/logs/b", "C:/logs/a"]
    assert data["sort_order"] == "asc"


def test_invalid_field_types_fall_back_to_defaults(store):
    store.path.parent.mkdir(parents=True)
    store.path.write_text(
        json.dumps(
            {
                "version": 1,
                "recent_folders": "not a list",
                "recent_files": {"not": "a list"},
                "sidebar_visible": "yes",
                "sort_order": "sideways",
                "last_dialog_dir": 5,
                "theme": "sepia",
                "sidebar_width": "wide",
                "drawer_height": True,
                "drawer_tab": "bogus",
            }
        ),
        encoding="utf-8",
    )

    state = store.load()
    assert state.recent_folders == []
    assert state.recent_files == []
    assert state.sidebar_visible is True
    assert state.sort_order == "desc"
    assert state.last_dialog_dir == ""
    assert state.theme == "system"
    assert state.sidebar_width == 280
    assert state.drawer_height == 260
    assert state.drawer_tab == "detail"
    assert state.notice == ""  # cleaned, not damaged


def test_invalid_entries_in_the_recent_list_are_sanitized(store):
    store.path.parent.mkdir(parents=True)
    store.path.write_text(
        json.dumps(
            {
                "version": 1,
                "recent_folders": [
                    "C:/ok",
                    7,
                    "",
                    None,
                    "C:/ok",
                    "C:/two",
                    "x" * (MAX_PATH + 1),
                    "C:/two",
                ],
            }
        ),
        encoding="utf-8",
    )

    assert store.load().recent_folders == ["C:/ok", "C:/two"]


def test_a_byte_order_mark_is_read_and_not_written_back(store):
    store.path.parent.mkdir(parents=True)
    payload = json.dumps(
        {
            "version": 1,
            "recent_folders": ["C:/logs"],
            "sidebar_visible": True,
            "sort_order": "desc",
            "last_dialog_dir": "",
        }
    )
    store.path.write_bytes(codecs.BOM_UTF8 + payload.encode("utf-8"))

    assert store.load().recent_folders == ["C:/logs"]
    store.set_sort_order("asc")
    assert not store.path.read_bytes().startswith(codecs.BOM_UTF8)


def test_a_file_in_use_is_not_replaced(store, monkeypatch):
    store.add_recent_folder("C:/logs/keep")
    before = store.path.read_text(encoding="utf-8")
    real_open = open

    def refuse(path, *args, **kwargs):
        if str(path) == str(store.path):
            raise OSError(5, "no access")

        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(settings_mod, "_RETRY_WAIT", 0)
    monkeypatch.setattr(settings_mod, "open", refuse, raising=False)

    assert "in use by another program" in store.load().notice
    state = store.add_recent_folder("C:/logs/new")
    assert "in use by another program" in state.notice
    monkeypatch.undo()
    assert store.path.read_text(encoding="utf-8") == before


def test_two_store_objects_in_two_threads_lose_nothing(tmp_path):
    first, second = SettingsStore(tmp_path), SettingsStore(tmp_path)
    errors = []

    def work(store, tag):
        for i in range(25):
            try:
                store.add_recent_folder(f"C:/logs/{tag}{i}")
                store.set_last_dialog_dir(f"C:/logs/{tag}{i}")
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

    threads = [
        threading.Thread(target=work, args=(first, "a")),
        threading.Thread(target=work, args=(second, "b")),
    ]
    [t.start() for t in threads]
    [t.join() for t in threads]

    assert not errors
    assert first._lock is second._lock
    state = first.load()
    assert len(state.recent_folders) == MAX_RECENT_FOLDERS
    assert len(set(state.recent_folders)) == MAX_RECENT_FOLDERS
    assert all(p.startswith("C:/logs/") for p in state.recent_folders)
    assert state.last_dialog_dir.startswith("C:/logs/")
    data = json.loads(first.path.read_text(encoding="utf-8"))
    assert data["version"] == SCHEMA_VERSION
    assert len(data["recent_folders"]) == MAX_RECENT_FOLDERS
