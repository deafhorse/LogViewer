# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The commands the Studio shell can run, and their keyboard shortcuts.

This module is deliberately plain Python: no NiceGUI widgets, no browser.  The
page registers one :class:`Command` per action; the Command Palette
(``palette.py``) and the keyboard router both look them up here, so a command
is written once, shown once and runs the same way everywhere.
"""

import re
from dataclasses import dataclass, field
from typing import Callable

_WORD_SPLIT = re.compile(r"[^a-z0-9]+")
"""What separates words in a title (for the "word starts with" rank)."""


@dataclass(frozen=True)
class Command:
    """One action of the shell."""

    id: str
    title: str
    category: str
    action: Callable
    shortcut: str = ""
    keywords: tuple = field(default_factory=tuple)
    enabled: Callable[[], bool] | None = None


def normalize_shortcut(shortcut):
    """A shortcut as it is compared: ``Ctrl + K`` and ``ctrl+k`` are one."""
    if not isinstance(shortcut, str):
        return ""

    parts = [part.strip().casefold() for part in shortcut.split("+")]

    if not any(parts):
        return ""

    aliases = {"control": "ctrl", "cmd": "meta", "command": "meta", "option": "alt"}

    return "+".join(aliases.get(part, part) for part in parts)


def _enabled(command):
    return command.enabled is None or bool(command.enabled())


class CommandRegistry:
    """Every command of one page, with fast lookup by id and shortcut."""

    def __init__(self):
        self._commands = {}
        self._shortcuts = {}

    def register(self, command):
        """Add a command.  Duplicate ids and shortcuts are a programming
        error, so they raise ``ValueError`` instead of silently shadowing."""
        if not isinstance(command, Command):
            raise TypeError("register() expects a Command")

        if command.id in self._commands:
            raise ValueError(f"There is already a command with id {command.id!r}.")

        key = normalize_shortcut(command.shortcut)

        if key and key in self._shortcuts:
            other = self._commands[self._shortcuts[key]]
            raise ValueError(
                f"The shortcut {command.shortcut!r} is already used by "
                f"{other.id!r} ({other.title})."
            )

        self._commands[command.id] = command

        if key:
            self._shortcuts[key] = command.id

        return command

    def all_commands(self, only_enabled=False):
        """Every registered command, in registration order."""
        commands = list(self._commands.values())

        if only_enabled:
            commands = [command for command in commands if _enabled(command)]

        return commands

    def get(self, command_id):
        """The command with this id, or ``None``."""
        return self._commands.get(command_id)

    def by_shortcut(self, shortcut):
        """The command using this shortcut, or ``None``."""
        command_id = self._shortcuts.get(normalize_shortcut(shortcut))

        return self._commands.get(command_id) if command_id else None

    def search(self, query, only_enabled=True):
        """Commands matching ``query``, best match first.

        Rank: exact title, title prefix, a word of the title starting with the
        query, a substring of the title, then the category / keywords.  The
        comparison ignores case; an empty query lists every command.
        """
        text = (query or "").strip().casefold()
        commands = self.all_commands(only_enabled=only_enabled)

        if not text:
            return commands

        ranked = []

        for index, command in enumerate(commands):
            title = command.title.casefold()
            category = command.category.casefold()
            keywords = [str(word).casefold() for word in command.keywords]
            words = [word for word in _WORD_SPLIT.split(title) if word]

            if title == text:
                rank = 0
            elif title.startswith(text):
                rank = 1
            elif any(word.startswith(text) for word in words):
                rank = 2
            elif text in title:
                rank = 3
            elif category.startswith(text) or text in category:
                rank = 4
            elif any(text in word or word.startswith(text) for word in keywords):
                rank = 5
            else:
                continue

            ranked.append((rank, title, index, command))

        ranked.sort(key=lambda entry: (entry[0], entry[1], entry[2]))

        return [entry[3] for entry in ranked]
