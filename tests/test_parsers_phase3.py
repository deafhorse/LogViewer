# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Phase 3.1: time stamps, Asterisk/Syslog parsers, fixed text parser, Auto order.

logview only (not dual-run): these behaviours do not exist in logp.py.
The reference date ("now") is always passed in, so nothing depends on today's date.
"""

import time
from datetime import datetime

import pytest

from logview.core.parsers import (
    AsteriskParser,
    AutoParser,
    JSONLogParser,
    SyslogParser,
    TextLogParser,
    timestamps,
)

NOW = datetime(2026, 12, 2, 12, 0, 0)
SRC = "src.log"


def lines_of(path):
    with open(path, encoding="utf-8", newline=None) as handle:
        return handle.readlines()


# ---------------------------------------------------------------------------
# timestamps.normalize
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected",
    [
        ("2026-12-02 10:15:03", "2026-12-02 10:15:03.000"),
        ("2026-12-02T10:15:03", "2026-12-02 10:15:03.000"),
        ("2026-12-02T10:15:03.123Z", "2026-12-02 10:15:03.123"),
        ("2026-12-02 10:15:03,456", "2026-12-02 10:15:03.456"),
        ("2026-12-02 10:15:03.5", "2026-12-02 10:15:03.500"),
        ("2026-12-02 10:15:03.12", "2026-12-02 10:15:03.120"),
        # longer fractions are truncated, not rounded
        ("2026-12-02 10:15:03.123987", "2026-12-02 10:15:03.123"),
        ("2026-12-02 10:15:03.9999999", "2026-12-02 10:15:03.999"),
        # the zone is dropped, the wall-clock time stays as written
        ("2026-12-02T10:15:05+01:00", "2026-12-02 10:15:05.000"),
        ("2026-12-02T10:15:06.250+0100", "2026-12-02 10:15:06.250"),
        ("2026-12-02T23:59:59-05:00", "2026-12-02 23:59:59.000"),
        ("2026-12-02T10:15:08Z", "2026-12-02 10:15:08.000"),
        # syslog / Asterisk style, year taken from the reference date
        ("Dec  2 10:15:03", "2026-12-02 10:15:03.000"),
        ("Dec  3 10:15:03", "2026-12-03 10:15:03.000"),
        ("dec  2 10:15:03", "2026-12-02 10:15:03.000"),
        ("DEC 2 10:15:03", "2026-12-02 10:15:03.000"),
        ("Dec  2 10:15:03.456", "2026-12-02 10:15:03.456"),
        ("Dec  2 10:15:03,4", "2026-12-02 10:15:03.400"),
        ("Jan  1 00:00:00", "2026-01-01 00:00:00.000"),
        # surrounding blanks are tolerated for a standalone value
        ("  2026-12-02 10:15:03  ", "2026-12-02 10:15:03.000"),
    ],
)
def test_normalize_formats(text, expected):
    result = timestamps.normalize(text, NOW)
    assert result == expected
    assert len(result) == 23


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not a time",
        "1764670508",
        "2026-12-02",
        "10:15:03",
        "2026-13-02 10:15:03",   # month 13
        "2026-02-30 10:15:03",   # Feb 30
        "2026-02-29 10:15:03",   # 2026 is no leap year
        "2026-12-02 24:00:00",
        "2026-12-02 10:60:00",
        "2026-12-02 10:15:61",
        "Feb 30 10:15:03",
        "Foo  2 10:15:03",
        "Dec 32 10:15:03",
        "Dec  0 10:15:03",
        "2026-12-02 10:15:03 and more",
        None,
        1764670508,
    ],
)
def test_normalize_rejects_non_timestamps(text):
    assert timestamps.normalize(text, NOW) is None


def test_normalize_or_keep_returns_the_original_when_unknown():
    assert timestamps.normalize_or_keep(1764670508, NOW) == 1764670508
    assert timestamps.normalize_or_keep("garbage", NOW) == "garbage"
    assert timestamps.normalize_or_keep(None, NOW) is None
    assert timestamps.normalize_or_keep("2026-12-02 10:15:03", NOW) == "2026-12-02 10:15:03.000"


# ---------------------------------------------------------------------------
# year rule for year-less dates
# ---------------------------------------------------------------------------

def test_year_rule_same_year():
    assert timestamps.normalize("Dec  2 10:15:03", NOW) == "2026-12-02 10:15:03.000"
    assert timestamps.normalize("Mar  5 08:00:00", NOW) == "2026-03-05 08:00:00.000"


def test_year_rule_december_line_read_on_january_first_is_previous_year():
    now = datetime(2027, 1, 1, 9, 0, 0)
    assert timestamps.normalize("Dec 31 23:59:59", now) == "2026-12-31 23:59:59.000"
    assert timestamps.normalize("Jan  1 08:00:00", now) == "2027-01-01 08:00:00.000"


def test_year_rule_up_to_one_day_ahead_keeps_the_current_year():
    now = datetime(2026, 12, 2, 12, 0, 0)
    # clock skew: one day (and exactly one day) ahead of "now" is still this year
    assert timestamps.normalize("Dec  3 11:59:59", now) == "2026-12-03 11:59:59.000"
    assert timestamps.normalize("Dec  3 12:00:00", now) == "2026-12-03 12:00:00.000"
    # more than one day ahead: previous year
    assert timestamps.normalize("Dec  3 12:00:01", now) == "2025-12-03 12:00:01.000"
    assert timestamps.normalize("Dec 25 10:00:00", now) == "2025-12-25 10:00:00.000"


def test_year_rule_feb_29():
    # 2024 was a leap year: in 2026 (no Feb 29) the newest valid year is used
    assert timestamps.normalize("Feb 29 10:00:00", NOW) == "2024-02-29 10:00:00.000"
    leap_now = datetime(2028, 3, 1, 12, 0, 0)
    assert timestamps.normalize("Feb 29 10:00:00", leap_now) == "2028-02-29 10:00:00.000"
    assert timestamps.normalize("Feb 30 10:00:00", leap_now) is None


def test_reference_date_can_be_a_callable():
    assert timestamps.normalize("Dec  2 10:15:03", lambda: datetime(2030, 12, 2)) == "2030-12-02 10:15:03.000"


def test_default_reference_is_the_current_time(monkeypatch):
    monkeypatch.setattr(timestamps, "current_time", lambda: datetime(2031, 6, 15, 12, 0, 0))
    assert timestamps.normalize("Jun 15 10:00:00") == "2031-06-15 10:00:00.000"
    assert TextLogParser().parse("Jun 15 10:00:00 x", SRC)[0] == "2031-06-15 10:00:00.000"


def test_canonical_format_sorts_as_text():
    values = ["2026-12-02T10:15:03Z", "2026-12-02 10:15:03.5", "2026-12-02 10:15:03,25",
              "2026-12-02T09:59:59+02:00", "Dec  2 10:15:04"]
    canon = [timestamps.normalize(v, NOW) for v in values]
    expected_order = [
        "2026-12-02 09:59:59.000", "2026-12-02 10:15:03.000", "2026-12-02 10:15:03.250",
        "2026-12-02 10:15:03.500", "2026-12-02 10:15:04.000",
    ]
    assert sorted(canon) == expected_order


# ---------------------------------------------------------------------------
# TextLogParser
# ---------------------------------------------------------------------------

def text(line):
    return TextLogParser(NOW).parse(line, SRC)


@pytest.mark.parametrize(
    "line, timestamp, level",
    [
        ("2026-12-02 10:15:03 ERROR boom", "2026-12-02 10:15:03.000", "ERROR"),
        ("[2026-12-02 10:15:03] ERROR boom", "2026-12-02 10:15:03.000", "ERROR"),
        ("[2026-12-02 10:15:03.250] [warn] boom", "2026-12-02 10:15:03.250", "WARN"),
        ("2026-12-02 10:15:03 [ERROR] boom", "2026-12-02 10:15:03.000", "ERROR"),
        ("2026-12-02 10:15:03 ERROR: boom", "2026-12-02 10:15:03.000", "ERROR"),
        ("2026-12-02 10:15:03 - ERROR - boom", "2026-12-02 10:15:03.000", "ERROR"),
        ("2026-12-02 10:15:03 | Error | boom", "2026-12-02 10:15:03.000", "ERROR"),
        ("2026-12-02 10:15:03|WARNING|boom", "2026-12-02 10:15:03.000", "WARNING"),
        ("   2026-12-02 10:15:03,456 debug x", "2026-12-02 10:15:03.456", "DEBUG"),
        ("Dec  2 10:15:03 INFO started", "2026-12-02 10:15:03.000", "INFO"),
        ("[Dec  2 10:15:03] VERBOSE x", "2026-12-02 10:15:03.000", "VERBOSE"),
        ("ERROR boom", None, "ERROR"),
        ("[error] boom", None, "ERROR"),
        ("  Fatal: boom", None, "FATAL"),
        ("VERBOSE x", None, "VERBOSE"),
        # B2: the timestamp survives when there is no level
        ("2026-12-02 10:15:07 heartbeat ok", "2026-12-02 10:15:07.000", "INFO"),
        ("2026-12-02T10:15:08Z service-b pool size=10", "2026-12-02 10:15:08.000", "INFO"),
        # level rule: first level word among the first 4 words; word 1 any case,
        # words 2-4 only UPPER-case; a level word further right does not count (B9)
        ("2026-12-02 10:15:03 service ERROR later", "2026-12-02 10:15:03.000", "ERROR"),
        ("2026-12-02 10:15:03 service error later", "2026-12-02 10:15:03.000", "INFO"),
        ("2026-12-02 10:15:03 a b c ERROR", "2026-12-02 10:15:03.000", "ERROR"),   # 4th word
        ("2026-12-02 10:15:03 a b c d ERROR", "2026-12-02 10:15:03.000", "INFO"),  # 5th word
        ("2026-12-02 10:15:03,123 [main] ERROR com.x - boom", "2026-12-02 10:15:03.123", "ERROR"),
        ("2026-12-02 10:15:03,123 - myapp - ERROR - boom", "2026-12-02 10:15:03.123", "ERROR"),
        ("2026-12-02 10:15:03 UTC ERROR x", "2026-12-02 10:15:03.000", "ERROR"),
        ("2026-12-02 10:15:03 warning low", "2026-12-02 10:15:03.000", "WARNING"),
        ("2026-12-02 10:15:03 INFO then ERROR later", "2026-12-02 10:15:03.000", "INFO"),
        ("a b c d ERROR", None, "INFO"),
        ("{not valid json but WARNING here}", None, "INFO"),
        ("{not json ERROR}", None, "ERROR"),
        ("connection error from peer", None, "INFO"),
        # short zone offset, right edge of the time
        ("2026-12-02T10:15:03+05 ERROR x", "2026-12-02 10:15:03.000", "ERROR"),
        ("10:15:0312 ERROR x", None, "ERROR"),
        ("Dec  2 10:15:03xyz ERROR x", None, "ERROR"),
        ("2026-12-02 10:15:03xyz ERROR x", None, "ERROR"),
        ("INFORMATION about errors", None, "INFO"),
        ("2026-12-02 10:15:03 WARNINGS ahead", "2026-12-02 10:15:03.000", "INFO"),
        ("2026-12-02 10:15:03 ERROR_CODE=5", "2026-12-02 10:15:03.000", "INFO"),
        # invalid date is no time stamp
        ("2026-02-30 10:15:03 ERROR boom", None, "ERROR"),
        # continuation lines stay time-less INFO rows
        ('  File "/opt/example/worker.py", line 42, in run', None, "INFO"),
    ],
)
def test_text_parser_time_and_level(line, timestamp, level):
    row = text(line)
    assert row == (timestamp, level, SRC, line)


def test_text_parser_message_is_the_raw_line():
    assert text("INFO crlf\r\n")[3] == "INFO crlf"
    assert text("INFO trailing   ")[3] == "INFO trailing   "
    assert text("   ") == (None, "INFO", SRC, "   ")
    assert text("") is None
    assert text("\r\n") is None


def test_text_parser_long_lines_are_fast():
    started = time.perf_counter()
    blank = " " * 40000
    assert text(blank) == (None, "INFO", SRC, blank)
    junk = "[" * 40000
    assert text(junk)[1] == "INFO"
    dashes = "2026-12-02 10:15:03 " + "- " * 20000
    assert text(dashes)[1] == "INFO"
    seps = "2026-12-02 10:15:03 " + "|" * 40000
    assert text(seps)[1] == "INFO"
    assert time.perf_counter() - started < 2


# ---------------------------------------------------------------------------
# AsteriskParser
# ---------------------------------------------------------------------------

def ast(line):
    return AsteriskParser(NOW).parse(line, SRC)


@pytest.mark.parametrize(
    "line, timestamp, level",
    [
        ("[Dec  2 10:15:03] NOTICE[1234][C-00000001] chan_sip.c: x", "2026-12-02 10:15:03.000", "NOTICE"),
        ("[2026-12-02 10:15:05] VERBOSE[1240][C-00000002] pbx.c: x", "2026-12-02 10:15:05.000", "VERBOSE"),
        ("[2026-12-02 10:15:05.123] DEBUG[1] x", "2026-12-02 10:15:05.123", "DEBUG"),
        ("[Dec  2 10:15:05.5] WARNING[1] x", "2026-12-02 10:15:05.500", "WARNING"),
        ("[2026-12-02 10:16:02] ERROR[1270] manager.c: x", "2026-12-02 10:16:02.000", "ERROR"),
        ("[2026-12-02 10:16:02] SECURITY[1270] x", "2026-12-02 10:16:02.000", "SECURITY"),
        ("[Dec  2 10:16:02] DTMF[9][C-00000001] x", "2026-12-02 10:16:02.000", "DTMF"),
        ("[Dec  2 10:16:02]  ERROR[9] two blanks", "2026-12-02 10:16:02.000", "ERROR"),
    ],
)
def test_asterisk_lines(line, timestamp, level):
    assert ast(line) == (timestamp, level, SRC, line)


def test_asterisk_detect():
    parser = AsteriskParser(NOW)
    assert parser.detect("[Dec  2 10:15:03] NOTICE[1234] x")
    assert parser.detect("[2026-12-02 10:15:03] ERROR[1] x")
    assert not parser.detect("2026-12-02 10:15:03 ERROR x")
    assert not parser.detect("[2026-12-02 10:15:03] error without bracket")
    assert not parser.detect("[2026-12-02 10:15:03] ERROR without bracket")
    assert not parser.detect("[2026-12-02 10:15:03] notice[1] lower case level")
    assert not parser.detect("Dec  2 10:15:03 host kernel: x")
    assert not parser.detect("")
    assert parser.parse_strict("plain text", SRC) is None


def test_asterisk_parser_standalone_falls_back_to_text_behaviour():
    assert ast("plain text") == (None, "INFO", SRC, "plain text")
    assert ast("2026-12-02 10:15:03 ERROR boom") == (
        "2026-12-02 10:15:03.000", "ERROR", SRC, "2026-12-02 10:15:03 ERROR boom")
    assert ast("   ") == (None, "INFO", SRC, "   ")
    assert ast("") is None


def test_asterisk_message_strips_only_line_end():
    assert ast("[Dec  2 10:15:03] NOTICE[1] x  \r\n")[3] == "[Dec  2 10:15:03] NOTICE[1] x  "


def test_asterisk_name():
    assert AsteriskParser.name == "Asterisk"


# ---------------------------------------------------------------------------
# SyslogParser
# ---------------------------------------------------------------------------

def sysl(line):
    return SyslogParser(NOW).parse(line, SRC)


@pytest.mark.parametrize(
    "line, timestamp, level",
    [
        ("Dec  2 10:15:03 host1 kamailio[123]: ERROR: <core> x", "2026-12-02 10:15:03.000", "ERROR"),
        ("Dec  2 10:15:09 host3 app[321]: debug: cache miss", "2026-12-02 10:15:09.000", "DEBUG"),
        ("Dec  2 10:15:09 host3 app[321]: fatal: cannot open", "2026-12-02 10:15:09.000", "FATAL"),
        ("Dec  3 10:15:09 host3 app[321]: Warn: low", "2026-12-03 10:15:09.000", "WARN"),
        ("Dec  2 10:15:09 host3 app[321]: WARNING: low", "2026-12-02 10:15:09.000", "WARNING"),
        ("Dec  2 10:15:09 host3 app[321]: verbose: x", "2026-12-02 10:15:09.000", "VERBOSE"),
        ("Dec  2 10:15:09 host3 app[321]: trace: x", "2026-12-02 10:15:09.000", "TRACE"),
        ("Dec  2 10:15:09 host3 app[321]: NOTICE: x", "2026-12-02 10:15:09.000", "NOTICE"),
        ("Dec  2 10:15:09 host3 app[321]: CRITICAL: x", "2026-12-02 10:15:09.000", "CRITICAL"),
        # [pid] is optional
        ("Dec  2 10:15:09 host1 kernel: [12345.678] eth0: link up", "2026-12-02 10:15:09.000", "INFO"),
        ("Dec  2 10:15:09 host1 kernel: ERROR: oops", "2026-12-02 10:15:09.000", "ERROR"),
        # no level word at the start of the message -> INFO
        ("Dec  2 10:15:06 host2 sshd[456]: Failed password for x", "2026-12-02 10:15:06.000", "INFO"),
        ("Dec  2 10:15:06 host2 sshd[456]: the ERROR: is later", "2026-12-02 10:15:06.000", "INFO"),
        ("Dec  2 10:15:06 host2 sshd[456]: ERRORS: not a level", "2026-12-02 10:15:06.000", "INFO"),
        ("Dec  2 10:15:06 host2 sshd[456]: ERROR without colon", "2026-12-02 10:15:06.000", "INFO"),
        ("Dec  2 10:15:08 host2 CRON[789]: (root) CMD (/usr/local/bin/backup.sh)", "2026-12-02 10:15:08.000", "INFO"),
    ],
)
def test_syslog_lines(line, timestamp, level):
    assert sysl(line) == (timestamp, level, SRC, line)


def test_syslog_detect():
    parser = SyslogParser(NOW)
    assert parser.detect("Dec  2 10:15:03 host1 kamailio[123]: ERROR: x")
    assert parser.detect("Dec  2 10:15:03 host1 kernel: x")
    assert not parser.detect("Dec  2 10:15:03 service started")   # no "prog:"
    assert not parser.detect("2026-12-02 10:15:03 host1 app: x")
    assert not parser.detect("[Dec  2 10:15:03] NOTICE[1] x")
    assert not parser.detect("")
    assert parser.parse_strict("plain text", SRC) is None


def test_syslog_standalone_falls_back_to_text_behaviour():
    # a syslog-style time without "host prog:" still gets its time from the text parser
    assert sysl("Dec  2 10:15:03 service started") == (
        "2026-12-02 10:15:03.000", "INFO", SRC, "Dec  2 10:15:03 service started")
    assert sysl("plain") == (None, "INFO", SRC, "plain")
    assert sysl("") is None


def test_syslog_name():
    assert SyslogParser.name == "Syslog"


# ---------------------------------------------------------------------------
# JSON time stamps
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "line, timestamp",
    [
        ('{"timestamp": "2026-12-02T10:15:03.123Z", "message": "m"}', "2026-12-02 10:15:03.123"),
        ('{"@timestamp": "2026-12-02T10:15:04+01:00", "message": "m"}', "2026-12-02 10:15:04.000"),
        ('{"time": "2026-12-02 10:15:05,5", "message": "m"}', "2026-12-02 10:15:05.500"),
        ('{"time": "Dec  2 10:15:06", "message": "m"}', "2026-12-02 10:15:06.000"),
        # unknown strings and numbers stay as they are (epoch handling: step 3.2)
        ('{"timestamp": "T1", "message": "m"}', "T1"),
        ('{"timestamp": "yesterday", "message": "m"}', "yesterday"),
        ('{"timestamp": 1764670508, "message": "m"}', 1764670508),
        ('{"message": "m"}', None),
    ],
)
def test_json_timestamp_is_canonical_when_recognised(line, timestamp):
    assert JSONLogParser(NOW).parse(line, SRC)[0] == timestamp


# ---------------------------------------------------------------------------
# AutoParser: JSON -> Asterisk -> Syslog -> Text
# ---------------------------------------------------------------------------

def auto(line):
    return AutoParser(NOW).parse(line, SRC)


def test_auto_detection_order():
    assert auto('{"timestamp": "2026-12-02 10:15:03", "level": "warn", "message": "m"}') == (
        "2026-12-02 10:15:03.000", "WARN", SRC, "m")
    assert auto("[Dec  2 10:15:03] VERBOSE[1] pbx.c: x")[:2] == ("2026-12-02 10:15:03.000", "VERBOSE")
    assert auto("Dec  2 10:15:03 host1 app[1]: ERROR: x")[:2] == ("2026-12-02 10:15:03.000", "ERROR")
    assert auto("2026-12-02 10:15:03 WARNING x")[:2] == ("2026-12-02 10:15:03.000", "WARNING")
    assert auto("just text")[:2] == (None, "INFO")
    # a line that starts with { but is no JSON goes on to the other parsers
    # (text rule: ERROR is within the first 4 words and upper-case)
    assert auto("{not json ERROR}")[:2] == (None, "ERROR")
    assert auto("{not valid json but WARNING here}")[:2] == (None, "INFO")
    assert auto("") is None


def test_auto_passes_the_reference_date_to_all_parsers():
    now = datetime(2030, 12, 2, 12, 0, 0)
    parser = AutoParser(now)
    assert parser.asterisk.now == parser.syslog.now == parser.text.now == parser.json.now == now
    assert parser.parse("[Dec  2 10:15:03] NOTICE[1] x", SRC)[0] == "2030-12-02 10:15:03.000"
    assert parser.parse("Dec  2 10:15:03 h p: x", SRC)[0] == "2030-12-02 10:15:03.000"
    assert parser.parse("Dec  2 10:15:03 free text", SRC)[0] == "2030-12-02 10:15:03.000"
    assert parser.parse('{"time": "Dec  2 10:15:03"}', SRC)[0] == "2030-12-02 10:15:03.000"


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

def test_registry_lists_the_new_parsers(tmp_path):
    from logview.core.parsers import ParserRegistry

    registry = ParserRegistry(tmp_path)
    assert registry.names() == ["Auto Detect", "Text", "JSON", "Asterisk", "Syslog"]
    assert isinstance(registry.get("Asterisk"), AsteriskParser)
    assert isinstance(registry.get("Syslog"), SyslogParser)


# ---------------------------------------------------------------------------
# Sample files: every line, exact canonical time and level
# ---------------------------------------------------------------------------

def rows_of(data_dir, name, parser=None):
    parser = parser or AutoParser(NOW)
    rows = [parser.parse(line, SRC) for line in lines_of(data_dir / name)]
    return [row for row in rows if row]


def clock(value, level):
    return ("2026-12-02 " + value if value else None, level)


ASTERISK_LOG = [
    clock("10:15:03.000", "NOTICE"), clock("10:15:04.000", "WARNING"),
    clock("10:15:05.000", "VERBOSE"), clock("10:15:06.000", "ERROR"),
    clock("10:15:07.000", "NOTICE"), clock("10:15:08.000", "WARNING"),
    clock("10:15:09.000", "DEBUG"), clock("10:15:10.000", "ERROR"),
    clock(None, "INFO"), clock(None, "INFO"), clock(None, "INFO"),     # SIP dump
    clock(None, "INFO"), clock(None, "INFO"),
    clock("10:15:11.000", "VERBOSE"), clock("10:16:02.000", "NOTICE"),
    clock("10:16:30.000", "ERROR"),
]

SYSLOG_LOG = [
    clock("10:15:03.000", "ERROR"), clock("10:15:04.000", "WARNING"),
    clock("10:15:05.000", "INFO"), clock("10:15:06.000", "INFO"),
    clock("10:15:07.000", "INFO"), clock("10:15:08.000", "INFO"),
    clock("10:15:09.000", "INFO"), clock("10:15:10.000", "CRITICAL"),
    clock("10:15:11.000", "DEBUG"), clock("10:15:12.000", "FATAL"),
]

ISO_APP_LOG = [
    clock("10:15:03.123", "INFO"), clock("10:15:03.456", "ERROR"),
    clock("10:15:04.500", "WARN"), clock("10:15:05.000", "DEBUG"),
    clock("10:15:06.250", "TRACE"), clock("10:15:07.000", "INFO"),
    clock("10:15:08.000", "INFO"), clock("10:16:01.000", "ERROR"),
    clock(None, "INFO"), clock(None, "INFO"), clock(None, "INFO"),     # stack trace
    clock(None, "INFO"), clock(None, "INFO"), clock(None, "INFO"),
    clock("10:16:02.000", "INFO"), clock("10:16:03.000", "INFO"),
    clock("10:16:04.000", "WARNING"), clock("10:17:00.000", "CRITICAL"),
    clock("10:17:01.000", "FATAL"), clock("10:17:02.000", "NOTICE"),
    clock(None, "INFO"), clock(None, "INFO"),
]

MIXED_TXT = [
    clock("10:15:03.000", "INFO"), clock("10:15:04.000", "WARN"),
    clock("10:15:05.000", "ERROR"), clock("10:15:06.000", "ERROR"),
    clock(None, "INFO"), clock("10:15:08.000", "NOTICE"),
    clock(None, "INFO"), ("2026-12-02 10:15:10.500", "DEBUG"),
]


@pytest.mark.parametrize(
    "name, expected",
    [
        ("asterisk.log", ASTERISK_LOG),
        ("syslog.log", SYSLOG_LOG),
        ("iso_app.log", ISO_APP_LOG),
        ("mixed.txt", MIXED_TXT),
    ],
)
def test_sample_files_exact_time_and_level(data_dir, name, expected):
    rows = rows_of(data_dir, name)
    assert [(row[0], row[1]) for row in rows] == expected
    raw = [line.rstrip("\r\n") for line in lines_of(data_dir / name) if line.rstrip("\r\n")]
    if name != "mixed.txt":  # JSON lines in mixed.txt carry their message field
        assert [row[3] for row in rows] == raw


def test_sample_files_through_the_dedicated_parsers(data_dir):
    # the dedicated parsers give the same rows as Auto Detect for their own format
    assert [(r[0], r[1]) for r in rows_of(data_dir, "asterisk.log", AsteriskParser(NOW))] == ASTERISK_LOG
    assert [(r[0], r[1]) for r in rows_of(data_dir, "syslog.log", SyslogParser(NOW))] == SYSLOG_LOG


def test_sample_asterisk_dump_lines_are_timeless_info_rows(data_dir):
    rows = rows_of(data_dir, "asterisk.log")
    dump = [row for row in rows if row[0] is None]
    assert len(dump) == 5
    assert all(row[1] == "INFO" for row in dump)


def test_every_stored_timestamp_is_canonical(data_dir):
    for name in ("asterisk.log", "syslog.log", "iso_app.log", "mixed.txt", "app.jsonl"):
        for row in rows_of(data_dir, name):
            stamp = row[0]
            if stamp is None or not isinstance(stamp, str):
                continue
            assert len(stamp) == 23 and stamp[10] == " " and stamp[19] == ".", (name, stamp)


# ---------------------------------------------------------------------------
# Review fixes (step 3.1)
# ---------------------------------------------------------------------------

def test_auto_detect_level_word_as_host_is_not_syslog():
    # "ERROR" is read as the host by a naive syslog pattern -> level INFO (wrong)
    assert auto("Dec  2 10:15:03 ERROR something: happened") == (
        "2026-12-02 10:15:03.000", "ERROR", SRC, "Dec  2 10:15:03 ERROR something: happened")
    assert auto("Dec  2 10:15:03 error something: happened")[1] == "ERROR"
    assert not SyslogParser(NOW).detect("Dec  2 10:15:03 ERROR something: happened")
    assert not SyslogParser(NOW).detect("Dec  2 10:15:03 warning something: happened")
    # a real host that merely starts with a level word is still a host
    assert SyslogParser(NOW).detect("Dec  2 10:15:03 errors1 app: x")
    # syslog line without LEVEL: at the start of the message -> INFO
    assert auto("Dec  2 10:15:03 host1 app[1]: something happened")[1] == "INFO"


def test_asterisk_only_known_levels_with_bracket_straight_after():
    parser = AsteriskParser(NOW)
    assert not parser.detect("[2026-12-02 10:15:03] GET[/index] 200")
    assert not parser.detect("[2026-12-02 10:15:03] ERROR [1] x")      # space before [
    assert not parser.detect("[2026-12-02 10:15:03] ERRORS[1] x")
    assert parser.detect("[2026-12-02 10:15:03] SECURITY[1] x")
    assert parser.detect("[2026-12-02 10:15:03] INFO[1] x")           # shared level word
    # unknown word falls through to Text: time kept, level INFO
    assert auto("[2026-12-02 10:15:03] GET[/index] 200")[:2] == ("2026-12-02 10:15:03.000", "INFO")
    assert ast("[2026-12-02 10:15:03] GET[/index] 200")[:2] == ("2026-12-02 10:15:03.000", "INFO")


def test_log_re_keeps_its_old_meaning_for_plugins():
    from logview.core.parsers import LOG_RE

    match = LOG_RE.search("2026-12-02 10:15:03 something ERROR later")
    assert match.group("timestamp") == "2026-12-02 10:15:03"
    assert match.group("level") == "ERROR"
    assert LOG_RE.search("connection error from peer").group("level") == "error"
    assert LOG_RE.search("nothing here") is None


def test_text_level_rule_is_linear_on_adversarial_lines():
    started = time.perf_counter()
    for line in (
        "A " * 25000,
        "- " * 25000,
        "[" * 50000,
        "|" * 50000,
        "2026-12-02 10:15:03 " + "x" * 50000,
        "2026-12-02 10:15:03 " + "[ " * 25000,
        "[" + " " * 50000 + "x",
        "Dec  2 10:15:03 " + "a " * 25000,
        "Dec  2 10:15:03 " + "a:" * 25000,
    ):
        assert text(line)[1] == "INFO"
        assert auto(line)[1] == "INFO"
    assert time.perf_counter() - started < 3


@pytest.mark.parametrize(
    "text_in, expected",
    [
        ("2026-12-02T10:15:03+05", "2026-12-02 10:15:03.000"),
        ("2026-12-02T10:15:03-05", "2026-12-02 10:15:03.000"),
        ("2026-12-02T10:15:03.5+05", "2026-12-02 10:15:03.500"),
        ("2026-12-02t10:15:03z", "2026-12-02 10:15:03.000"),
    ],
)
def test_short_zone_offsets_are_dropped(text_in, expected):
    assert timestamps.normalize(text_in, NOW) == expected


@pytest.mark.parametrize(
    "text_in",
    [
        "10:15:0312", "Dec  2 10:15:0312", "Dec  2 10:15:03xyz",
        "2026-12-02 10:15:0312", "2026-12-02 10:15:03xyz",
        "2026-12-02 10:15:03.123abc", "2026-12-02T10:15:03+0530x",
        "Dec  2 10:15:03.123abc", "2026-12-02T10:15:03Zx",
    ],
)
def test_time_needs_a_right_edge(text_in):
    assert timestamps.normalize(text_in, NOW) is None


def test_time_right_edge_inside_lines():
    assert text("Dec  2 10:15:03xyz ERROR x")[0] is None
    assert text("2026-12-02 10:15:0312 ERROR x")[0] is None
    assert sysl("Dec  2 10:15:03xyz host app: x")[0] is None   # not syslog, not text
    assert text("2026-12-02T10:15:03Z ERROR x")[0] == "2026-12-02 10:15:03.000"
    assert text("2026-12-02T10:15:03.5+01:00 ERROR x")[0] == "2026-12-02 10:15:03.500"


def test_year_rule_searches_up_to_eight_years_back_for_feb_29():
    # 2096 is a leap year; 2100 is not -> in 2100..2103 the newest Feb 29 is 2096 (4 years back)
    assert timestamps.normalize("Feb 29 10:00:00", datetime(2100, 6, 1)) == "2096-02-29 10:00:00.000"
    # 2096 -> 2104: in 2103 the newest is 2096 (7 years back); 8 years is the search limit
    assert timestamps.normalize("Feb 29 10:00:00", datetime(2103, 6, 1)) == "2096-02-29 10:00:00.000"


def test_timezone_aware_reference_date_is_accepted():
    from datetime import timezone

    aware = datetime(2030, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
    assert timestamps.normalize("Dec  2 10:15:03", aware) == "2030-12-02 10:15:03.000"
    assert timestamps.normalize("Dec  2 10:15:03", lambda: aware) == "2030-12-02 10:15:03.000"
    assert TextLogParser(aware).parse("Dec  2 10:15:03 x", SRC)[0] == "2030-12-02 10:15:03.000"


def test_invalid_date_in_asterisk_line_gives_no_time_but_keeps_level():
    line = "[Feb 30 10:15:03] ERROR[1] x"
    assert ast(line) == (None, "ERROR", SRC, line)
    assert auto(line) == (None, "ERROR", SRC, line)


def test_pinned_clock_fixture_is_active_and_restores():
    # conftest pins current_time for the session (restored when the session ends)
    assert timestamps.current_time() == datetime(2026, 12, 2, 12, 0, 0)
