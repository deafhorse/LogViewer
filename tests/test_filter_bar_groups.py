# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Step 3.3b1 review fixes: chip groups that follow the filter's own matching
rules, positive "show only" filters, readable quoting, time edge cases."""

import random

import pytest

from logview.core.filter import AppFilterEngine
from logview.services.session import LogSession
from logview.ui import filter_logic as fl

E = AppFilterEngine()
BS = chr(92)


# ---- readable quoting that still round-trips -----------------------------------


def test_windows_path_keeps_single_backslashes():
    path = "C:" + BS + "Users" + BS + "me" + BS + "a.log"
    assert fl.quote_value(path) == '"' + path + '"'
    assert E.parse("file=" + fl.quote_value(path)) == ("COND", "file", "=", path)


def test_backslash_is_doubled_only_where_needed():
    assert fl.quote_value("a" + BS + BS + "b") == '"a' + BS * 3 + 'b"'
    assert fl.quote_value("end" + BS) == '"end' + BS * 2 + '"'
    assert fl.quote_value(BS + '"') == '"' + BS * 2 + BS + '""'.replace('""', '"') + '"'
    assert fl.quote_value('a"b') == '"a' + BS + '"b"'


@pytest.mark.parametrize(
    "value",
    [
        "C:" + BS + "x" + BS + "y.log",
        "C:" + BS + "x" + BS,
        BS * 4,
        BS * 3 + "x",
        "x" + BS * 3,
        BS + '"' + BS,
        "a" + BS + BS + '"' + BS + "b",
        "" + BS,
        "\\\\server" + BS + "share" + BS + "f.log",
    ],
)
def test_windows_style_values_round_trip(value):
    assert E.parse("file=" + fl.quote_value(value)) == ("COND", "file", "=", value)


def test_random_values_round_trip():
    rng = random.Random(7)
    alphabet = ["a", "b", " ", BS, '"', "*", "?", "(", ")", "=", "x"]

    for _ in range(3000):
        value = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 12)))
        assert E.parse("message=" + fl.quote_value(value)) == ("COND", "message", "=", value), value


# ---- groups follow the filter's matching rules ------------------------------------

LEVEL_ROWS = [
    ("2026-12-02 10:00:00.000", "ERROR", "a.log", "one"),
    ("2026-12-02 10:00:01.000", "ERR", "a.log", "two"),
    ("2026-12-02 10:00:02.000", "error", "a.log", "three"),
    ("2026-12-02 10:00:03.000", "WARN", "a.log", "four"),
    ("2026-12-02 10:00:04.000", "WARNING", "a.log", "five"),
    ("2026-12-02 10:00:05.000", "INFO", "a.log", "six"),
    ("2026-12-02 10:00:06.000", "info", "a.log", "seven"),
]

SRC_UP = "C:" + BS + "Logs" + BS + "App.log"
SRC_LOW = "c:" + BS + "logs" + BS + "app.log"
FILE_ROWS = [
    ("2026-12-02 10:00:00.000", "INFO", SRC_UP, "one"),
    ("2026-12-02 10:00:01.000", "INFO", SRC_LOW, "two"),
    ("2026-12-02 10:00:02.000", "INFO", "/var/log/other.log", "three"),
]


@pytest.fixture
def session(tmp_path):
    s = LogSession.for_app(tmp_path / "app")
    yield s
    s.close()


def _groups(session):
    result = session.facets()

    return fl.group_levels(result.levels), fl.group_files(result.files)


def _messages(session, text):
    return sorted(r["message"] for r in session.search(text).rows)


def test_level_spellings_are_one_chip(session):
    session.db.insert(LEVEL_ROWS)
    levels, _ = _groups(session)
    assert [(k, n, c) for k, n, c in levels] == [
        ("ERROR", "ERROR", 3), ("WARNING", "WARNING", 2), ("INFO", "INFO", 2),
    ]


def test_show_only_a_level_group_finds_every_spelling(session):
    session.db.insert(LEVEL_ROWS)
    chips = fl.ChipSet()
    chips.show_only("ERROR")
    text = fl.compose_filter(levels=chips)
    assert text == 'level="ERROR"'  # one positive piece
    assert _messages(session, text) == ["one", "three", "two"]


def test_hide_a_level_group_hides_every_spelling(session):
    session.db.insert(LEVEL_ROWS)
    chips = fl.ChipSet(hidden={"ERROR"})
    assert _messages(session, fl.compose_filter(levels=chips)) == [
        "five", "four", "seven", "six",
    ]
    chips.toggle("WARNING", ["ERROR", "WARNING", "INFO"])
    assert _messages(session, fl.compose_filter(levels=chips)) == ["seven", "six"]


def test_show_only_several_levels_is_one_bracketed_or(session):
    session.db.insert(LEVEL_ROWS)
    chips = fl.ChipSet(only={"WARNING", "ERROR"})
    text = fl.compose_filter(levels=chips)
    assert text == '(level="ERROR" OR level="WARNING")'
    assert len(_messages(session, text)) == 5


def test_nothing_on_matches_no_row(session):
    session.db.insert(LEVEL_ROWS)
    chips = fl.ChipSet(only=set())
    assert chips.active()
    assert _messages(session, fl.compose_filter(levels=chips)) == []


def test_toggling_back_to_all_on_leaves_only_mode(session):
    chips = fl.ChipSet()
    chips.show_only("ERROR")
    chips.toggle("WARNING", ["ERROR", "WARNING"])
    assert not chips.active() and chips.is_on("WARNING") and chips.is_on("ERROR")


def test_file_paths_that_differ_in_case_are_one_chip(session):
    session.db.insert(FILE_ROWS)
    _, files = _groups(session)
    assert [(k, c) for k, _, c in files] == [
        (fl.file_key(SRC_UP), 2), ("/var/log/other.log", 1),
    ]
    assert fl.file_key(SRC_UP) == fl.file_key(SRC_LOW)


def test_show_only_and_hide_a_file_group(session):
    session.db.insert(FILE_ROWS)
    _, files = _groups(session)
    key, source, _ = files[0]
    names = {key: source}
    chips = fl.ChipSet()
    chips.show_only(key)
    text = fl.compose_filter(files=chips, file_names=names)
    assert text == "file=" + fl.quote_value(source)
    assert _messages(session, text) == ["one", "two"]
    hide = fl.ChipSet(hidden={key})
    assert _messages(session, fl.compose_filter(files=hide, file_names=names)) == ["three"]
    # the key alone (no known spelling) works too
    assert _messages(session, fl.compose_filter(files=chips)) == ["one", "two"]


def test_show_only_stays_one_condition_with_many_files():
    chips = fl.ChipSet(only={"/logs/f1.log"})
    text = fl.compose_filter(files=chips)
    assert text.count("file=") == 1
    many = fl.ChipSet(hidden={f"/logs/f{i}.log" for i in range(150)})
    assert E.parse(fl.compose_filter(files=many))  # 150 hidden files still fit


def test_chip_entries_keep_switched_off_groups_past_the_cap_and_gone_ones():
    groups = [(f"k{i:02d}", f"n{i}", 10 - i % 5) for i in range(40)]
    chips = fl.ChipSet(hidden={"k35", "gone"})
    entries = fl.chip_entries(groups, chips, cap=30)
    keys = [k for k, _, _ in entries]
    assert keys[:30] == [f"k{i:02d}" for i in range(30)]
    assert "k35" in keys and "gone" in keys and "k31" not in keys
    assert dict((k, c) for k, _, c in entries)["gone"] == 0
    only = fl.ChipSet(only={"k39", "vanished"})
    keys = [k for k, _, _ in fl.chip_entries(groups, only, cap=30)]
    assert "k39" in keys and "vanished" in keys


def test_wildcard_names_cannot_be_switched():
    pytest.importorskip("nicegui")
    from logview.ui.main_page import MainPage

    star = {"level": "*", "file": "x.log", "source": "/a/b*.log", "time": None, "message": "m"}
    assert MainPage.cell_choices(None, star, "level")["buttons"] == []
    assert MainPage.cell_choices(None, star, "file")["buttons"] == []
    assert MainPage.cell_choices(None, {**star, "level": "ERR"}, "level")["buttons"][0][2] == (
        "only_level", "ERROR",
    )


# ---- time edge cases ---------------------------------------------------------------


@pytest.mark.parametrize("newest", ["2026-12-02T10:00:00.000", "0001-01-01 00:00:00.000", "zzz"])
def test_minutes_back_raises_only_value_or_overflow_error(newest):
    with pytest.raises((ValueError, OverflowError)):
        fl.minutes_back(newest, 15)


def test_range_warning_when_from_is_after_to():
    newest = "2026-12-02 11:00:00.000"
    assert "later than To" in fl.range_warning("23:50", "00:10", newest)
    assert fl.range_warning("10:00", "10:30", newest) is None
    assert fl.range_warning("10:00", "", newest) is None
    assert fl.range_warning("junk", "10:30", newest) is None
    assert fl.range_warning("2026-12-03 01:00", "2026-12-02 23:00", None) is not None


def test_time_cell_without_a_date_offers_nothing():
    pytest.importorskip("nicegui")
    from logview.ui.main_page import MainPage

    row = {"level": "INFO", "file": "a", "source": "a", "message": "m"}
    assert MainPage.cell_choices(None, {**row, "time": "10:30:00.000"}, "time") is None
    assert MainPage.cell_choices(None, {**row, "time": None}, "time") is None
    assert MainPage.cell_choices(None, {**row, "time": "2026-12-02 10:30:00.000"}, "time")


# ---- the session ---------------------------------------------------------------------


def test_newest_time_walks_past_odd_times_at_the_top(session):
    session.db.insert([
        ("2026-12-02 10:00:00.000", "INFO", "a", "dated"),
        ("2026-12-03T09:00:00.000", "INFO", "a", "t-form but dated"),
        ("zzz", "INFO", "a", "junk"),
        (":x", "INFO", "a", "junk2"),
    ])
    assert session.newest_time() == "2026-12-03T09:00:00.000"


def test_facets_do_not_wait_for_the_page_connection(session):
    session.db.insert(LEVEL_ROWS)
    assert session.db.facet_db is not None
    assert session.db.facet_db is not session.db.read_db
    assert session.db.read_lock.acquire(timeout=1)

    try:
        assert session.facets().ok  # would block if it shared the page lock
    finally:
        session.db.read_lock.release()


def test_time_filter_uses_the_timestamp_index(session):
    session.db.insert(LEVEL_ROWS)
    where, params = E.compile('time>="2026-12-02 10:00:03"')
    plan = session.db.read_query("EXPLAIN QUERY PLAN SELECT COUNT(*) FROM logs WHERE " + where, params)[1]
    assert any("idx_logs_timestamp_id" in str(row[3]) for row in plan), [tuple(r) for r in plan]
