"""Protects SourceManager load/tail logic (driven through a stand-in for the Tk window).

The real window is never created; a small stub provides the few attributes SourceManager uses.
"""

import gzip
import threading
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.dual


class StubTree:
    def __init__(self):
        self.items = []

    def insert(self, parent, index, values=()):
        self.items.append(values)
        return f"I{len(self.items)}"

    def get_children(self):
        return [f"I{n + 1}" for n in range(len(self.items))]

    def delete(self, item):
        pass


class StubApp:
    def __init__(self, logp, db):
        self.db = db
        self.parser_registry = logp.ParserRegistry()
        self.source_tree = StubTree()
        self.status = SimpleNamespace(set=lambda text: self.statuses.append(text))
        self.statuses = []
        self.errors = []
        self.loaded_totals = []
        self.refresh_calls = 0
        self.live_tail = False
        self.done = threading.Event()
        # root.after(0, fn) runs fn straight away (no Tk main loop)
        self.root = SimpleNamespace(after=lambda delay, fn: fn())

    def error(self, title, message):
        self.errors.append((title, message))

    def loaded(self, total):
        self.loaded_totals.append(total)
        self.done.set()

    def refresh(self):
        self.refresh_calls += 1


@pytest.fixture
def app(logp, db):
    return StubApp(logp, db)


@pytest.fixture
def manager(logp, app):
    return logp.SourceManager(app)


def count(app):
    return app.db.query("SELECT COUNT(*) FROM logs")[1][0][0]


def messages(app):
    return [r["message"] for r in app.db.query("SELECT message FROM logs ORDER BY id")[1]]


# ---------------------------------------------------------------------------
# add / load
# ---------------------------------------------------------------------------

def test_add_loads_plain_file_in_background_thread(logp, app, manager, data_dir):
    path = str(data_dir / "syslog.log")
    manager.add([path], "Auto Detect")
    assert app.done.wait(10)
    assert app.loaded_totals == [10]
    assert count(app) == 10
    assert app.statuses == ["Loading 1 source(s)..."]
    assert app.source_tree.items == [(path, "Auto Detect")]
    assert manager.sources == [path]
    assert manager.parsers == {path: "Auto Detect"}


def test_load_remembers_file_size_as_tail_position(logp, app, manager, data_dir):
    path = data_dir / "syslog.log"
    manager.add([str(path)], "Auto Detect")
    assert app.done.wait(10)
    assert manager.positions == {str(path): path.stat().st_size}


def test_load_does_not_track_position_for_compressed_files(logp, app, manager, data_dir, tmp_path):
    gz = tmp_path / "syslog.log.gz"
    with gzip.open(gz, "wb") as handle:
        handle.write((data_dir / "syslog.log").read_bytes())
    manager.add([str(gz)], "Auto Detect")
    assert app.done.wait(10)
    assert count(app) == 10
    assert manager.positions == {}


def test_adding_same_source_twice_is_ignored_but_still_reloads_given_list(logp, is_new, app, manager, data_dir):
    # add() skips duplicates in the source list, but still calls load(sources) with the full
    # list it was given: the file is read AGAIN -> duplicate rows.
    # current behaviour, bug B1 in HANDOFF.md - will change in Phase 3
    path = str(data_dir / "syslog.log")
    manager.add([path], "Auto Detect")
    assert app.done.wait(10)
    app.done.clear()
    manager.add([path], "Auto Detect")

    if is_new:
        # 3.5b (B1/B14): a source that is already listed is not read again
        assert not app.done.wait(0.3)
        assert manager.sources == [path]
        assert len(app.source_tree.items) == 1
        assert count(app) == 10
        return

    assert app.done.wait(10)
    assert manager.sources == [path]
    assert len(app.source_tree.items) == 1
    assert count(app) == 20


def test_load_uses_the_parser_chosen_for_the_source(logp, app, manager, data_dir):
    path = str(data_dir / "app.jsonl")
    manager.add([path], "JSON")
    assert app.done.wait(10)
    # JSON parser returns None for the non-JSON lines: 13 lines - 3 (plain text, list, broken) = 10 rows
    assert count(app) == 10


def test_load_with_unknown_parser_reports_error_and_loads_nothing(logp, app, manager, data_dir):
    path = str(data_dir / "syslog.log")
    manager.add([path], "No Such Parser")
    assert app.done.wait(10)
    assert count(app) == 0
    assert app.loaded_totals == [0]
    assert len(app.errors) == 1
    title, message = app.errors[0]
    assert title == "Load Error"
    assert path in message
    assert "Parser: No Such Parser" in message
    assert "Unknown parser: No Such Parser" in message


def test_load_missing_file_reports_error_and_continues(logp, app, manager, data_dir, tmp_path):
    missing = str(tmp_path / "missing.log")
    good = str(data_dir / "syslog.log")
    manager.add([missing, good], "Auto Detect")
    assert app.done.wait(10)
    assert len(app.errors) == 1
    assert app.errors[0][0] == "Load Error"
    assert count(app) == 10
    assert app.loaded_totals == [10]


def test_load_uses_parse_lines_when_parser_offers_it(logp, app, manager, data_dir):
    class Multi:
        name = "Multi"

        def parse(self, line, source):
            return None

        def parse_lines(self, lines, source):
            lines = list(lines)
            yield ("T0", "INFO", source, f"{len(lines)} lines in one go")

    app.parser_registry.register(Multi())
    manager.add([str(data_dir / "syslog.log")], "Multi")
    assert app.done.wait(10)
    assert messages(app) == ["10 lines in one go"]


def test_remove_all_clears_sources_parsers_and_positions(logp, app, manager, data_dir):
    manager.add([str(data_dir / "syslog.log")], "Auto Detect")
    assert app.done.wait(10)
    manager.remove_all()
    assert manager.sources == []
    assert manager.parsers == {}
    assert manager.positions == {}
    # remove_all does NOT touch the database
    assert count(app) == 10


def test_add_with_empty_list_does_nothing(logp, app, manager):
    manager.add([], "Auto Detect")
    assert app.statuses == []
    assert manager.sources == []


# ---------------------------------------------------------------------------
# tail (run one pass synchronously: time.sleep stops the loop)
# ---------------------------------------------------------------------------

@pytest.fixture
def one_pass(logp, app, monkeypatch):
    """Run SourceManager.tail() for exactly one polling pass."""

    def stop_after_first_sleep(seconds):
        app.live_tail = False

    monkeypatch.setattr(logp, "time", SimpleNamespace(sleep=stop_after_first_sleep))

    def run(manager):
        app.live_tail = True
        manager.tail()

    return run


def tracked(manager, path, parser_name="Auto Detect", position=None):
    manager.sources.append(str(path))
    manager.parsers[str(path)] = parser_name
    if position is not None:
        manager.positions[str(path)] = position


def test_tail_reads_only_appended_lines(app, manager, one_pass, tmp_path):
    path = tmp_path / "live.log"
    path.write_text("2026-12-02 10:00:00 INFO old line\n", encoding="utf-8")
    tracked(manager, path, position=path.stat().st_size)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("2026-12-02 10:00:01 ERROR new line one\n2026-12-02 10:00:02 INFO new line two\n")
    one_pass(manager)
    assert messages(app) == [
        "2026-12-02 10:00:01 ERROR new line one",
        "2026-12-02 10:00:02 INFO new line two",
    ]
    assert manager.positions[str(path)] == path.stat().st_size
    assert app.refresh_calls == 1


def test_tail_without_changes_adds_nothing_and_does_not_refresh(app, manager, one_pass, tmp_path):
    path = tmp_path / "live.log"
    path.write_text("INFO a\n", encoding="utf-8")
    tracked(manager, path, position=path.stat().st_size)
    one_pass(manager)
    assert count(app) == 0
    assert app.refresh_calls == 0


def test_tail_source_without_known_position_reads_whole_file(is_new, app, manager, one_pass, tmp_path):
    # positions are only set after a finished load; until then tail starts at offset 0
    # (the load/tail race behind bug B1 in HANDOFF.md).  logview (3.5b): a file
    # without a saved position (never loaded, cut short, failed) is not tailed.
    path = tmp_path / "live.log"
    path.write_text("INFO a\nINFO b\n", encoding="utf-8")
    tracked(manager, path)
    one_pass(manager)

    if is_new:
        assert messages(app) == []
        assert str(path) not in manager.positions
        return

    assert messages(app) == ["INFO a", "INFO b"]
    assert manager.positions[str(path)] == path.stat().st_size


def test_tail_rotation_rereads_from_start_and_keeps_old_rows(app, manager, one_pass, tmp_path):
    # current behaviour, bug B1 in HANDOFF.md (rotation resets position, old rows stay)
    path = tmp_path / "live.log"
    path.write_text("INFO old one\nINFO old two\nINFO old three\n", encoding="utf-8")
    app.db.insert([(None, "INFO", str(path), "INFO old one"), (None, "INFO", str(path), "INFO old two"),
                   (None, "INFO", str(path), "INFO old three")])
    tracked(manager, path, position=path.stat().st_size)
    path.write_text("INFO fresh\n", encoding="utf-8")  # shorter file = rotated/truncated
    one_pass(manager)
    assert messages(app) == ["INFO old one", "INFO old two", "INFO old three", "INFO fresh"]
    assert manager.positions[str(path)] == path.stat().st_size


def test_tail_partial_last_line_becomes_two_rows(is_new, app, manager, one_pass, tmp_path):
    # current behaviour, bug B8 in HANDOFF.md (partial last line in tail parsed as two rows)
    path = tmp_path / "live.log"
    path.write_text("INFO first\n", encoding="utf-8")
    tracked(manager, path, position=path.stat().st_size)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("ERROR half a li")
    one_pass(manager)

    if is_new:
        # 3.5b: the unfinished line waits for its newline: one row in the end
        assert messages(app) == []
        assert manager.positions[str(path)] == path.stat().st_size - len("ERROR half a li")

    with open(path, "a", encoding="utf-8") as handle:
        handle.write("ne finished\n")
    one_pass(manager)

    if is_new:
        assert messages(app) == ["ERROR half a line finished"]
        return

    assert messages(app) == ["ERROR half a li", "ne finished"]


def test_tail_skips_compressed_sources(app, manager, one_pass, tmp_path):
    path = tmp_path / "live.log.gz"
    with gzip.open(path, "wb") as handle:
        handle.write(b"INFO a\n")
    tracked(manager, path)
    one_pass(manager)
    assert count(app) == 0


def test_tail_hides_errors_for_missing_files(app, manager, one_pass, tmp_path):
    # bare 'except' in tail: a missing file is silently skipped (bug B8 in HANDOFF.md)
    tracked(manager, tmp_path / "gone.log", position=5)
    one_pass(manager)
    assert count(app) == 0
    assert app.errors == []


def test_tail_hides_errors_for_unknown_parser(app, manager, one_pass, tmp_path):
    path = tmp_path / "live.log"
    path.write_text("INFO a\n", encoding="utf-8")
    tracked(manager, path, parser_name="No Such Parser", position=0)
    one_pass(manager)
    assert count(app) == 0
    assert app.errors == []


def test_tail_does_not_run_when_live_tail_is_off(app, manager, tmp_path):
    path = tmp_path / "live.log"
    path.write_text("INFO a\n", encoding="utf-8")
    tracked(manager, path)
    app.live_tail = False
    manager.tail()  # returns immediately
    assert count(app) == 0
