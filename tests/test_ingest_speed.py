# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Step 3.5a: the faster parsing gives exactly the rows the old code gave.

The old per-line logic (before the speed-up) is kept here as plain functions
("reference"), written out in full on top of the unchanged regular expressions
of the parser modules.  The tests feed the same lines to the reference and to
the real parsers and compare every row, for all sample logs in ``tests/data``,
a generated mixed file, hand-made edge cases and a seeded random mixture.
"""

import json
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from logview.core.parsers import (
    AsteriskParser,
    AutoParser,
    JSONLogParser,
    SyslogParser,
    TextLogParser,
)
from logview.core.parsers import asterisk as asterisk_mod
from logview.core.parsers import syslog as syslog_mod
from logview.core.parsers import text as text_mod
from logview.core.parsers import timestamps as ts
from logview.core.readers import SourceReader
from logview.services import ingest as ingest_mod

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(__file__).resolve().parent / "data"
NOW = datetime(2026, 12, 2, 12, 0, 0)
SOURCE = "/var/log/sample.log"

# ---------------------------------------------------------------------------
# The reference: the logic as it was before step 3.5a
# ---------------------------------------------------------------------------


def ref_canonical(dt, fraction):
    return dt.strftime("%Y-%m-%d %H:%M:%S") + "." + fraction


def ref_syslog_canonical(month, day, hour, minute, second, fraction, now):
    reference = ts._reference(now)
    limit = reference + timedelta(days=1)

    for year in range(reference.year, reference.year - 9, -1):
        try:
            dt = datetime(year, month, day, hour, minute, second)
        except ValueError:
            if month == 2 and day == 29:
                continue
            raise
        if dt <= limit:
            return ref_canonical(dt, fraction)

    return None


def ref_from_match(match, now=None):
    groups = match.groupdict()

    try:
        if groups.get("y") is not None:
            dt = datetime(
                int(groups["y"]), int(groups["mo"]), int(groups["d"]),
                int(groups["h"]), int(groups["mi"]), int(groups["s"]),
            )
            return ref_canonical(dt, ts._fraction(groups.get("f")))

        if groups.get("mon") is None:
            return None

        return ref_syslog_canonical(
            ts._MONTH_NUMBER[groups["mon"].lower()], int(groups["sd"]),
            int(groups["sh"]), int(groups["smi"]), int(groups["ss"]),
            ts._fraction(groups.get("sf")), now,
        )
    except ValueError:
        return None


def ref_normalize(value, now=None):
    if not isinstance(value, str):
        return None

    match = ts._FULL_RE.match(value.strip())

    if not match:
        return None

    return ref_from_match(match, now)


def ref_find_level(text):
    count = 0

    for token in text_mod._WORD_RE.finditer(text):
        found = text_mod._NAME_RE.search(token.group())

        if not found:
            continue

        word = found.group()
        count += 1

        if (count == 1 or word.isupper()) and word.upper() in text_mod._LEVEL_SET:
            return word.upper()

        if count >= text_mod._MAX_WORDS:
            break

    return None


def ref_text(line, source, now=NOW):
    line = line.rstrip("\r\n")

    if not line:
        return None

    pos = len(line) - len(line.lstrip())
    match = text_mod._LEAD_RE.match(line, pos)
    timestamp = None

    if match:
        timestamp = ref_from_match(match, now)
        rest = line[match.end():]
    else:
        rest = line[pos:]

    return timestamp, ref_find_level(rest) or "INFO", source, line


def ref_asterisk_strict(line, source, now=NOW):
    match = asterisk_mod.ASTERISK_RE.match(line)

    if not match:
        return None

    return (
        ref_from_match(match, now),
        match.group("level").upper(),
        source,
        line.rstrip("\r\n"),
    )


def ref_syslog_strict(line, source, now=NOW):
    match = syslog_mod.SYSLOG_RE.match(line)

    if not match:
        return None

    level_match = syslog_mod.MSG_LEVEL_RE.match(match.group("msg"))
    level = level_match.group("level").upper() if level_match else "INFO"

    return ref_from_match(match, now), level, source, line.rstrip("\r\n")


def ref_json(line, source, now=NOW):
    line = line.rstrip("\r\n")

    if not line:
        return None

    try:
        obj = json.loads(line)
    except Exception:
        return None

    if not isinstance(obj, dict):
        return None

    timestamp = obj.get("timestamp") or obj.get("@timestamp") or obj.get("time")
    canonical = ref_normalize(timestamp, now)
    timestamp = timestamp if canonical is None else canonical
    level = str(obj.get("level") or obj.get("severity") or "INFO").upper()
    message = str(obj.get("message") or obj.get("msg") or line)

    return timestamp, level, source, message


def ref_auto(line, source, now=NOW):
    """Auto Detect as it ran per line before 3.5a: every line is offered to
    JSON, Asterisk, Syslog and Text in this order."""
    if line.lstrip().startswith("{"):
        result = ref_json(line, source, now)

        if result:
            return result

    result = ref_asterisk_strict(line, source, now)

    if result:
        return result

    result = ref_syslog_strict(line, source, now)

    if result:
        return result

    return ref_text(line, source, now)


# ---------------------------------------------------------------------------
# The lines
# ---------------------------------------------------------------------------

EDGE_LINES = [
    "\u2003{\"a\": 1}\n", "\u00a0{\"a\": 1}\n", "\u3000{\"a\": 1}\n", "\x1c{\"a\": 1}\n",
    "\x1f{\"a\": 1}\n", "\x85{\"a\": 1}\n", "\x0b{\"a\": 1}\n", "\u2028{\"a\": 1}\n",
    "\u2003[2026-12-02 10:15:03] ERROR[1] x\n", "\x1c[2026-12-02 10:15:03] ERROR[1] x\n",
    "\x1c\n", "\x1c2026-12-02 10:15:03 ERROR x\n", "\x0c[Dec  2 10:15:03] NOTICE[1] x\n",
    "", "\n", "\r\n", "   \n", "\t\n", " \n", "x\r\n", "{", "  {", "[", "[]",
    "{\"a\": 1}\n", "\t{\"a\": 1}\n", " {\"time\": \"2026-12-02 10:15:03\"}\n",
    "{bad json\n", "{\"time\": \"x\"}\n", "{\"timestamp\": 1764670503}\n",
    "[1, 2, 3]\n", "{\"level\": \"warn\", \"msg\": \"hello\"}\n",
    "[2026-12-02 10:15:03] ERROR[1234] chan.c: boom\n",
    "[Dec  2 10:15:03] NOTICE[1234][C-1] pbx.c: hi\n",
    "[Dec  2 10:15:03] notice[1234] lower case level\n",
    "[2026-02-30 10:00:00] ERROR[1] impossible date\n",
    "[2026-12-02 10:15:03.5] DTMF[9] x\n",
    "[2026-12-02 10:15:03] GET[/index] not asterisk\n",
    "2026-02-30 10:00:00 INFO bad date\n",
    "0001-01-01 00:00:00 INFO year one\n",
    "0999-12-31 23:59:59.5 WARN year 999\n",
    "1000-01-01 00:00:00 INFO year 1000\n",
    "9999-12-31 23:59:59,999999 ERROR year 9999\n",
    "٢٠٢٦-١٢-٠٢ ١٠:١٥:٠٣ INFO arabic digits\n",
    "  2026-12-02 10:15:03 ERROR unicode space\n",
    "   2026-12-02 10:15:03 \n",
    "2026-12-02 10:15:03\n",
    "2026-12-02T10:15:03.123456789+01:00 INFO long fraction\n",
    "2026-12-02T10:15:03Z INFO zulu\n",
    "2026-12-02 10:15:03,456 [main] ERROR com.x.Y - failed\n",
    "[2026-12-02 10:15:03] [main] WARN something\n",
    "[ 2026-12-02 10:15:03 ] INFO spaced brackets\n",
    "2026-12-02 10:15:0312 INFO digit after time\n",
    "2026-12-02 10:15:03xyz INFO letter after time\n",
    "Dec 31 23:59:59 host prog: x\n",
    "Dec  2 10:15:03 host kernel[12]: ERROR: x\n",
    "dec  2 10:15:03 host kernel: debug: lower case\n",
    "DEC  2 10:15:03 host kernel: msg\n",
    "sep  2 10:15:03 host kernel: lower case month\n",
    "May  2 10:15:03 host kernel: may\n",
    "Feb 29 12:00:00 host prog: leap\n",
    "Feb 30 12:00:00 host prog: impossible\n",
    "Dec  2 10:15:03 ERROR something: x\n",
    "Dec  2 10:15:03.250 host prog: fraction\n",
    "Jan  1 00:00:00 host prog: new year\n",
    "[ERROR] 2026-12-02 10:15:03 level first\n",
    "- | ERROR x\n",
    "[main] ERROR com.x\n",
    "plain text, no time\n",
    "connection error from peer\n",
    "ERROR: first word is a level\n",
    "error lower case first word\n",
    "one two three four ERROR five\n",
    "my_var ERROR two words\n",
    "[a][b][c] WARN [d]\n",
    "x" * 100_000 + "\n",
    " " * 5_000 + "ERROR\n",
    "2026-12-02 10:15:03 " + "word " * 5_000 + "ERROR\n",
]


def sample_file_lines():
    lines = []

    for path in sorted(DATA.iterdir()):
        if path.is_file():
            lines.extend(SourceReader().lines(str(path)))

    return lines


def generated_log_lines(tmp_path):
    sys.path.insert(0, str(ROOT))
    from tools import bench

    text_path = tmp_path / "gen.log"
    sys_path = tmp_path / "gen_sys.log"
    bench.write_text_log(text_path, 3000)
    bench.write_syslog(sys_path, 600)

    return (
        list(SourceReader().lines(str(text_path)))
        + list(SourceReader().lines(str(sys_path)))
    )


FUZZ_PIECES = [
    "2026-12-02", "2026-02-30", "10:15:03", "25:61:61", "T", " ", " ", " ", "  ",
    "\t", "[", "]", "[", "]", "ERROR", "error", "INFO", "info", "WARN", "WARNING",
    "DEBUG", "VERBOSE", "NOTICE", "SECURITY", "{", "}", "\"a\":1", "Dec", "Feb",
    "29", "30", "2", "|", ":", "kernel", "host", "WARN:", "x_y", "-", "Z", "+01:00",
    ".123", ",456", "[1234]", "[C-1]", "chan.c:", " ", "٣",
]


def fuzz_lines(count=4000, seed=7):
    rnd = random.Random(seed)
    lines = []

    for _ in range(count):
        n = rnd.randint(0, 14)
        lines.append("".join(rnd.choice(FUZZ_PIECES) for _ in range(n)) + rnd.choice(["", "\n", "\r\n"]))

    return lines


@pytest.fixture(scope="module")
def all_lines(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("speed")

    return (
        sample_file_lines()
        + generated_log_lines(tmp_path)
        + EDGE_LINES
        + fuzz_lines()
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_the_reference_sees_every_format(all_lines):
    """The line set is meaningful: all four Auto Detect outcomes happen."""
    seen = {"json": 0, "asterisk": 0, "syslog": 0, "text": 0}

    for line in all_lines:
        if line.lstrip().startswith("{") and ref_json(line, SOURCE):
            seen["json"] += 1
        elif ref_asterisk_strict(line, SOURCE):
            seen["asterisk"] += 1
        elif ref_syslog_strict(line, SOURCE):
            seen["syslog"] += 1
        elif ref_text(line, SOURCE):
            seen["text"] += 1

    assert all(count > 10 for count in seen.values()), seen


def test_auto_detect_gives_the_old_rows_for_every_line(all_lines):
    auto = AutoParser(NOW)

    for line in all_lines:
        assert auto.parse(line, SOURCE) == ref_auto(line, SOURCE), repr(line[:120])


def test_auto_parse_lines_equals_per_line_auto_detect(all_lines):
    auto = AutoParser(NOW)
    expected = [row for row in (ref_auto(line, SOURCE) for line in all_lines) if row]

    assert list(auto.parse_lines(all_lines, SOURCE)) == expected


def test_auto_detect_on_a_mixed_file_matches_per_line(tmp_path):
    """A file that changes format line by line (the case a format guessed once
    per file would get wrong)."""
    lines = []
    rnd = random.Random(3)
    pool = sample_file_lines() + EDGE_LINES[:60]

    for _ in range(3000):
        lines.append(rnd.choice(pool))

    path = tmp_path / "mixed_generated.log"
    path.write_text("".join(lines), encoding="utf-8", newline="")
    read = list(SourceReader().lines(str(path)))

    auto = AutoParser(NOW)

    assert list(auto.parse_lines(read, SOURCE)) == [
        row for row in (ref_auto(line, SOURCE) for line in read) if row
    ]


@pytest.mark.parametrize(
    "parser_class, reference",
    [
        (TextLogParser, ref_text),
        (JSONLogParser, ref_json),
    ],
)
def test_single_format_parsers_give_the_old_rows(all_lines, parser_class, reference):
    parser = parser_class(NOW)

    for line in all_lines:
        assert parser.parse(line, SOURCE) == reference(line, SOURCE), repr(line[:120])


def test_asterisk_and_syslog_strict_and_fallback_give_the_old_rows(all_lines):
    asterisk = AsteriskParser(NOW)
    syslog = SyslogParser(NOW)

    for line in all_lines:
        assert asterisk.parse_strict(line, SOURCE) == ref_asterisk_strict(line, SOURCE)
        assert syslog.parse_strict(line, SOURCE) == ref_syslog_strict(line, SOURCE)
        assert asterisk.parse(line, SOURCE) == (
            ref_asterisk_strict(line, SOURCE) or ref_text(line, SOURCE)
        )
        assert syslog.parse(line, SOURCE) == (
            ref_syslog_strict(line, SOURCE) or ref_text(line, SOURCE)
        )


def test_timestamp_normalisation_gives_the_old_text():
    rnd = random.Random(11)
    samples = [
        "2026-12-02 10:15:03", "2026-12-02T10:15:03.123Z", "2026-12-02 10:15:03,456",
        "2026-12-02T10:15:03+01:00", "2026-12-02T10:15:03+0100", "2026-12-02T10:15:03+05",
        "2026-02-29 10:00:00", "2024-02-29 10:00:00", "0001-01-01 00:00:00",
        "0999-01-01 00:00:00.1", "1000-01-01 00:00:00", "9999-12-31 23:59:59.999999",
        "Dec  2 10:15:03", "dec 2 10:15:03.5", "Feb 29 01:02:03", "Feb 30 01:02:03",
        "Jan  1 00:00:00", "Dec 31 23:59:59", "10:15:03", "not a time", "",
        "٢٠٢٦-١٢-٠٢ 10:15:03",
    ]

    for _ in range(500):
        samples.append(
            f"{rnd.randint(1, 9999):04d}-{rnd.randint(0, 13):02d}-{rnd.randint(0, 32):02d}"
            f"{rnd.choice('T ')}{rnd.randint(0, 25):02d}:{rnd.randint(0, 61):02d}:{rnd.randint(0, 61):02d}"
            f"{rnd.choice(['', '.5', ',250', '.123456', 'Z', '+01:00'])}"
        )

    for sample in samples:
        assert ts.normalize(sample, NOW) == ref_normalize(sample, NOW), sample
        assert ts.normalize_or_keep(sample, NOW) == (ref_normalize(sample, NOW) or sample)

    assert ts.normalize(12345, NOW) is None


def test_find_level_start_argument_equals_slicing():
    text = "2026-12-02 10:15:03 [main] ERROR com.x - failed"

    for start in (0, 5, 19, 20, 27, len(text), len(text) + 3):
        assert text_mod.find_level(text, start) == ref_find_level(text[start:])


FAST_PATH_LINES = [
    "2026-12-02 10:15:03 INFO plain\n",
    "2026-12-02T10:15:03.123+01:00 ERROR zone\n",
    "2026-12-02 10:15:03,456 [main] WARN something\n",
    "2026-12-02 10:15:03 error lower case\n",
    "2026-12-02 10:15:03 ERROR\n",
    "2026-12-02 10:15:03\n",
    "2026-12-02 10:15:03 ",
    "2026-12-02 10:15:03  INFO two spaces\n",
    "2026-12-02 10:15:03\tINFO tab\n",
    "2026-12-02 10:15:03] INFO bracket\n",
    "2026-12-02 10:15:03Z INFO zulu\n",
    "2026-12-02t10:15:03 INFO lower t\n",
    "2026-02-29 10:15:03 INFO impossible date\n",
    "2024-02-29 10:15:03 INFO leap day\n",
    "2100-02-29 10:15:03 INFO no leap day\n",
    "0999-12-31 23:59:59.5 WARN old year\n",
    "1000-01-01 00:00:00 INFO year 1000\n",
    "\u0662\u0660\u0662\u0666-\u0661\u0662-\u0660\u0662 \u0661\u0660:\u0661\u0665:\u0660\u0663 ERROR arabic digits\n",
    "2026-12-02 10:15:03.\u0661\u0662\u0663 ERROR arabic fraction\n",
    "2026-12-02 10:15:03,999999 ERROR plenty of fraction\n",
    "2026-12-02 10:15:03|ERROR pipe\n",
    "2026-12-02 10:15:03 [ERROR] bracket level\n",
    "2026-12-02 10:15:03 WARNING\n",
    "  2026-12-02 10:15:03 INFO indented\n",
    "2026-12-02 10:15:03 INFO " + "x" * 100_000 + "\n",
]


def test_text_fast_iso_path_gives_the_same_rows_as_the_full_regex(
    all_lines, monkeypatch
):
    """Step 3.8b: the hand-written leading-ISO check is only a shortcut; it
    must never change a row (fall back to the regex for every odd case)."""
    lines = all_lines + FAST_PATH_LINES
    expected = [TextLogParser(NOW).parse(line, SOURCE) for line in lines]

    monkeypatch.setattr(ts, "fast_iso_prefix", lambda line: None)
    full_regex = [TextLogParser(NOW).parse(line, SOURCE) for line in lines]

    assert full_regex == expected


def test_from_match_keeps_the_datetime_path_for_an_unusual_plugin_year():
    """A plugin regex may use all ISO group names with a longer year; the
    integer-group fast path must not rewrite it differently from datetime."""
    import re

    pattern = re.compile(
        r"(?P<y>\d{5})-(?P<mo>\d\d)-(?P<d>\d\d) "
        r"(?P<h>\d\d):(?P<mi>\d\d):(?P<s>\d\d)"
    )

    assert ts.from_match(pattern.match("02026-12-02 10:15:03"), NOW) == (
        "2026-12-02 10:15:03.000"
    )

    letters = re.compile(
        r"(?P<y>\w{4})-(?P<mo>\d\d)-(?P<d>\d\d) "
        r"(?P<h>\d\d):(?P<mi>\d\d):(?P<s>\d\d)"
    )
    assert ts.from_match(letters.match("abcd-12-02 10:15:03"), NOW) is None

    short = re.compile(
        r"(?P<y>\d{4})-(?P<mo>\d{1,2})-(?P<d>\d{1,2}) "
        r"(?P<h>\d{1,2}):(?P<mi>\d{1,2}):(?P<s>\d{1,2})"
    )
    assert ts.from_match(short.match("2026-2-9 1:2:3"), NOW) == (
        "2026-02-09 01:02:03.000"
    )


def test_syslog_gate_is_exactly_the_case_insensitive_month_initials():
    """The Auto Detect shortcut may only skip the syslog regex for first
    characters that can never match a month, under re.I and Unicode rules."""
    import re

    from logview.core.parsers import auto as auto_mod

    month_initial = re.compile("[JFMASOND]", re.I)
    possible = {
        chr(code)
        for code in range(0x110000)
        if month_initial.fullmatch(chr(code))
    }

    assert possible == auto_mod._SYSLOG_FIRST


def test_records_loop_canonicalises_exactly_like_the_old_wrapper():
    """Step 3.8b inlines ``_canonical_row`` into ``_record_rows``: the rows
    (including short level names and NUL replacement) must stay identical."""
    parser = AutoParser(NOW)
    lines = [
        '{"timestamp": "2026-12-02T10:15:03.123Z", "level": "warn", "msg": "a"}\n',
        '{"level": "Err", "msg": "b"}\n',
        '{"level": "crit", "msg": "c"}\n',
        '{"level": null, "msg": "nul \\u0000 here"}\n',
        "2026-12-02 10:15:04 INFO text\n",
        "  continuation line\n",
        "Dec  2 10:15:05 host prog[1]: err: short level\n",
        "no time at all\n",
    ]

    def rows(parse_record, canonicalise):
        return list(
            ingest_mod._record_rows(
                parse_record,
                [list(lines)],
                SOURCE,
                lambda: None,
                [0],
                canonicalise=canonicalise,
            )
        )

    wrapped = rows(ingest_mod._record_parser(parser), False)
    inlined = rows(ingest_mod._raw_record_parser(parser), True)

    assert inlined == wrapped
    assert [row[1] for row in inlined[:4]] == [
        "WARNING", "ERROR", "CRITICAL", "INFO"
    ]
    assert "\ufffd" in inlined[3][3]
    assert "ERROR" in [row[1] for row in inlined]


def test_a_plugin_regex_without_every_iso_group_still_works():
    """A plugin may build its own regex from only some of the groups (here
    no fraction group ``f``); the general path reads it as before."""
    import re

    pattern = re.compile(
        r"(?P<y>\d{4})-(?P<mo>\d\d)-(?P<d>\d\d) (?P<h>\d\d):(?P<mi>\d\d):(?P<s>\d\d)"
    )
    bad = re.compile(r"(?P<y>\d{4})-(?P<mo>\d\d)-(?P<d>\d\d) (?P<h>\d\d):(?P<mi>\d\d):(?P<s>\d\d)")

    for text in ("2026-12-02 10:15:03", "2026-02-30 10:15:03"):
        match = pattern.match(text)
        assert ts.from_match(match, NOW) == ref_from_match(match, NOW)

    assert ts.from_match(pattern.match("2026-12-02 10:15:03"), NOW) == "2026-12-02 10:15:03.000"
    assert ts.from_match(bad.match("2026-02-30 10:15:03"), NOW) is None

    only_syslog = re.compile(
        r"(?P<mon>Dec) (?P<sd>\d\d?) (?P<sh>\d\d):(?P<smi>\d\d):(?P<ss>\d\d)"
    )
    match = only_syslog.match("Dec 2 10:15:03")
    assert ts.from_match(match, NOW) == ref_from_match(match, NOW) == "2026-12-02 10:15:03.000"
