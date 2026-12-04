# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Spec #2 / S4: XSS-proof highlights everywhere and the inline Find seek.

The tests here are plain Python (no browser): core spans, the Global Library
file and the read-only Find service.  The UI smoke test proves the same
behaviour through a simulated page.
"""

import json
from pathlib import Path

import pytest

from logview.core.highlight import (
    AppHighlightRule,
    FIND_COLOR,
    MAX_REGEX_CHARS,
    MAX_SPANS_PER_ROW,
    VALID_HEX_RE,
    contrast_fg,
    find_spans,
    is_valid_hex,
    resolve_row_highlights,
    validate_rule_pattern,
)
from logview.services.find import FindService
from logview.services.highlights import (
    HighlightError,
    HighlightStore,
    highlights_file,
)
from logview.services.session import LogSession

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# core: find_spans in every mode
# ---------------------------------------------------------------------------


def test_text_spans_are_linear_and_case_insensitive_by_default():
    assert find_spans("Error one, ERROR two, error", "error") == [
        (0, 5),
        (11, 16),
        (22, 27),
    ]
    assert find_spans("Error one, ERROR two", "ERROR", case_sensitive=True) == [
        (11, 16)
    ]


def test_text_spans_fold_unicode_without_losing_indices():
    text = "müller MÜLLER"
    assert find_spans(text, "müller") == [(0, 6), (7, 13)]


def test_text_spans_survive_an_expanding_casefold():
    # ß casefolds to "ss": the index map must still point at the original ß.
    assert find_spans("Straße und STRASSE", "strasse") == [(0, 6), (11, 18)]
    assert find_spans("Straße", "ss") == [(4, 5)]
    assert find_spans("STRASSE", "straße") == [(0, 7)]


def test_text_spans_are_code_point_offsets():
    # Python counts characters; the browser renderer splits by code point too.
    assert find_spans("😀 error", "error") == [(2, 7)]


def test_text_spans_skip_empty_needle_and_empty_text():
    assert find_spans("abc", "") == []
    assert find_spans("", "abc") == []


def test_wildcard_spans_use_the_linear_matcher():
    assert find_spans("a1b22c", "a*b", "wildcard") == [(0, 3)]
    assert find_spans("sip:1001@example.com", "sip:*@", "wildcard") == [(0, 9)]


def test_regex_spans_and_case_sensitivity():
    assert find_spans("abc 42 def 7", r"\d+", "regex") == [(4, 6), (11, 12)]
    assert find_spans("ABC abc", "abc", "regex", case_sensitive=True) == [(4, 7)]
    assert find_spans("ABC abc", "^abc$", "regex") == []


def test_regex_longer_than_the_limit_is_refused():
    pattern = "a" * (MAX_REGEX_CHARS + 1)
    assert find_spans("aaa", pattern, "regex") == []
    assert "too long" in validate_rule_pattern(pattern, "regex")


def test_invalid_regex_is_rejected_plainly():
    assert find_spans("abc", "(", "regex") == []

    message = validate_rule_pattern("(", "regex")
    assert message and "regular expression" in message.lower()


def test_filter_mode_highlights_every_text_condition():
    text = "timeout then error"

    assert find_spans(text, "error OR timeout", "filter") == [
        (0, 7),
        (13, 18),
    ]
    assert find_spans(text, "level>=WARNING", "filter") == []


def test_validate_rule_pattern_text_and_filter_modes():
    assert validate_rule_pattern("error", "text") is None
    assert validate_rule_pattern("err*", "wildcard") is None
    assert validate_rule_pattern("level>=WARNING", "filter") is None
    assert validate_rule_pattern("error AND", "filter")
    assert validate_rule_pattern("   ", "text")
    assert validate_rule_pattern("x", "nonsense")


# ---------------------------------------------------------------------------
# core: priority, overlap clipping and the cap
# ---------------------------------------------------------------------------


def rule(rule_id="r1", pattern="error", **changes):
    return AppHighlightRule(id=rule_id, pattern=pattern, **changes)


def test_find_wins_over_a_rule_on_the_same_text():
    message = "ERROR"
    row_bg, spans = resolve_row_highlights(
        {},
        message,
        [rule(pattern="error", color="#ef4444")],
        {"pattern": "error", "mode": "text"},
    )

    assert row_bg is None
    assert spans == [[0, 5, FIND_COLOR, contrast_fg(FIND_COLOR), True]]


def test_find_clips_a_lower_priority_rule_around_it():
    message = "abcdef"
    row_bg, spans = resolve_row_highlights(
        {},
        message,
        [rule(pattern="abcdef", color="#ef4444")],
        {"pattern": "cdef", "mode": "text"},
    )

    assert row_bg is None
    assert spans == [
        [0, 2, "#ef4444", contrast_fg("#ef4444"), False],
        [2, 6, FIND_COLOR, contrast_fg(FIND_COLOR), True],
    ]


def test_earlier_rule_wins_and_overlaps_are_clipped():
    message = "abcdefgh"
    row_bg, spans = resolve_row_highlights(
        {},
        message,
        [
            rule("a", "abcdef", color="#ef4444"),
            rule("b", "cdefgh", color="#3b82f6"),
        ],
    )

    assert row_bg is None
    assert spans == [
        [0, 6, "#ef4444", contrast_fg("#ef4444"), False],
        [6, 8, "#3b82f6", contrast_fg("#3b82f6"), False],
    ]


def test_spans_are_strictly_sorted_and_never_overlap():
    message = "error timeout error timeout"
    rules = [
        rule("a", "error", color="#ef4444"),
        rule("b", "error timeout", color="#3b82f6"),
        rule("c", "timeout", color="#22c55e"),
    ]
    _row_bg, spans = resolve_row_highlights({}, message, rules)

    assert len(spans) == 4
    last_end = 0

    for start, end, bg, fg, is_find in spans:
        assert 0 <= start < end <= len(message)
        assert start >= last_end
        assert is_valid_hex(bg) and is_valid_hex(fg)
        assert is_find is False
        last_end = end


def test_whole_row_scope_sets_the_row_background_only():
    row_bg, spans = resolve_row_highlights(
        {},
        "FATAL disk failure",
        [rule(pattern="fatal", color="#3b82f6", scope="row")],
    )

    assert row_bg == "#3b82f6"
    assert spans == []


def test_disabled_rules_and_no_find_cost_nothing():
    assert resolve_row_highlights({}, "error", [rule(enabled=False)]) == (None, [])
    assert resolve_row_highlights({}, "error", []) == (None, [])


def test_span_cap_is_enforced():
    message = "a" * 500

    assert len(find_spans(message, "a")) == MAX_SPANS_PER_ROW
    assert len(find_spans(message, "a", max_spans=7)) == 7

    _row_bg, spans = resolve_row_highlights({}, message, [rule(pattern="a")])
    assert len(spans) == MAX_SPANS_PER_ROW


def test_rule_defaults_and_validation():
    new = rule()

    assert new.mode == "text"
    assert new.color == "#f59e0b"
    assert new.scope == "span"
    assert new.case_sensitive is False
    assert new.enabled is True
    assert new.is_global is False

    with pytest.raises(ValueError):
        AppHighlightRule(id="x", pattern="a", color="red")

    with pytest.raises(ValueError):
        AppHighlightRule(id="x", pattern="a", mode="nonsense")

    with pytest.raises(ValueError):
        AppHighlightRule(id="x", pattern="a", scope="nonsense")


def test_contrast_and_hex_helpers():
    assert is_valid_hex("#f59e0b")
    assert is_valid_hex("#F59E0B")
    assert not is_valid_hex("f59e0b")
    assert not is_valid_hex("#fff")
    assert not is_valid_hex("#zzzzzz")
    assert not is_valid_hex("#f59e0b\n")
    assert not is_valid_hex(None)

    assert contrast_fg("#ffffff") == "#000000"
    assert contrast_fg("#000000") == "#ffffff"
    assert contrast_fg("#f59e0b") == "#000000"
    assert contrast_fg("#2563eb") == "#ffffff"
    assert contrast_fg("red") == "#ffffff"


# ---------------------------------------------------------------------------
# XSS: payloads are only indices and validated colours
# ---------------------------------------------------------------------------


def test_the_cell_menu_offers_highlight_this():
    from logview.ui.cell_menu import cell_choices

    choices = cell_choices(
        {"message": "needle in a haystack", "source": "a.log", "file": "a.log"},
        "message",
    )

    assert ("ctx-highlight", "Highlight this", ("highlight_text", "needle in a haystack")) in (
        choices["buttons"]
    )


@pytest.mark.parametrize(
    "payload, pattern, wanted",
    [
        ("<img src=x onerror=alert(1)>", "img", (1, 4)),
        ("<script>alert(1)</script>", "alert", (8, 13)),
        ("before <b>bold</b> after", "bold", (10, 14)),
    ],
)
def test_xss_payloads_produce_indices_and_hex_colours(payload, pattern, wanted):
    _row_bg, spans = resolve_row_highlights(
        {},
        payload,
        [rule(pattern=pattern, color="#ef4444")],
    )

    assert len(spans) == 1
    start, end, bg, fg, is_find = spans[0]
    assert (start, end) == wanted
    assert payload[start:end].lower() == pattern.lower()
    assert VALID_HEX_RE.match(bg) and VALID_HEX_RE.match(fg)
    assert is_find is False
    assert all(isinstance(value, int) for value in (start, end))


def test_the_grid_renderer_builds_dom_nodes_and_never_html():
    source = (ROOT / "logview" / "ui" / "log_grid.py").read_text(encoding="utf-8")

    assert "innerHTML" not in source
    assert "createTextNode" in source
    assert "document.createElement" in source
    assert ".textContent" in source
    assert "renderMessage" in source


# ---------------------------------------------------------------------------
# the Global Library store
# ---------------------------------------------------------------------------


def global_rule(rule_id="g1", pattern="timeout", **changes):
    return AppHighlightRule(
        id=rule_id,
        pattern=pattern,
        color=changes.pop("color", "#3b82f6"),
        scope=changes.pop("scope", "span"),
        is_global=True,
        **changes,
    )


def test_store_round_trip_and_global_persistence(tmp_path):
    store = HighlightStore(tmp_path)
    first = global_rule("g1", "timeout")
    second = global_rule("g2", "sip:*@", mode="wildcard", color="#22c55e", enabled=False)

    store.add(first)
    store.add(second)

    state = HighlightStore(tmp_path).load()
    assert [rule.id for rule in state.rules] == ["g1", "g2"]
    assert state.rules[0].pattern == "timeout"
    assert state.rules[1].mode == "wildcard"
    assert state.rules[1].enabled is False
    assert all(rule.is_global for rule in state.rules)
    assert state.notice == ""

    # atomic: no temp file is left behind
    assert list(tmp_path.glob("*.tmp")) == []


def test_store_marks_every_saved_rule_as_global(tmp_path):
    store = HighlightStore(tmp_path)
    store.add(AppHighlightRule(id="plain", pattern="x"))

    assert store.load().rules[0].is_global is True


def test_store_refuses_an_unusable_pattern(tmp_path):
    store = HighlightStore(tmp_path)

    with pytest.raises(ValueError):
        store.add(AppHighlightRule(id="empty", pattern="   "))

    with pytest.raises(ValueError):
        store.add(AppHighlightRule(id="long", pattern="a" * (MAX_REGEX_CHARS + 1)))

    assert store.load().rules == []


def test_store_update_toggle_and_remove(tmp_path):
    store = HighlightStore(tmp_path)
    store.add(global_rule("g1", "timeout"))

    store.update("g1", color="#ef4444", scope="row")
    store.toggle("g1", False)
    state = store.load()
    assert state.rules[0].color == "#ef4444"
    assert state.rules[0].scope == "row"
    assert state.rules[0].enabled is False

    store.remove("g1")
    assert store.load().rules == []

    with pytest.raises(HighlightError):
        store.add(global_rule("dup", "a"))
        store.add(global_rule("dup", "b"))

    with pytest.raises(ValueError):
        store.update("dup", nonsense=True)


def test_store_keeps_unknown_keys(tmp_path):
    path = highlights_file(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "rules": [],
                "future_section": {"keep": [1, 2, 3]},
                "another": "value",
            }
        ),
        encoding="utf-8",
    )

    HighlightStore(tmp_path).add(global_rule("g1", "x"))

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["future_section"] == {"keep": [1, 2, 3]}
    assert saved["another"] == "value"
    assert saved["rules"][0]["id"] == "g1"


def test_store_recovers_from_a_damaged_file(tmp_path):
    path = highlights_file(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")

    store = HighlightStore(tmp_path)
    broken = store.load()
    assert broken.rules == []
    assert broken.notice

    repaired = store.add(global_rule("g1", "timeout"))
    assert [rule.id for rule in repaired.rules] == ["g1"]
    assert repaired.notice == ""
    assert json.loads(path.read_text(encoding="utf-8"))["rules"][0]["id"] == "g1"
    assert list(tmp_path.glob("highlights.json.damaged-*"))


def test_store_skips_unusable_entries(tmp_path):
    path = highlights_file(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "rules": [
                    {"id": "ok", "pattern": "fine", "color": "#22c55e"},
                    {"id": "", "pattern": "no id"},
                    {"id": "bad-color", "pattern": "x", "color": "red"},
                    {"id": "bad-mode", "pattern": "x", "mode": "nope"},
                    {"id": "ok", "pattern": "duplicate id"},
                ],
            }
        ),
        encoding="utf-8",
    )

    state = HighlightStore(tmp_path).load()
    assert [rule.pattern for rule in state.rules] == ["fine"]


# ---------------------------------------------------------------------------
# FindService: next / previous / wrap in both orders, over the active filter
# ---------------------------------------------------------------------------


@pytest.fixture
def find_session(tmp_path):
    session = LogSession.for_app(tmp_path / "app")

    try:
        session.db.insert(
            [
                ("2026-12-02 10:00:00.000", "INFO", "a.log", "alpha needle"),
                ("2026-12-02 10:00:01.000", "ERROR", "a.log", "beta needle"),
                ("2026-12-02 10:00:02.000", "INFO", "a.log", "no match"),
                ("2026-12-02 10:00:03.000", "ERROR", "a.log", "gamma NEEDLE"),
                ("2026-12-02 10:00:04.000", "ERROR", "a.log", "delta"),
                ("2026-12-02 10:00:05.000", "ERROR", "a.log", "epsilon needle"),
            ]
        )
        yield session
    finally:
        session.close()


def matching_ids(session, order="desc", needle="needle"):
    result = session.search(
        f'level=ERROR AND message="*{needle}*"', 0, 100, order
    )
    return [row["id"] for row in result.rows]


def test_find_next_previous_and_wrap_desc(find_session):
    session = find_session
    service = FindService(session)
    matches = matching_ids(session, "desc")
    assert len(matches) == 3
    newest, second, oldest = matches

    first = service.find("needle", order="desc", filter_text="level=ERROR")
    assert (first.row_id, first.wrapped) == (newest, False)

    # next after each match, then wrap back to the top
    step = service.find(
        "needle",
        order="desc",
        filter_text="level=ERROR",
        anchor=(first.timestamp, first.row_id),
    )
    assert (step.row_id, step.wrapped) == (second, False)

    last = service.find(
        "needle",
        order="desc",
        filter_text="level=ERROR",
        anchor=(step.timestamp, step.row_id),
    )
    assert (last.row_id, last.wrapped) == (oldest, False)

    wrapped = service.find(
        "needle",
        order="desc",
        filter_text="level=ERROR",
        anchor=(last.timestamp, last.row_id),
    )
    assert (wrapped.row_id, wrapped.wrapped) == (newest, True)
    assert "Wrapped" in wrapped.note

    # previous from the top of the view wraps to the bottom match
    previous = service.find(
        "needle",
        order="desc",
        filter_text="level=ERROR",
        anchor=(first.timestamp, first.row_id),
        direction="prev",
    )
    assert (previous.row_id, previous.wrapped) == (oldest, True)

    bottom = service.find(
        "needle", order="desc", filter_text="level=ERROR", direction="prev"
    )
    assert (bottom.row_id, bottom.wrapped) == (oldest, False)


def test_find_next_and_previous_asc(find_session):
    session = find_session
    service = FindService(session)
    matches = matching_ids(session, "asc")
    assert len(matches) == 3
    oldest, second, newest = matches

    first = service.find(
        "needle", order="asc", filter_text="level=ERROR", direction="next"
    )
    assert (first.row_id, first.wrapped) == (oldest, False)

    step = service.find(
        "needle",
        order="asc",
        filter_text="level=ERROR",
        anchor=(first.timestamp, first.row_id),
    )
    assert step.row_id == second

    before = service.find(
        "needle",
        order="asc",
        filter_text="level=ERROR",
        anchor=(first.timestamp, first.row_id),
        direction="prev",
    )
    assert (before.row_id, before.wrapped) == (newest, True)

    bottom = service.find(
        "needle", order="asc", filter_text="level=ERROR", direction="prev"
    )
    assert bottom.row_id == newest


def test_find_case_sensitive_and_regex(find_session):
    session = find_session
    service = FindService(session)

    sensitive = service.find(
        "NEEDLE",
        case_sensitive=True,
        order="desc",
        filter_text="level=ERROR",
    )
    assert sensitive.ok
    assert sensitive.row_id == 4  # only gamma NEEDLE (id 4 in a fresh test DB)
    assert sensitive.timestamp == "2026-12-02 10:00:03.000"

    regex = service.find(
        r"n..dle",
        mode="regex",
        order="desc",
        filter_text="level=ERROR",
    )
    assert regex.ok
    assert regex.row_id == matching_ids(session, "desc")[0]


def test_find_never_hides_rows_and_keeps_the_filter(find_session):
    session = find_session
    service = FindService(session)
    before = session.count("level=ERROR")

    assert service.find(
        "needle", order="desc", filter_text="level=ERROR"
    ).ok
    assert service.find(
        "needle", order="asc", filter_text="level=ERROR", direction="prev"
    ).ok

    after = session.count("level=ERROR")
    assert before.ok and after.ok
    assert after.total == before.total == 4
    assert len(session.search("level=ERROR", 0, 100, "desc").rows) == 4


def test_find_works_with_the_full_text_index(find_session):
    session = find_session
    database = session.db

    if not database.fts_active():
        pytest.skip("this SQLite has no FTS5 trigram index")

    steps = 0

    while database.fts_pending() and steps < 100:
        database.fts_build_step()
        steps += 1

    service = FindService(session)
    matches = matching_ids(session, "desc")

    first = service.find("needle", order="desc", filter_text="level=ERROR")
    assert first.row_id == matches[0]

    step = service.find(
        "needle",
        order="desc",
        filter_text="level=ERROR",
        anchor=(first.timestamp, first.row_id),
    )
    assert step.row_id == matches[1]

    sensitive = service.find(
        "NEEDLE",
        case_sensitive=True,
        order="desc",
        filter_text="level=ERROR",
    )
    assert sensitive.row_id == 4  # the uppercase needle only (fresh test DB id 4)

    # an active filter that itself uses the full-text index must keep every
    # placeholder in order together with the find condition
    nested = service.find(
        "needle",
        order="desc",
        filter_text='level=ERROR AND message="*needle*"',
    )
    assert nested.row_id == matches[0]


def test_find_bad_pattern_and_bad_filter_are_plain_errors(find_session):
    service = FindService(find_session)

    assert service.find("", filter_text="").error
    assert service.find("(", mode="regex", filter_text="").error
    assert service.find("x", filter_text="level=ERROR AND").error
    assert service.find("nothing-here", filter_text="level=ERROR").ok is False
