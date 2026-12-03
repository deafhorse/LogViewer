# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""One text-matching rule for the SQL side and the Python side (app filters).

Rule: ``*`` = any text (also none), ``?`` = exactly one character, everything
else is literal.  Case-insensitive:

* a needle with only ASCII characters folds the letters a-z (exactly what
  SQLite's ``LIKE`` does, so the SQL side needs nothing extra and is fast);
* a needle with any other character folds with ``str.casefold`` on both the
  needle and the text (``müller`` finds ``MÜLLER``); the SQL side then calls
  the function ``logp_fold`` (see ``register_functions``) on the column.

``anchored=False``: the needle may match anywhere in the text (a bare word);
``anchored=True``: it must match the whole text (``field=value``).
The SQL side builds a ``LIKE`` pattern with ``like_pattern``; the Python side
uses ``glob_matches`` (a linear matcher).  ``tests/test_filter_lang.py`` runs both over the same rows.
"""

import re
from functools import lru_cache

FOLD_FUNCTION = "logp_fold"
"""Name of the SQL function that folds text for non-ASCII needles."""

_ASCII_LOWER = {code: code + 32 for code in range(ord("A"), ord("Z") + 1)}


def ascii_lower(text):
    """Lower-case the letters A-Z only."""
    return text.translate(_ASCII_LOWER)


def is_unicode_needle(needle):
    return not needle.isascii()


def fold_needle(needle):
    """The needle as compared: ASCII-lowered, or casefolded if it has any
    non-ASCII character."""
    if is_unicode_needle(needle):
        return needle.casefold()

    return ascii_lower(needle)


def fold_text(text, unicode_needle):
    """The text as compared (the Python twin of the SQL ``logp_fold`` / LIKE)."""
    if unicode_needle:
        return text.casefold()

    return ascii_lower(text)


def like_pattern(folded, anchored):
    """SQL ``LIKE ... ESCAPE '\\'`` pattern for an already folded needle."""
    body = (
        folded.replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
        .replace("*", "%")
        .replace("?", "_")
    )

    return body if anchored else f"%{body}%"


@lru_cache(maxsize=512)
def _piece_regex(piece):
    """Regex for a piece of a needle without ``*``: ``?`` is one character
    (also a line break); there is no repetition, so it cannot backtrack."""
    return re.compile(
        "".join("." if c == "?" else re.escape(c) for c in piece), re.DOTALL
    )


def _find(text, piece, start, end):
    """Leftmost index >= start where ``piece`` fits and ends by ``end``."""
    if "?" not in piece:
        return text.find(piece, start, end)

    found = _piece_regex(piece).search(text, start, end)

    return found.start() if found else -1


def _fits_at(text, piece, at):
    if "?" not in piece:
        return text.startswith(piece, at)

    return _piece_regex(piece).match(text, at, at + len(piece)) is not None


def glob_matches(text, needle, anchored):
    """``*`` / ``?`` matching of an already folded text and needle, in time
    linear in the text for every needle (no regex with ``.*``: a needle like
    ``*a*a*a*b`` on a long text cannot blow up).  The needle is cut at ``*``;
    each piece is searched left to right (greedy leftmost is exact for ``*``);
    with ``anchored`` the first piece must start the text and the last end it."""
    pieces = needle.split("*")

    if len(pieces) == 1:
        piece = pieces[0]

        if anchored:
            return len(text) == len(piece) and _fits_at(text, piece, 0)

        return _find(text, piece, 0, len(text)) >= 0

    start, end = 0, len(text)

    if anchored:
        first, last = pieces[0], pieces[-1]

        if len(first) + len(last) > len(text):
            return False

        if first and not _fits_at(text, first, 0):
            return False

        if last and not _fits_at(text, last, len(text) - len(last)):
            return False

        start = len(first)
        end = len(text) - len(last)
        pieces = pieces[1:-1]

    for piece in pieces:
        if not piece:
            continue

        at = _find(text, piece, start, end)

        if at < 0:
            return False

        start = at + len(piece)

    return True


def text_matches(text, needle, anchored):
    """True if ``text`` matches ``needle`` (see the module text).  ``None``
    counts as an empty text."""
    if text is None:
        text = ""
    elif not isinstance(text, str):
        text = str(text)

    unicode_needle = is_unicode_needle(needle)

    return glob_matches(
        fold_text(text, unicode_needle), fold_needle(needle), anchored
    )


def _sql_fold(value):
    if value is None:
        return ""

    return str(value).casefold()


def register_functions(conn):
    """Make ``logp_fold`` available on a SQLite connection.  Must be called
    on every connection that runs app filters (also the read-only ones)."""
    try:
        conn.create_function(FOLD_FUNCTION, 1, _sql_fold, deterministic=True)
    except TypeError:  # very old Python: no ``deterministic`` argument
        conn.create_function(FOLD_FUNCTION, 1, _sql_fold)
