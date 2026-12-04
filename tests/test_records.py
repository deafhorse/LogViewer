# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Step 3.2: records mode (logview only; logp.py has none of this).

Line numbers, extra JSON fields, continuation lines joined to the record
above, JSON epoch times.  Records mode is on only for the app
(``LogSession.for_app``); everything here builds it explicitly, and one test
proves that the default stays the old behaviour.  Synthetic files in tmp_path.
"""

import gzip
import json
import sqlite3
import zipfile
from datetime import datetime
from pathlib import Path

import pytest

from logview.core.parsers import JSONLogParser, ParserRegistry, timestamps
from logview.core.storage import Database, sanitize_row
from logview.services import ingest as ingest_mod
from logview.services.ingest import Ingest
from logview.services.session import LogSession

WAIT = 15
DATA = Path(__file__).parent / "data"

JAVA_TRACE = (
    "2026-12-02 10:15:03,123 ERROR [main] com.example.App - request failed\n"
    "java.lang.IllegalStateException: bad state\n"
    "\tat com.example.Foo.bar(Foo.java:10)\n"
    "\tat com.example.Main.main(Main.java:5)\n"
    "Caused by: java.io.IOException: disk\n"
    "\t... 2 more\n"
    "2026-12-02 10:15:04,000 INFO [main] com.example.App - next\n"
)

PYTHON_TRACE = (
    "2026-12-02 10:20:00,500 ERROR worker crashed\n"
    "Traceback (most recent call last):\n"
    '  File "/srv/app/worker.py", line 3, in run\n'
    "    raise ValueError('x')\n"
    "ValueError: x\n"
    "2026-12-02 10:20:01,000 INFO worker restarted\n"
)


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "t.db", records=True)
    yield database
    database.close()


@pytest.fixture
def registry(tmp_path):
    return ParserRegistry(tmp_path / "plugins")


@pytest.fixture
def ingest(db, registry):
    return Ingest(db, registry, records=True)


def write(path, text):
    # newline="" keeps the text exactly as written
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)

    return path


def load(ingest, paths, parser="Auto Detect"):
    ingest.add([str(p) for p in paths], parser)
    assert ingest.wait_idle(WAIT)


def rows(db):
    return [tuple(r) for r in db.query(
        "SELECT timestamp, level, message, line, extra FROM logs ORDER BY id"
    )[1]]


def tail_pass(ingest, monkeypatch):
    """Run exactly one polling pass of ``tail``."""
    state = {"on": True}

    def stop(_seconds):
        state["on"] = False

    monkeypatch.setattr(ingest_mod, "time", type("T", (), {"sleep": staticmethod(stop)}))
    ingest.live_tail = lambda: state["on"]
    ingest.tail()


# ---------------------------------------------------------------------------
# 1. continuation lines
# ---------------------------------------------------------------------------


def test_java_stack_trace_is_one_row(tmp_path, ingest, db):
    path = write(tmp_path / "java.log", JAVA_TRACE)
    load(ingest, [path])
    found = rows(db)

    assert len(found) == 2
    first, second = found
    assert first[0] == "2026-12-02 10:15:03.123"
    assert first[1] == "ERROR"
    assert first[2].split("\n") == JAVA_TRACE.split("\n")[:6]
    assert first[3] == 1
    assert second[2].endswith("com.example.App - next")
    assert second[3] == 7


def test_python_traceback_is_one_row(tmp_path, ingest, db):
    path = write(tmp_path / "py.log", PYTHON_TRACE)
    load(ingest, [path])
    found = rows(db)

    assert [r[3] for r in found] == [1, 6]
    assert found[0][2].count("\n") == 4
    assert found[0][2].endswith("ValueError: x")
    assert found[0][1] == "ERROR"


def test_sip_dump_block_is_joined(tmp_path, ingest, db):
    load(ingest, [DATA / "asterisk.log"])
    found = rows(db)
    dumps = [r for r in found if "<--- SIP read" in r[2]]

    assert len(dumps) == 1
    assert dumps[0][2].count("\n") == 5  # the ERROR line + 5 dump lines
    assert dumps[0][1] == "ERROR"
    assert dumps[0][3] == 8
    assert len(found) == 11  # 16 rows without joining, 5 lines joined
    # a blank line before a later record is no row and no part of a record
    assert all(r[2].strip() for r in found)
    assert [r[3] for r in found][-2:] == [15, 17]


def test_lines_before_the_first_timed_record_stay_separate(tmp_path, ingest, db):
    path = write(
        tmp_path / "lead.log",
        "    orphan line one\n"
        "    orphan line two\n"
        "2026-12-02 10:15:03 INFO first\n"
        "    detail of first\n",
    )
    load(ingest, [path])
    found = rows(db)

    assert [(r[0], r[2], r[3]) for r in found] == [
        (None, "    orphan line one", 1),
        (None, "    orphan line two", 2),
        ("2026-12-02 10:15:03.000", "2026-12-02 10:15:03 INFO first\n    detail of first", 3),
    ]


def test_join_works_across_chunk_and_batch_boundaries(tmp_path, ingest, db, monkeypatch):
    monkeypatch.setattr(ingest_mod, "CHUNK_SIZE", 2)
    monkeypatch.setattr(ingest_mod, "BATCH_SIZE", 3)
    lines = ["2026-12-02 10:00:00 ERROR head"]
    lines += [f"  frame {i}" for i in range(11)]
    lines += ["2026-12-02 10:00:01 INFO tail"]
    path = write(tmp_path / "chunks.log", "\n".join(lines) + "\n")
    load(ingest, [path])
    found = rows(db)

    assert len(found) == 2
    assert found[0][2].split("\n") == lines[:12]
    assert found[1][3] == 13


def test_blank_lines_inside_a_record_are_dropped(tmp_path, ingest, db):
    path = write(
        tmp_path / "blank.log",
        "2026-12-02 10:00:00 INFO a\n\n   \n  more\n2026-12-02 10:00:01 INFO b\n",
    )
    load(ingest, [path])
    found = rows(db)

    assert [r[2] for r in found] == ["2026-12-02 10:00:00 INFO a\n  more", "2026-12-02 10:00:01 INFO b"]
    assert found[1][3] == 5


def test_line_cap_starts_a_new_row_without_time(tmp_path, ingest, db):
    lines = ["2026-12-02 10:00:00 ERROR huge"] + [f"  frame {i}" for i in range(600)]
    lines += ["2026-12-02 10:00:01 INFO after"]
    path = write(tmp_path / "cap.log", "\n".join(lines) + "\n")
    load(ingest, [path])
    found = rows(db)

    assert len(found) == 3
    assert found[0][3] == 1
    assert found[0][2].count("\n") == ingest_mod.MAX_RECORD_LINES - 1
    assert found[1][0] is None
    assert found[1][3] == ingest_mod.MAX_RECORD_LINES + 1
    assert found[1][2].count("\n") == 100  # lines 501-601: 101 lines in one row
    assert found[2][2].endswith("after")


def test_size_cap_starts_a_new_row_without_time(tmp_path, ingest, db, monkeypatch):
    monkeypatch.setattr(ingest_mod, "MAX_RECORD_CHARS", 100)
    lines = ["2026-12-02 10:00:00 ERROR big"] + ["x" * 40] * 4
    path = write(tmp_path / "size.log", "\n".join(lines) + "\n")
    load(ingest, [path])
    found = rows(db)

    # 29 + 40 fits; the next 40 would reach 100: a new row, which fills the same way
    assert [(r[0] is None, r[2].count("\n") + 1, r[3]) for r in found] == [
        (False, 2, 1),
        (True, 2, 3),
        (True, 1, 5),
    ]


def test_unreadable_line_is_its_own_row_and_ends_the_record():
    def parse_record(line, source):
        if "BOOM" in line:
            raise RuntimeError("boom")

        if line.startswith("2026"):
            return ("2026-12-02 10:00:00.000", "INFO", source, line.rstrip(chr(10))), None, False

        return (None, "INFO", source, line.rstrip(chr(10))), None, False

    bad = []
    state = [0]
    lines = [x + chr(10) for x in ["2026-12-02 a", "  c1", "BOOM", "  c2", "2026-12-02 b"]]
    out = list(ingest_mod._record_rows(parse_record, [lines], "s", lambda: bad.append(1), state))

    # "BOOM" is a plain row of its own; "  c2" has no open record above it
    assert [(r[3], r[4]) for r in out] == [
        ("2026-12-02 a\n  c1", 1),
        ("BOOM", 3),
        ("  c2", 4),
        ("2026-12-02 b", 5),
    ]
    assert len(bad) == 1
    assert state[0] == 5


# ---------------------------------------------------------------------------
# 2. line numbers: compressed files, zip members, tail
# ---------------------------------------------------------------------------


def test_gz_line_numbers(tmp_path, ingest, db):
    path = tmp_path / "a.log.gz"

    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        handle.write(JAVA_TRACE)

    load(ingest, [path])

    assert [r[3] for r in rows(db)] == [1, 7]


def test_zip_member_line_numbers_restart_and_records_do_not_join(tmp_path, ingest, db):
    path = tmp_path / "pack.zip"

    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("one.log", "2026-12-02 10:00:00 INFO a\n  more a\n2026-12-02 10:00:01 INFO b\n")
        archive.writestr("skip.bin", "x\n")
        archive.writestr("two.log", "  stray first\n2026-12-02 10:00:02 INFO c\n")

    load(ingest, [path])
    found = rows(db)

    assert [(r[2], r[3]) for r in found] == [
        ("2026-12-02 10:00:00 INFO a\n  more a", 1),
        ("2026-12-02 10:00:01 INFO b", 3),
        ("  stray first", 1),  # a new member: nothing above to join to
        ("2026-12-02 10:00:02 INFO c", 2),
    ]


def test_tail_continues_line_numbers_and_closes_the_record(tmp_path, ingest, db, monkeypatch):
    path = write(tmp_path / "live.log", "2026-12-02 10:00:00 INFO a\n  detail\n")
    load(ingest, [path])
    assert ingest.line_counts[str(path)] == 2

    with open(path, "a", encoding="utf-8", newline="") as handle:
        handle.write("2026-12-02 10:00:05 ERROR b\n  b detail 1\n  b detail 2\n")

    tail_pass(ingest, monkeypatch)
    found = rows(db)

    assert [(r[2], r[3]) for r in found] == [
        ("2026-12-02 10:00:00 INFO a\n  detail", 1),
        ("2026-12-02 10:00:05 ERROR b\n  b detail 1\n  b detail 2", 3),
    ]
    assert ingest.line_counts[str(path)] == 5

    # a continuation that arrives in a later read is a row of its own
    with open(path, "a", encoding="utf-8", newline="") as handle:
        handle.write("  b detail 3\n2026-12-02 10:00:09 INFO c\n")

    tail_pass(ingest, monkeypatch)
    found = rows(db)

    assert [(r[0], r[2], r[3]) for r in found[2:]] == [
        (None, "  b detail 3", 6),
        ("2026-12-02 10:00:09.000", "2026-12-02 10:00:09 INFO c", 7),
    ]


def test_reload_numbers_lines_again_from_one(tmp_path, ingest, db):
    path = write(tmp_path / "again.log", "2026-12-02 10:00:00 INFO a\n  x\n")
    load(ingest, [path])
    ingest.load([str(path)])
    assert ingest.wait_idle(WAIT)

    assert [r[3] for r in rows(db)] == [1]


# ---------------------------------------------------------------------------
# 3. JSON: extra fields and epoch times
# ---------------------------------------------------------------------------


def test_json_extra_fields(tmp_path, ingest, db):
    path = write(
        tmp_path / "j.log",
        '{"time":"2026-12-02T10:15:03Z","level":"error","msg":"m","user":"alice","n":3,"ip":"192.0.2.1"}\n'
        '{"time":"2026-12-02T10:15:04Z","level":"info","message":"plain"}\n'
        '{"time":"2026-12-02T10:15:05Z","msg":"nested","ctx":{"a":[1,2],"b":null},"text":"ä"}\n',
    )
    load(ingest, [path])
    found = rows(db)

    assert [r[3] for r in found] == [1, 2, 3]
    assert found[0][4] == '{"user":"alice","n":3,"ip":"192.0.2.1"}'
    assert json.loads(found[0][4]) == {"user": "alice", "n": 3, "ip": "192.0.2.1"}
    assert found[1][4] is None
    assert json.loads(found[2][4]) == {"ctx": {"a": [1, 2], "b": None}, "text": "ä"}


def test_json_lines_are_complete_records(tmp_path, ingest, db):
    path = write(
        tmp_path / "mixed.log",
        '{"time":"2026-12-02T10:15:03Z","msg":"first"}\n'
        "stray text after json\n"
        '{"msg":"no time"}\n'
        "2026-12-02 10:15:09 INFO text record\n"
        '  {"looks": "like json but is a continuation"}\n',
    )
    load(ingest, [path])
    found = rows(db)

    # the JSON line without a time keeps its own row; the indented JSON object
    # after the text record is a JSON line too (a record of its own)
    assert [(r[0], r[2], r[3]) for r in found] == [
        ("2026-12-02 10:15:03.000", "first", 1),
        (None, "stray text after json", 2),
        (None, "no time", 3),
        ("2026-12-02 10:15:09.000", "2026-12-02 10:15:09 INFO text record", 4),
        (None, '  {"looks": "like json but is a continuation"}', 5),
    ]


def local(seconds, millis):
    return datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M:%S") + f".{millis:03d}"


@pytest.mark.parametrize("value, millis, text", [
    (1764670508, 0, "seconds"),
    (1764670508.25, 250, "float seconds"),
    (1764670508123, 123, "milliseconds"),
    (1764670508123456, 123, "microseconds"),
    (1764670508123456789, 123, "nanoseconds"),
])
def test_epoch_numbers_become_local_times(value, millis, text):
    assert timestamps.epoch_to_canonical(value) == local(1764670508, millis), text


@pytest.mark.parametrize("value", [
    0, 123, 1.5, -1764670508, 946684799, 4133980800,  # outside 2000-2100
    12345678901234567,  # no unit gives a year in range
    True, False, None, "1764670508", float("nan"), float("inf"), [1], {"a": 1},
    99999999999999999999,
])
def test_numbers_outside_the_rule_are_not_times(value):
    assert timestamps.epoch_to_canonical(value) is None


def test_epoch_in_records_mode_only(tmp_path, ingest, db):
    path = write(
        tmp_path / "epoch.log",
        '{"time": 1764670508, "msg": "s"}\n'
        '{"time": 1764670508123, "msg": "ms"}\n'
        '{"timestamp": 1764670508123456, "msg": "us"}\n'
        '{"@timestamp": 1764670508123456789, "msg": "ns"}\n'
        '{"time": 123, "msg": "small"}\n'
        '{"time": "1764670508", "msg": "text"}\n'
        '{"time": 99999999999999999999, "msg": "huge"}\n',
    )
    load(ingest, [path])
    found = rows(db)

    assert found[0][0] == local(1764670508, 0)
    assert found[1][0] == local(1764670508, 123)
    assert found[2][0] == local(1764670508, 123)
    assert found[3][0] == local(1764670508, 123)
    # other numbers keep the 3.5b rule: stored as they are or empty + note
    assert found[4][0] == "123"  # (the column is TEXT)
    assert found[5][0] == "1764670508"
    assert found[6][0] is None
    assert found[6][2].endswith("[time: 99999999999999999999]")

    # the plain parser (default mode, plugins, dual-run tests) is unchanged
    parser = JSONLogParser()
    assert parser.parse('{"time": 1764670508, "msg": "s"}', "s")[0] == 1764670508
    assert parser.parse_record('{"time": 1764670508, "msg": "s"}', "s")[0][0] == local(1764670508, 0)


# ---------------------------------------------------------------------------
# 4. records mode off, old databases, storage
# ---------------------------------------------------------------------------


def test_records_mode_off_keeps_the_old_behaviour(tmp_path, registry):
    database = Database(tmp_path / "old.db")

    try:
        ingest = Ingest(database, registry)
        path = write(tmp_path / "java.log", JAVA_TRACE)
        load(ingest, [path])
        columns = [r[1] for r in database.query("PRAGMA table_info(logs)")[1]]
        count = database.query("SELECT COUNT(*) FROM logs")[1][0][0]
        epoch = Ingest(database, registry)
        write(tmp_path / "e.log", '{"time": 1764670508, "msg": "s"}\n')
        load(epoch, [tmp_path / "e.log"])
        stored = database.query(
            "SELECT timestamp FROM logs WHERE message = 's'"
        )[1][0][0]

        assert columns == ["id", "timestamp", "level", "source", "message"]
        assert count == 7  # every line is its own row
        assert stored == "1764670508"  # the old rule: stored as it is (TEXT column)
        assert ingest.line_counts == {}
    finally:
        database.close()


def test_old_database_gets_the_new_columns(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE logs (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT,"
        " level TEXT, source TEXT, message TEXT);"
        "INSERT INTO logs (timestamp, level, source, message) VALUES ('t', 'INFO', 's', 'old');"
    )
    conn.commit()
    conn.close()

    for _ in range(2):  # opening it again must not fail
        database = Database(path, records=True)

        try:
            columns = [r[1] for r in database.query("PRAGMA table_info(logs)")[1]]
            # S10 adds raw_timestamp after the existing records columns.
            assert columns[-3:] == ["line", "extra", "raw_timestamp"]
            assert database.query("SELECT message, line, extra FROM logs")[1][0][:] == ("old", None, None)
        finally:
            database.close()

    database = Database(path, records=True, fast=True)

    try:
        database.insert([("t2", "INFO", "s", "new", 7, '{"a":1}')])
        _, found = database.read_query("SELECT message, line, extra FROM logs ORDER BY id")
        assert [tuple(r) for r in found] == [("old", None, None), ("new", 7, '{"a":1}')]
    finally:
        database.close()


def test_sanitize_row_in_records_mode():
    assert sanitize_row(("t", "INFO", "s", "m", 5, "{}"), True) == ("t", "INFO", "s", "m", 5, "{}")
    assert sanitize_row(("t", "INFO", "s", "m"), True) == ("t", "INFO", "s", "m", None, None)
    assert sanitize_row(("t", "INFO", "s", "m", "x", 3), True) == ("t", "INFO", "s", "m", None, "3")
    assert sanitize_row("abc", True) == (None, "INFO", "", "abc", None, None)
    assert sanitize_row(("t", "INFO", "s", "m")) == ("t", "INFO", "s", "m")  # default: unchanged


def test_records_insert_survives_a_bad_value(db):
    repaired = db.insert([
        ("t", "INFO", "s", "ok", 1, None),
        ("t", "INFO", "s", "bad \ud800 text", 2, '{"x":"\ud800"}'),
        ("t", "INFO", "s", "four columns only"),
    ])

    assert repaired == 2  # the bad value and the 4-column row
    found = db.query("SELECT message, line FROM logs ORDER BY id")[1]
    assert [r[0] for r in found] == ["ok", "bad � text", "four columns only"]
    assert [r[1] for r in found] == [1, 2, None]


def test_plugin_with_its_own_parse_lines_gets_empty_record_fields(tmp_path, db):
    class Reg:
        def get(self, name):
            return Multi()

    class Multi:
        name = "Multi"

        def parse(self, line, source):
            return None

        def parse_lines(self, lines, source):
            for line in lines:
                if line.strip():
                    yield ("2026-12-02 10:00:00.000", "INFO", source, line.strip())

    ingest = Ingest(db, Reg(), records=True)
    path = write(tmp_path / "m.log", "a\n  b\n")
    load(ingest, [path], parser="Multi")

    assert [(r[2], r[3], r[4]) for r in rows(db)] == [("a", None, None), ("b", None, None)]


# ---------------------------------------------------------------------------
# 5. the session
# ---------------------------------------------------------------------------


def test_session_search_returns_the_record_fields(tmp_path):
    session = LogSession(tmp_path / "app", records=True)

    try:
        write(tmp_path / "j.log", JAVA_TRACE)
        write(tmp_path / "k.log", '{"time":"2026-12-02T10:15:30Z","msg":"j","user":"bob"}\n')
        session.ingest.add([str(tmp_path / "j.log"), str(tmp_path / "k.log")], "Auto Detect")
        assert session.ingest.wait_idle(WAIT)

        result = session.search("")
        assert result.ok
        assert all({"line", "extra"} <= set(r) for r in result.rows)
        by_file = {(r["file"], r["line"]): r for r in result.rows}
        assert by_file[("k.log", 1)]["extra"] == '{"user":"bob"}'
        assert by_file[("j.log", 7)]["extra"] is None
        assert by_file[("j.log", 1)]["message"].count("\n") == 5

        # filters see the whole joined message
        found = session.search("IOException")
        assert [r["line"] for r in found.rows] == [1]

        # jumping and the order switch still work
        for order in ("desc", "asc"):
            rows_ = session.search("", order=order).rows

            for index, row in enumerate(rows_):
                assert session.position_of_row("", order, row["time"], row["id"]).index == index
    finally:
        session.close()


def test_session_default_has_no_record_fields(tmp_path):
    session = LogSession(tmp_path / "app")

    try:
        write(tmp_path / "j.log", JAVA_TRACE)
        session.ingest.add([str(tmp_path / "j.log")], "Auto Detect")
        assert session.ingest.wait_idle(WAIT)
        result = session.search("")

        assert len(result.rows) == 7
        assert set(result.rows[0]) == {"id", "time", "level", "file", "source", "message"}
    finally:
        session.close()


def test_for_app_turns_records_on(tmp_path):
    session = LogSession.for_app(tmp_path / "app")

    try:
        assert session.db.records and session.ingest.records
    finally:
        session.close()


# ---------------------------------------------------------------------------
# 6. review fixes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("message", [None, b"bytes", 42])
def test_row_with_a_message_that_is_no_text_takes_no_continuation(message):
    def parse_record(line, source):
        if line.startswith("2026"):
            return ("2026-12-02 10:00:00.000", "INFO", source, message), None, False

        return (None, "INFO", source, line.rstrip(chr(10))), None, False

    out = list(ingest_mod._record_rows(
        parse_record, [["2026 head\n", "  more\n", "  more 2\n"]], "s", lambda: None, [0]
    ))

    assert [(r[3], r[4]) for r in out] == [(message, 1), ("  more", 2), ("  more 2", 3)]


def test_plugin_with_parse_lines_and_handles_bad_lines_is_not_bypassed(tmp_path, db):
    class Multi:
        name = "Multi"
        handles_bad_lines = True

        def parse(self, line, source):
            raise AssertionError("parse must not be used")

        def parse_lines(self, lines, source, on_bad_line=None):
            block = [line.strip() for line in lines if line.strip()]
            yield ("2026-12-02 10:00:00.000", "INFO", source, "\n".join(block))

    class Reg:
        def get(self, name):
            return Multi()

    path = write(tmp_path / "m.log", "first\nsecond\nthird\n")
    ingest = Ingest(db, Reg(), records=True)
    load(ingest, [path], parser="Multi")

    assert [(r[2], r[3], r[4]) for r in rows(db)] == [("first\nsecond\nthird", None, None)]


def test_joined_record_takes_the_most_severe_level(tmp_path, ingest, db):
    path = write(
        tmp_path / "lv.log",
        "2026-12-03 10:00:00 INFO start\n"
        "ERROR could not open file\n"
        "WARN something else\n"
        "FATAL: out of memory\n"
        "2026-12-03 10:00:01 DEBUG next\n"
        "WARNING careful\n"
        "ERROR: boom\n"
        "info only again\n",
    )
    load(ingest, [path])
    found = rows(db)

    assert [(r[1], r[3]) for r in found] == [("FATAL", 1), ("ERROR", 5)]
    assert found[0][2].count("\n") == 3


def test_plain_stack_lines_do_not_change_the_level(tmp_path, ingest, db):
    path = write(tmp_path / "plain.log", JAVA_TRACE + PYTHON_TRACE)
    load(ingest, [path])
    found = rows(db)

    assert [r[1] for r in found] == ["ERROR", "INFO", "ERROR", "INFO"]

    path = write(
        tmp_path / "keep.log",
        "2026-12-03 10:00:00 ERROR head\n  info text\n  DEBUG detail\n  trace x\n",
    )
    load(ingest, [path])
    assert rows(db)[-1][1] == "ERROR"


def test_level_escalation_with_the_cap(tmp_path, ingest, db):
    lines = ["2026-12-03 10:00:00 INFO head"] + ["  frame"] * 600
    lines[1] = "ERROR early"
    lines[550] = "FATAL late"
    path = write(tmp_path / "cap.log", "\n".join(lines) + "\n")
    load(ingest, [path])
    found = rows(db)

    # the first 500 lines hold the ERROR; a later FATAL joined the overflow row
    assert [(r[0] is None, r[1], r[3]) for r in found] == [
        (False, "ERROR", 1),
        (True, "FATAL", 501),
    ]


def test_load_ending_mid_line_keeps_the_line_number_for_tail(tmp_path, ingest, db, monkeypatch):
    path = write(
        tmp_path / "mid.log",
        "2026-12-02 10:00:00 INFO a\n2026-12-02 10:00:01 INFO b",
    )
    load(ingest, [path])
    assert ingest.line_counts[str(path)] == 1

    with open(path, "a", encoding="utf-8", newline="") as handle:
        handle.write(" rest of b\n2026-12-02 10:00:05 INFO c\n")

    tail_pass(ingest, monkeypatch)

    assert [(r[2], r[3]) for r in rows(db)] == [
        ("2026-12-02 10:00:00 INFO a", 1),
        ("2026-12-02 10:00:01 INFO b", 2),
        (" rest of b", 2),
        ("2026-12-02 10:00:05 INFO c", 3),
    ]


def test_tail_cut_giant_line_is_one_line_number(tmp_path, ingest, db, monkeypatch):
    path = write(tmp_path / "giant.log", "2026-12-02 10:00:00 INFO a\n")
    load(ingest, [path])
    monkeypatch.setattr(ingest_mod, "TAIL_READ_BYTES", 10)

    with open(path, "a", encoding="utf-8", newline="") as handle:
        handle.write("X" * 25 + "\n2026-12-02 10:00:09 INFO z\n")

    tail_pass(ingest, monkeypatch)
    found = rows(db)

    assert [r[3] for r in found if r[2].startswith("X")] == [2, 2, 2]
    assert [r[3] for r in found][-1] == 3
    assert ingest.line_counts[str(path)] == 3
