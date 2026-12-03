# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Folder listing for the browse dialog (synthetic temp folders only)."""

from pathlib import Path

import pytest

from logview.services import browse
from logview.services.browse import BrowseError


def _make_tree(root):
    (root / "beta").mkdir()
    (root / "Alpha").mkdir()
    (root / "gamma").mkdir()
    (root / "zeta.log").write_text("x" * 7)
    (root / "Apple.log").write_text("")
    (root / "banana.txt").write_text("abc")
    (root / "Alpha" / "inner.log").write_text("1")
    (root / "Alpha" / "deep").mkdir()
    (root / "Alpha" / "deep" / "deeper.log").write_text("2")
    (root / "beta" / "b.log").write_text("3")


def test_roots_not_empty_and_are_folders():
    found = browse.roots()
    assert found
    assert all(e.is_dir for e in found)


def test_list_dir_folders_first_then_files_case_insensitive(tmp_path):
    _make_tree(tmp_path)
    entries = browse.list_dir(tmp_path)

    assert [e.name for e in entries] == [
        "Alpha", "beta", "gamma", "Apple.log", "banana.txt", "zeta.log",
    ]
    assert [e.is_dir for e in entries] == [True] * 3 + [False] * 3


def test_list_dir_entry_fields(tmp_path):
    _make_tree(tmp_path)
    by_name = {e.name: e for e in browse.list_dir(tmp_path)}

    assert by_name["zeta.log"].size == 7
    assert by_name["zeta.log"].path == str(tmp_path / "zeta.log")
    assert by_name["beta"].size is None
    assert by_name["beta"].path == str(tmp_path / "beta")


def test_list_dir_accepts_a_string_path(tmp_path):
    _make_tree(tmp_path)
    assert len(browse.list_dir(str(tmp_path))) == 6


def test_list_dir_empty_folder(tmp_path):
    assert browse.list_dir(tmp_path) == []


def test_files_in_is_recursive_files_only_same_rule_as_logp(tmp_path):
    _make_tree(tmp_path)
    expected = [str(p) for p in Path(tmp_path).rglob("*") if p.is_file()]

    got = browse.files_in(tmp_path)

    assert got == expected  # logp.py: rglob("*") + is_file, no sorting
    assert sorted(Path(p).name for p in got) == sorted(
        ["zeta.log", "Apple.log", "banana.txt", "inner.log", "deeper.log", "b.log"]
    )
    assert all(isinstance(p, str) for p in got)


def test_files_in_empty_folder(tmp_path):
    assert browse.files_in(tmp_path) == []


@pytest.mark.parametrize("func", [browse.list_dir, browse.files_in])
def test_missing_path_gives_plain_error(tmp_path, func):
    with pytest.raises(BrowseError) as info:
        func(tmp_path / "nope")

    text = str(info.value)
    assert "not found" in text
    assert "Traceback" not in text
    assert str(tmp_path / "nope") in text


@pytest.mark.parametrize("func", [browse.list_dir, browse.files_in])
def test_file_instead_of_folder_gives_plain_error(tmp_path, func):
    f = tmp_path / "a.log"
    f.write_text("x")

    with pytest.raises(BrowseError) as info:
        func(f)

    assert "not a folder" in str(info.value)


def test_nul_in_path_gives_plain_error():
    with pytest.raises(BrowseError):
        browse.list_dir("bad\0path")


def test_access_denied_message(tmp_path, monkeypatch):
    """Access denied cannot be reproduced portably on Windows, so the
    PermissionError is simulated."""
    def boom(path):
        raise PermissionError("denied")

    monkeypatch.setattr(browse.os, "scandir", boom)

    with pytest.raises(BrowseError) as info:
        browse.list_dir(tmp_path)

    assert "Access denied" in str(info.value)


@pytest.mark.parametrize("bad", ["", "   "])
def test_empty_path_is_an_error_not_the_current_folder(bad):
    with pytest.raises(BrowseError, match="No folder was given"):
        browse.list_dir(bad)


def test_bare_drive_is_an_error():
    with pytest.raises(BrowseError, match="not a full path"):
        browse.list_dir("C:")


def test_roots_survive_missing_home(monkeypatch):
    monkeypatch.setattr(browse.sys, "platform", "linux")

    def no_home():
        raise RuntimeError("no home")

    monkeypatch.setattr(browse.Path, "home", staticmethod(no_home))
    assert [e.path for e in browse.roots()] == ["/"]


def test_roots_use_listdrives_when_available(monkeypatch):
    monkeypatch.setattr(browse.sys, "platform", "win32")
    monkeypatch.setattr(browse.os, "listdrives", lambda: ["C:\\", "D:\\"], raising=False)
    assert [e.path for e in browse.roots()] == ["C:\\", "D:\\"]


# ---- Explorer-style helpers (step 4a.1) ------------------------------------


@pytest.mark.parametrize(
    "size, expected",
    [
        (None, ""),
        (0, "0 B"),
        (1023, "1023 B"),
        (1024, "1.0 KB"),
        (1536, "1.5 KB"),
        (5 * 1024 * 1024, "5.0 MB"),
        (3 * 1024**3, "3.0 GB"),
        (5000 * 1024**3, "5000.0 GB"),
    ],
)
def test_format_size(size, expected):
    assert browse.format_size(size) == expected


def test_format_modified():
    import time

    epoch = time.mktime((2026, 3, 4, 5, 6, 7, 0, 0, -1))
    assert browse.format_modified(epoch) == "2026-03-04 05:06"
    assert browse.format_modified(None) == ""
    assert browse.format_modified(1e30) == ""


def test_list_dir_has_modified_for_files_and_folders(tmp_path):
    _make_tree(tmp_path)
    entries = browse.list_dir(tmp_path)

    assert all(isinstance(e.modified, float) for e in entries)


@pytest.mark.parametrize(
    "name, pattern, expected",
    [
        ("a.log", "", True),
        ("a.log", "*.log", True),
        ("A.LOG", "*.log", True),
        ("a.txt", "*.log", False),
        ("asterisk.log", "aster", True),  # no wildcard = contains
        ("syslog.log", "aster", False),
        ("a1.log", "a?.log", True),
    ],
)
def test_name_filter_matches(name, pattern, expected):
    assert browse.name_filter_matches(name, pattern) is expected


def test_filter_entries_keeps_folders(tmp_path):
    _make_tree(tmp_path)
    names = [e.name for e in browse.filter_entries(browse.list_dir(tmp_path), "*.log")]

    assert names == ["Alpha", "beta", "gamma", "Apple.log", "zeta.log"]


def test_breadcrumbs_windows():
    assert browse.breadcrumbs("C:\\Users\\me\\logs") == [
        ("C:\\", "C:\\"),
        ("Users", "C:\\Users"),
        ("me", "C:\\Users\\me"),
        ("logs", "C:\\Users\\me\\logs"),
    ]
    assert browse.breadcrumbs("D:\\") == [("D:\\", "D:\\")]


def test_breadcrumbs_posix():
    assert browse.breadcrumbs("/var/log/asterisk") == [
        ("/", "/"),
        ("var", "/var"),
        ("log", "/var/log"),
        ("asterisk", "/var/log/asterisk"),
    ]
    assert browse.breadcrumbs("/") == [("/", "/")]
    assert browse.breadcrumbs("") == []


def test_quick_links_only_existing_folders(tmp_path):
    (tmp_path / "Desktop").mkdir()
    (tmp_path / "Downloads").mkdir()
    (tmp_path / "Documents").write_text("a file, not a folder")

    links = browse.quick_links(home=tmp_path, platform="win32", environ={})

    assert [e.name for e in links] == ["Home", "Desktop", "Downloads"]
    assert links[0].path == str(tmp_path)
    assert all(e.is_dir for e in links)


def test_quick_links_onedrive_redirect(tmp_path):
    home = tmp_path / "home"
    one = tmp_path / "OneDrive"
    home.mkdir()
    (one / "Desktop").mkdir(parents=True)

    links = browse.quick_links(home=home, platform="win32", environ={"OneDrive": str(one)})

    assert [e.name for e in links] == ["Home", "Desktop (OneDrive)"]


def test_quick_links_linux_has_no_onedrive(tmp_path):
    (tmp_path / "Desktop").mkdir()
    links = browse.quick_links(home=tmp_path, platform="linux", environ={"OneDrive": "x"})

    assert [e.name for e in links][:2] == ["Home", "Desktop"]
