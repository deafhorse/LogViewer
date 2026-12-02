"""Protects the whole non-UI chain: read file -> parse -> store in SQLite -> filter -> rows.

The five sample files are loaded in a fixed order into one database, so row ids are stable:
asterisk.log = 1-16, syslog.log = 17-26, iso_app.log = 27-48, app.jsonl = 49-61, mixed.txt = 62-69.
"""

import gzip
import inspect
import re
import zipfile
from types import SimpleNamespace

import pytest

from conftest import read_rows

pytestmark = pytest.mark.dual

FILES = [
    ("asterisk.log", 16, 1),
    ("syslog.log", 10, 17),
    ("iso_app.log", 22, 27),
    ("app.jsonl", 13, 49),
    ("mixed.txt", 8, 62),
]


@pytest.fixture
def all_db(logp, data_dir, db):
    for name, _, _ in FILES:
        db.insert(read_rows(logp, data_dir / name))
    return db


def run_filter(logp, db, expression):
    """Same SQL as the log window: LogP.build_sql_query (filter + ORDER BY + LIMIT 10000)."""
    stub = SimpleNamespace(filters=logp.FilterEngine())
    sql, params = logp.LogP.build_sql_query(stub, expression)
    return db.query(sql, params)[1]


def ids(rows):
    return [row["id"] for row in rows]


def test_row_counts_per_file(logp, data_dir, db):
    for name, expected_count, first_id in FILES:
        before = db.query("SELECT COUNT(*) FROM logs")[1][0][0]
        db.insert(read_rows(logp, data_dir / name))
        after = db.query("SELECT COUNT(*) FROM logs")[1][0][0]
        assert after - before == expected_count, name
        first = db.query("SELECT MIN(id) FROM logs WHERE id > ?", (before,))[1][0][0]
        assert first == first_id, name


def test_total_rows(all_db):
    assert all_db.query("SELECT COUNT(*) FROM logs")[1][0][0] == 69


def test_source_column_holds_the_path_as_given(logp, data_dir, db):
    path = data_dir / "syslog.log"
    db.insert(read_rows(logp, path))
    sources = {row["source"] for row in db.query("SELECT DISTINCT source FROM logs")[1]}
    assert sources == {str(path)}


LEVELS_NEW = [
    ("CRITICAL", 2),
    ("DEBUG", 5),
    ("ERROR", 10),
    ("FATAL", 3),
    ("INFO", 34),
    ("NOTICE", 5),
    ("TRACE", 1),
    ("VERBOSE", 2),
    ("WARN", 2),
    ("WARNING", 5),
]


def test_level_distribution(all_db, is_new):
    _, rows = all_db.query("SELECT level, COUNT(*) AS n FROM logs GROUP BY level ORDER BY level")
    if is_new:
        # Phase 3.1: VERBOSE is a level; only the first word after the time counts
        assert [(r["level"], r["n"]) for r in rows] == LEVELS_NEW
        return
    assert [(r["level"], r["n"]) for r in rows] == [
        ("CRITICAL", 2),
        ("DEBUG", 5),
        ("ERROR", 11),
        ("FATAL", 3),
        ("INFO", 34),
        ("NOTICE", 5),
        ("TRACE", 1),
        ("WARN", 2),
        ("WARNING", 6),
    ]


def test_null_timestamps_come_from_asterisk_syslog_and_unlabelled_lines(all_db, is_new):
    # reference: current behaviour, bug B2 in HANDOFF.md.
    # new (Phase 3.1): only SIP dump lines, stack-trace lines, JSON without time
    # and free text have no time.
    def null_count(first_id, last_id):
        sql = "SELECT COUNT(*) FROM logs WHERE timestamp IS NULL AND id BETWEEN ? AND ?"
        return all_db.query(sql, (first_id, last_id))[1][0][0]

    if is_new:
        assert null_count(1, 16) == 5     # asterisk.log: the 5 SIP dump lines
        assert null_count(17, 26) == 0    # syslog.log
        assert null_count(27, 48) == 8    # iso_app.log: 6 stack-trace lines + 2 plain
        assert null_count(49, 61) == 4    # app.jsonl: unchanged
        assert null_count(62, 69) == 2    # mixed.txt: brace line + free text
        _, rows = all_db.query("SELECT id FROM logs WHERE timestamp IS NULL ORDER BY id")
        assert [r["id"] for r in rows] == [9, 10, 11, 12, 13, 35, 36, 37, 38, 39, 40, 47, 48,
                                           53, 58, 59, 60, 66, 68]
        return

    assert null_count(1, 16) == 16    # asterisk.log: all 16 rows
    assert null_count(17, 26) == 10   # syslog.log: all 10 rows
    assert null_count(27, 48) == 10   # iso_app.log: 2 lines with time but no level + 6 trace lines + 2 plain
    assert null_count(49, 61) == 4    # app.jsonl: no time key, 2 broken JSON lines, 1 non-JSON line
    assert null_count(62, 69) == 4    # mixed.txt
    _, rows = all_db.query("SELECT id FROM logs WHERE timestamp IS NULL AND id BETWEEN 27 AND 48 ORDER BY id")
    assert [r["id"] for r in rows] == [32, 33, 35, 36, 37, 38, 39, 40, 47, 48]


def test_json_numeric_timestamp_is_stored_as_text(all_db):
    _, rows = all_db.query("SELECT timestamp, typeof(timestamp) AS t FROM logs WHERE id = 55")
    assert (rows[0]["timestamp"], rows[0]["t"]) == ("1764670508", "text")


# expression -> ids in display order (ORDER BY timestamp DESC, id DESC)
FILTER_CASES = [
    ("error", [34, 54, 64, 51, 28, 65, 58, 48, 40, 39, 17, 16, 8, 4]),
    ("level=ERROR", [34, 54, 64, 51, 28, 65, 58, 17, 16, 8, 4]),
    ("level=error", [34, 54, 64, 51, 28, 65, 58, 17, 16, 8, 4]),
    ("level=WARN", [50, 43, 29, 63, 66, 18, 6, 2]),
    ("level=fatal", [45, 57, 26]),
    ("level!=INFO", [69, 31, 30, 50, 46, 45, 44, 43, 34, 57, 54, 64, 51, 29, 63, 28, 67, 66, 65, 58,
                     53, 26, 25, 24, 18, 17, 16, 15, 8, 7, 6, 5, 4, 2, 1]),
    ("192.0.2.10", [50, 27, 62, 19, 17, 11, 9, 2, 1]),
    ("source=*asterisk*", [16, 15, 14, 13, 12, 11, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1]),
    ("msg=*sip*", [19, 15, 14, 12, 11, 10, 9, 6, 5, 4, 3, 2, 1]),
    ("(error OR warning) AND source=*iso_app*", [43, 34, 28, 48, 40, 39]),
    ("timeout", [46, 2]),
    ("time=2026-12-02", [69, 31, 30, 50, 49, 27, 46, 45, 44, 43, 42, 41, 34, 61, 57, 56, 54, 52,
                         64, 51, 29, 63, 62, 28]),
    ("level=INFO AND time=2026", [49, 27, 42, 41, 61, 56, 52, 62]),
    ("msg=*Müller*", [42]),
    ("msg=*umlaut*", [42]),
    ('"Dec  2"', [65, 26, 25, 24, 23, 22, 21, 20, 19, 18, 17, 4, 3, 2, 1]),
    # AND binds tighter than OR: (syslog AND CRITICAL) OR FATAL
    ("source=*syslog* AND level=CRITICAL OR level=FATAL", [45, 57, 26, 24]),
    ("nosuchwordanywhere", []),
]


# Phase 3.1: same expressions on the new side.  Different ids because of the new
# levels (VERBOSE, first-word rule) and because every row now has a canonical time,
# so ORDER BY timestamp DESC interleaves the files by time.
FILTER_CASES_NEW = {
    "error": [16, 34, 8, 54, 65, 4, 64, 51, 28, 17, 58, 48, 40, 39],
    "level=ERROR": [16, 34, 8, 54, 65, 4, 64, 51, 28, 17],
    "level=error": [16, 34, 8, 54, 65, 4, 64, 51, 28, 17],
    "level=WARN": [43, 6, 29, 63, 50, 18, 2],
    "level=fatal": [45, 26, 57],
    "level!=INFO": [46, 45, 44, 16, 43, 15, 34, 26, 25, 14, 69, 57, 24, 8, 7, 67, 6, 54, 5, 31,
                    65, 4, 64, 51, 30, 3, 29, 63, 50, 18, 2, 28, 17, 1, 53],
    "192.0.2.10": [19, 50, 2, 27, 62, 17, 1, 11, 9],
    "source=*asterisk*": [16, 15, 14, 8, 7, 6, 5, 4, 3, 2, 1, 13, 12, 11, 10, 9],
    "msg=*sip*": [15, 14, 6, 5, 4, 19, 3, 2, 1, 12, 11, 10, 9],
    "time=2026-12-02": [46, 45, 44, 16, 43, 42, 41, 15, 34, 26, 61, 25, 14, 69, 57, 24, 8, 56, 23,
                        7, 67, 33, 22, 6, 54, 32, 21, 5, 31, 65, 52, 20, 4, 64, 51, 30, 19, 3, 29,
                        63, 50, 18, 2, 28, 49, 27, 62, 17, 1],
    "level=INFO AND time=2026": [42, 41, 61, 56, 23, 33, 22, 32, 21, 52, 20, 19, 49, 27, 62],
    '"Dec  2"': [26, 25, 24, 23, 22, 21, 65, 20, 4, 19, 3, 18, 2, 17, 1],
    "source=*syslog* AND level=CRITICAL OR level=FATAL": [45, 26, 57, 24],
}


@pytest.mark.parametrize("expression, expected", FILTER_CASES)
def test_filter_results_ids_in_display_order(logp, is_new, all_db, expression, expected):
    if is_new:
        expected = FILTER_CASES_NEW.get(expression, expected)
    assert ids(run_filter(logp, all_db, expression)) == expected


def test_empty_filter_returns_everything_newest_timestamp_first(logp, is_new, all_db):
    rows = run_filter(logp, all_db, "")
    assert len(rows) == 69
    if is_new:
        # Phase 3.1: 19 rows without time (sorted last, highest id first), 1 numeric epoch
        # text ('1764670508') sorts after all canonical '2026-...' strings
        assert ids(rows)[:12] == [46, 45, 44, 16, 43, 42, 41, 15, 34, 26, 61, 25]
        stamped = [row["timestamp"] for row in rows if row["timestamp"] is not None]
        assert stamped[:-1] == sorted(stamped[:-1], reverse=True)  # text order = time order
        assert stamped[-1] == "1764670508"
        assert all(row["timestamp"] is None for row in rows[-19:])
        assert ids(rows)[-19:] == sorted(ids(rows)[-19:], reverse=True)
        return
    assert ids(rows)[:12] == [69, 31, 30, 50, 49, 27, 46, 45, 44, 43, 42, 41]
    # NULL timestamps sort last; within them the highest id comes first
    assert ids(rows)[-26:] == sorted(ids(rows)[-26:], reverse=True)
    assert all(row["timestamp"] is None for row in rows[-26:])


def test_display_order_mixes_timestamp_formats(logp, is_new, all_db):
    # reference: timestamps are sorted as TEXT: 'T' sorts after ' ', so ISO-with-T rows float
    # above space-separated rows of the same minute (B13).
    # new (Phase 3.1): one canonical format, so text order is time order.
    rows = run_filter(logp, all_db, "time=2026-12-02")
    if is_new:
        stamps = [row["timestamp"] for row in rows]
        assert stamps[:3] == ["2026-12-02 10:17:02.000", "2026-12-02 10:17:01.000",
                              "2026-12-02 10:17:00.000"]
        assert all(len(stamp) == 23 for stamp in stamps)
        assert stamps == sorted(stamps, reverse=True)
        return
    first_three = [row["timestamp"] for row in rows[:3]]
    assert first_three == ["2026-12-02T10:15:10.500Z", "2026-12-02T10:15:06.250+0100", "2026-12-02T10:15:05+01:00"]


def test_first_row_content(logp, is_new, all_db):
    row = run_filter(logp, all_db, "level=FATAL")[0]
    expected_time = "2026-12-02 10:17:01.000" if is_new else "2026-12-02 10:17:01"
    assert (row["id"], row["timestamp"], row["level"]) == (45, expected_time, "FATAL")
    assert row["message"] == "2026-12-02 10:17:01 FATAL shutting down service-a"
    assert row["source"].endswith("iso_app.log")


def test_filter_result_is_limited_to_10000_rows(logp, db):
    # current behaviour, bug B4 in HANDOFF.md (silent cap) - will change in Phase 3
    db.insert([("2026-12-02 10:00:00", "INFO", "s", f"row {n}") for n in range(10050)])
    rows = run_filter(logp, db, "")
    assert len(rows) == 10000
    assert rows[0]["id"] == 10050
    assert rows[-1]["id"] == 51


def test_graph_query_takes_the_oldest_10000_rows(logp, db):
    # current behaviour, bug B4 in HANDOFF.md: the chart query ignores the filter and is capped
    db.insert([("2026-12-02 10:00:00", "INFO", "s", f"row {n}") for n in range(10050)])
    _, rows = db.query(graph_query_of(logp))  # the implementation's own chart query
    assert len(rows) == 10000
    assert rows[0]["id"] == 1
    assert rows[-1]["id"] == 10000


GRAPH_SQL = (
    "SELECT id, timestamp, level, source, message FROM logs "
    "ORDER BY timestamp ASC, id ASC LIMIT 10000"
)


def graph_query_of(logp):
    """The chart query the implementation really uses, whitespace-normalised.

    [new]: logview.core.queries.build_graph_query() (via the LogP shim).
    [reference]: logp.py has no callable for it - the SQL is a string literal
    inside LogP.refresh (needs a Tk window to run).  We read it from the source
    of that method without running it: the triple-quoted string passed to
    ``self.db.query`` right after the 'Graph uses all logs' comment.
    """
    if hasattr(logp.LogP, "graph_query"):
        sql = logp.LogP.graph_query()
    else:
        source = inspect.getsource(logp.LogP.refresh)
        found = re.search(r'Graph uses all logs.*?self\.db\.query\("""(.*?)"""', source, re.S)
        assert found, "graph query literal not found in LogP.refresh"
        sql = found.group(1)
    return " ".join(sql.split())


def test_graph_query_text_is_the_expected_literal(logp):
    assert graph_query_of(logp) == GRAPH_SQL


def test_graph_query_of_the_implementation_runs_on_a_sample_database(logp, all_db):
    _, rows = all_db.query(graph_query_of(logp))
    assert len(rows) == 69
    assert rows[0]["timestamp"] is None  # NULLs sort first when ascending
    stamped = [row["timestamp"] for row in rows if row["timestamp"] is not None]
    assert stamped == sorted(stamped)


def test_chart_data_from_loaded_rows(logp, is_new, all_db):
    _, rows = all_db.query("SELECT id, timestamp, level, source, message FROM logs ORDER BY id")
    result = logp.ChartData(rows, [], logp.FilterEngine()).build()
    if is_new:
        # Phase 3.1: 49 rows have a canonical time (19 NULL + 1 epoch are not charted)
        assert list(result) == ["2026-12-02 10:15", "2026-12-02 10:16", "2026-12-02 10:17"]
        assert sum(result["2026-12-02 10:15"].values()) == 40
        assert sum(result["2026-12-02 10:16"].values()) == 6
        assert sum(result["2026-12-02 10:17"].values()) == 3
        assert result["2026-12-02 10:17"] == {
            ("level", "CRITICAL", "CRITICAL", "#c0392b"): 1,
            ("level", "FATAL", "FATAL", "#8e0000"): 1,
            ("level", "NOTICE", "NOTICE", "#1abc9c"): 1,
        }
        assert result["2026-12-02 10:16"] == {
            ("level", "ERROR", "ERROR", "#e74c3c"): 2,
            ("level", "INFO", "INFO", "#2ecc71"): 2,
            ("level", "NOTICE", "NOTICE", "#1abc9c"): 1,
            ("level", "WARNING", "WARNING", "#f39c12"): 1,
        }
        return
    # rows with a timestamp starting with an ISO date are bucketed per minute; the numeric
    # JSON timestamp (1764670508) and all 44 NULL-timestamp rows are not charted
    assert list(result) == ["2026-12-02 10:15", "2026-12-02 10:16", "2026-12-02 10:17"]
    assert sum(result["2026-12-02 10:15"].values()) == 17
    assert sum(result["2026-12-02 10:16"].values()) == 4
    assert sum(result["2026-12-02 10:17"].values()) == 3
    assert result["2026-12-02 10:17"] == {
        ("level", "CRITICAL", "CRITICAL", "#c0392b"): 1,
        ("level", "FATAL", "FATAL", "#8e0000"): 1,
        ("level", "NOTICE", "NOTICE", "#1abc9c"): 1,
    }
    assert result["2026-12-02 10:16"] == {
        ("level", "ERROR", "ERROR", "#e74c3c"): 1,
        ("level", "INFO", "INFO", "#2ecc71"): 2,
        ("level", "WARNING", "WARNING", "#f39c12"): 1,
    }


def test_compressed_copy_of_a_log_gives_identical_rows(logp, data_dir, tmp_path):
    gz_path = tmp_path / "iso_app.log.gz"
    with gzip.open(gz_path, "wb") as handle:
        handle.write((data_dir / "iso_app.log").read_bytes())
    plain = read_rows(logp, data_dir / "iso_app.log")
    packed = read_rows(logp, gz_path)
    assert [row[:2] + row[3:] for row in packed] == [row[:2] + row[3:] for row in plain]
    assert {row[2] for row in packed} == {str(gz_path)}


def test_zip_bundle_pipeline(logp, is_new, data_dir, tmp_path, db):
    zip_path = tmp_path / "bundle.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.write(data_dir / "syslog.log", "syslog.log")
        archive.write(data_dir / "app.jsonl", "app.json")  # renamed so the .json rule applies
        archive.write(data_dir / "mixed.txt", "mixed.txt")
        archive.writestr("notes.csv", "ERROR,should,be,ignored\n")
    rows = read_rows(logp, zip_path)
    assert len(rows) == 10 + 13 + 8
    db.insert(rows)
    # syslog rows are ids 1-10, app.json rows 11-23, mixed.txt rows 24-31
    # new (Phase 3.1): the syslog row has a time (10:15:12) and sorts above the JSON row
    assert ids(run_filter(logp, db, "level=FATAL")) == ([10, 19] if is_new else [19, 10])
    assert run_filter(logp, db, "ERROR,should")[0:] == []  # notes.csv inside the zip is not read
    # every row of a zip carries the zip path as source
    assert {row["source"] for row in db.query("SELECT DISTINCT source FROM logs")[1]} == {str(zip_path)}


def test_custom_parser_through_the_pipeline(logp, data_dir, tmp_path, db):
    parser_path = logp.PARSER_DIR / "pipeline_plugin.py"
    parser_path.write_text(
        "class Pipe:\n"
        "    name = 'Pipe'\n"
        "    def parse(self, line, source):\n"
        "        line = line.strip()\n"
        "        if not line:\n"
        "            return None\n"
        "        return ('2026-12-02 00:00:00', 'NOTICE', source, 'PIPE ' + line)\n",
        encoding="utf-8",
    )
    try:
        registry = logp.ParserRegistry()
        parser = registry.get("Pipe")
        db.insert(read_rows(logp, data_dir / "syslog.log", parser))
    finally:
        parser_path.unlink()
    assert len(run_filter(logp, db, "level=NOTICE")) == 10
    assert len(run_filter(logp, db, "msg=PIPE*")) == 10
