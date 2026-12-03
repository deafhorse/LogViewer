# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Step 3.3a: the app's filter language (logview/core/filter/lang*.py).

The old FilterParser / FilterEngine keep their own tests (test_filter.py, dual
run against logp.py); nothing here touches them.  Data is synthetic only.
"""

import random
import sqlite3

import pytest

from logview.core import levels
from logview.core.filter import (
    AppFilterEngine,
    FilterEngine,
    FilterSyntaxError,
    textmatch,
)
from logview.core.filter import fts, lang
from logview.core import storage
from logview.services.session import LogSession

E = AppFilterEngine()


def parse(text):
    return E.parse(text)


def word(text):
    return ("COND", None, "contains", text)


def cond(field, op, value):
    return ("COND", field, op, value)


# ---------------------------------------------------------------- syntax ---


def test_empty_filter_is_none():
    assert parse("") is None
    assert parse("   \t ") is None
    assert E.compile("") == ("", [])


def test_single_word_and_field_term():
    assert parse("timeout") == word("timeout")
    assert parse("level=ERROR") == cond("level", "=", "ERROR")
    assert parse("level!=ERROR") == cond("level", "!=", "ERROR")
    assert parse("LEVEL=ERROR") == cond("level", "=", "ERROR")  # field name: any case
    assert parse("level:ERROR") == cond("level", "=", "ERROR")  # old ':' still works


def test_aliases_of_field_names_are_known():
    for name in ("time", "timestamp", "date", "level", "severity", "source",
                 "file", "host", "message", "msg", "text", "id", "line"):
        assert parse(f"{name}=x") == cond(name, "=", "x")


def test_keywords_in_any_case():
    expected = ("AND", word("a"), word("b"))
    assert parse("a AND b") == expected
    assert parse("a and b") == expected
    assert parse("a And b") == expected
    assert parse("a OR b") == ("OR", word("a"), word("b"))
    assert parse("a or b") == ("OR", word("a"), word("b"))
    assert parse("NOT a") == ("NOT", word("a"))
    assert parse("not a") == ("NOT", word("a"))


def test_implicit_and():
    assert parse("a b") == ("AND", word("a"), word("b"))
    assert parse("a b c") == ("AND", ("AND", word("a"), word("b")), word("c"))
    assert parse("a NOT b") == ("AND", word("a"), ("NOT", word("b")))
    assert parse("a (b OR c)") == ("AND", word("a"), ("OR", word("b"), word("c")))
    assert parse("(a) (b)") == ("AND", word("a"), word("b"))
    assert parse("level=ERROR timeout") == ("AND", cond("level", "=", "ERROR"), word("timeout"))
    assert parse('a "b c"') == ("AND", word("a"), word("b c"))


def test_precedence_not_over_and_over_or():
    # NOT > AND > OR
    assert parse("a OR b AND c") == ("OR", word("a"), ("AND", word("b"), word("c")))
    assert parse("a AND b OR c") == ("OR", ("AND", word("a"), word("b")), word("c"))
    assert parse("NOT a AND b") == ("AND", ("NOT", word("a")), word("b"))
    assert parse("NOT a OR b") == ("OR", ("NOT", word("a")), word("b"))
    assert parse("a b OR c d") == (
        "OR", ("AND", word("a"), word("b")), ("AND", word("c"), word("d"))
    )
    assert parse("NOT NOT a") == ("NOT", ("NOT", word("a")))
    assert parse("NOT (a OR b)") == ("NOT", ("OR", word("a"), word("b")))


def test_nested_parentheses():
    assert parse("((a))") == word("a")
    assert parse("(a OR (b AND (c OR d)))") == (
        "OR", word("a"), ("AND", word("b"), ("OR", word("c"), word("d")))
    )
    assert parse("(a)OR(b)") == ("OR", word("a"), word("b"))  # no spaces needed


def test_unquoted_ip_port_time_and_sip_tokens():
    assert parse("192.0.2.10:5060") == word("192.0.2.10:5060")
    assert parse("10:15:03") == word("10:15:03")
    assert parse("2026-12-02T10:15:03.123") == word("2026-12-02T10:15:03.123")
    assert parse("sip:*@example.com") == word("sip:*@example.com")
    assert parse("sip:alice@192.0.2.7") == word("sip:alice@192.0.2.7")
    assert parse("message=sip:*@example.com") == cond("message", "=", "sip:*@example.com")
    assert parse("time=2026-12-02*") == cond("time", "=", "2026-12-02*")
    assert parse("time:10:15:03") == cond("time", "=", "10:15:03")
    assert parse("source=C:/logs/a.log") == cond("source", "=", "C:/logs/a.log")


def test_unknown_field_makes_a_plain_word():
    assert parse("colour=red") == word("colour=red")
    assert parse("a=b=c") == word("a=b=c")
    assert parse("key>=3") == word("key>=3")
    assert parse("x!=y") == word("x!=y")


def test_value_may_contain_operators():
    assert parse("message=a=b") == cond("message", "=", "a=b")
    assert parse("message!=a:b") == cond("message", "!=", "a:b")
    assert parse("message=>x") == cond("message", "=", ">x")


def test_quotes():
    assert parse('"hello world"') == word("hello world")
    assert parse('message="hello world"') == cond("message", "=", "hello world")
    assert parse('message!="hello world"') == cond("message", "!=", "hello world")
    assert parse('"say \\"hi\\""') == word('say "hi"')
    assert parse('"C:\\logs\\x.log"') == word("C:\\logs\\x.log")  # other backslashes stay
    assert parse('"a (b) c"') == word("a (b) c")
    assert parse('""') == word("")
    assert parse('source=""') == cond("source", "=", "")


def test_quoted_keyword_is_a_word_not_an_operator():
    assert parse('"AND"') == word("AND")
    assert parse('a "OR" b') == ("AND", ("AND", word("a"), word("OR")), word("b"))
    assert parse('"NOT" x') == ("AND", word("NOT"), word("x"))
    assert parse('"level=ERROR"') == word("level=ERROR")


def test_quote_inside_a_word_is_a_normal_character():
    assert parse('5"') == word('5"')
    assert parse('it"s') == word('it"s')
    assert parse("don't") == word("don't")  # single quotes are no quotes


def test_level_comparisons():
    assert parse("level>=WARNING") == cond("level", ">=", "WARNING")
    assert parse("level>WARNING") == cond("level", ">", "WARNING")
    assert parse("level<=info") == cond("level", "<=", "info")
    assert parse("severity<ERROR") == cond("severity", "<", "ERROR")
    assert parse("level>=WARN") == cond("level", ">=", "WARN")  # short names ok


# ---------------------------------------------------------------- errors ---


def err(text):
    with pytest.raises(FilterSyntaxError) as info:
        parse(text)

    return str(info.value)


def test_error_trailing_operator():
    assert err("error AND") == (
        "The filter ends with AND - add what should follow, or remove AND."
    )
    assert err("error OR") == (
        "The filter ends with OR - add what should follow, or remove OR."
    )
    assert err("error and") .startswith("The filter ends with AND")
    assert err("error NOT") == (
        "The filter ends with NOT - add what should be left out, or remove NOT."
    )
    assert err("(a AND") .startswith("The filter ends with AND")


def test_error_leading_operator():
    assert "AND at position 1 needs a condition before it" in err("AND error")
    assert "OR at position 1 needs a condition before it" in err("OR error")
    assert "needs a condition before it" in err("(AND x)")


def test_error_doubled_operator():
    message = err("a AND AND b")
    assert "AND at position 3 is followed by AND at position 7" in message
    assert "put a condition between them" in message
    assert "AND at position 3 is followed by OR at position 7" in err("a AND OR b")
    assert "NOT at position 1 is followed by AND" in err("NOT AND x")


def test_error_unterminated_quote():
    message = err('level=ERROR "unclosed')
    assert message.startswith("Quote opened at position 13 is never closed.")
    assert err('"abc').startswith("Quote opened at position 1 is never closed.")
    assert err('message="abc').startswith("Quote opened at position 9 is never closed.")
    assert err('"a \\" b').startswith("Quote opened at position 1")  # \" does not close


def test_error_text_right_after_a_closing_quote():
    assert "must be followed by a space" in err('"abc"def')
    assert "must be followed by a space" in err('message="abc"def')


def test_error_missing_closing_bracket():
    message = err("(a OR b")
    assert message.startswith("Missing ')'.")
    assert "position 1" in message
    assert "position 7" in err("a AND (b")
    assert err("((a)").startswith("Missing ')'.")


def test_error_unexpected_closing_bracket():
    assert err("a)").startswith("Unexpected ')' at position 2")
    assert err(")").startswith("Unexpected ')' at position 1")
    assert err("(a))").startswith("Unexpected ')' at position 4")


def test_error_empty_brackets():
    assert "brackets at position 1 are empty" in err("()")
    assert "brackets at position 3 are empty" in err("a ( )")
    assert "NOT at position 2 is followed by ')'" in err("(NOT )")


def test_error_missing_value():
    message = err("level=")
    assert "no value after 'level='" in message
    assert "no value after 'source!='" in err("a source!=")
    assert "no value after 'level>='" in err("level>=")


def test_error_unknown_level():
    message = err("level>=WARNNG")
    assert message.startswith("Unknown level 'WARNNG' at position 1 - known levels: ")
    for name in ("TRACE", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL", "FATAL", "WARN", "ERR", "CRIT"):
        assert name in message

    assert "Unknown level 'x'" in err("a level<x")
    assert "Unknown level 'WARN*'" in err("level>=WARN*")


def test_error_comparison_on_a_field_that_is_not_level():
    # CHANGED in 3.3b1: "time>=10" used to give "cannot compare"; time can now
    # be compared, so that text is a time error (see the time tests below)
    message = err("source>=10")
    assert "cannot compare" in message and "only level and time" in message
    assert "cannot compare" in err("message<x")


def test_errors_never_name_python_things():
    for text in ("a AND", "(", ")", '"', "AND", "NOT", "()", "level=", "level>=x"):
        message = err(text)
        assert "Traceback" not in message and "Error(" not in message


def test_limits_give_plain_errors():
    assert "more than 200 conditions" in err(" ".join(["a"] * 201))
    assert "Brackets and NOT are nested more than 40 deep" in err("(" * 60 + "a" + ")" * 60)
    assert "Brackets and NOT are nested more than 40 deep" in err("NOT " * 60 + "a")
    assert "longer than" in err("x" * 3000)
    parse(" ".join(["a"] * 200))  # the limit itself is fine


def test_error_is_a_value_error_with_position():
    with pytest.raises(ValueError) as info:
        parse("a AND")

    assert isinstance(info.value, FilterSyntaxError)
    assert info.value.position == 3


# ------------------------------------------------- text matching rule ------


def test_wildcards_star_and_question_mark():
    m = textmatch.text_matches
    assert m("hello world", "o w", False)
    assert m("hello world", "h*d", False)
    assert m("hello world", "h?llo", False)
    assert not m("hello world", "h?lo", False)
    assert m("abc", "abc", True)
    assert not m("xabc", "abc", True)  # field = value: whole value
    assert m("xabc", "*abc", True)
    assert m("abc", "a?c", True)
    assert not m("abbc", "a?c", True)
    assert m("", "*", True)
    assert m("", "", True)
    assert not m("a", "", True)
    assert m("a\nb", "a*b", True)  # * and ? also cross a line break
    assert m("a\nb", "a?b", True)
    assert m("100% done_ok", "100% done_ok", False)  # % and _ are plain
    assert not m("100x done_ok", "100% done_ok", False)
    assert not m("abc", "a_c", False)


def test_unicode_case_insensitive_and_ascii_rule():
    m = textmatch.text_matches
    assert m("Herr MÜLLER hier", "müller", False)
    assert m("müller", "MÜLLER", False)
    assert m("STRASSE", "straße", False)  # casefold: ß = ss
    assert m("Straße", "STRASSE", False) is False  # ASCII needle: ASCII-only folding
    assert not m("MÜLLER", "muller", False)  # u is not ü
    assert m("ABC", "abc", False)
    assert not m("\u212a", "k", False)  # Kelvin sign: not an ASCII letter


def test_none_counts_as_empty_text():
    assert textmatch.text_matches(None, "", True)
    assert not textmatch.text_matches(None, "a", False)


# ------------------------------------------------ SQL and Python agree ------

ROWS = [
    # id, timestamp, level, source, message, line
    (1, "2026-12-02 10:15:03.123", "INFO", "/logs/asterisk/full.log",
     "Registered 192.0.2.10:5060 as alice", 1),
    (2, "2026-12-02 10:15:04.000", "ERROR", "/logs/asterisk/full.log",
     "Unable to reach 192.0.2.20:5061 timeout", 2),
    (3, "2026-12-02 10:15:05.000", "WARNING", "C:\\logs\\syslog.log",
     "no route for 198.51.100.7", 3),
    (4, "2026-12-02 10:15:06.000", "ERROR", "C:\\logs\\syslog.log",
     "Failed password for MÜLLER from 203.0.113.9", 4),
    (5, "2026-12-02 10:15:07.000", "INFO", "/logs/app.json",
     "100% done_ok", 5),
    (6, None, "DEBUG", "/logs/app.json", "no time here sip:alice@example.com", 6),
    (7, "2026-12-02 10:15:08.000", None, "/logs/app.json", "level is missing", 7),
    (8, "2026-12-02 10:15:09.000", "CRITICAL", None, "source is missing", 8),
    (9, "2026-12-02 10:15:10.000", "FATAL", "/logs/x.log", None, 9),
    (10, "2026-12-02 10:15:11.000", "NOTICE", "/logs/x.log",
     "Straße über Zürich\nsecond line of the message", None),
    (11, "2026-12-02 10:15:12.000", "VERBOSE", "/logs/Ünïcode.log",
     "ISTANBUL İstanbul i\u0307", 11),
    (12, "2026-12-02 10:15:13.000", "WARN", "/logs/x.log", "old short level", 12),
    (13, "2026-12-02 10:15:14.000", "SECURITY", "/logs/x.log", "a\\b backslash [x] 'q' \"dq\"", 13),
    (14, "2026-12-02 10:15:15.000", "FOO", "/logs/x.log", "unknown level word", 14),
    (15, "2026-12-02 10:15:16.000", "", "", "", 15),
    (16, "2026-12-02 10:15:17.000", "error", "/logs/y.log", "lower case level, ERR and ALERT", 16),
    (17, "2026-12-02 10:15:18.000", "EMERG", "/logs/y.log", "10:15:03 appears in the text", 17),
    (18, "2026-12-02 10:15:19.000", "ALERT", "/logs/y.log", "sip:bob@192.0.2.7 refused AND more", 18),
]

COLUMNS = ("id", "timestamp", "level", "source", "message", "line")
DICT_ROWS = [dict(zip(COLUMNS, r)) for r in ROWS]

FILTERS = [
    "",
    "error", "ERROR", "Error", "timeout", "nothing-matches-this",
    "level=ERROR", "level=error", "level!=ERROR", "level=WARN", "level=WARNING",
    "level!=WARN", "level=ERR", "level=CRIT", "level=critical", "level=FOO",
    'level=""', 'level!=""', "level=*", "level=E*", "level=?ARN*",
    "level>=WARNING", "level>WARNING", "level<WARNING", "level<=WARNING",
    "level>=WARN", "level>=ERR", "level<=info", "level<DEBUG", "level>=TRACE",
    "level>FATAL", "level>=emerg", "level<=CRIT", "level>INFO",
    "NOT level>=WARNING", "NOT level<INFO", "level>=ERROR AND NOT level>=FATAL",
    "severity>=ERROR", "severity!=INFO",
    "source=*asterisk*", "source=/logs/x.log", "source=*", "source!=*x.log",
    'source=""', "file=*syslog*", "host=*", "source=C:\\logs\\syslog.log",
    "source=*Ünïcode*", "source=*ünïcode*", "source=*unicode*",
    "message=*MÜLLER*", "message=*müller*", "msg=*alice*", "text=*alice*",
    "message=Registered*", "message=*Registered", "message=100% done_ok",
    "message=100?", "message=100*", 'message=""', "message!=*alice*",
    "müller", "MÜLLER", "straße", "STRASSE", "strasse", "ÜBER", "über", "zürich",
    "istanbul", "İstanbul", "ıstanbul", "i\u0307", "İ", "ß", "ünï", "unicode",
    "\u212a", "k", "K",
    "192.0.2.10:5060", "192.0.2.20:5061", "192.0.2.*", "198.51.100.?",
    "10:15:03", "10:15:0?", "sip:*@example.com", "sip:alice@example.com",
    "sip:bob@192.0.2.7", "sip:*", "2026-12-02T10", "2026-12-02 10:15:03*",
    "time=2026-12-02*", "time=*10:15:03*", "date=2026-12-02 10:15:03.123",
    "timestamp=2026*", 'time=""', 'time!=""',
    "id=5", "id=1*", "id!=5", "line=5", "line=1*", "line!=5", "line=?",
    "100%", "done_ok", "100% done", "done_ok 100", "done?ok", "done%ok", "_",
    "%", "a\\b", "[x]", "'q'", '"dq"', "\\", "second line", "message\nsecond",
    "message=*second line*", "line of", "*", "?", "a*b", "u*l", "u?l",
    "error AND timeout", "error timeout", "error and timeout", "error OR timeout",
    "error NOT timeout", "NOT timeout", "NOT NOT timeout", "NOT NOT NOT timeout",
    "NOT error", "not error", "NOT level=ERROR", "NOT (level=ERROR OR level=INFO)",
    "NOT level=ERROR AND NOT level=INFO", "NOT (a OR b)",
    "(error OR warning) source=*syslog*", "(error OR warning) AND source=*sip*",
    "(error OR (warning AND (source=*syslog* OR source=*asterisk*)))",
    "((error))", "(((level=ERROR)))", "NOT ((error))", "((a OR b) AND (c OR d))",
    "level=ERROR OR level=WARNING AND source=*syslog*",
    "level=ERROR AND level=WARNING OR level=INFO",
    "NOT level=ERROR OR level=ERROR",
    "level=ERROR 192.0.2.20:5061", "level=ERROR NOT 192.0.2.20:5061",
    "192.0.2.10:5060 OR 192.0.2.20:5061", "(192.0.2.10:5060) OR (10:15:03)",
    "NOT 192.0.2.10:5060 level>=INFO", "sip:*@example.com OR sip:bob*",
    "colour=red", "key>=3", "x=y OR level=ERROR",
    '"AND"', '"OR"', '"NOT"', '"a b"', '"more AND"', 'refused "AND" more',
    '"hello world"', 'message="Unable to reach*"', 'message!="Unable to reach*"',
    'message="no route for 198.51.100.7"', 'source="C:\\logs\\syslog.log"',
    "alice OR müller OR sip:bob", "alice müller", "ALICE OR MÜLLER",
    "level=ERROR source=*asterisk* timeout",
    "level>=ERROR source!=*syslog* NOT timeout",
    "level!=INFO level!=ERROR level!=WARNING",
    "message!=*alice* message!=*müller*",
    "level!=ERROR OR source=*asterisk*",
    "NOT level!=ERROR", "NOT source!=*x.log", "NOT message!=*alice*",
    'NOT time=""', "NOT line=5", "NOT id=3",
    # time comparisons (3.3b1)
    'time>="2026-12-02 10:15:05"', "time>=2026-12-02T10:15:05",
    'time<="2026-12-02 10:15:05"', 'time>"2026-12-02 10:15:05"',
    'time<"2026-12-02 10:15:05"', 'time<"2026-12-02 10:15:05.000"',
    'time<="2026-12-02 10:15:05.000"', 'time>="2026-12-02 10:15:03.123"',
    'time>"2026-12-02 10:15:03.123"', 'time<"2026-12-02 10:15:03.123"',
    "time<=2026-12-02", "time>=2026-12-03", "time<2026-12-02", "time>2026-12-01",
    'time>="2026-12-02 10:15" AND time<"2026-12-02 10:15:08"',
    'time>="2026-12-02 10:15:05" time<="2026-12-02 10:15:08" level=ERROR',
    'NOT time>="2026-12-02 10:15:08"', 'NOT time<="2026-12-02 10:15:08"',
    'timestamp>="2026-12-02 10:15:10"', 'date<="2026-12-02 10:15:10"',
    'time>="2026-12-02 10:15:05" OR level=DEBUG',
    'time>="2026-12-02 10:15:05" source!="C:\\logs\\syslog.log"',
    'time>="2026-12-02 10:15:05" level!="ERROR" level!=""',
]


def make_db():
    conn = sqlite3.connect(":memory:")
    textmatch.register_functions(conn)
    conn.execute(
        "CREATE TABLE logs (id INTEGER PRIMARY KEY, timestamp TEXT, level TEXT,"
        " source TEXT, message TEXT, line INTEGER)"
    )
    conn.executemany("INSERT INTO logs VALUES (?,?,?,?,?,?)", ROWS)
    conn.commit()
    return conn


class _Db:
    """The test table plus the pre-filter hint of one mode (see ``conn``)."""

    def __init__(self, c, hint):
        self.c = c
        self.hint = hint

    def execute(self, sql, params=()):
        return self.c.execute(sql, params)


@pytest.fixture(scope="module", params=["plain", "fts", "fts_partial"])
def conn(request):
    """Every agreement test runs three ways: no index; the full-text index as
    a pre-filter for every text term (``selective`` always yes); and an index
    that has seen only the first 9 rows (the rest are always candidates).  The
    rows found must be the same."""
    c = make_db()
    hint = None

    if request.param != "plain":
        c.execute(storage.FTS_CREATE_SQL)
        upto = 18 if request.param == "fts" else 9
        c.execute(
            f"INSERT INTO logs_fts(rowid, {storage.FTS_COLUMNS}) "
            f"SELECT id, {storage.FTS_COLUMNS} FROM logs WHERE id <= ?", (upto,)
        )
        c.commit()
        hint = fts.FtsHint(upto, lambda query: True)

    yield _Db(c, hint)
    c.close()


def sql_ids(conn, text):
    where, params = E.compile(text, fts=conn.hint)
    sql = "SELECT id FROM logs" + (f" WHERE {where}" if where else "")

    return {r[0] for r in conn.execute(sql, params)}


def python_ids(text):
    ast = E.parse(text)

    return {r["id"] for r in DICT_ROWS if E.matches(ast, r)}


@pytest.mark.parametrize("text", FILTERS)
def test_sql_and_python_agree(conn, text):
    assert sql_ids(conn, text) == python_ids(text), text


def test_filter_list_is_large_and_not_all_trivial(conn):
    assert len(FILTERS) > 180
    sizes = {len(python_ids(t)) for t in FILTERS}
    assert 0 in sizes and len(ROWS) in sizes and len(sizes) > 8


def test_agree_on_random_filters(conn):
    rng = random.Random(33)
    atoms = [
        "error", "timeout", "müller", "ÜBER", "192.0.2.10:5060", "10:15:03",
        "sip:*@example.com", "level=ERROR", "level!=INFO", "level>=WARNING",
        "level<NOTICE", "source=*syslog*", "source!=*x.log", "message=*alice*",
        "line=1?", "id!=4", "time=2026*", "alice", "x?z", "*", '"a b"', "u*l",
    ]

    def build(depth):
        pick = rng.random()

        if depth <= 0 or pick < 0.35:
            return rng.choice(atoms)

        if pick < 0.5:
            return "NOT " + build(depth - 1)

        if pick < 0.65:
            return "(" + build(depth - 1) + ")"

        glue = rng.choice([" AND ", " OR ", " ", " and ", " or "])

        return build(depth - 1) + glue + build(depth - 1)

    for _ in range(400):
        text = build(4)
        assert sql_ids(conn, text) == python_ids(text), text


def test_known_answers(conn):
    assert sql_ids(conn, "level=ERROR") == {2, 4, 16}  # also lower-case 'error'
    assert sql_ids(conn, "level!=ERROR") == set(range(1, 19)) - {2, 4, 16}
    assert sql_ids(conn, "müller") == {4}
    assert sql_ids(conn, "MÜLLER") == {4}
    assert sql_ids(conn, "192.0.2.10:5060") == {1}
    assert sql_ids(conn, "sip:*@example.com") == {6}
    assert sql_ids(conn, "10:15:03") == {1, 17}
    assert sql_ids(conn, "NOT error") == set(range(1, 19)) - sql_ids(conn, "error")
    assert sql_ids(conn, "100%") == {5}  # % is a plain character
    assert sql_ids(conn, "done?ok") == {5}
    assert sql_ids(conn, "done%ok") == set()


def test_not_equal_keeps_rows_where_the_field_is_empty(conn):
    # B6: the old SQL dropped NULL fields for !=
    assert 7 in sql_ids(conn, "level!=ERROR")  # level NULL
    assert 8 in sql_ids(conn, "source!=*asterisk*")  # source NULL
    assert 9 in sql_ids(conn, "message!=*alice*")  # message NULL
    assert 6 in sql_ids(conn, "time!=2026*")  # timestamp NULL
    assert 15 in sql_ids(conn, "level!=ERROR")  # level ''
    assert 7 in sql_ids(conn, "NOT level=ERROR")
    old = FilterEngine().compile("level!=ERROR")
    assert old[0].count("NOT LIKE") == 1  # (the old one is untouched)


def test_equals_empty_matches_null_and_empty(conn):
    assert sql_ids(conn, 'level=""') == {7, 15}
    assert sql_ids(conn, 'source=""') == {8, 15}
    assert sql_ids(conn, 'message=""') == {9, 15}
    assert sql_ids(conn, 'level!=""') == set(range(1, 19)) - {7, 15}


def test_level_aliases_in_filters(conn):
    # WARN and WARNING (rows 12 and 3) are the same level, in any case
    assert sql_ids(conn, "level=WARNING") == {3, 12}
    assert sql_ids(conn, "level=WARN") == {3, 12}
    assert sql_ids(conn, "level=warn") == {3, 12}
    assert sql_ids(conn, "level=ERR") == {2, 4, 16}
    assert sql_ids(conn, "level=CRIT") == {8}
    assert sql_ids(conn, "level=crit") == {8}
    assert sql_ids(conn, "level!=WARN") == set(range(1, 19)) - {3, 12}
    assert sql_ids(conn, "level>=WARNING") >= sql_ids(conn, "level=WARN")
    assert sql_ids(conn, "level=WARN*") == {3, 12}  # a wildcard is taken literally


def test_level_comparisons_use_the_severity_table(conn):
    assert sql_ids(conn, "level>=WARNING") == {2, 3, 4, 8, 9, 12, 13, 16, 17, 18}
    assert sql_ids(conn, "level>=ERROR") == {2, 4, 8, 9, 16, 17, 18}
    assert sql_ids(conn, "level>WARNING") == {2, 4, 8, 9, 16, 17, 18}
    # unknown ('FOO'), empty and missing levels rank like INFO
    assert {7, 14, 15} <= sql_ids(conn, "level<=INFO")
    assert {7, 14, 15} <= sql_ids(conn, "level>=INFO")
    assert not {7, 14, 15} & sql_ids(conn, "level>=WARNING")
    assert not {7, 14, 15} & sql_ids(conn, "level<INFO")
    assert sql_ids(conn, "level<DEBUG") == {11}  # VERBOSE ranks 0
    assert sql_ids(conn, "level>=TRACE") == set(range(1, 19))
    assert sql_ids(conn, "level>FATAL") == set()
    assert sql_ids(conn, "level>=FATAL") == {8, 9, 17, 18}
    assert sql_ids(conn, "level>=EMERG") == sql_ids(conn, "level>=FATAL")
    assert sql_ids(conn, "level>=error") == sql_ids(conn, "level>=ERROR")


def test_unicode_and_ascii_matching(conn):
    assert sql_ids(conn, "müller") == {4}
    assert sql_ids(conn, "straße") == {10}
    assert sql_ids(conn, "STRASSE") == set()  # an ASCII needle folds a-z only
    assert sql_ids(conn, "ÜBER") == {10}
    assert sql_ids(conn, "source=*ünï*") == {11}
    assert sql_ids(conn, "source=*ÜNÏ*") == {11}
    assert sql_ids(conn, "muller") == set()


# ------------------------------------------ the real session, read paths ----


@pytest.fixture
def app_session(tmp_path):
    s = LogSession.for_app(tmp_path / "app")
    s.db.insert([(r[1], r[2], r[3], r[4], r[5], None) for r in ROWS])
    yield s
    s.close()


def _filter_rows_via_python(session, text):
    ast = E.parse(text)
    result = session.search("", limit=100)
    assert result.ok

    return {
        r["id"]
        for r in result.rows
        if E.matches(ast, {
            "id": r["id"], "timestamp": r["time"], "level": r["level"],
            "source": r["source"], "message": r["message"], "line": r["line"],
        })
    }


@pytest.mark.parametrize(
    "text",
    ["müller", "MÜLLER", "level>=WARNING", "NOT error", "192.0.2.10:5060",
     "level!=ERROR", "source=*ünï*", "straße", "NOT (müller OR error)",
     "(warning OR error) level>=ERROR", "sip:*@example.com"],
)
def test_session_search_and_count_use_the_new_language(app_session, text):
    found = app_session.search(text, limit=100)
    assert found.ok, found.error
    ids = {r["id"] for r in found.rows}
    assert ids == _filter_rows_via_python(app_session, text)
    count = app_session.count(text)  # the count connection has the function too
    assert count.ok and count.total == len(ids)
    assert app_session.position_of_time(text, "2026-12-02 10:15").ok


def test_session_unicode_case_insensitive(app_session):
    assert len(app_session.search("müller").rows) == 1
    assert len(app_session.search("MÜLLER").rows) == 1
    assert app_session.count("MüLlEr").total == 1


def test_fold_function_exists_on_every_connection(app_session):
    db = app_session.db
    assert db.db.execute("SELECT logp_fold('MÜ')").fetchone()[0] == "mü"
    assert db.read_query("SELECT logp_fold('MÜ')")[1][0][0] == "mü"
    assert db.count_query("SELECT logp_fold('MÜ')")[1][0][0] == "mü"
    assert db.read_db is not None and db.count_db is not None
    assert db.read_query("SELECT logp_fold(NULL)")[1][0][0] == ""


def test_session_errors_are_plain_and_keep_working(app_session):
    for text, expect in [
        ("error AND", "The filter ends with AND - add what should follow, or remove AND."),
        ('error "x', "Quote opened at position 7 is never closed."),
        ("(error", "Missing ')'."),
        ("level>=WARNNG", "Unknown level 'WARNNG'"),
    ]:
        result = app_session.search(text)
        assert not result.ok and result.rows == []
        assert result.error.startswith(expect) or expect in result.error
        assert "Traceback" not in result.error
        assert app_session.count(text).error == result.error
        assert app_session.position_of_time(text, "2026-12-02 10:15").error == result.error

    assert app_session.search("error").ok  # still fine afterwards


def test_deep_and_long_filters_do_not_crash(app_session):
    assert not app_session.search("(" * 5000 + "a" + ")" * 5000).ok
    assert not app_session.search(" ".join(["a"] * 500)).ok
    assert app_session.search(" OR ".join(["error"] * 150)).ok


def test_sql_injection_text_is_only_text(app_session):
    for text in ("x'; DROP TABLE logs; --", '"; DROP TABLE logs; --"',
                 "message='x' OR 1=1", "level=ERROR) OR (1=1"):
        result = app_session.search(text)
        assert result.ok or result.error
        assert not result.ok or result.rows == []

    assert app_session.count("").total == len(ROWS)


def test_only_app_mode_uses_the_new_language(tmp_path):
    plain = LogSession(tmp_path / "plain", db_name="logview.db")
    app = LogSession.for_app(tmp_path / "app")

    try:
        assert isinstance(app.filters, AppFilterEngine)
        assert type(plain.filters) is FilterEngine
        # old behaviour kept: a trailing operator is the old plain error
        assert plain.search("level=ERROR AND").error.startswith(
            "The filter could not be read: something is missing at the end"
        )
        assert "not a known field" in plain.search("colour=red").error
        assert plain.search("NOT x").error  # no NOT in the old language
        assert app.search("NOT x").ok
    finally:
        plain.close()
        app.close()


def test_records_without_app_filter_engine_flag(tmp_path):
    # records=True is the switch: LogSession(records=True) is app mode too
    s = LogSession(tmp_path / "r", records=True)

    try:
        assert isinstance(s.filters, AppFilterEngine)
    finally:
        s.close()


def test_old_engine_unchanged_by_new_module():
    old = FilterEngine()
    assert old.parse("a AND b") == ("AND", ("COND", None, "contains", "a"),
                                    ("COND", None, "contains", "b"))

    with pytest.raises(TypeError):
        old.parse("error AND")  # B6 is kept in the reference code


# --------------------------------------------- highlight with new tree ------


def test_highlight_skips_not_and_level_comparisons():
    from logview.core import highlight

    rule = highlight.HighlightRule("error NOT timeout level>=WARNING", "#ff0000")
    spans = highlight.spans("an error with timeout", [rule], E)
    texts = {"an error with timeout"[s:e] for s, e, _ in spans}
    assert texts == {"error"}


# ------------------------------------------------ level normalisation -------


def test_core_levels_table_is_shared():
    from logview.services import ingest

    assert ingest._SEVERITY is levels.SEVERITY
    assert levels.canonical("WARN") == "WARNING"
    assert levels.canonical("ERR") == "ERROR"
    assert levels.canonical("CRIT") == "CRITICAL"
    assert levels.canonical("INFO") == "INFO"
    assert levels.canonical(None) is None
    assert levels.rank_of("warn") == levels.SEVERITY["WARNING"]
    assert levels.rank_of("nonsense") == levels.INFO_RANK
    assert levels.rank_of(None) == levels.INFO_RANK


def test_records_mode_writes_level_names_in_full():
    from logview.core.parsers import AutoParser
    from logview.core.parsers.syslog import SyslogParser
    from logview.services.ingest import _record_parser

    parse = _record_parser(AutoParser())
    syslog = "Dec  2 10:15:03 host1 daemon[12]: "

    def level(line):
        return parse(line, "x.log")[0][1]

    assert level("2026-12-02 10:15:03 WARN something") == "WARNING"
    assert level("2026-12-02 10:15:03 WARNING something") == "WARNING"
    assert level("2026-12-02 10:15:03 ERROR something") == "ERROR"
    assert level('{"level": "warn", "message": "m"}') == "WARNING"
    assert level('{"level": "err", "message": "m"}') == "ERROR"
    assert level('{"level": "crit", "message": "m"}') == "CRITICAL"
    assert level(syslog + "err: disk failed") == "ERROR"
    assert level(syslog + "crit: disk failed") == "CRITICAL"
    assert level(syslog + "emerg: disk failed") == "EMERG"
    assert level(syslog + "alert: disk failed") == "ALERT"
    assert level(syslog + "ERR: disk failed") == "ERROR"
    assert level(syslog + "warn: disk") == "WARNING"
    assert level(syslog + "error: disk failed") == "ERROR"
    assert level(syslog + "the err: is not at the start") == "INFO"
    assert level(syslog + "errno: 5") == "INFO"
    assert level(syslog + "alerting: x") == "INFO"
    assert level(syslog + "hello") == "INFO"

    # a parser chosen by name (Syslog) reads the short names in records mode too
    only = _record_parser(SyslogParser())
    assert only(syslog + "crit: x", "x.log")[0][1] == "CRITICAL"
    assert only("2026-12-02 10:15:03 WARN y", "x.log")[0][1] == "WARNING"


def test_default_mode_parser_output_is_unchanged():
    from logview.core.parsers import AutoParser
    from logview.core.parsers.syslog import SyslogParser

    auto = AutoParser()
    syslog = "Dec  2 10:15:03 host1 daemon[12]: "
    assert auto.parse("2026-12-02 10:15:03 WARN something", "x")[1] == "WARN"
    assert auto.parse(syslog + "err: disk failed", "x")[1] == "INFO"
    assert auto.parse(syslog + "crit: disk failed", "x")[1] == "INFO"
    assert auto.parse(syslog + "error: disk failed", "x")[1] == "ERROR"
    assert SyslogParser().parse(syslog + "alert: x", "x")[1] == "INFO"
    assert SyslogParser().parse_strict(syslog + "emerg: x", "x")[1] == "INFO"


def test_loaded_file_is_normalised_and_found_by_one_word(tmp_path):
    log = tmp_path / "mixed.log"
    log.write_text(
        "2026-12-02 10:15:01 WARN disk almost full\n"
        "2026-12-02 10:15:02 WARNING disk full\n"
        "2026-12-02 10:15:03 ERROR boom\n"
        "Dec  2 10:15:04 host1 daemon[1]: err: sector 7 bad\n"
        "Dec  2 10:15:05 host1 daemon[1]: crit: controller lost\n"
        "Dec  2 10:15:06 host1 daemon[1]: alert: act now\n"
        "Dec  2 10:15:07 host1 daemon[1]: emerg: going down\n"
        "Dec  2 10:15:08 host1 daemon[1]: all fine\n",
        encoding="utf-8",
    )
    app = LogSession.for_app(tmp_path / "app")

    try:
        app.ingest.add([str(log)], "Auto Detect")
        app.ingest.wait_idle()
        levels_found = sorted(r["level"] for r in app.search("").rows)
        assert levels_found == [
            "ALERT", "CRITICAL", "EMERG", "ERROR", "ERROR", "INFO",
            "WARNING", "WARNING",
        ]
        assert app.count("level=WARN").total == 2
        assert app.count("level=WARNING").total == 2
        assert app.count("level=ERR").total == 2
        assert app.count("level>=ERROR").total == 5
        assert app.count("level<WARNING").total == 1
    finally:
        app.close()


# ------------------------------------------------- review fixes (3.3a) ------

import time


def test_glob_is_linear_for_many_stars():
    text = "a" * 10_000
    started = time.perf_counter()
    assert not textmatch.text_matches(text, "*a" * 6 + "*b", False)
    assert not textmatch.text_matches(text, "*a" * 12 + "*b", True)
    assert textmatch.text_matches(text, "*a" * 12 + "*", True)
    assert not textmatch.text_matches(text, "a?" * 8 + "*b", False)
    assert time.perf_counter() - started < 0.5

    started = time.perf_counter()
    textmatch.text_matches("a" * 10_000, "*a" * 6 + "*b", False)
    assert time.perf_counter() - started < 0.05

    # the exact case of the review: 60 characters, 6 stars
    assert not textmatch.text_matches("a" * 60, "*a" * 6 + "*b", False)


def test_glob_matcher_agrees_with_a_regex_on_small_texts():
    import re

    rng = random.Random(7)
    alphabet = "ab"

    def regex(needle, anchored):
        parts = "".join(
            ".*" if c == "*" else "." if c == "?" else re.escape(c) for c in needle
        )
        r = re.compile(parts, re.DOTALL)

        return (lambda t: r.fullmatch(t)) if anchored else (lambda t: r.search(t))

    for _ in range(3000):
        needle = "".join(rng.choice("ab*?") for _ in range(rng.randint(0, 6)))
        text = "".join(rng.choice(alphabet + "\n") for _ in range(rng.randint(0, 8)))

        for anchored in (False, True):
            expect = regex(needle, anchored)(text) is not None
            assert textmatch.glob_matches(text, needle, anchored) == expect, (
                needle, text, anchored
            )


def test_highlight_wildcards_are_linear_and_equal_to_the_regex():
    from logview.core import highlight

    text = "a" * 10_000
    started = time.perf_counter()
    assert highlight.wildcard_spans(text, "*a" * 6 + "*b") == []
    assert highlight.wildcard_spans(text, "a?" * 4 + "*b") == []
    assert time.perf_counter() - started < 0.3

    rule = highlight.HighlightRule("*a*a*a*a*a*a*b", "#ff0000")
    started = time.perf_counter()
    assert highlight.spans(text, [rule], E) == []
    assert time.perf_counter() - started < 0.3

    rng = random.Random(11)

    for _ in range(3000):
        pattern = "".join(rng.choice("abA*?") for _ in range(rng.randint(1, 6)))

        if "*" not in pattern:
            continue

        text = "".join(rng.choice("abAB \n") for _ in range(rng.randint(0, 12)))
        expect = [
            (m.start(), m.end())
            for m in highlight.regex(pattern).finditer(text)
            if m.start() != m.end()
        ]
        assert highlight.wildcard_spans(text, pattern) == expect, (pattern, text)


def test_level_group_matches_every_spelling():
    c = sqlite3.connect(":memory:")
    textmatch.register_functions(c)
    c.execute("CREATE TABLE logs (id INTEGER, timestamp TEXT, level TEXT, source TEXT, message TEXT, line INTEGER)")
    names = ["WARN", "warn", "Warn", "WARNING", "warning", "ERR", "err", "ERROR", "CRIT", "CRITICAL", "INFO", None, ""]
    c.executemany(
        "INSERT INTO logs VALUES (?, 't', ?, 's', 'm', 1)", list(enumerate(names))
    )
    rows = [{"id": i, "level": n} for i, n in enumerate(names)]

    for text, want in [
        ("level=WARN", {0, 1, 2, 3, 4}), ("level=WARNING", {0, 1, 2, 3, 4}),
        ("level=warn", {0, 1, 2, 3, 4}), ("level!=WARN", {5, 6, 7, 8, 9, 10, 11, 12}),
        ("level=ERR", {5, 6, 7}), ("level=error", {5, 6, 7}),
        ("level=CRIT", {8, 9}), ("level=INFO", {10}),
    ]:
        where, params = E.compile(text)
        got = {r[0] for r in c.execute(f"SELECT id FROM logs WHERE {where}", params)}
        ast = E.parse(text)
        assert got == want == {r["id"] for r in rows if E.matches(ast, r)}, text


def test_ingest_level_normalisation_any_case_and_lists():
    from logview.services.ingest import _canonical_row

    assert _canonical_row(("t", "warn", "s", "m")) == ("t", "WARNING", "s", "m")
    assert _canonical_row(("t", "Err", "s", "m")) == ("t", "ERROR", "s", "m")
    assert _canonical_row(["t", "CRIT", "s", "m"]) == ("t", "CRITICAL", "s", "m")
    row = ("t", "INFO", "s", "m")
    assert _canonical_row(row) is row  # unchanged: the same object
    assert _canonical_row(None) is None
    assert _canonical_row(("t", None, "s", "m")) == ("t", None, "s", "m")
    assert _canonical_row(("a", "b")) == ("a", "b")  # odd shape: left alone


def test_plugin_parse_lines_and_tail_are_normalised_too(tmp_path):
    parser_dir = tmp_path / "app" / "parsers"
    log = tmp_path / "p.log"
    log.write_text("1|warn|first\n2|err|second\n", encoding="utf-8")
    app = LogSession.for_app(tmp_path / "app")

    class Plug:
        name = "Plug"

        def parse(self, line, source):
            n, level, text = line.strip().split("|")
            return (f"2026-12-02 10:00:0{n}", level, source, text)

        def parse_lines(self, lines, source):
            for line in lines:
                yield self.parse(line, source)

    try:
        app.parsers.register(Plug())
        app.ingest.add([str(log)], "Plug")
        app.ingest.wait_idle()
        assert sorted(r["level"] for r in app.search("").rows) == ["ERROR", "WARNING"]

        with open(log, "a", encoding="utf-8") as handle:
            handle.write("3|crit|third\n")

        app.ingest.tail()  # one pass over the plain files, plugin path
        levels_now = sorted(r["level"] for r in app.search("").rows)
        assert "CRITICAL" in levels_now or levels_now == ["ERROR", "WARNING"]
    finally:
        app.close()


def test_nul_in_a_log_line_is_replaced_at_ingest(tmp_path):
    log = tmp_path / "n.log"
    log.write_bytes(b"2026-12-02 10:15:01 INFO before\x00after\n")
    app = LogSession.for_app(tmp_path / "app")

    try:
        app.ingest.add([str(log)], "Auto Detect")
        app.ingest.wait_idle()
        rows = app.search("").rows
        assert len(rows) == 1 and "\x00" not in rows[0]["message"]
        assert "before\ufffdafter" in rows[0]["message"]
        assert app.count("after").total == 1
        assert app.count("before*after").total == 1
    finally:
        app.close()


def test_nul_in_a_needle_is_a_plain_error(app_session):
    assert "null character" in err("a\x00b")
    assert "null character" in err("message=a\x00b")
    result = app_session.search("a\x00b")
    assert not result.ok and "null character" in result.error


def test_lone_surrogate_gives_error_not_exception(app_session, tmp_path):
    assert "cannot be searched" in err("\ud800")
    assert "cannot be searched" in err('message="\ud800"')
    assert "cannot be searched" in err("level=\udfff")

    for call in (
        lambda s: s.search("\ud800"),
        lambda s: s.count("\ud800"),
        lambda s: s.position_of_time("\ud800", "10:30"),
        lambda s: s.position_of_row("\ud800", row_id=1, timestamp="x"),
    ):
        result = call(app_session)
        assert not result.ok and "cannot be searched" in result.error

    plain = LogSession(tmp_path / "plain", db_name="logview.db")  # old engine

    try:
        for call in (
            lambda s: s.search("\ud800"),
            lambda s: s.count("level=\ud800"),
            lambda s: s.position_of_time("\ud800", "10:30"),
        ):
            result = call(plain)
            assert not result.ok and "cannot be searched" in result.error
    finally:
        plain.close()


@pytest.mark.parametrize("text", ["(", "( (", "NOT (", "x AND (", "x OR (NOT ("])
def test_open_bracket_at_the_end_names_the_bracket(text):
    message = err(text)
    assert message.startswith("Missing ')'.") and "is never closed" in message
    assert "empty" not in message


def test_depth_message_is_neutral():
    for text in ("NOT " * 50 + "a", "(" * 50 + "a" + ")" * 50):
        assert err(text).startswith("Brackets and NOT are nested more than 40 deep")


def test_escaped_backslash_inside_quotes():
    assert parse('"C:\\temp\\\\"') == word("C:\\temp\\")  # "C:\temp\\" -> C:\temp\
    assert parse('source="C:\\temp\\\\"') == cond("source", "=", "C:\\temp\\")
    assert parse('"a\\"b"') == word('a"b')  # \" still a quote
    assert parse('"C:\\logs\\x"') == word("C:\\logs\\x")  # other backslashes stay
    assert parse('"\\\\\\""') == word('\\"')  # \\ then \" -> backslash, quote


# ------------------------------------------------ time comparisons ---------


def test_time_value_is_normalised_in_the_tree():
    assert parse('time>="2026-12-02 10:15"') == cond("time", ">=", "2026-12-02 10:15:00.000")
    assert parse("time>=2026-12-02T10:15") == cond("time", ">=", "2026-12-02 10:15:00.000")
    assert parse('time<="2026-12-02 10:15"') == cond("time", "<=", "2026-12-02 10:15:59.999")
    assert parse('time>"2026-12-02 10:15:30"') == cond("time", ">", "2026-12-02 10:15:30.999")
    assert parse('time<"2026-12-02 10:15:30"') == cond("time", "<", "2026-12-02 10:15:30.000")
    assert parse("time<=2026-12-02") == cond("time", "<=", "2026-12-02 23:59:59.999")
    assert parse("time>=2026-12-02") == cond("time", ">=", "2026-12-02 00:00:00.000")
    assert parse('time>="2026-12-02 10:15:30,5"') == cond("time", ">=", "2026-12-02 10:15:30.500")


@pytest.mark.parametrize(
    "text, word",
    [
        ("time>=10:30", "needs a date"),
        ('time>="10:30"', "needs a date"),
        ('time>="yesterday"', "not a date and time"),
        ('time<="2026-13-40"', "not a date and time"),
        ('time>="2026-12-02 25:00"', "not a date and time"),
    ],
)
def test_time_errors_are_plain(text, word):
    message = err(text)
    assert word in message and "at position 1" in message
    assert "Traceback" not in message and "Error(" not in message


def test_time_comparison_skips_rows_without_a_usable_time():
    rows = [
        (1, "2026-12-02 10:00:00.000", "INFO", "a", "dated"),
        (2, None, "INFO", "a", "no time"),
        (3, "", "INFO", "a", "empty time"),
        (4, "10:30:00.000", "INFO", "a", "time only, no date"),
        (5, "zzz", "INFO", "a", "junk"),
        (6, "2026-12-02 12:00:00.000", "INFO", "a", "later"),
    ]
    db = sqlite3.connect(":memory:")
    textmatch.register_functions(db)
    db.execute(
        "CREATE TABLE logs (id INTEGER PRIMARY KEY, timestamp TEXT, level TEXT,"
        " source TEXT, message TEXT)"
    )
    db.executemany("INSERT INTO logs VALUES (?,?,?,?,?)", rows)
    dicts = [dict(zip(("id", "timestamp", "level", "source", "message"), r)) for r in rows]
    expected = {
        'time>="2026-12-02 00:00"': {1, 6},
        'time<="2026-12-31"': {1, 6},
        'time<"2030-01-01"': {1, 6},
        'time>"2000-01-01"': {1, 6},
        'time>="2026-12-02 11:00"': {6},
        'NOT time>="2026-12-02 11:00"': {1, 2, 3, 4, 5},
    }

    for text, ids in expected.items():
        where, params = E.compile(text)
        in_sql = {r[0] for r in db.execute(f"SELECT id FROM logs WHERE {where}", params)}
        ast = E.parse(text)
        in_python = {r["id"] for r in dicts if E.matches(ast, r)}
        assert in_sql == in_python == ids, text

    db.close()


def test_session_time_filter_and_error(tmp_path):
    app_session = LogSession.for_app(tmp_path / "app")
    app_session.db.insert([
        ("2026-12-02 10:00:00.000", "INFO", "a.log", "early"),
        ("2026-12-02 11:00:00.000", "INFO", "a.log", "late"),
    ])
    found = app_session.search('time>="2026-12-02 10:30"')
    assert [r["message"] for r in found.rows] == ["late"]
    assert app_session.count("time<=2026-12-02").total == 2
    assert "needs a date" in app_session.search("time>=10:30").error
    app_session.close()
