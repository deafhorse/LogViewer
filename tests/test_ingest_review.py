# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Step 3.5b, after the independent review: damaged files, path spellings,
tail/loader races, plugin parsers, reloading of cut files.  Synthetic files."""

import gzip
import os
import threading
import time

import pytest

from logview.core.parsers import AutoParser, ParserRegistry
from logview.core.storage import Database
from logview.services import ingest as ingest_mod
from logview.services.ingest import Ingest

WAIT = 15


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "t.db")
    yield database
    database.close()


@pytest.fixture
def registry(tmp_path):
    return ParserRegistry(tmp_path / "plugins")


def rows(db):
    return [tuple(r) for r in db.query(
        "SELECT timestamp, level, source, message FROM logs ORDER BY id")[1]]


def messages(db):
    return [r[3] for r in rows(db)]


def load(ingest, paths, parser="Auto Detect"):
    ingest.add([str(p) for p in paths], parser)
    assert ingest.wait_idle(WAIT)


def wait_for(check, seconds=WAIT):
    end = time.monotonic() + seconds

    while time.monotonic() < end:
        if check():
            return True

        time.sleep(0.01)

    return check()


def tail_pass(ingest, monkeypatch):
    state = {"on": True}

    def stop(_seconds):
        state["on"] = False

    monkeypatch.setattr(ingest_mod, "time", type("T", (), {"sleep": staticmethod(stop)}))
    ingest.live_tail = lambda: state["on"]
    ingest.tail()


class Gated:
    """parse_lines: yields rows, waits at row ``stop_at`` until released."""

    name = "Gated"

    def __init__(self, stop_at=0, total=30000):
        self.stop_at = stop_at
        self.total = total
        self.reached = threading.Event()
        self.gate = threading.Event()

    def parse(self, line, source):
        return None

    def parse_lines(self, lines, source):
        for number in range(self.total):
            if number == self.stop_at:
                self.reached.set()
                self.gate.wait(WAIT)

            yield ("2026-12-02 10:00:00.000", "INFO", source, f"row {number}")


# ---- JSON values that are no time ------------------------------------------


def test_json_non_time_values_have_no_timestamp_and_stay_visible(db, registry, tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_text(
        '{"time": {"a": 1}, "msg": "m1"}\n'
        '{"time": NaN, "msg": "m2"}\n'
        '{"time": Infinity, "msg": "m3"}\n'
        '{"time": 123, "msg": "m4"}\n'
        '{"time": "2026-12-02T10:00:00Z", "msg": "m5"}\n',
        encoding="utf-8",
    )
    load(Ingest(db, registry), [path], "JSON")

    got = rows(db)
    assert [r[0] for r in got] == [None, None, None, "123", "2026-12-02 10:00:00.000"]
    assert got[0][3] == "m1 [time: {'a': 1}]"
    assert got[1][3] == "m2 [time: nan]"
    assert got[2][3] == "m3 [time: inf]"
    assert got[3][3] == "m4"


# ---- a damaged compressed file ---------------------------------------------


def test_truncated_gzip_keeps_what_was_read_and_reports_one_error(db, registry, tmp_path):
    import random

    rnd = random.Random(1)
    text = "".join(
        f"2026-12-02 10:00:00 INFO line {n} {rnd.random()}\n" for n in range(20000)
    )
    full = tmp_path / "full.log.gz"

    with gzip.open(full, "wb") as handle:
        handle.write(text.encode("utf-8"))

    data = full.read_bytes()
    cut = tmp_path / "cut.log.gz"
    cut.write_bytes(data[: len(data) // 2])

    errors = []
    ingest = Ingest(db, registry, on_error=lambda title, message: errors.append(message))
    load(ingest, [cut])

    got = messages(db)
    assert len(errors) == 1 and "cut.log.gz" in errors[0]
    assert 1000 < len(got) < 20000
    # what was stored is a clean prefix of the file
    assert got[:100] == [line for line in text.splitlines()[:100]]
    assert str(cut) not in ingest.positions
    assert not ingest.is_open(str(cut))  # a failed file is reloaded by add()


# ---- the same file under another spelling ----------------------------------


def test_other_spellings_of_a_listed_path_are_not_loaded_again(db, registry, tmp_path, monkeypatch):
    path = tmp_path / "a.log"
    path.write_text("INFO a\n", encoding="utf-8")
    ingest = Ingest(db, registry)
    load(ingest, [path])

    monkeypatch.chdir(tmp_path)
    spellings = [
        os.path.join(str(tmp_path), ".", "a.log"),
        os.path.join(str(tmp_path), "sub", "..", "a.log"),
        "a.log",
        str(path).replace(os.sep, "/"),
        str(path).upper(),  # a different file on Linux, the same one on Windows
    ]

    for text in spellings:
        if os.path.normcase(os.path.abspath(text)) != os.path.normcase(str(path)):
            continue

        assert ingest.is_open(text)
        load(ingest, [text])

    assert messages(db) == ["INFO a"]
    assert ingest.sources == [str(path)]  # the first spelling stays on show


def test_two_spellings_in_one_add_load_once(db, registry, tmp_path):
    path = tmp_path / "a.log"
    path.write_text("INFO a\n", encoding="utf-8")
    ingest = Ingest(db, registry)
    load(ingest, [path, os.path.join(str(tmp_path), ".", "a.log")])
    assert messages(db) == ["INFO a"] and len(ingest.sources) == 1


def test_load_of_another_spelling_replaces_the_rows_once(db, registry, tmp_path):
    path = tmp_path / "a.log"
    path.write_text("INFO a\n", encoding="utf-8")
    ingest = Ingest(db, registry)
    load(ingest, [path])
    ingest.load([os.path.join(str(tmp_path), ".", "a.log")])
    assert ingest.wait_idle(WAIT)
    assert messages(db) == ["INFO a"]


# ---- tail and loader never work on a file together ---------------------------


def test_tail_leaves_a_file_alone_while_it_is_reloaded(db, registry, monkeypatch, tmp_path):
    path = tmp_path / "a.log"
    path.write_bytes(b"INFO a\n")
    ingest = Ingest(db, registry)
    load(ingest, [path])
    assert str(path) in ingest.positions

    gated = Gated(stop_at=5)
    registry.register(gated)
    ingest.parsers[str(path)] = "Gated"
    ingest.load([str(path)])
    assert gated.reached.wait(WAIT)

    with open(path, "ab") as handle:
        handle.write(b"INFO b\n")

    before = len(rows(db))
    tail_pass(ingest, monkeypatch)  # window: reload is running, no position
    assert len(rows(db)) == before
    assert "INFO b" not in messages(db)

    gated.gate.set()
    assert ingest.wait_idle(WAIT)


def test_loader_waits_for_a_tail_pass_in_progress(db, registry, monkeypatch, tmp_path):
    path = tmp_path / "a.log"
    path.write_bytes(b"INFO a\n")
    ingest = Ingest(db, registry)
    load(ingest, [path])

    inside = threading.Event()
    go = threading.Event()
    original = ingest._tail_locked

    def slow(source):
        inside.set()
        go.wait(WAIT)
        return original(source)

    monkeypatch.setattr(ingest, "_tail_locked", slow)

    with open(path, "ab") as handle:
        handle.write(b"INFO b\n")

    tailer = threading.Thread(target=lambda: tail_pass(ingest, monkeypatch), daemon=True)
    tailer.start()
    assert inside.wait(WAIT)

    ingest.load([str(path)])  # the loader must wait for the pass
    time.sleep(0.4)
    assert str(path) in ingest.positions and messages(db) == ["INFO a"]

    go.set()
    tailer.join(WAIT)
    assert ingest.wait_idle(WAIT)
    assert messages(db) == ["INFO a", "INFO b"]  # no duplicates, nothing lost
    assert ingest.positions[str(path)] == path.stat().st_size


def test_pending_is_marked_inside_add(db, registry, tmp_path):
    path = tmp_path / "a.log"
    path.write_bytes(b"INFO a\n")
    seen = []
    ingest = Ingest(db, registry)
    original = ingest.on_source_added
    ingest.on_source_added = lambda s, p: seen.append(str(s) in ingest._pending)
    ingest.add([str(path)], "Auto Detect")
    assert ingest.wait_idle(WAIT)
    assert seen == [True]  # already pending when the first callback runs
    assert original is not None


# ---- idle state, cut files ---------------------------------------------------


def test_pending_is_cleared_when_idle_and_a_cut_file_without_rows_counts_right(db, registry, tmp_path):
    gated = Gated(stop_at=0)
    registry.register(gated)
    results = []
    ingest = Ingest(db, registry, on_cancelled=results.append)
    first = tmp_path / "f0.log"
    second = tmp_path / "f1.log"

    for p in (first, second):
        p.write_bytes(b"x\n")

    ingest.add([str(first), str(second)], "Gated")
    assert gated.reached.wait(WAIT)
    ingest.cancel_load()
    gated.gate.set()
    assert ingest.wait_idle(WAIT)

    assert results[0].cut_rows == 0 and results[0].not_started == 1
    assert ingest._pending == {} and ingest.sources == []
    assert not ingest._cut


def test_add_reloads_a_cut_file_without_duplicates(db, registry, tmp_path):
    gated = Gated(stop_at=25000)
    registry.register(gated)
    ingest = Ingest(db, registry)
    path = tmp_path / "big.log"
    path.write_bytes(b"INFO a\nINFO b\n")
    ingest.add([str(path)], "Gated")
    assert gated.reached.wait(WAIT)
    ingest.cancel_load()
    gated.gate.set()
    assert ingest.wait_idle(WAIT)

    assert 0 < len(rows(db)) < 30000
    assert not ingest.is_open(str(path))  # listed, but cut: not "open"

    ingest.add([str(path)], "Auto Detect")  # the same file again: reload
    assert ingest.wait_idle(WAIT)
    assert messages(db) == ["INFO a", "INFO b"]
    assert ingest.is_open(str(path)) and str(path) in ingest.positions
    assert ingest.sources == [str(path)] and ingest.parsers[str(path)] == "Auto Detect"


def test_add_reloads_a_failed_file(db, registry, tmp_path):
    path = tmp_path / "a.log"
    path.write_bytes(b"INFO a\n")
    errors = []
    ingest = Ingest(db, registry, on_error=lambda t, m: errors.append(m))
    ingest.add([str(path)], "No Such Parser")
    assert ingest.wait_idle(WAIT) and len(errors) == 1
    assert not ingest.is_open(str(path))

    ingest.add([str(path)], "Auto Detect")
    assert ingest.wait_idle(WAIT)
    assert messages(db) == ["INFO a"] and ingest.is_open(str(path))


# ---- plugin parsers ------------------------------------------------------------


class PluginLines:
    """A plugin with parse_lines (no handles_bad_lines) that raises on BOOM."""

    name = "PluginLines"

    def parse(self, line, source):
        if "BOOM" in line:
            raise ValueError("no")

        return ("2026-12-02 10:00:00.000", "INFO", source, line.rstrip("\r\n"))

    def parse_lines(self, lines, source):
        for line in lines:
            yield self.parse(line, source)


def test_plugin_parse_lines_that_raises_does_not_abort_the_file(db, registry, tmp_path):
    registry.register(PluginLines())
    notices = []
    ingest = Ingest(db, registry, on_notice=notices.append)
    path = tmp_path / "p.log"
    path.write_bytes(b"a\nb\nBOOM\nc\nd\n")
    load(ingest, [path], "PluginLines")

    assert messages(db) == ["a", "b", "BOOM", "c", "d"]
    assert rows(db)[2][0] is None  # the bad line: no time
    assert notices == ["p.log: 1 line could not be read and was kept as plain text."]
    assert str(path) in ingest.positions


def test_rows_of_the_wrong_shape_become_plain_rows_with_the_source(db, registry, tmp_path):
    class Short:
        name = "Short"

        def parse(self, line, source):
            if line.startswith("S"):
                return ("t", "INFO", source)

            return ("t", "INFO", source, line.rstrip("\r\n"))

    registry.register(Short())
    notices = []
    ingest = Ingest(db, registry, on_notice=notices.append)
    path = tmp_path / "s.log"
    path.write_bytes(b"one\nShort\ntwo\n")
    load(ingest, [path], "Short")

    got = rows(db)
    assert [r[3] for r in got] == ["one", "Short", "two"]
    assert got[1] == (None, "INFO", str(path), "Short")
    assert notices == ["s.log: 1 line could not be read and was kept as plain text."]


# ---- positions and small things ------------------------------------------------


def test_the_saved_position_is_what_the_reader_read(db, registry, tmp_path):
    class Reader:
        read_end = {}

        def lines(self, source):
            yield "INFO a\n"
            self.read_end[source] = 4

    path = tmp_path / "a.log"
    path.write_bytes(b"INFO a\nINFO appended later\n")
    ingest = Ingest(db, registry, reader=Reader())
    load(ingest, [path])
    assert ingest.positions[str(path)] == 4


def test_a_real_load_saves_the_bytes_read(db, registry, tmp_path):
    path = tmp_path / "a.log"
    path.write_bytes(b"INFO a\nINFO b")  # last line without a newline
    ingest = Ingest(db, registry)
    load(ingest, [path])
    assert messages(db) == ["INFO a", "INFO b"]
    assert ingest.positions[str(path)] == path.stat().st_size


def test_utf16_tail_position_is_aligned(db, registry, monkeypatch, tmp_path):
    path = tmp_path / "u.log"
    path.write_bytes(b"\xff\xfe" + "INFO one\n".encode("utf-16-le"))
    ingest = Ingest(db, registry)
    ingest.sources.append(str(path))
    ingest.parsers[str(path)] = "Auto Detect"
    ingest.positions[str(path)] = 3  # odd: inside the first character
    tail_pass(ingest, monkeypatch)
    assert messages(db) == ["INFO one"]


def test_delete_is_skipped_for_a_file_never_loaded(db, registry, tmp_path):
    calls = []
    original = db.delete_source
    db.delete_source = lambda source: calls.append(source) or original(source)
    path = tmp_path / "a.log"
    path.write_bytes(b"INFO a\n")
    ingest = Ingest(db, registry)
    load(ingest, [path])
    assert calls == []
    ingest.load([str(path)])
    assert ingest.wait_idle(WAIT)
    assert calls == [str(path)] and messages(db) == ["INFO a"]


def test_wrong_shape_rows_through_the_parser_registry_default(registry):
    assert isinstance(registry.get("Auto Detect"), AutoParser)
