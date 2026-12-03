# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Step 3.5b: ingest correctness (logview only; logp.py has none of these).

One bad line never aborts a file, no duplicate rows, encodings and BOMs,
a partial last line, rotation, the year of year-less dates, tail safety.
Synthetic files in tmp_path only.
"""

import gzip
import os
import threading
import time
from datetime import datetime

import pytest

from logview.core.parsers import AutoParser, ParserRegistry
from logview.core.storage import FAST_PAGE_SIZE, Database, sanitize_row
from logview.services import ingest as ingest_mod
from logview.services.ingest import Ingest, bad_lines_text

WAIT = 15


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "t.db")
    yield database
    database.close()


@pytest.fixture
def registry(tmp_path):
    return ParserRegistry(tmp_path / "plugins")


@pytest.fixture
def notices():
    return []


@pytest.fixture
def ingest(db, registry, notices):
    return Ingest(db, registry, on_notice=notices.append)


def load(ingest, paths, parser="Auto Detect"):
    ingest.add([str(p) for p in paths], parser)
    assert ingest.wait_idle(WAIT)


def rows(db):
    return [tuple(r) for r in db.query(
        "SELECT timestamp, level, source, message FROM logs ORDER BY id")[1]]


def messages(db):
    return [r[3] for r in rows(db)]


def tail_pass(ingest, monkeypatch):
    """Run exactly one polling pass of ``tail``."""
    state = {"on": True}

    def stop(_seconds):
        state["on"] = False

    monkeypatch.setattr(ingest_mod, "time", type("T", (), {"sleep": staticmethod(stop)}))
    ingest.live_tail = lambda: state["on"]
    ingest.tail()


# ---------------------------------------------------------------------------
# 1. one bad line never aborts a file
# ---------------------------------------------------------------------------


class Boom(AutoParser):
    """Auto Detect that raises on every line containing BOOM."""

    def parse(self, line, source):
        if "BOOM" in line:
            raise ValueError("cannot parse")

        return super().parse(line, source)


class BoomText:
    """A plugin-style parser (parse only) that raises on BOOM lines."""

    name = "BoomText"

    def parse(self, line, source):
        if "BOOM" in line:
            raise ValueError("cannot parse")

        return ("2026-12-02 10:00:00.000", "INFO", source, line.rstrip("\r\n"))


def test_bad_line_becomes_plain_row_and_is_reported_once(db, registry, notices, tmp_path):
    registry.register(Boom())
    ingest = Ingest(db, registry, on_notice=notices.append)
    path = tmp_path / "app.log"
    path.write_text(
        "2026-12-02 10:00:00 INFO one\nBOOM two\n2026-12-02 10:00:01 INFO three\nBOOM four\n",
        encoding="utf-8",
    )
    load(ingest, [path], "Auto Detect")

    got = rows(db)
    assert [r[3] for r in got] == [
        "2026-12-02 10:00:00 INFO one", "BOOM two", "2026-12-02 10:00:01 INFO three", "BOOM four"]
    assert got[1][:3] == (None, "INFO", str(path))
    assert notices == ["app.log: 2 lines could not be read and were kept as plain text."]
    assert not ingest._cut and ingest.positions[str(path)] == path.stat().st_size


def test_bad_line_in_a_parse_only_parser(db, registry, notices, tmp_path):
    registry.register(BoomText())
    ingest = Ingest(db, registry, on_notice=notices.append)
    path = tmp_path / "x.log"
    path.write_text("a\nBOOM\nb\n", encoding="utf-8")
    load(ingest, [path], "BoomText")

    assert [(r[0], r[1], r[3]) for r in rows(db)] == [
        ("2026-12-02 10:00:00.000", "INFO", "a"),
        (None, "INFO", "BOOM"),
        ("2026-12-02 10:00:00.000", "INFO", "b"),
    ]
    assert notices == ["x.log: 1 line could not be read and was kept as plain text."]


def test_no_notice_for_a_clean_file(ingest, notices, tmp_path):
    path = tmp_path / "ok.log"
    path.write_text("2026-12-02 10:00:00 INFO fine\n", encoding="utf-8")
    load(ingest, [path])
    assert notices == []


def test_bad_lines_text():
    assert bad_lines_text("/x/app.log", 3) == (
        "app.log: 3 lines could not be read and were kept as plain text.")
    assert bad_lines_text("/x/app.log", 1) == (
        "app.log: 1 line could not be read and was kept as plain text.")


LONG_S = "\u017f"  # LATIN SMALL LETTER LONG S: matches "s" case-insensitively


@pytest.mark.parametrize("parser", ["Auto Detect", "Text", "Syslog", "Asterisk"])
def test_long_s_month_does_not_abort_the_file(db, registry, ingest, tmp_path, parser):
    path = tmp_path / "s.log"
    path.write_text(
        "Dec  2 10:15:03 host1 prog[1]: first\n"
        + LONG_S + "ep  2 10:15:03 host1 prog[1]: second\n"
        + "[" + LONG_S + "ep  2 10:15:03] NOTICE[1] third\n"
        + "Dec  2 10:15:04 host1 prog[1]: fourth\n",
        encoding="utf-8",
    )
    load(ingest, [path], parser)

    assert len(rows(db)) == 4 or parser in ("Syslog", "Asterisk")
    assert rows(db)[-1][0] in ("2026-12-02 10:15:04.000", None)
    assert rows(db)[0][0] == "2026-12-02 10:15:03.000"


def test_long_s_month_in_json_time(db, ingest, tmp_path):
    path = tmp_path / "j.jsonl"
    path.write_text(
        '{"time": "' + LONG_S + 'ep  2 10:15:03", "msg": "a"}\n{"msg": "b"}\n', encoding="utf-8")
    load(ingest, [path], "JSON")
    assert messages(db) == ["a", "b"]


JSON_CRASH_FILE = (
    '{"time": {"a": 1}, "msg": "object time"}\n'
    '{"time": [1], "msg": "list time"}\n'
    '{"time": 99999999999999999999, "msg": "huge time"}\n'
    '{"time": true, "msg": "bool time"}\n'
    '{"time": 1764670508, "msg": "epoch"}\n'
    '{"time": 1.5, "msg": "float"}\n'
    '{"msg": "\\ud800"}\n'
    '{"msg": "ok", "level": "\\udfff"}\n'
    '{"msg": "last"}\n'
)


def test_json_values_sqlite_cannot_store_lose_nothing(db, ingest, tmp_path):
    path = tmp_path / "bad.jsonl"
    path.write_text(JSON_CRASH_FILE, encoding="utf-8")
    load(ingest, [path], "JSON")

    got = rows(db)
    assert len(got) == 9
    # a value that is no time: no timestamp (it would sort above every real
    # date), the value stays visible in the message
    assert got[0][0] is None and got[0][3] == "object time [time: {'a': 1}]"
    assert got[1][0] is None and got[1][3] == "list time [time: [1]]"
    assert got[2][0] is None and got[2][3] == "huge time [time: 99999999999999999999]"
    assert got[3][0] is None and got[3][3] == "bool time [time: True]"
    assert got[4][0] == "1764670508"
    assert got[5][0] == "1.5"
    assert got[6][3] == "\ufffd"
    assert got[7][1] == "\ufffd"
    assert got[8][3] == "last"


def test_json_crash_file_through_auto_detect(db, ingest, tmp_path):
    path = tmp_path / "bad.jsonl"
    path.write_text(JSON_CRASH_FILE, encoding="utf-8")
    load(ingest, [path])
    assert len(rows(db)) == 9


def test_insert_keeps_every_row_that_can_be_stored(db):
    batch = [
        ("2026-12-02 10:00:00.000", "INFO", "s", "good 1"),
        ("2026-12-02 10:00:01.000", "INFO", "s", "bad \ud800 surrogate"),
        ({"a": 1}, "INFO", "s", "dict time"),
        (10 ** 30, "INFO", "s", "huge int"),
        ("only", "three", "values"),
        ("2026-12-02 10:00:02.000", "INFO", "s", "good 2"),
    ]
    repaired = db.insert(batch)

    assert repaired == 4
    got = rows(db)
    assert [r[3] for r in got] == [
        "good 1", "bad \ufffd surrogate", "dict time", "huge int", "('only', 'three', 'values')", "good 2"]
    assert got[2][0] == "{'a': 1}" and got[3][0] == str(10 ** 30)


def test_insert_batch_error_leaves_no_half_batch(db):
    # the failed fast path is rolled back, then every row is stored once
    db.insert([("t", "INFO", "s", "a"), ("t", "INFO", "s", "b\ud800")])
    assert [r[3] for r in rows(db)] == ["a", "b\ufffd"]


def test_good_batch_reports_zero_repairs(db):
    assert db.insert([("t", "INFO", "s", "a")]) == 0


def test_sanitize_row_always_gives_four_storable_values():
    assert sanitize_row(None) == (None, "INFO", "", "None")
    assert sanitize_row((1, 2.5, b"x", "\ud800")) == (1, 2.5, "b'x'", "\ufffd")


def test_repaired_rows_are_counted_in_the_notice(ingest, notices, tmp_path):
    path = tmp_path / "bad.jsonl"
    path.write_text(JSON_CRASH_FILE, encoding="utf-8")
    load(ingest, [path], "JSON")
    # only the two lone-surrogate rows need a repair (the times were made
    # storable by the parser)
    assert notices == [
        "bad.jsonl: 2 lines could not be read fully and were stored with replacements."]


# ---------------------------------------------------------------------------
# 2. no duplicate rows (B1, B14)
# ---------------------------------------------------------------------------


def test_adding_a_listed_file_again_loads_nothing(db, ingest, tmp_path):
    path = tmp_path / "a.log"
    path.write_text("INFO a\nINFO b\n", encoding="utf-8")
    load(ingest, [path])
    ingest.add([str(path)], "Auto Detect")
    assert ingest.wait_idle(WAIT)
    assert len(rows(db)) == 2 and ingest.sources == [str(path)]


def test_add_with_a_listed_and_a_new_file_loads_only_the_new_one(db, ingest, tmp_path):
    first = tmp_path / "a.log"
    second = tmp_path / "b.log"
    first.write_text("INFO a\n", encoding="utf-8")
    second.write_text("INFO b\n", encoding="utf-8")
    load(ingest, [first])
    load(ingest, [first, second])
    assert sorted(messages(db)) == ["INFO a", "INFO b"]


def test_reload_replaces_the_rows_of_that_file_only(db, ingest, tmp_path):
    first = tmp_path / "a.log"
    second = tmp_path / "b.log"
    first.write_text("INFO a1\nINFO a2\n", encoding="utf-8")
    second.write_text("INFO b1\n", encoding="utf-8")
    load(ingest, [first, second])

    first.write_text("INFO a1\nINFO a2\nINFO a3\n", encoding="utf-8")
    ingest.load([str(first)])
    assert ingest.wait_idle(WAIT)

    assert sorted(messages(db)) == ["INFO a1", "INFO a2", "INFO a3", "INFO b1"]
    assert ingest.positions[str(first)] == first.stat().st_size


def test_add_after_remove_all_without_clearing_the_db_does_not_duplicate(db, ingest, tmp_path):
    path = tmp_path / "a.log"
    path.write_text("INFO a\n", encoding="utf-8")
    load(ingest, [path])
    ingest.remove_all()
    load(ingest, [path])
    assert messages(db) == ["INFO a"]


# ---------------------------------------------------------------------------
# 3. encodings
# ---------------------------------------------------------------------------

LINES = "2026-12-02 10:00:00 INFO first \u00e4\u20ac\n2026-12-02 10:00:01 ERROR second\n"


def check_two_rows(db):
    got = rows(db)
    assert [r[0] for r in got] == ["2026-12-02 10:00:00.000", "2026-12-02 10:00:01.000"]
    assert [r[1] for r in got] == ["INFO", "ERROR"]
    assert got[0][3] == "2026-12-02 10:00:00 INFO first \u00e4\u20ac"


@pytest.mark.parametrize("name, data", [
    ("utf8.log", LINES.encode("utf-8")),
    ("utf8bom.log", b"\xef\xbb\xbf" + LINES.encode("utf-8")),
    ("utf16le.log", b"\xff\xfe" + LINES.encode("utf-16-le")),
    ("utf16be.log", b"\xfe\xff" + LINES.encode("utf-16-be")),
])
def test_bom_and_utf16_files_load_cleanly(db, ingest, tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data)
    load(ingest, [path])
    check_two_rows(db)


def test_compressed_utf16_and_bom_files(db, ingest, tmp_path):
    first = tmp_path / "a.log.gz"
    with gzip.open(first, "wb") as handle:
        handle.write(b"\xff\xfe" + LINES.encode("utf-16-le"))
    load(ingest, [first])
    check_two_rows(db)


def test_bad_bytes_are_replaced_and_never_crash(db, ingest, notices, tmp_path):
    path = tmp_path / "bad.log"
    path.write_bytes(b"2026-12-02 10:00:00 INFO ok \xff\xfe bad\nINFO next\n")
    load(ingest, [path])
    assert messages(db) == ["2026-12-02 10:00:00 INFO ok \ufffd\ufffd bad", "INFO next"]
    assert notices == []


def test_odd_utf16_length_does_not_crash(db, ingest, tmp_path):
    path = tmp_path / "odd.log"
    path.write_bytes(b"\xff\xfe" + "INFO a\n".encode("utf-16-le") + b"\x41")
    load(ingest, [path])
    assert messages(db)[0] == "INFO a"


# ---------------------------------------------------------------------------
# 4. partial last line
# ---------------------------------------------------------------------------


def test_load_stores_a_last_line_without_newline(db, ingest, tmp_path):
    path = tmp_path / "a.log"
    path.write_bytes(b"INFO one\nINFO two")
    load(ingest, [path])
    assert messages(db) == ["INFO one", "INFO two"]
    assert ingest.positions[str(path)] == path.stat().st_size


def test_tail_waits_for_the_newline_of_an_unfinished_line(db, ingest, monkeypatch, tmp_path):
    path = tmp_path / "live.log"
    path.write_bytes(b"INFO one\n")
    load(ingest, [path])
    start = path.stat().st_size

    with open(path, "ab") as handle:
        handle.write(b"INFO two\nERROR half")
    tail_pass(ingest, monkeypatch)
    assert messages(db) == ["INFO one", "INFO two"]
    assert ingest.positions[str(path)] == start + len(b"INFO two\n")

    with open(path, "ab") as handle:
        handle.write(b" a line\n")
    tail_pass(ingest, monkeypatch)
    assert messages(db) == ["INFO one", "INFO two", "ERROR half a line"]


def test_tail_reads_utf16_files(db, ingest, monkeypatch, tmp_path):
    path = tmp_path / "u16.log"
    path.write_bytes(b"\xff\xfe" + "INFO one\n".encode("utf-16-le"))
    load(ingest, [path])

    with open(path, "ab") as handle:
        handle.write("ERROR \u00e4 two\nINFO par".encode("utf-16-le"))
    tail_pass(ingest, monkeypatch)
    assert messages(db) == ["INFO one", "ERROR \u00e4 two"]

    with open(path, "ab") as handle:
        handle.write("tial\n".encode("utf-16-le"))
    tail_pass(ingest, monkeypatch)
    assert messages(db)[-1] == "INFO partial"


def test_tail_from_zero_skips_the_bom(db, ingest, monkeypatch, tmp_path):
    path = tmp_path / "bom.log"
    path.write_bytes(b"\xef\xbb\xbfINFO one\n")
    ingest.sources.append(str(path))
    ingest.parsers[str(path)] = "Auto Detect"
    ingest.positions[str(path)] = 0
    tail_pass(ingest, monkeypatch)
    assert messages(db) == ["INFO one"]


def test_tail_bad_line_is_kept_as_plain_text(db, registry, notices, monkeypatch, tmp_path):
    registry.register(BoomText())
    statuses = []
    ingest = Ingest(db, registry, on_notice=notices.append, on_status=statuses.append)
    path = tmp_path / "live.log"
    path.write_bytes(b"a\n")
    load(ingest, [path], "BoomText")

    with open(path, "ab") as handle:
        handle.write(b"BOOM\nb\n")
    tail_pass(ingest, monkeypatch)
    assert messages(db) == ["a", "BOOM", "b"]
    # tail reports on its own (status), never as a notice of some later load
    assert notices == []
    assert statuses[-1] == "live.log: 1 line could not be read and was kept as plain text."


# ---------------------------------------------------------------------------
# 5. rotation
# ---------------------------------------------------------------------------


def test_tail_reads_a_rotated_file_from_the_start(db, ingest, monkeypatch, tmp_path):
    path = tmp_path / "live.log"
    path.write_bytes(b"INFO old one\nINFO old two\nINFO old three\n")
    load(ingest, [path])
    path.write_bytes(b"INFO new\n")
    tail_pass(ingest, monkeypatch)
    assert messages(db)[-1] == "INFO new"
    assert ingest.positions[str(path)] == path.stat().st_size


def test_rotation_with_only_a_partial_line_still_resets_the_position(db, ingest, monkeypatch, tmp_path):
    path = tmp_path / "live.log"
    path.write_bytes(b"INFO old one\nINFO old two\n")
    load(ingest, [path])
    path.write_bytes(b"INFO ne")  # shorter, no newline yet
    tail_pass(ingest, monkeypatch)
    assert ingest.positions[str(path)] == 0
    path.write_bytes(b"INFO new line that is longer than the old file was\n")
    tail_pass(ingest, monkeypatch)
    assert messages(db)[-1] == "INFO new line that is longer than the old file was"


# ---------------------------------------------------------------------------
# 6. year of year-less dates
# ---------------------------------------------------------------------------


def test_year_comes_from_the_file_modification_time(db, ingest, monkeypatch, tmp_path):
    monkeypatch.setattr(ingest_mod, "file_reference_time", ingest_mod.mtime_reference)
    path = tmp_path / "old.log"
    path.write_text(
        "Dec 31 23:00:00 host1 prog[1]: late\nJan  2 01:00:00 host1 prog[1]: early\n",
        encoding="utf-8",
    )
    stamp = datetime(2024, 1, 5, 12, 0, 0).timestamp()
    os.utime(path, (stamp, stamp))
    load(ingest, [path])
    assert [r[0] for r in rows(db)] == ["2023-12-31 23:00:00.000", "2024-01-02 01:00:00.000"]


def test_year_from_mtime_applies_to_tail_too(db, ingest, monkeypatch, tmp_path):
    monkeypatch.setattr(ingest_mod, "file_reference_time", ingest_mod.mtime_reference)
    path = tmp_path / "live.log"
    path.write_text("Mar  3 10:00:00 h p[1]: one\n", encoding="utf-8")
    stamp = datetime(2021, 3, 4, 0, 0, 0).timestamp()
    os.utime(path, (stamp, stamp))
    load(ingest, [path])
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("Mar  3 10:00:05 h p[1]: two\n")
    os.utime(path, (stamp, stamp))
    tail_pass(ingest, monkeypatch)
    assert [r[0] for r in rows(db)] == ["2021-03-03 10:00:00.000", "2021-03-03 10:00:05.000"]


def test_the_reference_time_does_not_leak_to_other_threads(monkeypatch):
    from logview.core.parsers import timestamps

    seen = []
    with timestamps.reference_time(datetime(2001, 1, 1)):
        thread = threading.Thread(target=lambda: seen.append(timestamps.normalize("Jan  1 10:00:00")))
        thread.start()
        thread.join()
        assert timestamps.normalize("Jan  1 10:00:00") == "2001-01-01 10:00:00.000"

    assert seen == ["2026-01-01 10:00:00.000"]  # the pinned test clock
    assert timestamps.normalize("Jan  1 10:00:00") == "2026-01-01 10:00:00.000"


# ---------------------------------------------------------------------------
# 7. tail safety
# ---------------------------------------------------------------------------


def test_a_second_tail_call_returns_at_once_and_only_one_loop_runs(db, ingest, tmp_path):
    path = tmp_path / "live.log"
    path.write_bytes(b"INFO one\n")
    load(ingest, [path])
    live = {"on": True}
    ingest.live_tail = lambda: live["on"]
    passes = []
    original = ingest._tail_source

    def counting(source):
        passes.append(threading.current_thread().name)
        return original(source)

    ingest._tail_source = counting
    first = threading.Thread(target=ingest.tail, name="tail-1", daemon=True)
    first.start()
    assert wait_for(lambda: passes)

    started = time.monotonic()
    ingest.tail()  # second call: must not block, must not start a second loop
    assert time.monotonic() - started < 0.5

    live["on"] = False
    first.join(WAIT)
    assert not first.is_alive()
    assert set(passes) == {"tail-1"}


def test_tail_switched_off_and_on_again_keeps_exactly_one_loop(db, ingest, monkeypatch, tmp_path):
    path = tmp_path / "live.log"
    path.write_bytes(b"INFO one\n")
    load(ingest, [path])
    live = {"on": True}
    ingest.live_tail = lambda: live["on"]
    monkeypatch.setattr(ingest_mod, "TAIL_INTERVAL", 0.2)
    first = threading.Thread(target=ingest.tail, daemon=True)
    first.start()
    time.sleep(0.05)

    live["on"] = False
    time.sleep(0.02)
    live["on"] = True
    ingest.tail()  # the "second thread": returns at once

    with open(path, "ab") as handle:
        handle.write(b"INFO two\n")

    assert wait_for(lambda: messages(db) == ["INFO one", "INFO two"])
    live["on"] = False
    first.join(WAIT)
    assert not first.is_alive()
    assert messages(db) == ["INFO one", "INFO two"]


def wait_for(check, seconds=WAIT):
    end = time.monotonic() + seconds

    while time.monotonic() < end:
        if check():
            return True

        time.sleep(0.01)

    return check()


class Gated:
    """parse_lines that yields 30000 rows and waits at row 25000."""

    name = "Gated"

    def __init__(self):
        self.reached = threading.Event()
        self.gate = threading.Event()

    def parse(self, line, source):
        return None

    def parse_lines(self, lines, source):
        for number in range(30000):
            if number == 25000:
                self.reached.set()
                self.gate.wait(WAIT)

            yield ("2026-12-02 10:00:00.000", "INFO", source, f"row {number}")


def test_a_cut_file_is_not_tailed_until_it_is_loaded_completely(db, registry, monkeypatch, tmp_path):
    gated = Gated()
    registry.register(gated)
    ingest = Ingest(db, registry)
    path = tmp_path / "big.log"
    path.write_bytes(b"INFO a\nINFO b\n")
    ingest.add([str(path)], "Gated")
    assert gated.reached.wait(WAIT)
    ingest.cancel_load()
    gated.gate.set()
    assert ingest.wait_idle(WAIT)

    written = rows(db)
    assert 0 < len(written) < 30000
    assert str(path) in ingest.sources and str(path) not in ingest.positions

    tail_pass(ingest, monkeypatch)  # must not read the file from 0
    assert len(rows(db)) == len(written)

    # a finished reload makes it tail-able again, without duplicates
    registry.register(AutoParser())
    ingest.parsers[str(path)] = "Auto Detect"
    ingest.load([str(path)])
    assert ingest.wait_idle(WAIT)
    assert messages(db) == ["INFO a", "INFO b"]
    with open(path, "ab") as handle:
        handle.write(b"INFO c\n")
    tail_pass(ingest, monkeypatch)
    assert messages(db) == ["INFO a", "INFO b", "INFO c"]


def test_a_failed_file_is_not_tailed(db, registry, monkeypatch, tmp_path):
    class Broken:
        def lines(self, source):
            yield "INFO first\n"
            raise OSError("broken file")

    errors = []
    ingest = Ingest(db, registry, reader=Broken(), on_error=lambda title, msg: errors.append(title))
    path = tmp_path / "f.log"
    path.write_bytes(b"INFO a\n")
    load(ingest, [path], "Auto Detect")
    assert errors == ["Load Error"] and not ingest.positions
    assert messages(db) == ["INFO first"]  # read before the error: kept

    before = len(rows(db))
    ingest.parsers[str(path)] = "Auto Detect"
    tail_pass(ingest, monkeypatch)
    assert len(rows(db)) == before


def test_a_file_that_is_loading_is_not_tailed(db, registry, monkeypatch, tmp_path):
    gated = Gated()
    registry.register(gated)
    ingest = Ingest(db, registry)
    path = tmp_path / "big.log"
    path.write_bytes(b"INFO a\n")
    ingest.add([str(path)], "Gated")
    assert gated.reached.wait(WAIT)

    tail_pass(ingest, monkeypatch)
    assert str(path) not in ingest.positions
    assert not any(r[3] == "INFO a" for r in rows(db))

    gated.gate.set()
    assert ingest.wait_idle(WAIT)


# ---------------------------------------------------------------------------
# 8. long lines and the 3.8b storage tuning
# ---------------------------------------------------------------------------


def test_a_very_long_single_line_is_stored_whole(db, ingest, tmp_path):
    payload = "A" * 300_000
    line = f"2026-12-02 10:00:00 INFO start {payload}"
    path = tmp_path / "long.log"
    path.write_text(
        line + "\n2026-12-02 10:00:01 INFO next\n", encoding="utf-8"
    )
    load(ingest, [path])

    assert messages(db) == [line, "2026-12-02 10:00:01 INFO next"]


def test_batches_are_flushed_by_message_size_without_losing_rows(
    db, registry, monkeypatch, tmp_path
):
    limit = 5000
    monkeypatch.setattr(ingest_mod, "BATCH_CHARS", limit)
    batch_chars = []
    original_insert = db.insert

    def recording_insert(rows):
        batch = list(rows)
        batch_chars.append(
            sum(
                len(row[3])
                for row in batch
                if len(row) > 3 and isinstance(row[3], str)
            )
        )
        return original_insert(batch)

    db.insert = recording_insert
    ingest = Ingest(db, registry)
    payload = "y" * 1000
    lines = [
        f"2026-12-02 10:00:{i % 60:02d} INFO {i:05d} {payload}"
        for i in range(80)
    ]
    path = tmp_path / "big_rows.log"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    load(ingest, [path])

    assert messages(db) == lines
    assert len(batch_chars) > 1  # the 80 KB would be one batch without the guard
    assert max(batch_chars) <= 2 * limit


def test_batches_account_for_json_extra_fields(tmp_path, registry, monkeypatch):
    """Records mode keeps JSON extras in a separate column: multi-KB extras
    must count towards the memory limit too, not only the short message."""
    limit = 5000
    monkeypatch.setattr(ingest_mod, "BATCH_CHARS", limit)
    database = Database(tmp_path / "extras.db", records=True)
    batch_chars = []

    try:
        original_insert = database.insert

        def recording_insert(rows):
            batch = list(rows)
            batch_chars.append(
                sum(
                    len(row[3]) + len(row[5] or "")
                    for row in batch
                    if len(row) > 5
                )
            )
            return original_insert(batch)

        database.insert = recording_insert
        ingest = Ingest(database, registry, records=True)
        blob = "z" * 1000
        lines = [
            f'{{"timestamp": "2026-12-02 10:00:00", "msg": "{i:05d}", '
            f'"blob": "{blob}"}}'
            for i in range(80)
        ]
        path = tmp_path / "extras.jsonl"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        load(ingest, [path])

        assert database.query("SELECT COUNT(*) FROM logs")[1][0][0] == 80
    finally:
        database.close()

    assert len(batch_chars) > 1
    assert max(batch_chars) <= 2 * limit


def test_fast_storage_uses_big_pages_on_a_new_db_and_keeps_an_old_db(tmp_path):
    old_path = tmp_path / "old.db"
    old = Database(old_path)
    try:
        old_page_size = old.query("PRAGMA page_size")[1][0][0]
        old.insert([("2026-12-02 10:00:00.000", "INFO", "s", "one")])
    finally:
        old.close()

    new = Database(tmp_path / "new.db", fast=True)
    try:
        assert new.query("PRAGMA page_size")[1][0][0] == FAST_PAGE_SIZE
    finally:
        new.close()

    reopened = Database(old_path, fast=True)
    try:
        # the fast-mode pragma is a no-op for an existing database
        assert reopened.query("PRAGMA page_size")[1][0][0] == old_page_size
        reopened.insert([("2026-12-02 10:00:01.000", "INFO", "s", "two")])
        assert reopened.query("SELECT COUNT(*) FROM logs")[1][0][0] == 2
    finally:
        reopened.close()


def test_records_mode_writes_short_levels_out_in_full(tmp_path, registry):
    database = Database(tmp_path / "records.db", records=True)
    try:
        ingest = Ingest(database, registry, records=True)
        path = tmp_path / "levels.jsonl"
        path.write_text(
            '{"level": "warn", "msg": "a"}\n'
            '{"level": "ERR", "msg": "b"}\n'
            '{"level": "crit", "msg": "c"}\n'
            '{"level": "fatal", "msg": "d"}\n'
            '{"level": null, "msg": "nul \\u0000 here"}\n',
            encoding="utf-8",
        )
        load(ingest, [path])
        got = [
            tuple(row)
            for row in database.query(
                "SELECT level, message FROM logs ORDER BY id"
            )[1]
        ]
    finally:
        database.close()

    assert got == [
        ("WARNING", "a"),
        ("ERROR", "b"),
        ("CRITICAL", "c"),
        ("FATAL", "d"),
        ("INFO", "nul \ufffd here"),
    ]
