"""Protects the pure helpers of HighlightManager: regex(), contrast(), conditions(), apply()."""

import re
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.dual


# ---------------------------------------------------------------------------
# regex()
# ---------------------------------------------------------------------------

def test_regex_is_case_insensitive_and_literal(logp):
    regex = logp.HighlightManager.regex("error")
    assert regex.flags & re.IGNORECASE
    assert regex.pattern == "error"
    assert regex.search("An ERROR occurred")


def test_regex_wildcards(logp):
    assert logp.HighlightManager.regex("a*b?").pattern == "a.*b."
    regex = logp.HighlightManager.regex("sip:*@example.com")
    assert regex.search("from sip:1001@example.com ok").group(0) == "sip:1001@example.com"


def test_regex_special_characters_are_escaped(logp):
    regex = logp.HighlightManager.regex("a.b(c)+[d]")
    assert regex.search("xa.b(c)+[d]y")
    assert not regex.search("axb(c)+[d]")


def test_regex_percent_and_underscore_are_literal(logp):
    regex = logp.HighlightManager.regex("50%_x")
    assert regex.search("load 50%_x")
    assert not regex.search("load 50abx")


def test_regex_star_is_greedy_to_end_of_line(logp):
    regex = logp.HighlightManager.regex("a*c")
    assert regex.search("a b c d c").group(0) == "a b c d c"


def test_regex_non_string_pattern_is_converted(logp):
    assert logp.HighlightManager.regex(123).pattern == "123"


def test_regex_empty_pattern_compiles_to_empty_match(logp):
    regex = logp.HighlightManager.regex("")
    assert regex.pattern == ""
    assert regex.search("anything").group(0) == ""


def test_regex_unicode_case_insensitive(logp):
    assert logp.HighlightManager.regex("müller").search("MÜLLER")


# ---------------------------------------------------------------------------
# contrast()
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "color, expected",
    [
        ("#ffffff", "#000000"),
        ("#000000", "#ffffff"),
        ("#fff59d", "#000000"),   # the default highlight yellow
        ("#ff0000", "#ffffff"),   # brightness 76
        ("#00ff00", "#ffffff"),   # brightness 149.7 -> just below the 150 threshold
        ("#00ffff", "#000000"),   # brightness 178
        ("#808080", "#ffffff"),   # 128
        ("#969696", "#ffffff"),   # exactly 150 -> not "> 150"
        ("#979797", "#000000"),   # 151
        ("#FFFFFF", "#000000"),   # upper case hex
        ("ffffff", "#000000"),    # '#' is optional
        ("#ffffff00", "#000000"), # extra digits are ignored
    ],
)
def test_contrast_values(logp, color, expected):
    assert logp.HighlightManager.contrast(color) == expected


@pytest.mark.parametrize("bad", ["#fff", "", "#zzzzzz", "red", None, 123, "#12"])
def test_contrast_falls_back_to_white_on_bad_input(logp, bad):
    assert logp.HighlightManager.contrast(bad) == "#ffffff"


# ---------------------------------------------------------------------------
# conditions() and rule list management (no window needed)
# ---------------------------------------------------------------------------

@pytest.fixture
def manager(logp):
    return logp.HighlightManager(app=None)


def test_new_manager_is_empty(manager):
    assert manager.rules == []
    assert manager.counter == 0


def test_conditions_of_none_is_empty(manager):
    assert manager.conditions(None) == []


def test_conditions_flattens_tree_in_order(logp, manager):
    ast = logp.FilterEngine().parse("(a OR level=ERROR) AND msg!=x")
    assert manager.conditions(ast) == [
        ("COND", None, "contains", "a"),
        ("COND", "level", "=", "ERROR"),
        ("COND", "msg", "!=", "x"),
    ]


def test_remove_and_clear(manager):
    rule_a = {"expression": "a", "color": "#fff59d", "enabled": True, "tag": "highlight_1"}
    rule_b = {"expression": "b", "color": "#fff59d", "enabled": True, "tag": "highlight_2"}
    manager.rules.extend([rule_a, rule_b])
    manager.remove(rule_a)
    assert manager.rules == [rule_b]
    manager.remove(rule_a)  # removing twice is harmless
    assert manager.rules == [rule_b]
    manager.clear()
    assert manager.rules == []


# ---------------------------------------------------------------------------
# apply() with a recording stand-in for the Tk text widget
# ---------------------------------------------------------------------------

class FakeText:
    def __init__(self):
        self.calls = []

    def tag_add(self, tag, start, end):
        self.calls.append((tag, start, end))


def make_manager(logp, rules):
    text = FakeText()
    app = SimpleNamespace(filters=logp.FilterEngine(), log_text=text)
    manager = logp.HighlightManager(app)
    manager.rules = rules
    return manager, text


def rule(expression, tag="highlight_1", enabled=True):
    return {"expression": expression, "color": "#fff59d", "enabled": enabled, "tag": tag}


def test_apply_marks_every_occurrence_case_insensitively(logp):
    manager, text = make_manager(logp, [rule("error")])
    manager.apply(7, "Error one, ERROR two, no match, error")
    assert text.calls == [
        ("highlight_1", "7.0 + 0 chars", "7.0 + 5 chars"),
        ("highlight_1", "7.0 + 11 chars", "7.0 + 16 chars"),
        ("highlight_1", "7.0 + 32 chars", "7.0 + 37 chars"),
    ]


def test_apply_skips_disabled_rules(logp):
    manager, text = make_manager(logp, [rule("error", enabled=False)])
    manager.apply(1, "error")
    assert text.calls == []


def test_apply_skips_invalid_expressions(logp):
    manager, text = make_manager(logp, [rule("error AND"), rule("(x"), rule("ok", tag="highlight_3")])
    manager.apply(1, "this is ok")
    assert text.calls == [("highlight_3", "1.0 + 8 chars", "1.0 + 10 chars")]


def test_apply_highlights_every_condition_of_an_expression(logp):
    manager, text = make_manager(logp, [rule("error OR timeout")])
    manager.apply(2, "timeout then error")
    # conditions are processed in expression order: 'error' first, then 'timeout'
    assert text.calls == [
        ("highlight_1", "2.0 + 13 chars", "2.0 + 18 chars"),
        ("highlight_1", "2.0 + 0 chars", "2.0 + 7 chars"),
    ]


def test_apply_ignores_field_names_and_negation(logp):
    # the pattern is highlighted in the whole line, whatever field or operator was used
    manager, text = make_manager(logp, [rule("level=ERROR"), rule("msg!=disk", tag="highlight_2")])
    manager.apply(1, "ERROR disk")
    assert text.calls == [
        ("highlight_1", "1.0 + 0 chars", "1.0 + 5 chars"),
        ("highlight_2", "1.0 + 6 chars", "1.0 + 10 chars"),
    ]


def test_apply_wildcard_pattern(logp):
    manager, text = make_manager(logp, [rule("sip1*@")])
    manager.apply(3, "from sip1001@example.com")
    assert text.calls == [("highlight_1", "3.0 + 5 chars", "3.0 + 13 chars")]


def test_apply_unquoted_colon_is_read_as_field_separator(logp):
    # "sip:*@" is parsed as field 'sip' + value '*@', so the highlight is '.*@' from the line start
    # (the same unquoted-colon trap as in the filter language, see B6 in HANDOFF.md)
    manager, text = make_manager(logp, [rule("sip:*@")])
    manager.apply(3, "from sip:1001@example.com")
    assert text.calls == [("highlight_1", "3.0 + 0 chars", "3.0 + 14 chars")]


def test_apply_empty_value_does_nothing(logp):
    manager, text = make_manager(logp, [rule('msg=""')])
    manager.apply(1, "abc")
    assert text.calls == []


def test_apply_with_no_rules_does_nothing(logp):
    manager, text = make_manager(logp, [])
    manager.apply(1, "abc")
    assert text.calls == []
