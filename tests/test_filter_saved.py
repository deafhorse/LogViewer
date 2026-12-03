# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Joining saved filters into the filter bar's text (pure functions)."""

import pytest

from logview.services.session import LogSession
from logview.ui import filter_logic as fl


@pytest.fixture
def session(tmp_path):
    s = LogSession.for_app(tmp_path / "app")
    s.db.insert([
        ("2026-12-02 10:00:00.000", "INFO", "a.log", "alpha"),
        ("2026-12-02 10:00:01.000", "ERROR", "a.log", "beta"),
        ("2026-12-02 10:00:02.000", "ERROR", "b.log", "alpha beta"),
        ("2026-12-02 10:00:03.000", "DEBUG", "b.log", "gamma"),
        ("2026-12-02 10:00:04.000", "WARNING", "b.log", "delta"),
    ])
    yield s
    s.close()


def messages(session, text):
    result = session.search(text)
    assert result.ok, (text, getattr(result, "error", None))
    return sorted(r["message"] for r in result.rows)


def test_nothing_gives_nothing():
    assert fl.compose_saved([]) == ""
    assert fl.compose_saved([("", False), ("  ", True)]) == ""


def test_one_filter_is_bracketed():
    assert fl.compose_saved([("a OR b", False)]) == "(a OR b)"
    assert fl.compose_saved([("a OR b", True)]) == "NOT (a OR b)"


def test_several_are_joined_by_and_or_or_and_bracketed():
    items = [("a OR b", False), ("c", True)]
    assert fl.compose_saved(items, "all") == "((a OR b) AND NOT (c))"
    assert fl.compose_saved(items, "any") == "((a OR b) OR NOT (c))"
    assert fl.compose_saved(items) == fl.compose_saved(items, "all")


def test_compose_filter_puts_saved_after_typed_and_before_the_chips():
    saved = fl.compose_saved([("a", False)])
    text = fl.compose_filter("typed", extras=['message="*x*"'], saved=saved)
    assert text == '(typed) (a) message="*x*"'
    assert fl.compose_filter("", saved=saved) == "(a)"
    assert fl.compose_filter("typed") == "typed"  # unchanged without saved filters
    assert fl.has_click_filters(saved=saved)
    assert not fl.has_click_filters(saved="")


def test_an_or_inside_a_saved_filter_cannot_bind_wrongly(session):
    either = 'message="alpha" OR message="beta"'
    # without brackets this would read  a OR (b AND level=ERROR)  and also show "alpha"
    saved = fl.compose_saved([(either, False)])
    text = fl.compose_filter("", levels=None, extras=['level="ERROR"'], saved=saved)
    assert messages(session, text) == ["beta"]
    unbracketed = either + ' level="ERROR"'
    assert messages(session, unbracketed) != messages(session, text)


def test_match_all_and_match_any_and_not_give_the_expected_rows(session):
    a = ('message="*alpha*"', False)
    e = ('level="ERROR"', False)
    assert messages(session, fl.compose_saved([a, e], "all")) == ["alpha beta"]
    assert messages(session, fl.compose_saved([a, e], "any")) == ["alpha", "alpha beta", "beta"]
    assert messages(session, fl.compose_saved([('level="ERROR"', True)])) == [
        "alpha", "delta", "gamma",
    ]
    # alpha rows that are not errors
    assert messages(session, fl.compose_saved([a, ('level="ERROR"', True)], "all")) == ["alpha"]
    # a NOT filter whose text has an OR inside excludes both sides of it
    both = ('message="beta" OR message="gamma"', True)
    assert messages(session, fl.compose_saved([both])) == ["alpha", "alpha beta", "delta"]


def test_saved_part_and_chips_and_typed_all_apply(session):
    saved = fl.compose_saved([('level="ERROR"', False)])
    chips = fl.ChipSet()
    chips.show_only("a.log")
    files = chips
    text = fl.compose_filter(
        "beta", files=files, file_names={"a.log": "a.log"}, saved=saved
    )
    assert messages(session, text) == ["beta"]


def test_shorten():
    assert fl.shorten("a   b\n c") == "a b c"
    assert fl.shorten("x" * 200).endswith("...") and len(fl.shorten("x" * 200)) == 100


def test_saved_history_label_names_the_saved_filters():
    assert fl.saved_history_label([]) == ""
    assert fl.saved_history_label([("", False)]) == ""
    assert fl.saved_history_label([("Errors", False)]) == "Errors"
    assert fl.saved_history_label([("Errors", True)]) == "NOT Errors"
    two = [("Errors", False), ("Warn", True)]
    assert fl.saved_history_label(two) == "Errors + NOT Warn"
    assert fl.saved_history_label(two, "any") == "Errors or NOT Warn"
    assert fl.saved_history_label([(" Errors ", False), ("Warn", False)], "all") == (
        "Errors + Warn"
    )


def test_failed_filter_note_names_the_saved_filters_in_use():
    from types import SimpleNamespace

    from logview.ui.main_page import MainPage

    none = SimpleNamespace(saved_active={})
    some = SimpleNamespace(saved_active={"Errors": False, "Odd one": True})
    assert MainPage.saved_hint(none) == ""
    hint = MainPage.saved_hint(some)
    assert '"Errors", "Odd one"' in hint and "switch it off" in hint
