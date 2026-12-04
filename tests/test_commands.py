# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Unit tests for the Command Registry (no browser, no NiceGUI widgets)."""

from dataclasses import FrozenInstanceError

import pytest

from logview.ui.commands import Command, CommandRegistry, normalize_shortcut


def make(command_id="file.open", title="Open Files...", category="File",
         shortcut="", keywords=(), enabled=None):
    return Command(
        command_id,
        title,
        category,
        lambda: None,
        shortcut,
        tuple(keywords),
        enabled,
    )


def test_register_get_and_lookup_by_shortcut():
    registry = CommandRegistry()
    first = registry.register(make("file.open", "Open Files...", "File", "Ctrl+O"))
    second = registry.register(make("view.sidebar", "Toggle Sidebar", "View", "Ctrl+B"))

    assert registry.get("file.open") is first
    assert registry.get("view.sidebar") is second
    assert registry.get("missing") is None
    assert registry.by_shortcut("Ctrl+O") is first
    assert registry.by_shortcut("ctrl + o") is first
    assert registry.by_shortcut("CONTROL+B") is second
    assert registry.by_shortcut("Ctrl+K") is None
    assert registry.all_commands() == [first, second]


def test_shortcut_normalisation():
    assert normalize_shortcut("Ctrl + Shift + S") == "ctrl+shift+s"
    assert normalize_shortcut("control+o") == "ctrl+o"
    assert normalize_shortcut("  ") == ""
    assert normalize_shortcut(None) == ""
    assert normalize_shortcut("Home") == "home"


def test_duplicate_ids_are_refused():
    registry = CommandRegistry()
    registry.register(make("file.open"))

    with pytest.raises(ValueError, match="already a command"):
        registry.register(make("file.open", "Another"))

    assert len(registry.all_commands()) == 1


def test_duplicate_non_empty_shortcuts_are_refused():
    registry = CommandRegistry()
    registry.register(make("file.open", "Open Files...", "File", "Ctrl+O"))

    with pytest.raises(ValueError, match="already used"):
        registry.register(make("file.folder", "Open Folder...", "File", "ctrl + o"))

    # an empty shortcut is not a shortcut: several commands may have none
    registry.register(make("file.browse", "Browse...", "File", ""))
    registry.register(make("file.recent", "Recent...", "File", ""))

    assert len(registry.all_commands()) == 3


def test_only_enabled_filters_commands():
    registry = CommandRegistry()
    on = registry.register(make("on", "Enabled", "Test", enabled=lambda: True))
    off = registry.register(make("off", "Disabled", "Test", enabled=lambda: False))
    always = registry.register(make("always", "Always", "Test"))

    assert registry.all_commands() == [on, off, always]
    assert registry.all_commands(only_enabled=True) == [on, always]
    assert registry.search("") == [on, always]
    assert registry.search("", only_enabled=False) == [on, off, always]


def test_search_ranks_title_matches_before_category_and_keywords():
    registry = CommandRegistry()
    registry.register(make("file.open", "Open Files...", "File", keywords=("load",)))
    registry.register(make("file.folder", "Open Folder...", "File"))
    registry.register(make("view.sidebar", "Toggle Sidebar", "View", keywords=("panel",)))
    registry.register(make("theme.cycle", "Cycle Theme", "Theme", keywords=("dark", "light")))
    registry.register(make("nav.top", "Jump to Top", "Navigate", keywords=("scroll",)))
    registry.register(make("filter.focus", "Focus Filter Box", "Filter", keywords=("search",)))

    assert [c.id for c in registry.search("open")][:2] == [
        "file.open",
        "file.folder",
    ]
    assert [c.id for c in registry.search("sidebar")] == ["view.sidebar"]
    assert [c.id for c in registry.search("toggle")] == ["view.sidebar"]
    assert [c.id for c in registry.search("cycle theme")] == ["theme.cycle"]
    assert [c.id for c in registry.search("CYCLE")] == ["theme.cycle"]

    # a keyword / category match works too
    assert "theme.cycle" in [c.id for c in registry.search("dark")]
    assert [c.id for c in registry.search("navigate")] == ["nav.top"]
    assert [c.id for c in registry.search("search")] == ["filter.focus"]

    assert registry.search("nothing-like-this") == []


def test_search_puts_an_exact_title_first():
    registry = CommandRegistry()
    registry.register(make("one", "Top", "Navigate"))
    registry.register(make("two", "Jump to Top", "Navigate"))
    registry.register(make("three", "Topmost", "Navigate"))

    assert [c.id for c in registry.search("top")] == ["one", "three", "two"]
    assert [c.id for c in registry.search("Jump to Top")][0] == "two"


def test_search_is_case_insensitive_and_keeps_registration_order_on_ties():
    registry = CommandRegistry()
    registry.register(make("b", "Same Title", "File"))
    registry.register(make("a", "Same Title", "File"))

    assert [c.id for c in registry.search("same title")] == ["b", "a"]
    assert [c.id for c in registry.search("SAME")] == ["b", "a"]


def test_a_command_is_frozen_and_keeps_its_defaults():
    command = make("test", "Test", "Test")

    assert command.shortcut == ""
    assert command.keywords == ()
    assert command.enabled is None

    with pytest.raises(FrozenInstanceError):
        command.title = "Changed"
