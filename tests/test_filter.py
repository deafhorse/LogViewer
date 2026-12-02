"""Protects the filter language: FilterParser/FilterEngine -> exact SQL, errors, and matches()."""

import pytest

pytestmark = pytest.mark.dual

COLUMNS = ("timestamp", "level", "source", "message")
BS = "\\"  # one backslash


def norm(sql):
    """Collapse whitespace (the engine emits multi-line SQL)."""
    return " ".join(sql.split())


def any_field():
    """Normalised SQL for a bare word: the word is searched in all four columns."""
    parts = " OR ".join(f"CAST({c} AS TEXT) LIKE ? ESCAPE '{BS}'" for c in COLUMNS)
    return f"( {parts} )"


def like(column):
    return f"CAST({column} AS TEXT) LIKE ? ESCAPE '{BS}'"


def not_like(column):
    return f"CAST({column} AS TEXT) NOT LIKE ? ESCAPE '{BS}'"


def compile_norm(engine, expression):
    sql, params = engine.compile(expression)
    return norm(sql), params


# ---------------------------------------------------------------------------
# AST (what the parser builds)
# ---------------------------------------------------------------------------

AST_CASES = [
    ("error", ("COND", None, "contains", "error")),
    ("level=ERROR", ("COND", "level", "=", "ERROR")),
    ("level:ERROR", ("COND", "level", ":", "ERROR")),
    ("level!=INFO", ("COND", "level", "!=", "INFO")),
    ("LEVEL=ERROR", ("COND", "level", "=", "ERROR")),  # field name lower-cased, value kept
    ("level = ERROR", ("COND", "level", "=", "ERROR")),  # spaces around the operator are fine
    ('msg="two words"', ("COND", "msg", "=", "two words")),
    ("msg='two words'", ("COND", "msg", "=", "two words")),
    ('"quoted bare"', ("COND", None, "contains", "quoted bare")),
    ("a AND b", ("AND", ("COND", None, "contains", "a"), ("COND", None, "contains", "b"))),
    ("a and b", ("AND", ("COND", None, "contains", "a"), ("COND", None, "contains", "b"))),
    ("a OR b", ("OR", ("COND", None, "contains", "a"), ("COND", None, "contains", "b"))),
    (
        "a OR b AND c",
        ("OR", ("COND", None, "contains", "a"),
         ("AND", ("COND", None, "contains", "b"), ("COND", None, "contains", "c"))),
    ),
    (
        "a AND b OR c",
        ("OR", ("AND", ("COND", None, "contains", "a"), ("COND", None, "contains", "b")),
         ("COND", None, "contains", "c")),
    ),
    (
        "(a OR b) AND c",
        ("AND", ("OR", ("COND", None, "contains", "a"), ("COND", None, "contains", "b")),
         ("COND", None, "contains", "c")),
    ),
    # left-associative chains
    (
        "a AND b AND c",
        ("AND", ("AND", ("COND", None, "contains", "a"), ("COND", None, "contains", "b")),
         ("COND", None, "contains", "c")),
    ),
    # a lone keyword is just a word
    ("AND", ("COND", None, "contains", "AND")),
    # parentheses around a single condition vanish
    ("((a))", ("COND", None, "contains", "a")),
]


@pytest.mark.parametrize("expression, ast", AST_CASES)
def test_parse_ast(engine, expression, ast):
    assert engine.parse(expression) == ast


@pytest.mark.parametrize("expression", ["", "   ", "\t\n"])
def test_parse_empty_expression_gives_none(engine, expression):
    assert engine.parse(expression) is None


def test_tokenizer_output(logp):
    tokens = logp.FilterParser.tokenize('(a OR b) AND level!=INFO msg:"x y" \'z\'')
    assert tokens == ["(", "a", "OR", "b", ")", "AND", "level", "!=", "INFO", "msg", ":", '"x y"', "'z'"]


# ---------------------------------------------------------------------------
# compile -> exact SQL + params
# ---------------------------------------------------------------------------

def test_compile_empty_expression(engine):
    assert engine.compile("") == ("", [])
    assert engine.compile("   ") == ("", [])


def test_compile_bare_word_raw_sql_is_exact(engine):
    sql, params = engine.compile("error")
    expected = (
        "(\n"
        f"                CAST(timestamp AS TEXT) LIKE ? ESCAPE '{BS}'\n"
        f"                OR CAST(level AS TEXT) LIKE ? ESCAPE '{BS}'\n"
        f"                OR CAST(source AS TEXT) LIKE ? ESCAPE '{BS}'\n"
        f"                OR CAST(message AS TEXT) LIKE ? ESCAPE '{BS}'\n"
        "            )"
    )
    assert sql == expected
    assert params == ["%error%"] * 4


def test_compile_returns_list_params(engine):
    _, params = engine.compile("level=ERROR")
    assert isinstance(params, list)


COMPILE_CASES = [
    # bare words search every column; the case of the word is kept in the parameter
    ("error", any_field(), ["%error%"] * 4),
    ("ERROR", any_field(), ["%ERROR%"] * 4),
    ('"connection refused"', any_field(), ["%connection refused%"] * 4),
    ("'single quoted'", any_field(), ["%single quoted%"] * 4),
    # AND / OR / precedence / parentheses
    (
        "error AND timeout",
        f"({any_field()} AND {any_field()})",
        ["%error%"] * 4 + ["%timeout%"] * 4,
    ),
    (
        "error and timeout",
        f"({any_field()} AND {any_field()})",
        ["%error%"] * 4 + ["%timeout%"] * 4,
    ),
    (
        "error OR timeout",
        f"({any_field()} OR {any_field()})",
        ["%error%"] * 4 + ["%timeout%"] * 4,
    ),
    (
        "a OR b AND c",
        f"({any_field()} OR ({any_field()} AND {any_field()}))",
        ["%a%"] * 4 + ["%b%"] * 4 + ["%c%"] * 4,
    ),
    (
        "a AND b OR c",
        f"(({any_field()} AND {any_field()}) OR {any_field()})",
        ["%a%"] * 4 + ["%b%"] * 4 + ["%c%"] * 4,
    ),
    (
        "(a OR b) AND c",
        f"(({any_field()} OR {any_field()}) AND {any_field()})",
        ["%a%"] * 4 + ["%b%"] * 4 + ["%c%"] * 4,
    ),
    (
        "level=ERROR OR level=FATAL",
        f"({like('level')} OR {like('level')})",
        ["%ERROR%", "%FATAL%"],
    ),
    (
        "(error OR warning) AND source=*sip*",
        f"(({any_field()} OR {any_field()}) AND {like('source')})",
        ["%error%"] * 4 + ["%warning%"] * 4 + ["%sip%"],
    ),
    # field operators
    ("level=ERROR", like("level"), ["%ERROR%"]),
    ("level:ERROR", like("level"), ["%ERROR%"]),
    ("level!=INFO", not_like("level"), ["%INFO%"]),
    ("level = ERROR", like("level"), ["%ERROR%"]),
    ("LEVEL=error", like("level"), ["%error%"]),
    # quotes keep spaces and special characters
    ('msg="connection refused"', like("message"), ["%connection refused%"]),
    ("msg='a:b=c'", like("message"), ["%a:b=c%"]),
    ('msg="(x) AND y"', like("message"), ["%(x) AND y%"]),
    # empty quoted value
    ('msg=""', like("message"), ["%%"]),
    # wildcards: * -> %, ? -> _ ; when a wildcard is present the value is NOT wrapped in %...%
    ("source=*sip*", like("source"), ["%sip%"]),
    ("source=sip*", like("source"), ["sip%"]),
    ("source=*sip", like("source"), ["%sip"]),
    ("source=?ip", like("source"), ["_ip"]),
    ("msg=a*b?c", like("message"), ["a%b_c"]),
    ("msg=*", like("message"), ["%"]),
    ("level!=ERR?R", not_like("level"), ["ERR_R"]),
    # LIKE metacharacters in the user text are escaped with backslash
    ("msg=50%", like("message"), [f"%50{BS}%%"]),
    ("msg=a_b", like("message"), [f"%a{BS}_b%"]),
    ('msg="a\\b"', like("message"), [f"%a{BS}{BS}b%"]),
    ("a_b", any_field(), [f"%a{BS}_b%"] * 4),
    ("100%", any_field(), [f"%100{BS}%%"] * 4),
    # wildcard together with an escaped metacharacter
    ("msg=a_b*", like("message"), [f"a{BS}_b%"]),
    ("msg=100%*", like("message"), [f"100{BS}%%"]),
    # an escaped quote inside a quoted value: the backslash stays in the value and is doubled
    ('msg="say \\"hi\\""', like("message"), [f"%say {BS}{BS}\"hi{BS}{BS}\"%"]),
    # an unterminated quote is NOT an error: the quote becomes part of the value
    # current behaviour, see B6 in HANDOFF.md
    ('msg="abc', like("message"), ['%"abc%']),
    # a keyword used as a value or word
    ("AND", any_field(), ["%AND%"] * 4),
    ("level=AND", like("level"), ["%AND%"]),
    # level=WARN is a substring match, so it also matches WARNING (B6)
    ("level=WARN", like("level"), ["%WARN%"]),
    # the id column
    ("id=5", like("id"), ["%5%"]),
]


@pytest.mark.parametrize("expression, sql, params", COMPILE_CASES)
def test_compile_table(engine, expression, sql, params):
    assert compile_norm(engine, expression) == (sql, params)


ALIAS_TABLE = [
    ("time", "timestamp"),
    ("timestamp", "timestamp"),
    ("date", "timestamp"),
    ("level", "level"),
    ("severity", "level"),
    ("source", "source"),
    ("file", "source"),
    ("host", "source"),
    ("message", "message"),
    ("msg", "message"),
    ("text", "message"),
    ("id", "id"),
]


@pytest.mark.parametrize("alias, column", ALIAS_TABLE)
def test_field_aliases(engine, alias, column):
    assert compile_norm(engine, f"{alias}=x") == (like(column), ["%x%"])
    assert compile_norm(engine, f"{alias.upper()}!=x") == (not_like(column), ["%x%"])


def test_alias_table_is_exactly_this(logp):
    assert logp.FilterEngine.FIELDS == dict(ALIAS_TABLE)


def test_wildcard_helper(logp):
    wildcard = logp.FilterEngine.wildcard
    assert wildcard("a*b?c") == "a%b_c"
    assert wildcard("50%") == f"50{BS}%"
    assert wildcard("a_b") == f"a{BS}_b"
    assert wildcard(f"a{BS}b") == f"a{BS}{BS}b"
    assert wildcard(123) == "123"
    assert wildcard("") == ""


def test_build_sql_query_with_empty_filter(logp, engine):
    from types import SimpleNamespace

    stub = SimpleNamespace(filters=engine)
    sql, params = logp.LogP.build_sql_query(stub, "")
    assert sql == (
        "SELECT id, timestamp, level, source, message FROM logs "
        "ORDER BY timestamp DESC, id DESC LIMIT 10000"
    )
    assert params == []


def test_build_sql_query_with_filter(logp, engine):
    from types import SimpleNamespace

    stub = SimpleNamespace(filters=engine)
    sql, params = logp.LogP.build_sql_query(stub, "level=ERROR AND msg=*sip*")
    assert sql == (
        "SELECT id, timestamp, level, source, message FROM logs WHERE "
        f"(CAST(level AS TEXT) LIKE ? ESCAPE '{BS}' AND CAST(message AS TEXT) LIKE ? ESCAPE '{BS}') "
        "ORDER BY timestamp DESC, id DESC LIMIT 10000"
    )
    assert params == ["%ERROR%", "%sip%"]


def test_build_sql_query_bare_word_whitespace_is_normalised(logp, engine):
    from types import SimpleNamespace

    stub = SimpleNamespace(filters=engine)
    sql, params = logp.LogP.build_sql_query(stub, "x")
    assert "\n" not in sql
    assert "  " not in sql
    assert params == ["%x%"] * 4


# ---------------------------------------------------------------------------
# errors
# ---------------------------------------------------------------------------

def test_error_trailing_operator_raises_type_error(engine):
    # current behaviour, bug B6 in HANDOFF.md - will change in Phase 3
    # (clean(None) -> len(None)); a ValueError with a clear message is expected later
    with pytest.raises(TypeError):
        engine.compile("error AND")
    with pytest.raises(TypeError):
        engine.compile("error OR")


def test_error_leading_operator_is_just_a_word_then_unexpected_token(engine):
    with pytest.raises(ValueError, match="Unexpected token: error"):
        engine.compile("OR error")


def test_error_missing_closing_parenthesis(engine):
    with pytest.raises(ValueError) as info:
        engine.compile("(error")
    assert str(info.value) == "Missing closing ')'"


def test_error_empty_parentheses(engine):
    with pytest.raises(ValueError) as info:
        engine.compile("()")
    assert str(info.value) == "Missing closing ')'"


def test_error_extra_closing_parenthesis(engine):
    with pytest.raises(ValueError) as info:
        engine.compile("error )")
    assert str(info.value) == "Unexpected token: )"


def test_lone_closing_parenthesis_is_a_word(engine):
    assert compile_norm(engine, ")") == (any_field(), ["%)%"] * 4)


def test_error_no_implicit_and(engine):
    # current behaviour, see B6 in HANDOFF.md ("no implicit AND")
    with pytest.raises(ValueError) as info:
        engine.compile("error timeout")
    assert str(info.value) == "Unexpected token: timeout"


def test_error_not_keyword_is_not_supported(engine):
    with pytest.raises(ValueError) as info:
        engine.compile("NOT error")
    assert str(info.value) == "Unexpected token: error"


def test_error_missing_value_after_operator(engine):
    with pytest.raises(ValueError) as info:
        engine.compile("level=")
    assert str(info.value) == "Missing value after level="
    with pytest.raises(ValueError) as info:
        engine.compile("level!=")
    assert str(info.value) == "Missing value after level!="
    with pytest.raises(ValueError) as info:
        engine.compile("level:")
    assert str(info.value) == "Missing value after level:"


def test_error_unknown_field(engine):
    with pytest.raises(ValueError) as info:
        engine.compile("colour=red")
    assert str(info.value) == "Unknown filter field: colour"


def test_error_unknown_field_is_raised_at_compile_not_parse(engine):
    # parse() accepts any field name; compile() rejects it
    assert engine.parse("colour=red") == ("COND", "colour", "=", "red")


def test_error_unquoted_value_with_colon_is_read_as_field(engine):
    # current behaviour, see B6 in HANDOFF.md (values with ':' or '=' need quotes)
    with pytest.raises(ValueError) as info:
        engine.compile("192.0.2.10:5060")
    assert str(info.value) == "Unknown filter field: 192.0.2.10"


def test_error_unquoted_time_with_colons(engine):
    # current behaviour, see B6 in HANDOFF.md
    with pytest.raises(ValueError) as info:
        engine.compile("10:15:03")
    assert str(info.value) == "Unexpected token: :"


def test_quoted_value_with_colons_works(engine):
    assert compile_norm(engine, 'time="2026-12-02 10:15:03"') == (like("timestamp"), ["%2026-12-02 10:15:03%"])


def test_error_unterminated_quote_with_space(engine):
    with pytest.raises(ValueError) as info:
        engine.compile('msg="abc def')
    assert str(info.value) == "Unexpected token: def"


def test_error_invalid_character_in_tokenizer(engine):
    with pytest.raises(ValueError) as info:
        engine.compile("error !")
    assert str(info.value) == "Invalid filter near:  !"


def test_error_tokenize_error_message_for_lone_bang(logp):
    with pytest.raises(ValueError, match="Invalid filter near: !x"):
        logp.FilterParser.tokenize("!x")


# ---------------------------------------------------------------------------
# matches(): the Python-side evaluation (used for chart highlights)
# ---------------------------------------------------------------------------

ROW = {
    "id": 15,
    "timestamp": "2026-12-02 10:15:03",
    "level": "ERROR",
    "source": "/var/log/asterisk.log",
    "message": "Registration from 192.0.2.10 failed: Wrong password",
}


def m(engine, expression, row=ROW):
    return engine.matches(engine.parse(expression), row)


MATCH_CASES = [
    ("error", True),            # found in 'level' (case-insensitive)
    ("ERROR", True),
    ("registration", True),     # case-insensitive in message
    ("nothinghere", False),
    ("192.0.2.10", True),       # the '.' is literal
    ("192x0x2x10", False),
    ("asterisk", True),         # found in source
    ("2026-12-02", True),       # found in timestamp
    ("level=ERROR", True),
    ("level=err", True),        # substring
    ("level=WARN", False),
    ("level!=INFO", True),
    ("level!=ERROR", False),
    ("level:ERROR", True),
    ("message=*failed*", True),
    ("msg=Registration*", True),
    ("msg=*password", True),
    ("msg=Reg?stration*", True),
    ("msg=Reg??stration*", False),
    ("source=*.log", True),
    ("source=host", False),
    ("host=asterisk", True),    # alias of source
    ("file=asterisk", True),
    ("text=failed", True),
    ("severity=error", True),
    ("time=2026-12-02", True),
    ("date=2026", True),
    ("id=15", True),
    ("id=1", True),             # substring of '15'
    ("id=2", False),
    ("error AND failed", True),
    ("error AND nothinghere", False),
    ("nothinghere OR failed", True),
    ("nothinghere OR nothinghere2", False),
    ("(nothinghere OR failed) AND level=ERROR", True),
    ("(nothinghere OR failed) AND level=INFO", False),
    ("level=INFO OR level=ERROR AND msg=password", True),
]


@pytest.mark.parametrize("expression, expected", MATCH_CASES)
def test_matches_table(engine, expression, expected):
    assert m(engine, expression) is expected


def test_matches_none_ast_is_true(engine):
    assert engine.matches(None, ROW) is True


def test_matches_unknown_field_is_false(engine):
    # compile() would raise here; matches() quietly says False
    assert m(engine, "colour=red") is False


def test_matches_missing_values_are_empty_strings(engine):
    row = {"id": 1, "timestamp": None, "level": None, "source": None, "message": None}
    assert m(engine, "level=ERROR", row) is False
    assert m(engine, "level!=ERROR", row) is True
    assert m(engine, "anything", row) is False


def test_matches_wildcard_star_matches_across_everything(engine):
    assert m(engine, "msg=*") is True


def test_matches_regex_special_characters_are_literal(engine):
    row = dict(ROW, message="cost (5+5) [x] a.b ^caret$ \\back")
    assert m(engine, 'msg="(5+5)"', row) is True
    assert m(engine, 'msg="[x]"', row) is True
    assert m(engine, 'msg="a.b"', row) is True
    assert m(engine, 'msg="axb"', row) is False
    assert m(engine, 'msg="^caret$"', row) is True
    assert m(engine, 'msg="\\back"', row) is True


def test_matches_percent_and_underscore_are_literal(engine):
    row = dict(ROW, message="load 50% of a_b")
    assert m(engine, "msg=50%", row) is True
    assert m(engine, "msg=a_b", row) is True
    assert m(engine, "msg=a_c", row) is False
    assert m(engine, "msg=axb", row) is False


def test_matches_non_ascii_is_case_insensitive(engine):
    row = dict(ROW, message="Grüße für Müller")
    assert m(engine, "msg=müller", row) is True
    assert m(engine, "msg=MÜLLER", row) is True


# ---------------------------------------------------------------------------
# SQL result versus matches(): where they AGREE and where they DISAGREE
# ---------------------------------------------------------------------------

SQL_ROWS = [
    ("2026-12-02 10:15:01", "INFO", "a.log", "a connection error happened"),      # id 1
    ("2026-12-02 10:15:02", "ERROR", "a.log", "error at start"),                   # id 2
    ("2026-12-02 10:15:03", "WARNING", "b.log", "disk 50% full"),                  # id 3
    (None, "INFO", "b.log", "no timestamp here"),                                  # id 4
    ("2026-12-02 10:15:05", "WARN", "c.log", "Grüße für Müller"),                  # id 5
    ("2026-12-02 10:15:06", "XERRORX", "c.log", "weird level"),                    # id 6
    ("2026-12-02 10:15:07", "ERROR", "c.log", "a_b and aXb"),                      # id 7
]


@pytest.fixture
def filled(db):
    db.insert(SQL_ROWS)
    return db


def sql_ids(db, engine, expression):
    where, params = engine.compile(expression)
    sql = "SELECT id FROM logs"
    if where:
        sql += f" WHERE {where}"
    sql += " ORDER BY id"
    _, rows = db.query(sql, params)
    return [r["id"] for r in rows]


def py_ids(db, engine, expression):
    ast = engine.parse(expression)
    _, rows = db.query("SELECT id, timestamp, level, source, message FROM logs ORDER BY id")
    return [r["id"] for r in rows if engine.matches(ast, r)]


AGREE = [
    "error",
    "ERROR",
    "level=ERROR",
    "level=WARN",             # substring: matches WARNING and WARN in both
    "level!=INFO",
    "source=b.log",
    "msg=*full",
    "msg=50%",
    "msg=a_b",
    "error AND level=ERROR",
    "(error OR warning) AND source=c.log",
    "msg=Grüße*",
]


@pytest.mark.parametrize("expression", AGREE)
def test_sql_and_matches_agree(filled, engine, expression):
    assert sql_ids(filled, engine, expression) == py_ids(filled, engine, expression)


def test_sql_results_for_reference_expressions(filled, engine):
    assert sql_ids(filled, engine, "error") == [1, 2, 6, 7]
    assert sql_ids(filled, engine, "level=WARN") == [3, 5]
    assert sql_ids(filled, engine, "level=ERROR") == [2, 6, 7]
    assert sql_ids(filled, engine, "msg=50%") == [3]
    assert sql_ids(filled, engine, "msg=a_b") == [7]
    assert sql_ids(filled, engine, "") == [1, 2, 3, 4, 5, 6, 7]


def test_sql_like_is_case_insensitive_for_ascii(filled, engine):
    assert sql_ids(filled, engine, "level=error") == sql_ids(filled, engine, "level=ERROR")
    assert sql_ids(filled, engine, "msg=ERROR") == [1, 2]


def test_disagree_anchoring_wildcards_sql_anchored_matches_unanchored(filled, engine):
    # current behaviour, bug B6 in HANDOFF.md ("chart highlight (regex, unanchored)
    # can disagree with SQL (anchored)") - will change in Phase 3
    # msg=error* : SQL means "message STARTS with error"; matches() means "contains error"
    assert sql_ids(filled, engine, "msg=error*") == [2]
    assert py_ids(filled, engine, "msg=error*") == [1, 2]


def test_disagree_anchoring_question_mark(filled, engine):
    # current behaviour, bug B6 in HANDOFF.md
    # level=ERR?R : SQL needs the WHOLE level to be 5 chars matching; matches() finds it inside XERRORX
    assert sql_ids(filled, engine, "level=ERR?R") == [2, 7]
    assert py_ids(filled, engine, "level=ERR?R") == [2, 6, 7]


def test_disagree_not_equal_and_null_rows(filled, engine):
    # current behaviour, bug B6 in HANDOFF.md ("!= drops NULL rows"):
    # SQL NOT LIKE on a NULL timestamp gives NULL -> row 4 excluded; matches() treats NULL as ''
    assert sql_ids(filled, engine, 'time!="2026-12-02 10:15:01"') == [2, 3, 5, 6, 7]
    assert py_ids(filled, engine, 'time!="2026-12-02 10:15:01"') == [2, 3, 4, 5, 6, 7]


def test_disagree_non_ascii_case(filled, engine):
    # SQLite LIKE only folds ASCII case; matches() uses re.I which folds Unicode
    assert sql_ids(filled, engine, "msg=MÜLLER") == []
    assert py_ids(filled, engine, "msg=MÜLLER") == [5]
    assert sql_ids(filled, engine, "msg=müller") == [5]


def test_filter_matching_null_timestamp_row_in_any_column(filled, engine):
    # a NULL timestamp row is still found through its other columns
    assert sql_ids(filled, engine, '"no timestamp"') == [4]
