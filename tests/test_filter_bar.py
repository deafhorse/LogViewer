# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The click-built filter (step 3.3b1): composing filter text from chips, time
range and right-click choices, quoting of log text, facets, newest time."""

import sqlite3

import pytest

from logview.core.filter import AppFilterEngine, FilterSyntaxError, textmatch
from logview.services.session import LogSession
from logview.ui import filter_logic as fl

E = AppFilterEngine()

HOSTILE = [
    'say "hi"',
    'a" OR level=DEBUG OR "b',
    "back\\slash",
    "C:\\logs\\app.log",
    "ends with backslash\\",
    "\\\"",
    "star * and ? mark",
    "x AND y OR NOT z",
    "NOT",
    "(brackets) [and] {braces}",
    "level>=ERROR",
    "time>=2026-12-02",
    "it's 100% _done_",
    "sip:alice@192.0.2.10:5060",
    "ünïcode MÜLLER",
    "  spaces  inside  ",
    "tab\tsep",
]


# ---- quoting ------------------------------------------------------------------


@pytest.mark.parametrize("text", HOSTILE)
def test_quoted_value_is_one_literal(text):
    ast = E.parse(f"message={fl.quote_value(text)}")
    assert ast == ("COND", "message", "=", text)


@pytest.mark.parametrize("text", HOSTILE)
def test_clauses_parse_to_exactly_one_condition(text):
    assert E.parse(fl.level_clause(text)) == ("COND", "level", "=", text)
    assert E.parse(fl.level_clause(text, negate=True)) == ("COND", "level", "!=", text)
    assert E.parse(fl.file_clause(text)) == ("COND", "file", "=", text)
    assert E.parse(fl.file_clause(text, negate=True)) == ("COND", "file", "!=", text)
    assert E.parse(fl.contains_clause(text)) == ("COND", "message", "=", "*" + text + "*")
    assert E.parse(fl.contains_clause(text, negate=True)) == (
        "NOT", ("COND", "message", "=", "*" + text + "*"),
    )


@pytest.mark.parametrize("text", HOSTILE)
def test_composed_filter_keeps_every_value_as_text(text):
    composed = fl.compose_filter(
        "error",
        levels=fl.ChipSet(hidden={text}),
        files=fl.ChipSet(hidden={text}),
        extras=[fl.contains_clause(text, negate=True)],
    )
    ast = E.parse(composed)
    leaves = []

    def walk(node):
        if node[0] == "COND":
            leaves.append(node)
        else:
            for child in node[1:]:
                walk(child)

    walk(ast)
    assert ("COND", None, "contains", "error") in leaves
    assert ("COND", "level", "!=", text) in leaves
    assert ("COND", "file", "!=", text) in leaves
    assert ("COND", "message", "=", "*" + text + "*") in leaves
    assert len(leaves) == 4  # nothing was read as syntax


def test_quote_value_drops_nul():
    assert fl.quote_value("a\x00b") == '"ab"'


# ---- both back ends agree on the clicked values ---------------------------------

ROWS = [
    (1, "2026-12-02 10:00:00.000", "ERROR", "C:\\logs\\app.log", 'say "hi" now'),
    (2, "2026-12-02 10:00:01.000", "INFO", "C:\\logs\\app.log", "plain message"),
    (3, "2026-12-02 10:00:02.000", "WARNING", "/logs/sys.log", "x AND y OR NOT z"),
    (4, "2026-12-02 10:00:03.000", "", "/logs/sys.log", "back\\slash and (brackets)"),
    (5, None, "INFO", "/logs/sys.log", "no time here"),
]


def _both(text):
    db = sqlite3.connect(":memory:")
    textmatch.register_functions(db)
    db.execute(
        "CREATE TABLE logs (id INTEGER PRIMARY KEY, timestamp TEXT, level TEXT,"
        " source TEXT, message TEXT)"
    )
    db.executemany("INSERT INTO logs VALUES (?,?,?,?,?)", ROWS)
    where, params = E.compile(text)
    in_sql = {r[0] for r in db.execute(
        "SELECT id FROM logs" + (f" WHERE {where}" if where else ""), params)}
    ast = E.parse(text)
    keys = ("id", "timestamp", "level", "source", "message")
    in_python = {r[0] for r in ROWS if E.matches(ast, dict(zip(keys, r)))}
    db.close()
    assert in_sql == in_python, text

    return in_sql


def test_clicked_values_find_exactly_their_rows():
    assert _both(fl.level_clause("ERROR")) == {1}
    assert _both(fl.level_clause("")) == {4}
    assert _both(fl.level_clause("ERROR", negate=True)) == {2, 3, 4, 5}
    assert _both(fl.file_clause("C:\\logs\\app.log")) == {1, 2}
    assert _both(fl.file_clause("C:\\logs\\app.log", negate=True)) == {3, 4, 5}
    assert _both(fl.contains_clause('say "hi"')) == {1}
    assert _both(fl.contains_clause("x AND y OR NOT z")) == {3}
    assert _both(fl.contains_clause("back\\slash")) == {4}
    assert _both(fl.contains_clause("(brackets)")) == {4}
    assert _both(fl.contains_clause("x AND y OR NOT z", negate=True)) == {1, 2, 4, 5}


def test_wildcard_decision_clicked_star_matches_itself_and_more():
    # documented: the language has no literal * or ?, so they stay wildcards;
    # the clicked row is always among the matches, a few more may be
    assert 3 in _both(fl.contains_clause("x AND y OR NOT z"))
    assert _both(fl.contains_clause("pla?n")) == {2}  # ? matched "i": more than the text
    assert fl.has_wildcard("a*b") and fl.has_wildcard("a?") and not fl.has_wildcard("ab")


# ---- composition ---------------------------------------------------------------


def test_compose_nothing_gives_the_typed_filter_unchanged():
    assert fl.compose_filter("") == ""
    assert fl.compose_filter("  level=ERROR AND x ") == "level=ERROR AND x"


def test_compose_levels_files_time_extras_and_typed_join_with_and():
    text = fl.compose_filter(
        "a OR b",
        levels=fl.ChipSet(hidden={"DEBUG", "ERROR", ""}),
        files=fl.ChipSet(hidden={"/logs/z.log", "/logs/A.log"}),
        time_from="2026-12-02 10:00",
        time_to="2026-12-02 10:30",
        extras=['message="*x*"'],
    )
    assert text == (
        '(a OR b) level!="ERROR" level!="" level!="DEBUG" '
        'file!="/logs/A.log" file!="/logs/z.log" '
        'time>="2026-12-02 10:00:00.000" time<="2026-12-02 10:30:59.999" '
        'message="*x*"'
    )
    E.parse(text)  # and it is a valid filter


def test_compose_without_typed_has_no_brackets():
    assert fl.compose_filter(levels=fl.ChipSet(hidden={"DEBUG"})) == 'level!="DEBUG"'


def test_levels_are_listed_most_severe_first():
    assert fl.level_order(["DEBUG", "ERROR", "", "INFO", "FATAL", "WARNING"]) == [
        "FATAL", "ERROR", "WARNING", "", "INFO", "DEBUG",
    ]


def test_compose_time_without_date_uses_the_newest_row():
    text = fl.compose_filter(time_from="10:30", time_to="10:45", newest="2026-12-02 11:00:00.000")
    assert text == 'time>="2026-12-02 10:30:00.000" time<="2026-12-02 10:45:59.999"'
    assert fl.resolve_bound("2026-12-01 08:00:05.5", None, True) == "2026-12-01 08:00:05.500"
    assert fl.resolve_bound("", "2026-12-02 11:00:00.000", True) is None


@pytest.mark.parametrize("text", ["yesterday", "25:00", "2026-13-01", "10:75"])
def test_compose_bad_time_is_a_plain_error(text):
    with pytest.raises(ValueError) as caught:
        fl.compose_filter(time_from=text, newest="2026-12-02 11:00:00.000")

    assert str(caught.value).startswith("From: ")
    assert "Traceback" not in str(caught.value)

    with pytest.raises(ValueError) as caught:
        fl.compose_filter(time_to=text, newest="2026-12-02 11:00:00.000")

    assert str(caught.value).startswith("To: ")


def test_compose_time_without_any_dated_row_is_a_plain_error():
    with pytest.raises(ValueError, match="no rows with a date"):
        fl.compose_filter(time_from="10:30", newest=None)


def test_has_click_filters():
    assert not fl.has_click_filters()
    assert not fl.has_click_filters(time_from="  ", time_to="")
    assert not fl.has_click_filters(fl.ChipSet(), fl.ChipSet())
    assert fl.has_click_filters(levels=fl.ChipSet(hidden={"X"}))
    assert fl.has_click_filters(files=fl.ChipSet(only={"f"}))
    assert fl.has_click_filters(time_to="10:00")
    assert fl.has_click_filters(extras=["x"])


def test_show_only():
    assert fl.show_only("B", {"A", "B", "C"}) == {"A", "C"}
    assert fl.show_only("B", {"B"}) == set()


# ---- right-click pieces ---------------------------------------------------------


def test_pick_text_prefers_a_selection_inside_the_message():
    message = "Registration failed for alice\nsecond line"
    assert fl.pick_text(message, "failed for") == "failed for"
    assert fl.pick_text(message, "not in the message") == "Registration failed for alice"
    assert fl.pick_text(message, "") == "Registration failed for alice"
    assert fl.pick_text("\n\n  first real line \nmore", None) == "first real line"
    assert fl.pick_text(None, "") == ""
    assert fl.pick_text("", "") == ""


def test_pick_text_is_capped():
    assert len(fl.pick_text("x" * 5000)) == fl.MAX_PICK_CHARS
    assert len(fl.pick_text("whole", "y" * 5000 + "whole")) <= fl.MAX_PICK_CHARS


def test_multi_line_selection_uses_its_first_line_that_is_in_the_message():
    message = "line one\nline two"
    assert fl.pick_text(message, "line one\nline two") == "line one"


def test_file_labels_are_names_and_tell_equal_names_apart():
    labels = fl.file_labels(["C:\\logs\\a.log", "/var/log/b.log", "/x/one/c.log", "/x/two/c.log"])
    assert labels["C:\\logs\\a.log"] == "a.log"
    assert labels["/var/log/b.log"] == "b.log"
    assert labels["/x/one/c.log"] == "one/c.log"
    assert labels["/x/two/c.log"] == "two/c.log"


def test_marker_names_and_colors():
    assert fl.marker_name("a.log") == "a_log"
    assert fl.marker_name("") == "none"
    assert fl.level_color("ERROR") == "negative"
    assert fl.level_color("warn") == "warning"
    assert fl.level_color("DEBUG") == "grey-7"
    assert fl.level_label("") == "(no level)"


def test_minutes_back_counts_from_the_given_time():
    assert fl.minutes_back("2026-12-02 10:15:03.123", 15) == "2026-12-02 10:00:03.123"
    assert fl.minutes_back("2026-12-02 00:10:00.000", 60) == "2026-12-01 23:10:00.000"
    assert fl.minutes_back("2026-12-02 10:15:03.123", 24 * 60) == "2026-12-01 10:15:03.123"
    assert fl.minutes_back("2026-12-02 10:15:03", 1) == "2026-12-02 10:14:03.000"


# ---- the session: facets, newest time, one row ------------------------------------


@pytest.fixture
def session(tmp_path):
    s = LogSession.for_app(tmp_path / "app")
    yield s
    s.close()


def _rows(session):
    session.db.insert([
        ("2026-12-02 10:00:00.000", "INFO", "C:\\logs\\a.log", "one"),
        ("2026-12-02 10:00:01.000", "ERROR", "C:\\logs\\a.log", "two"),
        ("2026-12-02 10:00:02.000", "ERROR", "/logs/b.log", "three"),
        ("2026-12-02 10:00:03.000", "DEBUG", "/logs/b.log", "four"),
        ("2026-12-02 10:00:04.000", None, "/logs/b.log", "five"),
        (None, "WARNING", "/logs/b.log", "no time"),
        ("2026-12-02 12:00:00.000", "FATAL", "/logs/c.log", "late"),
    ])


def test_facets_count_levels_and_files_in_one_pass(session):
    _rows(session)
    result = session.facets()
    assert result.ok
    assert result.levels == [
        ("FATAL", 1), ("ERROR", 2), ("WARNING", 1), ("", 1), ("INFO", 1), ("DEBUG", 1),
    ]
    assert result.files == [
        ("C:\\logs\\a.log", 2), ("/logs/b.log", 4), ("/logs/c.log", 1),
    ]


def test_facets_of_nothing(session):
    result = session.facets()
    assert result.ok and result.levels == [] and result.files == []


def test_facets_do_not_follow_the_filter(session):
    _rows(session)
    assert session.count('level="ERROR"').total == 2
    assert sum(n for _, n in session.facets().levels) == 7


def test_newest_time_is_the_newest_dated_row(session):
    assert session.newest_time() is None
    session.db.insert([(None, "INFO", "a.log", "no time")])
    assert session.newest_time() is None
    _rows(session)
    assert session.newest_time() == "2026-12-02 12:00:00.000"


def test_newest_time_ignores_times_without_a_date(session):
    session.db.insert([
        ("2026-12-02 10:00:00.000", "INFO", "a.log", "dated"),
        ("23:59:59.000", "INFO", "a.log", "time only"),
        ("zzz", "INFO", "a.log", "junk"),
    ])
    assert session.newest_time() == "2026-12-02 10:00:00.000"


def test_last_n_minutes_is_measured_from_the_newest_row_not_the_clock(session):
    _rows(session)
    newest = session.newest_time()
    start = fl.minutes_back(newest, 15)
    assert start == "2026-12-02 11:45:00.000"
    text = fl.compose_filter(time_from=start, newest=newest)
    assert [r["message"] for r in session.search(text).rows] == ["late"]
    wide = fl.compose_filter(time_from=fl.minutes_back(newest, 24 * 60), newest=newest)
    assert session.count(wide).total == 6  # the row with no time never matches


def test_time_range_through_the_session(session):
    _rows(session)
    text = fl.compose_filter(time_from="10:00:01", time_to="10:00:03", newest=session.newest_time())
    assert [r["message"] for r in session.search(text, order="asc").rows] == ["two", "three", "four"]


def test_row_by_id(session):
    _rows(session)
    first = session.search("message=one").rows[0]
    row = session.row_by_id(first["id"])
    assert row == {
        "time": "2026-12-02 10:00:00.000",
        "level": "INFO",
        "file": "a.log",
        "source": "C:\\logs\\a.log",
        "message": "one",
    }
    assert session.row_by_id(10**9) is None
    assert session.row_by_id("x") is None
    assert session.row_by_id(None) is None


def test_check_filter_gives_the_plain_message_or_none(session):
    assert session.check_filter("") is None
    assert session.check_filter("level=ERROR AND x") is None
    assert "ends with AND" in session.check_filter("level=ERROR AND")
    assert session.check_filter(None) is None


def test_clear_resets_the_composition():
    # "Clear filters" is "nothing hidden, no range, no extras, no typed text"
    assert fl.compose_filter("", fl.ChipSet(), fl.ChipSet(), "", "", ()) == ""
    assert not fl.has_click_filters(fl.ChipSet(), fl.ChipSet(), "", "", ())


def test_every_composed_filter_of_hostile_values_is_accepted_by_the_session(session):
    _rows(session)

    for text in HOSTILE:
        composed = fl.compose_filter(
            levels=fl.ChipSet(hidden={text}), files=fl.ChipSet(only={text}),
            extras=[fl.contains_clause(text, negate=True)],
        )
        assert session.check_filter(composed) is None, text
        assert session.search(composed).ok, text


def test_filter_syntax_error_is_still_raised_for_unquoted_text():
    # the reason for quoting: the same text unquoted is read as syntax
    with pytest.raises(FilterSyntaxError):
        E.parse("message=*a" + '"' + " OR (*")
