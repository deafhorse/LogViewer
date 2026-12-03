# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Tests for the screen-free helpers in logview.ui (no NiceGUI needed)."""

import socket
import sys

import pytest

from logview.ui import logic
from logview.ui.app import parse_args


def test_classify_path(tmp_path):
    f = tmp_path / "a.log"
    f.write_text("x")
    assert logic.classify_path(str(f)) == ("file", str(f))
    assert logic.classify_path(f'  "{f}"  ') == ("file", str(f))
    assert logic.classify_path(str(tmp_path)) == ("folder", str(tmp_path))
    assert logic.classify_path("")[0] == "empty"
    assert logic.classify_path("   ")[0] == "empty"
    assert logic.classify_path(None)[0] == "empty"
    assert logic.classify_path(str(tmp_path / "nope"))[0] == "missing"
    assert logic.classify_path("bad\0name")[0] == "missing"


def test_is_root_path(tmp_path):
    assert logic.is_root_path(tmp_path.anchor)
    assert not logic.is_root_path(tmp_path)
    assert not logic.is_root_path("bad\0name")


@pytest.mark.parametrize(
    "count, expected",
    [
        (0, "empty"),
        (1, "ok"),
        (logic.CONFIRM_FILE_COUNT, "ok"),
        (logic.CONFIRM_FILE_COUNT + 1, "confirm"),
        (logic.MAX_FILE_COUNT, "confirm"),
        (logic.MAX_FILE_COUNT + 1, "refuse"),
    ],
)
def test_folder_file_decision(count, expected):
    assert logic.folder_file_decision(count) == expected


def test_parent_of(tmp_path):
    assert logic.parent_of("") is None
    assert logic.parent_of(tmp_path.anchor) is None
    assert logic.parent_of(str(tmp_path)) == str(tmp_path.parent)

    if sys.platform == "win32":
        assert logic.parent_of("C:\\Users") == "C:\\"
        assert logic.parent_of("C:\\") is None
    else:
        assert logic.parent_of("/home") == "/"
        assert logic.parent_of("/") is None


def test_limit_entries():
    assert logic.limit_entries([1, 2, 3], cap=5) == ([1, 2, 3], 0)
    assert logic.limit_entries(range(10), cap=4) == ([0, 1, 2, 3], 6)


def test_grid_rows_keeps_only_grid_fields():
    row = {
        "id": 7,
        "time": "t",
        "level": "INFO",
        "file": "a.log",
        "source": "/full/a.log",
        "message": "m",
    }
    assert logic.grid_rows([row]) == [
        {"id": 7, "time": "t", "level": "INFO", "file": "a.log", "message": "m"}
    ]


def test_last_page_and_clamp():
    assert logic.last_page(0, 1000) == 0
    assert logic.last_page(None, 1000) == 0
    assert logic.last_page(1000, 1000) == 0
    assert logic.last_page(1001, 1000) == 1
    assert logic.last_page(5000, 500) == 9
    assert logic.clamp_page(-3, 2500, 1000) == 0
    assert logic.clamp_page(1, 2500, 1000) == 1
    assert logic.clamp_page(99, 2500, 1000) == 2
    assert logic.clamp_page(5, 0, 1000) == 0


def test_page_offset():
    assert logic.page_offset(0, 1000) == 0
    assert logic.page_offset(3, 500) == 1500
    assert logic.page_offset(-1, 500) == 0


def test_can_go_older():
    assert logic.can_go_older(0, 1000, 1000, 2500)
    assert logic.can_go_older(1, 1000, 1000, 2500)
    assert not logic.can_go_older(2, 1000, 500, 2500)
    assert not logic.can_go_older(0, 1000, 1000, 1000)
    # count still running: a full page suggests there is more
    assert logic.can_go_older(0, 1000, 1000, None)
    assert not logic.can_go_older(0, 1000, 20, None)


def test_pager_text():
    assert logic.pager_text(0, 1000, 1000, 52310) == "rows 1–1,000 of 52,310"
    assert logic.pager_text(2, 1000, 310, 2310) == "rows 2,001–2,310 of 2,310"
    assert logic.pager_text(0, 1000, 20, None) == "rows 1–20 of counting..."
    assert logic.pager_text(0, 1000, 20, None, counting=False) == "rows 1–20 of ?"
    assert logic.pager_text(0, 1000, 0, 0) == "No rows."
    assert logic.pager_text(0, 1000, 1, 1) == "1 row."
    assert "No rows on this page" in logic.pager_text(5, 1000, 0, 100)


def test_page_sizes_fit_the_session_maximum():
    from logview.services.session import MAX_PAGE_SIZE

    assert logic.DEFAULT_PAGE_SIZE in logic.PAGE_SIZES
    assert max(logic.PAGE_SIZES) <= MAX_PAGE_SIZE


def test_loaded_text():
    assert logic.loaded_text(5, 0) == "Done: 5 rows loaded."
    assert "1 file could not be read" in logic.loaded_text(5, 1)
    assert "2 files could not be read" in logic.loaded_text(5, 2)


def test_port_is_free():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    port = sock.getsockname()[1]
    try:
        assert not logic.port_is_free(port)
    finally:
        sock.close()
    assert logic.port_is_free(port)


def test_listens_on_localhost_only():
    assert logic.LISTEN_HOST == "127.0.0.1"


def test_parse_args():
    args = parse_args([])
    assert args.port == 8080 and args.no_browser is False
    args = parse_args(["--port", "9000", "--no-browser"])
    assert args.port == 9000 and args.no_browser is True

    with pytest.raises(SystemExit):
        parse_args(["--port", "0"])

    with pytest.raises(SystemExit):
        parse_args(["--port", "abc"])


@pytest.mark.parametrize("example", logic.FILTER_EXAMPLES)
def test_filter_hint_examples_compile(example):
    from logview.core.filter import FilterEngine

    FilterEngine().compile(example)  # must not raise
    assert example in logic.filter_hint()
    assert "NOT" not in logic.filter_hint()


def test_level_colours_and_width():
    js = logic.level_style_js()

    for word in ("CRITICAL", "ERROR", "WARNING", "NOTICE"):
        assert f"'{word}'" in js

    assert "'INFO'" not in js and "'DEBUG'" not in js
    # the column fits the longest level word (roughly 9 px per capital letter)
    assert logic.LEVEL_COLUMN_WIDTH >= 9 * len("CRITICAL") + 24


def test_level_style_js_is_one_valid_expression():
    """NiceGUI evaluates a ':'-prefixed prop as ``return (<text>)``, so the
    text must be a single arrow-function expression, and the returned style
    objects must use JS object syntax (commas, camelCase), not CSS."""
    import re
    import shutil
    import subprocess

    js = logic.level_style_js()
    assert js.startswith("p => {") and js.endswith("}")
    assert js.count("{") == js.count("}")
    assert js.count("(") == js.count(")")

    for obj in re.findall(r"return (\{[^}]*\})", js):
        assert re.fullmatch(r"\{ color: '[^']+'(, fontWeight: 'bold')? \}", obj), obj

    node = shutil.which("node")

    if node:
        result = subprocess.run(
            [node, "-e", f"const f = ({js}); console.log(f({{value: 'ERROR'}}).color)"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "red"


def test_remember_folder_newest_first_no_duplicates_capped():
    recent = []

    for name in ["a", "b", "c", "a"]:
        recent = logic.remember_folder(recent, name)

    assert recent == ["a", "c", "b"]
    assert logic.remember_folder(recent, "") == recent
    assert logic.remember_folder(recent, "  ") == recent

    many = []

    for i in range(20):
        many = logic.remember_folder(many, f"f{i}")

    assert len(many) == logic.MAX_RECENT_FOLDERS
    assert many[0] == "f19"


def test_recent_folders_shared_list_returns_copy():
    before = logic.recent_folders()

    try:
        logic.add_recent_folder("/some/where")
        got = logic.recent_folders()
        assert got[0] == "/some/where"
        got.clear()  # must not clear the shared list
        assert logic.recent_folders()[0] == "/some/where"
    finally:
        logic._recent_folders[:] = before


def test_start_folder_order(tmp_path):
    typed = tmp_path / "typed"
    recent = tmp_path / "recent"
    home = tmp_path / "home"

    for d in (typed, recent, home):
        d.mkdir()

    gone = str(tmp_path / "gone")

    assert logic.start_folder(str(typed), [str(recent)], str(home)) == str(typed)
    assert logic.start_folder("", [gone, str(recent)], str(home)) == str(recent)
    assert logic.start_folder(gone, [], str(home)) == str(home)
    assert logic.start_folder("", [], gone) == ""
