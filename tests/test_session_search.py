# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""LogSession: own logview.db, opt-in fresh start, search with plain-language errors."""

import sqlite3

import pytest

from logview.core import paths
from pathlib import Path

from logview.services.session import AlreadyRunningError, LogSession

ROWS = [
    ("2026-12-02 10:00:00.000", "INFO", "/logs/asterisk/full.log", "Registered 192.0.2.10"),
    ("2026-12-02 10:00:01.000", "ERROR", "/logs/asterisk/full.log", "Unable to reach 192.0.2.20"),
    ("2026-12-02 10:00:02.000", "WARNING", "C:\\logs\\syslog.log", "no route for 198.51.100.7"),
    ("2026-12-02 10:00:03.000", "ERROR", "C:\\logs\\syslog.log", "Failed password for alice"),
    ("2026-12-02 10:00:04.000", "INFO", "/logs/app.json", "100% done_ok"),
]


@pytest.fixture
def session(tmp_path):
    s = LogSession(tmp_path / "app", db_name="logview.db")
    s.db.insert(ROWS)
    yield s
    s.close()


def test_default_session_still_uses_logp_db(tmp_path):
    s = LogSession(tmp_path / "app")
    s.close()
    assert (tmp_path / "app" / "logp.db").is_file()
    assert not (tmp_path / "app" / "logview.db").exists()


def test_for_app_uses_logview_db_not_logp_db(tmp_path):
    app = tmp_path / "app"
    s = LogSession.for_app(app)
    s.close()

    assert paths.logview_db_file(app) == app / "logview.db"
    assert (app / "logview.db").is_file()
    assert not (app / "logp.db").exists()


def test_clear_on_start_empties_old_rows_and_never_touches_logp_db(tmp_path):
    # CHANGED for #6 / ADR-0003: for_app() keeps logview.db across restarts;
    # a fresh start is now the explicit clear_on_start=True.
    app = tmp_path / "app"

    old = LogSession(app)  # the Tk app's database
    old.db.insert(ROWS)
    old.close()
    logp_bytes = (app / "logp.db").read_bytes()

    first = LogSession.for_app(app)
    first.db.insert(ROWS)
    first.close()

    second = LogSession.for_app(app, clear_on_start=True)
    try:
        assert second.db.query("SELECT COUNT(*) FROM logs")[1][0][0] == 0
        assert second.search("").rows == []
    finally:
        second.close()

    assert (app / "logp.db").read_bytes() == logp_bytes
    check = LogSession(app)
    try:
        assert check.db.query("SELECT COUNT(*) FROM logs")[1][0][0] == len(ROWS)
    finally:
        check.close()


def test_fresh_db_false_keeps_rows(tmp_path):
    app = tmp_path / "app"
    a = LogSession(app, db_name="logview.db")
    a.db.insert(ROWS)
    a.close()

    b = LogSession(app, db_name="logview.db")
    try:
        assert len(b.search("").rows) == len(ROWS)
    finally:
        b.close()


def test_second_fresh_session_is_refused_and_first_rows_survive(tmp_path):
    app = tmp_path / "app"
    first = LogSession.for_app(app)
    first.db.insert(ROWS)
    try:
        with pytest.raises(AlreadyRunningError) as info:
            LogSession.for_app(app)

        assert "already running" in str(info.value)
        assert len(first.search("").rows) == len(ROWS)
    finally:
        first.close()

    again = LogSession.for_app(app)  # lock released by close()
    again.close()


def test_lock_held_by_another_process_blocks_start_and_deletes_nothing(tmp_path):
    import subprocess
    import sys

    app = tmp_path / "app"
    seed = LogSession(app, db_name="logview.db")
    seed.db.insert(ROWS)
    seed.close()

    code = (
        "import sys\n"
        "from logview.services.session import _InstanceLock\n"
        "l = _InstanceLock(sys.argv[1])\n"
        "print('locked', flush=True)\n"
        "sys.stdin.readline()\n"
    )
    root = str(Path(__file__).resolve().parent.parent)
    proc = subprocess.Popen(
        [sys.executable, "-c", code, str(app / "logview.lock")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=root,
    )
    try:
        assert proc.stdout.readline().strip() == "locked"
        with pytest.raises(AlreadyRunningError):
            LogSession.for_app(app)
        assert (app / "logview.db").stat().st_size > 0
    finally:
        proc.stdin.write("\n")
        proc.stdin.flush()
        proc.wait(timeout=10)

    check = LogSession(app, db_name="logview.db")
    try:
        assert len(check.search("").rows) == len(ROWS)
    finally:
        check.close()


def test_fresh_db_refused_for_any_other_name(tmp_path):
    app = tmp_path / "app"
    old = LogSession(app)
    old.db.insert(ROWS)
    old.close()

    with pytest.raises(ValueError, match="only allowed for logview.db"):
        LogSession(app, fresh_db=True)
    with pytest.raises(ValueError):
        LogSession(app, db_name="logp.db", fresh_db=True)

    check = LogSession(app)
    try:
        assert len(check.search("").rows) == len(ROWS)
    finally:
        check.close()


@pytest.mark.parametrize("name", ["../x.db", "sub/x.db", "..", ".", "/abs/x.db"])
def test_db_name_must_be_a_bare_file_name(tmp_path, name):
    with pytest.raises(ValueError, match="plain file name"):
        LogSession(tmp_path / "app", db_name=name)


def test_search_never_raises_on_odd_paging_values(session):
    assert session.search("", offset=float("inf")).error
    assert session.search("", limit=float("inf")).error
    assert session.search("", limit=float("nan")).error
    assert session.search("", offset=2**70).rows == []  # clamped
    assert len(session.search("", limit=2**70).rows) == len(ROWS)
    assert session.search("", offset=-5).ok
    assert session.search("", limit=-5).rows == []


def test_search_coerces_filter_text(session):
    assert len(session.search(None).rows) == 5
    assert len(session.search(123).rows) == 0
    assert session.search(["level=ERROR"]).error is None or session.search(["level=ERROR"]).error.startswith("The filter")


def test_doubled_operators_get_their_own_message(session):
    for text in ["level=ERROR AND AND level=INFO", "level=ERROR AND OR level=INFO"]:
        r = session.search(text)
        assert "AND / OR cannot follow each other" in r.error


def test_unknown_field_message_names_the_field(session):
    r = session.search("colour=red")
    assert "'colour' is not a known field" in r.error


def test_sqlite_error_has_plain_text_and_detail(session, monkeypatch):
    import sqlite3

    def boom(sql, params=()):
        raise sqlite3.OperationalError("near X: syntax error")

    monkeypatch.setattr(session.db, "query", boom)
    r = session.search("")
    assert "syntax error" not in r.error and "sqlite" not in r.error.lower()
    assert "syntax error" in r.detail


def test_deep_nesting_says_too_many_brackets(session):
    r = session.search("(" * 5000 + "a" + ")" * 5000)
    assert r.error is not None
    assert r.error.startswith("The filter could not be read")


def test_file_name_flavours():
    from logview.services.session import _file_name

    assert _file_name("C:\\logs\\a.log", windows=True) == "a.log"
    assert _file_name("C:/logs/a.log", windows=True) == "a.log"
    assert _file_name("/logs/a.log", windows=False) == "a.log"
    assert _file_name("/logs/a\\b.log", windows=False) == "a\\b.log"
    assert _file_name("", windows=False) == ""


def test_search_all_rows_newest_first(session):
    result = session.search("")
    assert result.ok and result.error is None
    assert [r["time"] for r in result.rows] == sorted(
        (r[0] for r in ROWS), reverse=True
    )
    first = result.rows[0]
    assert set(first) == {"id", "time", "level", "file", "source", "message"}
    assert first["file"] == "app.json"


def test_search_none_and_blank_mean_all(session):
    assert len(session.search(None).rows) == 5
    assert len(session.search("   ").rows) == 5


def test_search_file_name_from_both_path_styles(session):
    files = {r["file"] for r in session.search("").rows}
    assert files == {"full.log", "syslog.log", "app.json"}


def test_search_good_filters(session):
    r = session.search("level=ERROR")
    assert [x["message"] for x in r.rows] == [
        "Failed password for alice",
        "Unable to reach 192.0.2.20",
    ]

    r = session.search("level=ERROR AND source=*asterisk*")
    assert [x["message"] for x in r.rows] == ["Unable to reach 192.0.2.20"]

    r = session.search("198.51.100.7 OR alice")
    assert len(r.rows) == 2

    assert session.search("nothing-matches-this").rows == []


def test_search_values_are_bound_not_pasted_into_sql(session):
    r = session.search("message=\"x' OR 1=1 --\"")
    assert r.ok and r.rows == []
    r = session.search("level=\"INFO'; DROP TABLE logs; --\"")
    assert r.ok and r.rows == []
    assert len(session.search("").rows) == 5  # table still there


def test_search_offset_and_limit(session):
    all_rows = session.search("").rows

    assert session.search("", limit=2).rows == all_rows[:2]
    assert session.search("", offset=2, limit=2).rows == all_rows[2:4]
    assert session.search("", offset=4, limit=10).rows == all_rows[4:]
    assert session.search("", offset=99).rows == []
    assert session.search("", limit=0).rows == []
    assert session.search("level=ERROR", offset=1, limit=5).rows == (
        session.search("level=ERROR").rows[1:]
    )


def test_search_default_limit_is_the_10000_cap(tmp_path):
    s = LogSession(tmp_path / "app", db_name="logview.db")
    try:
        s.db.insert(
            [(f"2026-12-02 10:{i // 60 % 60:02d}:{i % 60:02d}.000", "INFO", "a", f"m{i}")
             for i in range(10_050)]
        )
        assert len(s.search("").rows) == 10_000
        assert len(s.search("", offset=10_000).rows) == 50
    finally:
        s.close()


def test_search_bad_offset_gives_error_not_crash(session):
    assert session.search("", offset="abc").error
    assert session.search("", limit=None).error


BAD_FILTERS = [
    ("level=ERROR AND", "something is missing at the end"),
    ("level=ERROR OR", "something is missing at the end"),
    ("(level=ERROR", "never closed"),
    ("level=", "no value after"),
    ("colour=red", "not a known field"),
    ("level=ERROR)", "wrong place"),
    ("level=ERROR AND AND level=INFO", None),
    ("!", "cannot use"),
    ("((((", None),
    ("= =", None),
    ("level=ERROR ) (", None),
]


@pytest.mark.parametrize("text,expect", BAD_FILTERS)
def test_search_bad_filters_return_plain_language_errors(session, text, expect):
    r = session.search(text)  # must not raise

    assert r.error is not None, f"{text!r} should be rejected"
    assert not r.ok and r.rows == []
    assert r.error.startswith("The filter could not be read")
    assert "Traceback" not in r.error and "Error(" not in r.error
    if expect:
        assert expect in r.error


def test_trailing_operator_message_wording(session):
    r = session.search("level=ERROR AND")
    assert r.error == (
        "The filter could not be read: something is missing at the end "
        "(after AND/OR or an opening bracket). Example: "
        "level=ERROR AND source=*asterisk*"
    )


def test_search_never_crashes_on_odd_text(session):
    for text in ["", "'", '"', "\\", "%", "_", "*", "(((", ")))", "a=b=c", "\x00",
                 "level!=", "!= =", "'unterminated", '"unterminated', "x" * 5000]:
        r = session.search(text)
        assert r.error is None or r.error.startswith("The filter could not be read")


def test_close_cancels_ingest_and_closes_db(tmp_path):
    s = LogSession(tmp_path / "app", db_name="logview.db")
    s.close()
    assert s.ingest.cancel_event.is_set()
    with pytest.raises(sqlite3.ProgrammingError):
        s.db.query("SELECT 1")
