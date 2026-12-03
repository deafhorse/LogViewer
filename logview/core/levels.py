# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The level words the parsers know, their order of severity and their aliases.

Used by the loader (joined lines take the worst level, short level names are
written out in full) and by the filter language (``level>=WARNING``).  No UI
and no services here: the core and the services both import it.
"""

SEVERITY = {
    "TRACE": 0, "VERBOSE": 0, "DEBUG": 1, "DTMF": 1,
    "INFO": 2, "NOTICE": 2, "SECURITY": 3,
    "WARNING": 3, "WARN": 3, "ERROR": 4,
    "CRITICAL": 5, "FATAL": 5, "ALERT": 5, "EMERG": 5, "EMERGENCY": 5,
}
"""Order of the level words the parsers know; an unknown word ranks like INFO."""

INFO_RANK = SEVERITY["INFO"]

ALIASES = {
    "WARN": "WARNING",
    "ERR": "ERROR",
    "CRIT": "CRITICAL",
}
"""Short level names and the name they are stored under (records mode)."""

RANKS = {
    **SEVERITY,
    **{short: SEVERITY[full] for short, full in ALIASES.items()},
}
"""Every level word a filter may name (the table plus the short names)."""

_ASCII_UPPER = {code: code - 32 for code in range(ord("a"), ord("z") + 1)}


def ascii_upper(text):
    """Upper-case the letters a-z only (what SQLite's UPPER() does)."""
    return text.translate(_ASCII_UPPER)


def canonical(level):
    """The stored form of a level word: ``WARN`` -> ``WARNING`` ...; any
    other value is returned unchanged."""
    if type(level) is str:
        return ALIASES.get(level, level)

    return level


def alias_group(word):
    """All spellings of one level when ``word`` is a level that has a short
    name (``WARN`` / ``WARNING`` -> ``("WARN", "WARNING")``), else None."""
    upper = ascii_upper(str(word).strip())
    full = ALIASES.get(upper, upper)
    shorts = [short for short, name in ALIASES.items() if name == full]

    if not shorts:
        return None

    return tuple(sorted([full, *shorts]))


def rank_of(level):
    """Severity rank of a stored level value; an empty, missing or unknown
    level ranks like INFO."""
    if not isinstance(level, str):
        return INFO_RANK

    return RANKS.get(ascii_upper(level), INFO_RANK)


def known_levels_text():
    """The level words in order of severity, for a message to the user."""
    words = sorted(RANKS, key=lambda w: (RANKS[w], w in ALIASES, w))

    return ", ".join(words)
