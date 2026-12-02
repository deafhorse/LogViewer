"""Protects the line parsers: Text, JSON, Auto Detect and the parser registry/plugins.

Every expectation records what logp.py does today, including known weaknesses.
"""

import json

import pytest

pytestmark = pytest.mark.dual  # run against logp.py and logview

SRC = "src.log"


def lines_of(path):
    """All lines of a sample file, with line endings, exactly as a reader gives them."""
    with open(path, encoding="utf-8", newline=None) as handle:
        return handle.readlines()


# ---------------------------------------------------------------------------
# TextLogParser
# ---------------------------------------------------------------------------

TEXT_CASES = [
    # ISO timestamp + level at the start
    ("2026-12-02 10:15:03 ERROR boom",
     ("2026-12-02 10:15:03", "ERROR", SRC, "2026-12-02 10:15:03 ERROR boom")),
    # 'T' separator, fraction and Z are all kept in the timestamp
    ("2026-12-02T10:15:03.123Z INFO x",
     ("2026-12-02T10:15:03.123Z", "INFO", SRC, "2026-12-02T10:15:03.123Z INFO x")),
    # numeric time zone with colon / without colon
    ("2026-12-02T10:15:05+01:00 DEBUG x",
     ("2026-12-02T10:15:05+01:00", "DEBUG", SRC, "2026-12-02T10:15:05+01:00 DEBUG x")),
    ("2026-12-02T10:15:06.250+0100 TRACE x",
     ("2026-12-02T10:15:06.250+0100", "TRACE", SRC, "2026-12-02T10:15:06.250+0100 TRACE x")),
    # comma fraction (Python logging default): the timestamp stops at the comma
    ("2026-12-02 10:15:03,456 ERROR x",
     ("2026-12-02 10:15:03", "ERROR", SRC, "2026-12-02 10:15:03,456 ERROR x")),
    # level is upper-cased, search is case-insensitive
    ("2026-12-02 10:15:03 warning low",
     ("2026-12-02 10:15:03", "WARNING", SRC, "2026-12-02 10:15:03 warning low")),
    # the first level word wins
    ("2026-12-02 10:15:03 INFO then ERROR later",
     ("2026-12-02 10:15:03", "INFO", SRC, "2026-12-02 10:15:03 INFO then ERROR later")),
    # all level words
    ("TRACE a", (None, "TRACE", SRC, "TRACE a")),
    ("DEBUG a", (None, "DEBUG", SRC, "DEBUG a")),
    ("INFO a", (None, "INFO", SRC, "INFO a")),
    ("NOTICE a", (None, "NOTICE", SRC, "NOTICE a")),
    ("WARN a", (None, "WARN", SRC, "WARN a")),
    ("WARNING a", (None, "WARNING", SRC, "WARNING a")),
    ("ERROR a", (None, "ERROR", SRC, "ERROR a")),
    ("CRITICAL a", (None, "CRITICAL", SRC, "CRITICAL a")),
    ("FATAL a", (None, "FATAL", SRC, "FATAL a")),
    # a level word anywhere in a normal sentence counts (lower case too)
    ("connection error from peer", (None, "ERROR", SRC, "connection error from peer")),
    # word boundaries: INFORMATION and "errors" are not levels
    ("INFORMATION only", (None, "INFO", SRC, "INFORMATION only")),
    ("many errors here", (None, "INFO", SRC, "many errors here")),
    # VERBOSE (Asterisk) is not a known level -> default INFO
    ("VERBOSE something", (None, "INFO", SRC, "VERBOSE something")),
    # no level word: default INFO and the timestamp is LOST, bug B2 in HANDOFF.md
    # current behaviour, bug B2 in HANDOFF.md - will change in Phase 3
    ("2026-12-02 10:15:07 heartbeat ok",
     (None, "INFO", SRC, "2026-12-02 10:15:07 heartbeat ok")),
    # timestamp not at the very start is lost too (Asterisk brackets)
    # current behaviour, bug B2 in HANDOFF.md - will change in Phase 3
    ("[2026-12-02 10:15:07] NOTICE x",
     (None, "NOTICE", SRC, "[2026-12-02 10:15:07] NOTICE x")),
    # leading whitespace also loses the timestamp
    # current behaviour, bug B2 in HANDOFF.md - will change in Phase 3
    ("  2026-12-02 10:15:03 INFO x",
     (None, "INFO", SRC, "  2026-12-02 10:15:03 INFO x")),
    # classic syslog / Asterisk date formats are never parsed
    # current behaviour, bug B2 in HANDOFF.md - will change in Phase 3
    ("Dec  2 10:15:03 host1 kamailio[123]: ERROR: x",
     (None, "ERROR", SRC, "Dec  2 10:15:03 host1 kamailio[123]: ERROR: x")),
    ("[Dec  2 10:15:03] WARNING[1] x",
     (None, "WARNING", SRC, "[Dec  2 10:15:03] WARNING[1] x")),
    # stack-trace continuation lines become separate INFO rows without time
    # current behaviour, bug B2 in HANDOFF.md - will change in Phase 3
    ('  File "/opt/example/worker.py", line 42, in run',
     (None, "INFO", SRC, '  File "/opt/example/worker.py", line 42, in run')),
    # only CR/LF are stripped from the end; other whitespace is kept
    ("INFO trailing spaces   ", (None, "INFO", SRC, "INFO trailing spaces   ")),
    ("INFO crlf\r\n", (None, "INFO", SRC, "INFO crlf")),
    ("INFO lf\n", (None, "INFO", SRC, "INFO lf")),
    # whitespace-only line is NOT empty -> still becomes a row
    ("   ", (None, "INFO", SRC, "   ")),
    # non-ASCII text is kept untouched
    ("2026-12-02 10:16:03 INFO Grüße 5 €",
     ("2026-12-02 10:16:03", "INFO", SRC, "2026-12-02 10:16:03 INFO Grüße 5 €")),
]


def _row(line, timestamp, level):
    return (timestamp, level, SRC, line)


# Phase 3.1 (B2, B9, B13): where the logview parser deliberately differs from
# logp.py.  Key = line, value = the new expectation; the reference side keeps
# the expectation in TEXT_CASES.  Times are in the canonical format.
TEXT_CASES_NEW = {
    "2026-12-02 10:15:03 ERROR boom":
        _row("2026-12-02 10:15:03 ERROR boom", "2026-12-02 10:15:03.000", "ERROR"),
    "2026-12-02T10:15:03.123Z INFO x":
        _row("2026-12-02T10:15:03.123Z INFO x", "2026-12-02 10:15:03.123", "INFO"),
    "2026-12-02T10:15:05+01:00 DEBUG x":
        _row("2026-12-02T10:15:05+01:00 DEBUG x", "2026-12-02 10:15:05.000", "DEBUG"),
    "2026-12-02T10:15:06.250+0100 TRACE x":
        _row("2026-12-02T10:15:06.250+0100 TRACE x", "2026-12-02 10:15:06.250", "TRACE"),
    "2026-12-02 10:15:03,456 ERROR x":
        _row("2026-12-02 10:15:03,456 ERROR x", "2026-12-02 10:15:03.456", "ERROR"),
    "2026-12-02 10:15:03 warning low":
        _row("2026-12-02 10:15:03 warning low", "2026-12-02 10:15:03.000", "WARNING"),
    "2026-12-02 10:15:03 INFO then ERROR later":
        _row("2026-12-02 10:15:03 INFO then ERROR later", "2026-12-02 10:15:03.000", "INFO"),
    # a level word later in the sentence no longer counts
    "connection error from peer": _row("connection error from peer", None, "INFO"),
    # VERBOSE is a level
    "VERBOSE something": _row("VERBOSE something", None, "VERBOSE"),
    # B2: the timestamp is kept when there is no level word
    "2026-12-02 10:15:07 heartbeat ok":
        _row("2026-12-02 10:15:07 heartbeat ok", "2026-12-02 10:15:07.000", "INFO"),
    # bracketed and indented timestamps are read
    "[2026-12-02 10:15:07] NOTICE x":
        _row("[2026-12-02 10:15:07] NOTICE x", "2026-12-02 10:15:07.000", "NOTICE"),
    "  2026-12-02 10:15:03 INFO x":
        _row("  2026-12-02 10:15:03 INFO x", "2026-12-02 10:15:03.000", "INFO"),
    # syslog time is read; "ERROR:" is the 3rd word after it (UPPER-case, within
    # the first 4 words), so the Text parser finds ERROR too
    "Dec  2 10:15:03 host1 kamailio[123]: ERROR: x":
        _row("Dec  2 10:15:03 host1 kamailio[123]: ERROR: x", "2026-12-02 10:15:03.000", "ERROR"),
    "[Dec  2 10:15:03] WARNING[1] x":
        _row("[Dec  2 10:15:03] WARNING[1] x", "2026-12-02 10:15:03.000", "WARNING"),
    "2026-12-02 10:16:03 INFO Grüße 5 €":
        _row("2026-12-02 10:16:03 INFO Grüße 5 €", "2026-12-02 10:16:03.000", "INFO"),
}


@pytest.mark.parametrize("line, expected", TEXT_CASES)
def test_text_parser_cases(logp, is_new, line, expected):
    if is_new:
        expected = TEXT_CASES_NEW.get(line, expected)
    assert logp.TextLogParser().parse(line, SRC) == expected


@pytest.mark.parametrize("line", ["", "\n", "\r\n"])
def test_text_parser_skips_empty_lines(logp, line):
    assert logp.TextLogParser().parse(line, SRC) is None


def test_text_parser_very_long_line_is_kept_whole(logp, is_new):
    line = "2026-12-02 10:16:04 WARNING " + "padding-" * 5000 + "end\n"
    result = logp.TextLogParser().parse(line, SRC)
    # new: canonical time format (Phase 3.1)
    assert result[0] == ("2026-12-02 10:16:04.000" if is_new else "2026-12-02 10:16:04")
    assert result[1] == "WARNING"
    assert result[3] == line.rstrip("\r\n")
    assert len(result[3]) == 40031


def test_text_parser_name(logp):
    assert logp.TextLogParser.name == "Text"


# ---------------------------------------------------------------------------
# JSONLogParser
# ---------------------------------------------------------------------------

JSON_CASES = [
    # key variants for timestamp / level / message
    ('{"timestamp": "T1", "level": "info", "message": "m"}', ("T1", "INFO", SRC, "m")),
    ('{"@timestamp": "T2", "severity": "warning", "msg": "m2"}', ("T2", "WARNING", SRC, "m2")),
    ('{"time": "T3", "level": "error", "message": "m3"}', ("T3", "ERROR", SRC, "m3")),
    # key priority: timestamp > @timestamp > time, level > severity, message > msg
    ('{"time": "c", "@timestamp": "b", "timestamp": "a"}',
     ("a", "INFO", SRC, '{"time": "c", "@timestamp": "b", "timestamp": "a"}')),
    ('{"level": "debug", "severity": "fatal", "message": "M", "msg": "m"}',
     (None, "DEBUG", SRC, "M")),
    # empty / null / falsy values fall through to the next key or the default
    ('{"timestamp": "", "time": "T"}',
     ("T", "INFO", SRC, '{"timestamp": "", "time": "T"}')),
    ('{"timestamp": null, "time": "T", "message": "m"}', ("T", "INFO", SRC, "m")),
    ('{"level": "", "severity": "fatal", "message": ""}',
     (None, "FATAL", SRC, '{"level": "", "severity": "fatal", "message": ""}')),
    ('{"level": 0, "severity": "warn", "message": "m"}', (None, "WARN", SRC, "m")),
    # missing message -> the whole raw line is the message
    ('{"timestamp": "T", "level": "ERROR"}',
     ("T", "ERROR", SRC, '{"timestamp": "T", "level": "ERROR"}')),
    # level is upper-cased but NOT normalised (warn stays WARN)
    ('{"level": "warn", "message": "m"}', (None, "WARN", SRC, "m")),
    # non-string values are kept as they are (timestamp) or str()'d (message)
    ('{"timestamp": 1764670508, "message": 123}', (1764670508, "INFO", SRC, "123")),
    ('{"message": {"a": 1}}', (None, "INFO", SRC, "{'a': 1}")),
    # empty object is a valid dict -> a row
    ("{}", (None, "INFO", SRC, "{}")),
    # unicode survives
    ('{"message": "Gr\\u00fc\\u00dfe \\u20ac"}', (None, "INFO", SRC, "Grüße €")),
    # line ending is stripped before parsing
    ('{"message": "m"}\r\n', (None, "INFO", SRC, "m")),
]


@pytest.mark.parametrize("line, expected", JSON_CASES)
def test_json_parser_cases(logp, line, expected):
    assert logp.JSONLogParser().parse(line, SRC) == expected


@pytest.mark.parametrize(
    "line",
    [
        "",
        "\n",
        "not json",
        "{broken",
        '{"a": 1,}',
        '["a", "list"]',
        "123",
        '"just a string"',
        "null",
        "true",
    ],
)
def test_json_parser_returns_none_for_non_objects(logp, line):
    assert logp.JSONLogParser().parse(line, SRC) is None


def test_json_parser_name(logp):
    assert logp.JSONLogParser.name == "JSON"


# ---------------------------------------------------------------------------
# AutoParser
# ---------------------------------------------------------------------------

AUTO_CASES = [
    # JSON object -> JSON parser
    ('{"timestamp": "T", "level": "warn", "message": "m"}', ("T", "WARN", SRC, "m")),
    # leading whitespace before { is allowed
    ('   {"time": "T", "severity": "error", "msg": "m"}', ("T", "ERROR", SRC, "m")),
    # starts with { but is not valid JSON -> text parser
    ("{not valid json but WARNING here}",
     (None, "WARNING", SRC, "{not valid json but WARNING here}")),
    ('{"broken": json', (None, "INFO", SRC, '{"broken": json')),
    # JSON list does not start with { -> text parser
    ('["a", "list"]', (None, "INFO", SRC, '["a", "list"]')),
    # plain text
    ("2026-12-02 10:15:03 INFO x", ("2026-12-02 10:15:03", "INFO", SRC, "2026-12-02 10:15:03 INFO x")),
    # a UTF-8 BOM in front of '{' is not whitespace -> JSON line is parsed as TEXT
    # current behaviour, BOM not handled (B8 in HANDOFF.md)
    ('\ufeff{"timestamp": "T", "level": "error", "message": "m"}',
     (None, "ERROR", SRC, '\ufeff{"timestamp": "T", "level": "error", "message": "m"}')),
]


AUTO_CASES_NEW = {
    # the level word must be the first word: "WARNING" inside the braces no longer counts
    "{not valid json but WARNING here}":
        (None, "INFO", SRC, "{not valid json but WARNING here}"),
    "2026-12-02 10:15:03 INFO x":
        ("2026-12-02 10:15:03.000", "INFO", SRC, "2026-12-02 10:15:03 INFO x"),
    # BOM line is still parsed as text (BOM handling is step 3.5); "error" is not the first word
    '\ufeff{"timestamp": "T", "level": "error", "message": "m"}':
        (None, "INFO", SRC, '\ufeff{"timestamp": "T", "level": "error", "message": "m"}'),
}


@pytest.mark.parametrize("line, expected", AUTO_CASES)
def test_auto_parser_cases(logp, is_new, line, expected):
    if is_new:
        expected = AUTO_CASES_NEW.get(line, expected)
    assert logp.AutoParser().parse(line, SRC) == expected


@pytest.mark.parametrize("line", ["", "\n"])
def test_auto_parser_skips_empty_lines(logp, line):
    assert logp.AutoParser().parse(line, SRC) is None


def test_auto_parser_name(logp):
    assert logp.AutoParser.name == "Auto Detect"


# ---------------------------------------------------------------------------
# Whole sample files through AutoParser
# ---------------------------------------------------------------------------

ASTERISK_EXPECTED = [
    (None, "NOTICE"), (None, "WARNING"), (None, "INFO"), (None, "ERROR"),
    (None, "NOTICE"), (None, "WARNING"), (None, "DEBUG"), (None, "ERROR"),
    # the 5-line SIP dump block: every line is its own INFO row
    (None, "INFO"), (None, "INFO"), (None, "INFO"), (None, "INFO"), (None, "INFO"),
    (None, "INFO"), (None, "NOTICE"), (None, "ERROR"),
]

SYSLOG_EXPECTED = [
    (None, "ERROR"), (None, "WARNING"), (None, "INFO"), (None, "INFO"), (None, "INFO"),
    (None, "INFO"), (None, "INFO"), (None, "CRITICAL"), (None, "DEBUG"), (None, "FATAL"),
]

ISO_EXPECTED = [
    ("2026-12-02T10:15:03.123Z", "INFO"),
    ("2026-12-02 10:15:03", "ERROR"),
    ("2026-12-02 10:15:04.500", "WARN"),
    ("2026-12-02T10:15:05+01:00", "DEBUG"),
    ("2026-12-02T10:15:06.250+0100", "TRACE"),
    (None, "INFO"),  # timestamp but no level word -> timestamp lost (B2)
    (None, "INFO"),  # same, 'Z' timestamp
    ("2026-12-02 10:16:01", "ERROR"),
    (None, "INFO"), (None, "INFO"), (None, "INFO"),  # stack trace lines (B2)
    (None, "INFO"), (None, "INFO"), (None, "INFO"),
    ("2026-12-02 10:16:02", "INFO"),
    ("2026-12-02 10:16:03", "INFO"),
    ("2026-12-02 10:16:04", "WARNING"),
    ("2026-12-02 10:17:00", "CRITICAL"),
    ("2026-12-02 10:17:01", "FATAL"),
    ("2026-12-02 10:17:02", "NOTICE"),
    (None, "INFO"),
    (None, "INFO"),
]


def _t(clock, level):
    return ("2026-12-02 " + clock, level)


# Phase 3.1: the same sample files through the new AutoParser (canonical times).
# Lines of the SIP dump and stack traces stay time-less INFO rows (out of scope).
SAMPLE_EXPECTED_NEW = {
    "asterisk.log": [
        _t("10:15:03.000", "NOTICE"), _t("10:15:04.000", "WARNING"),
        _t("10:15:05.000", "VERBOSE"), _t("10:15:06.000", "ERROR"),
        _t("10:15:07.000", "NOTICE"), _t("10:15:08.000", "WARNING"),
        _t("10:15:09.000", "DEBUG"), _t("10:15:10.000", "ERROR"),
        (None, "INFO"), (None, "INFO"), (None, "INFO"), (None, "INFO"), (None, "INFO"),
        _t("10:15:11.000", "VERBOSE"), _t("10:16:02.000", "NOTICE"),
        _t("10:16:30.000", "ERROR"),
    ],
    "syslog.log": [
        _t("10:15:03.000", "ERROR"), _t("10:15:04.000", "WARNING"),
        _t("10:15:05.000", "INFO"), _t("10:15:06.000", "INFO"),
        _t("10:15:07.000", "INFO"), _t("10:15:08.000", "INFO"),
        _t("10:15:09.000", "INFO"), _t("10:15:10.000", "CRITICAL"),
        _t("10:15:11.000", "DEBUG"), _t("10:15:12.000", "FATAL"),
    ],
    "iso_app.log": [
        _t("10:15:03.123", "INFO"), _t("10:15:03.456", "ERROR"),
        _t("10:15:04.500", "WARN"), _t("10:15:05.000", "DEBUG"),
        _t("10:15:06.250", "TRACE"), _t("10:15:07.000", "INFO"),
        _t("10:15:08.000", "INFO"), _t("10:16:01.000", "ERROR"),
        (None, "INFO"), (None, "INFO"), (None, "INFO"),  # stack trace lines
        (None, "INFO"), (None, "INFO"), (None, "INFO"),
        _t("10:16:02.000", "INFO"), _t("10:16:03.000", "INFO"),
        _t("10:16:04.000", "WARNING"), _t("10:17:00.000", "CRITICAL"),
        _t("10:17:01.000", "FATAL"), _t("10:17:02.000", "NOTICE"),
        (None, "INFO"), (None, "INFO"),
    ],
}


@pytest.mark.parametrize(
    "name, expected",
    [
        ("asterisk.log", ASTERISK_EXPECTED),
        ("syslog.log", SYSLOG_EXPECTED),
        ("iso_app.log", ISO_EXPECTED),
    ],
)
def test_sample_text_files_timestamp_and_level(logp, is_new, data_dir, name, expected):
    parser = logp.AutoParser()
    rows = [parser.parse(line, SRC) for line in lines_of(data_dir / name)]
    rows = [row for row in rows if row]
    if is_new:
        expected = SAMPLE_EXPECTED_NEW[name]
    assert [(row[0], row[1]) for row in rows] == expected
    # text rows: the message is always the whole raw line
    raw = [line.rstrip("\r\n") for line in lines_of(data_dir / name) if line.rstrip("\r\n")]
    assert [row[3] for row in rows] == raw
    assert {row[2] for row in rows} == {SRC}


def test_sample_asterisk_timestamps(logp, is_new, data_dir):
    # reference: current behaviour, bug B2 in HANDOFF.md: every row has no time.
    # new (Phase 3.1): only the 5 lines of the SIP dump have no time.
    parser = logp.AutoParser()
    rows = [parser.parse(line, SRC) for line in lines_of(data_dir / "asterisk.log")]
    rows = [row for row in rows if row]
    if is_new:
        assert sum(1 for row in rows if row[0] is None) == 5
    else:
        assert all(row[0] is None for row in rows)


def test_sample_jsonl_full_rows(logp, is_new, data_dir):
    parser = logp.AutoParser()
    rows = [parser.parse(line, SRC) for line in lines_of(data_dir / "app.jsonl")]
    if is_new:
        assert rows == JSONL_ROWS_NEW
        return
    assert rows == [
        ("2026-12-02T10:15:03.123Z", "INFO", SRC, "service started"),
        ("2026-12-02T10:15:04Z", "WARNING", SRC, "slow query from 192.0.2.10"),
        ("2026-12-02 10:15:05", "ERROR", SRC, "connection refused by 198.51.100.7"),
        ("2026-12-02 10:15:06", "INFO", SRC, "no level key here"),
        (None, "DEBUG", SRC, "no timestamp key here"),
        ("2026-12-02 10:15:07", "ERROR", SRC, '{"timestamp": "2026-12-02 10:15:07", "level": "ERROR"}'),
        (1764670508, "INFO", SRC, "numeric timestamp"),
        ("2026-12-02 10:15:09", "INFO", SRC, "Grüße ä € from example.net"),
        ("2026-12-02 10:15:10", "FATAL", SRC,
         '{"timestamp": "2026-12-02 10:15:10", "level": "", "severity": "fatal", "message": ""}'),
        # non-JSON line: handled by the text parser
        (None, "ERROR", SRC, "this line is not json at all but says ERROR once"),
        (None, "INFO", SRC, '["a", "list", "not", "an", "object"]'),
        (None, "INFO", SRC, '{"broken": json'),
        ("2026-12-02 10:15:11", "INFO", SRC, "last line"),
    ]


JSONL_ROWS_NEW = [
    ("2026-12-02 10:15:03.123", "INFO", SRC, "service started"),
    ("2026-12-02 10:15:04.000", "WARNING", SRC, "slow query from 192.0.2.10"),
    ("2026-12-02 10:15:05.000", "ERROR", SRC, "connection refused by 198.51.100.7"),
    ("2026-12-02 10:15:06.000", "INFO", SRC, "no level key here"),
    (None, "DEBUG", SRC, "no timestamp key here"),
    ("2026-12-02 10:15:07.000", "ERROR", SRC, '{"timestamp": "2026-12-02 10:15:07", "level": "ERROR"}'),
    (1764670508, "INFO", SRC, "numeric timestamp"),  # epoch handling: step 3.2
    ("2026-12-02 10:15:09.000", "INFO", SRC, "Grüße ä € from example.net"),
    ("2026-12-02 10:15:10.000", "FATAL", SRC,
     '{"timestamp": "2026-12-02 10:15:10", "level": "", "severity": "fatal", "message": ""}'),
    # non-JSON line: text parser; "ERROR" is not the first word any more
    (None, "INFO", SRC, "this line is not json at all but says ERROR once"),
    (None, "INFO", SRC, '["a", "list", "not", "an", "object"]'),
    (None, "INFO", SRC, '{"broken": json'),
    ("2026-12-02 10:15:11.000", "INFO", SRC, "last line"),
]

MIXED_ROWS_NEW = [
    ("2026-12-02 10:15:03.000", "INFO", SRC, "2026-12-02 10:15:03 INFO plain text line from 192.0.2.10"),
    ("2026-12-02 10:15:04.000", "WARN", SRC, "json line in the middle"),
    ("2026-12-02 10:15:05.000", "ERROR", SRC, "indented json line"),
    ("2026-12-02 10:15:06.000", "ERROR", SRC, "Dec  2 10:15:06 host1 app[1]: ERROR: syslog style line"),
    (None, "INFO", SRC, "{not valid json but starts with a brace, has WARNING in it}"),
    ("2026-12-02 10:15:08.000", "NOTICE", SRC, "[2026-12-02 10:15:08] NOTICE[1] pbx.c: asterisk style"),
    (None, "INFO", SRC, "just some free text without anything special"),
    ("2026-12-02 10:15:10.500", "DEBUG", SRC, "2026-12-02T10:15:10.500Z DEBUG iso with fraction"),
]


def test_sample_mixed_full_rows(logp, is_new, data_dir):
    parser = logp.AutoParser()
    rows = [parser.parse(line, SRC) for line in lines_of(data_dir / "mixed.txt")]
    rows = [row for row in rows if row]  # the blank line is skipped
    if is_new:
        assert rows == MIXED_ROWS_NEW
        return
    assert rows == [
        ("2026-12-02 10:15:03", "INFO", SRC, "2026-12-02 10:15:03 INFO plain text line from 192.0.2.10"),
        ("2026-12-02 10:15:04", "WARN", SRC, "json line in the middle"),
        ("2026-12-02 10:15:05", "ERROR", SRC, "indented json line"),
        (None, "ERROR", SRC, "Dec  2 10:15:06 host1 app[1]: ERROR: syslog style line"),
        (None, "WARNING", SRC, "{not valid json but starts with a brace, has WARNING in it}"),
        (None, "NOTICE", SRC, "[2026-12-02 10:15:08] NOTICE[1] pbx.c: asterisk style"),
        (None, "INFO", SRC, "just some free text without anything special"),
        ("2026-12-02T10:15:10.500Z", "DEBUG", SRC, "2026-12-02T10:15:10.500Z DEBUG iso with fraction"),
    ]


def test_sample_iso_long_line_and_unicode_preserved(logp, data_dir):
    parser = logp.AutoParser()
    rows = [parser.parse(line, SRC) for line in lines_of(data_dir / "iso_app.log")]
    umlaut = rows[15]
    assert "Grüße für Müller, Preis 5 € (ä ö ü)" in umlaut[3]
    long_row = rows[16]
    assert len(long_row[3]) == 458
    assert long_row[3].endswith("padding-end-of-line")


# ---------------------------------------------------------------------------
# ParserRegistry
# ---------------------------------------------------------------------------

@pytest.fixture
def parser_dir(logp):
    """The (temporary-home) plugin folder, emptied of .py files before and after."""

    def wipe():
        for path in logp.PARSER_DIR.glob("*.py"):
            path.unlink()

    wipe()
    yield logp.PARSER_DIR
    wipe()


@pytest.fixture
def builtins(is_new):
    """Names of the built-in parsers in registry order (Phase 3.1 added two)."""
    names = ["Auto Detect", "Text", "JSON"]
    return names + ["Asterisk", "Syslog"] if is_new else names


def test_registry_builtin_names_and_order(logp, builtins, parser_dir):
    registry = logp.ParserRegistry()
    assert registry.names() == builtins


def test_registry_get_returns_instances(logp, parser_dir):
    registry = logp.ParserRegistry()
    assert isinstance(registry.get("Auto Detect"), logp.AutoParser)
    assert isinstance(registry.get("Text"), logp.TextLogParser)
    assert isinstance(registry.get("JSON"), logp.JSONLogParser)


def test_registry_get_unknown_raises_value_error(logp, parser_dir):
    registry = logp.ParserRegistry()
    with pytest.raises(ValueError, match="Unknown parser: Nope"):
        registry.get("Nope")


def test_registry_register_requires_parse_method(logp, parser_dir):
    registry = logp.ParserRegistry()

    class NoParse:
        name = "NoParse"

    with pytest.raises(ValueError, match="Parser 'NoParse' does not implement parse"):
        registry.register(NoParse())


def test_registry_register_uses_class_name_when_no_name_attribute(logp, parser_dir):
    registry = logp.ParserRegistry()

    class Unnamed:
        def parse(self, line, source):
            return None

    registry.register(Unnamed())
    assert "Unnamed" in registry.names()


def test_registry_register_same_name_replaces(logp, builtins, parser_dir):
    registry = logp.ParserRegistry()
    replacement = logp.TextLogParser()
    registry.register(replacement)
    assert registry.names() == builtins
    assert registry.get("Text") is replacement


PLUGIN_OK = '''
class ShoutParser:
    name = "Shout"

    def parse(self, line, source):
        line = line.rstrip("\\r\\n")
        if not line:
            return None
        return ("T0", "INFO", source, line.upper())
'''


def test_registry_loads_custom_plugin(logp, builtins, parser_dir):
    (parser_dir / "shout.py").write_text(PLUGIN_OK, encoding="utf-8")
    registry = logp.ParserRegistry()
    assert registry.names() == builtins + ["Shout"]
    assert registry.get("Shout").parse("hello\n", "s") == ("T0", "INFO", "s", "HELLO")


def test_registry_reload_picks_up_new_and_removed_plugins(logp, parser_dir):
    registry = logp.ParserRegistry()
    assert "Shout" not in registry.names()
    (parser_dir / "shout.py").write_text(PLUGIN_OK, encoding="utf-8")
    registry.reload()
    assert "Shout" in registry.names()
    (parser_dir / "shout.py").unlink()
    registry.reload()
    assert "Shout" not in registry.names()


def test_registry_plugins_loaded_in_filename_order(logp, builtins, parser_dir):
    (parser_dir / "b_plugin.py").write_text(PLUGIN_OK.replace("Shout", "BParser"), encoding="utf-8")
    (parser_dir / "a_plugin.py").write_text(PLUGIN_OK.replace("Shout", "AParser"), encoding="utf-8")
    registry = logp.ParserRegistry()
    assert registry.names() == builtins + ["AParser", "BParser"]


def test_registry_skips_plugin_files_starting_with_underscore(logp, parser_dir):
    (parser_dir / "_hidden.py").write_text(PLUGIN_OK, encoding="utf-8")
    registry = logp.ParserRegistry()
    assert "Shout" not in registry.names()


def test_registry_ignores_non_py_files(logp, parser_dir):
    (parser_dir / "shout.txt").write_text(PLUGIN_OK, encoding="utf-8")
    registry = logp.ParserRegistry()
    assert "Shout" not in registry.names()


def test_registry_plugin_can_override_builtin_name(logp, builtins, parser_dir):
    (parser_dir / "text2.py").write_text(
        PLUGIN_OK.replace('name = "Shout"', 'name = "Text"'), encoding="utf-8"
    )
    registry = logp.ParserRegistry()
    assert registry.names() == builtins
    assert registry.get("Text").parse("abc", "s") == ("T0", "INFO", "s", "ABC")


def test_registry_broken_plugin_is_reported_on_stderr_not_raised(logp, builtins, parser_dir, capsys):
    (parser_dir / "broken.py").write_text("this is not python (\n", encoding="utf-8")
    registry = logp.ParserRegistry()
    assert registry.names() == builtins
    err = capsys.readouterr().err
    assert "LogP: failed to load parser" in err
    assert "broken.py" in err


def test_registry_plugin_without_parser_class_is_reported(logp, builtins, parser_dir, capsys):
    (parser_dir / "empty.py").write_text("X = 1\n", encoding="utf-8")
    registry = logp.ParserRegistry()
    assert registry.names() == builtins
    assert "LogP: no parser classes found in" in capsys.readouterr().err


def test_registry_ignores_imported_classes_with_parse_method(logp, builtins, parser_dir, capsys):
    # email.parser.Parser has a parse() method but lives in another module
    (parser_dir / "imp.py").write_text("from email.parser import Parser\n", encoding="utf-8")
    registry = logp.ParserRegistry()
    assert registry.names() == builtins
    assert "no parser classes found" in capsys.readouterr().err


def test_registry_plugin_class_that_cannot_be_constructed(logp, builtins, parser_dir, capsys):
    code = (
        "class NeedsArg:\n"
        "    name = 'NeedsArg'\n"
        "    def __init__(self, required):\n"
        "        pass\n"
        "    def parse(self, line, source):\n"
        "        return None\n"
    )
    (parser_dir / "needs_arg.py").write_text(code, encoding="utf-8")
    registry = logp.ParserRegistry()
    assert registry.names() == builtins
    assert "LogP: failed to load parser" in capsys.readouterr().err


def test_registry_plugin_with_several_classes_registers_all(logp, builtins, parser_dir):
    code = PLUGIN_OK + PLUGIN_OK.replace("Shout", "Second")
    (parser_dir / "two.py").write_text(code, encoding="utf-8")
    registry = logp.ParserRegistry()
    # inspect.getmembers returns classes sorted by class name
    assert registry.names() == builtins + ["Second", "Shout"]


def test_registry_plugin_with_parse_lines_is_kept_as_is(logp, parser_dir):
    code = (
        "class Multi:\n"
        "    name = 'Multi'\n"
        "    def parse(self, line, source):\n"
        "        return None\n"
        "    def parse_lines(self, lines, source):\n"
        "        for line in lines:\n"
        "            yield ('T', 'INFO', source, line.strip())\n"
    )
    (parser_dir / "multi.py").write_text(code, encoding="utf-8")
    registry = logp.ParserRegistry()
    parser = registry.get("Multi")
    assert list(parser.parse_lines(["a\n", "b\n"], "s")) == [
        ("T", "INFO", "s", "a"),
        ("T", "INFO", "s", "b"),
    ]


def test_json_module_available_for_plugin_contract(logp):
    # contract used by the loader: a plugin row is (timestamp, level, source, message)
    row = logp.JSONLogParser().parse(json.dumps({"message": "m"}), "s")
    assert len(row) == 4
