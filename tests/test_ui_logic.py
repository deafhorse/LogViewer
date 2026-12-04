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
    from logview.core import colors

    row = {
        "id": 7,
        "time": "t",
        "level": "INFO",
        "file": "a.log",
        "source": "/full/a.log",
        "message": "m",
    }
    assert logic.grid_rows([row]) == [
        {
            "id": 7, "time": "t", "level": "INFO", "file": "a.log",
            "message": "m", "file_color": colors.file_color("/full/a.log"),
        }
    ]


def test_cap_text_and_grid_rows():
    assert logic.cap_text(None) is None
    assert logic.cap_text("abc") == "abc"
    assert logic.cap_text("x" * logic.MAX_MESSAGE_CHARS) == "x" * logic.MAX_MESSAGE_CHARS
    capped = logic.cap_text("x" * (logic.MAX_MESSAGE_CHARS + 5))
    assert len(capped) == logic.MAX_MESSAGE_CHARS + 1 and capped.endswith("\u2026")
    row = {"id": 1, "time": "t", "level": "INFO", "file": "f", "message": "y" * 10**6}
    assert len(logic.grid_rows([row])[0]["message"]) == logic.MAX_MESSAGE_CHARS + 1


def test_rows_text():
    assert logic.rows_text(52310) == "52,310 rows"
    assert logic.rows_text(52310, filtered=True) == "52,310 matching rows"
    assert logic.rows_text(1) == "1 row"
    assert logic.rows_text(1, filtered=True) == "1 matching row"
    assert logic.rows_text(0) == "No rows."
    assert logic.rows_text(0, filtered=True) == "No matching rows."
    assert logic.rows_text(None) == "counting..."
    assert "not available" in logic.rows_text(None, counting=False)


def test_block_size_fits_the_session_maximum():
    from logview.services.session import MAX_PAGE_SIZE

    assert 0 < logic.BLOCK_SIZE <= MAX_PAGE_SIZE
    assert logic.MAX_CACHED_BLOCKS * logic.BLOCK_SIZE <= 10_000  # small cache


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
    # None: window mode picks a free port; browser mode uses 8080 in main()
    assert args.port is None and args.no_browser is False
    args = parse_args(["--port", "9000", "--no-browser"])
    assert args.port == 9000 and args.no_browser is True

    with pytest.raises(SystemExit):
        parse_args(["--port", "0"])

    with pytest.raises(SystemExit):
        parse_args(["--port", "abc"])


@pytest.mark.parametrize("example", logic.FILTER_EXAMPLES)
def test_filter_hint_examples_compile(example):
    # the hint is for the app, which uses the app filter language (3.3a);
    # the examples show NOT, level>= and an unquoted ip:port
    from logview.core.filter import AppFilterEngine

    AppFilterEngine().compile(example)  # must not raise
    assert example in logic.filter_hint()


def test_filter_hint_shows_not_and_unquoted_ip_port():
    hint = logic.filter_hint()
    assert "NOT" in hint
    assert "192.0.2.10:5060" in hint and '"' not in hint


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
        assert re.fullmatch(r"\{ color: '[^']+'(, fontWeight: '(bold|normal)')? \}", obj), obj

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


def test_recent_folder_cap_matches_the_settings_store():
    from logview.services import settings

    assert settings.MAX_RECENT_FOLDERS == logic.MAX_RECENT_FOLDERS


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


# ---- step 3.5a: progress and cancel texts ------------------------------------


def test_progress_text_names_the_file_position_and_rows():
    assert (
        logic.progress_text("/var/log/app.log", 1, 5, 312000)
        == "Loading app.log (2 of 5) - 312,000 rows..."
    )
    assert logic.progress_text("/tmp/a.log", 0, 1, 0) == "Loading a.log (1 of 1) - 0 rows..."


def test_progress_text_copes_with_odd_numbers_and_no_file():
    assert logic.progress_text("", 0, 0, 5) == "Loading (1 of 1) - 5 rows..."
    assert logic.progress_text("/x/a.log", 9, 3, 1) == "Loading a.log (3 of 3) - 1 rows..."


def test_cancelled_text_says_which_file_was_cut_short():
    text = logic.cancelled_text("/var/log/app.log", 120000, 312000, 0)
    assert text.startswith("Cancelled. 312,000 rows were loaded.")
    assert "app.log was cut short (120,000 of its rows are loaded)" in text
    assert "Open it again to load it completely" in text
    assert "never started" not in text


def test_cancelled_text_for_files_not_started_and_empty_cut():
    assert "2 files were never started and not opened." in logic.cancelled_text("", 0, 10, 2)
    assert "1 file was never started" in logic.cancelled_text("", 0, 10, 1)
    text = logic.cancelled_text("/x/big.log", 0, 0, 0)
    assert "big.log was cut short before any row was loaded" in text


# ---- step 3.2: line column and multi-line messages ------------------------------


def test_message_summary_one_line_is_unchanged():
    assert logic.message_summary("plain") == ("plain", None)
    assert logic.message_summary("") == ("", None)
    assert logic.message_summary(None) == (None, None)


def test_message_summary_shows_first_line_and_count():
    text = "ERROR boom\n\tat a.b(C.java:1)\n\tat d.e(F.java:2)"
    assert logic.message_summary(text) == ("ERROR boom (+2 lines)", text)
    assert logic.message_summary("a\nb") == ("a (+1 line)", "a\nb")


def test_message_summary_caps_long_text():
    first = "x" * (logic.MAX_MESSAGE_CHARS + 50)
    shown, whole = logic.message_summary(first + "\nnext")
    assert shown == "x" * logic.MAX_MESSAGE_CHARS + "\u2026 (+1 line)"
    assert len(whole) == logic.MAX_MESSAGE_CHARS + 1


def test_grid_rows_with_a_line_number_cuts_multi_line_messages():
    from logview.core import colors

    base = {"id": 1, "time": "t", "level": "ERROR", "file": "a.log", "source": "/a.log"}
    plain = dict(base, message="one", line=4, extra=None)
    joined = dict(base, id=2, message="head\nmore\nmore", line=9, extra='{"a":1}')
    color = colors.file_color("/a.log")

    assert logic.grid_rows([plain, joined]) == [
        {
            "id": 1, "time": "t", "level": "ERROR", "file": "a.log",
            "message": "one", "file_color": color, "line": 4,
        },
        {
            "id": 2, "time": "t", "level": "ERROR", "file": "a.log",
            "message": "head (+2 lines)", "file_color": color, "line": 9,
            "tip": "head\nmore\nmore",
        },
    ]


def test_grid_rows_compute_a_validated_file_color_from_overrides():
    from logview.core import colors

    row = {
        "id": 1,
        "time": "t",
        "level": "INFO",
        "file": "a.log",
        "source": "C:/logs/a.log",
        "message": "m",
    }

    assert logic.grid_rows([row], {"C:/logs/a.log": "#7C3AED"})[0]["file_color"] == (
        "#7C3AED"
    )
    # an invalid override never reaches the style
    assert logic.grid_rows([row], {"C:/logs/a.log": "red;)"})[0]["file_color"] in (
        colors.FILE_COLOR_PALETTE
    )
    # a row without a source keeps no colour key (old callers unchanged)
    plain = {key: value for key, value in row.items() if key != "source"}
    assert "file_color" not in logic.grid_rows([plain])[0]


def test_grid_rows_without_a_line_key_keep_the_whole_message():
    row = {"id": 1, "time": "t", "level": "INFO", "file": "f", "message": "a\nb"}
    assert logic.grid_rows([row])[0] == {
        "id": 1, "time": "t", "level": "INFO", "file": "f", "message": "a\nb",
    }


def test_rows_for_the_browser_are_plain_json_data():
    import json

    joined = {"id": 2, "time": "t", "level": "E", "file": "f", "message": "</script>\nx", "line": 3}
    text = json.dumps(logic.grid_rows([joined]))
    assert json.loads(text)[0]["tip"] == "</script>\nx"


def test_main_page_has_a_line_column_after_file():
    from logview.ui import main_page

    names = [c["headerName"] for c in main_page.COLUMNS]
    assert names == ["Time", "Level", "File", "Line", "Message"]


def test_message_summary_line_endings_and_empty_pieces():
    assert logic.message_summary("a\nb\n") == ("a (+1 line)", "a\nb\n")
    assert logic.message_summary("a\n") == ("a", None)
    assert logic.message_summary("\nb") == ("b", None)
    assert logic.message_summary("\n\nb\nc") == ("b (+1 line)", "\n\nb\nc")
    shown, whole = logic.message_summary("a\r\nb\r\nc")
    assert shown == "a (+2 lines)" and "\r" not in shown
    assert logic.message_summary("a\rb")[0] == "a (+1 line)"
    assert logic.message_summary("\n\n") == ("", None)


def test_level_style_js_has_an_explicit_default_for_other_levels():
    """The grid recycles cells: a cell that is given null keeps the style of
    the row it showed before (INFO rows looked red)."""
    import shutil
    import subprocess

    js = logic.level_style_js()
    assert "return null" not in js
    assert js.rstrip("}").rstrip().endswith("return { color: 'inherit', fontWeight: 'normal' };")
    node = shutil.which("node")

    if node:
        code = (
            f"const f = ({js}); "
            "const out = ['INFO', 'DEBUG', '', 'ERROR', 'WARNING'].map(v => JSON.stringify(f({value: v}))); "
            "console.log(out.join('|'))"
        )
        result = subprocess.run([node, "-e", code], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        info, debug, empty, error, warning = result.stdout.strip().split("|")
        assert info == debug == empty == '{"color":"inherit","fontWeight":"normal"}'
        assert '"bold"' in error and '"normal"' in warning
