# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The full-text pre-filter (step 3.8): which rows can a text needle match?

The app can keep an SQLite FTS5 index (``tokenize='trigram'``) of the four
text columns.  It is a PRE-FILTER only: it narrows the rows to a superset of
the real matches, and the exact condition (``LIKE`` / ``logp_fold``) is still
applied on top, so every result is the same with or without the index.

Safety rules kept here:

* only an ASCII needle is looked up (Unicode needles fold in Python, the index
  folds differently), and only its literal runs of 3 or more characters
  (``*`` and ``?`` cut the needle; the index knows nothing of wildcards);
* the index query is built from quoted 3-character terms only (``"abc"``,
  a quote inside is doubled), joined with AND - never from user text as FTS
  syntax, so ``NEAR``, ``-``, ``^``, ``:`` or ``OR`` in a needle are plain
  characters;
* a row the index has not seen yet (``id`` above ``upto``) is always a
  candidate.
"""

import re

TABLE = "logs_fts"
"""Name of the FTS5 table (external content of ``logs``)."""

INDEXED_COLUMNS = ("timestamp", "level", "source", "message")
"""The columns the index holds; a plain word is searched in all of them."""

MAX_TERMS = 24
"""At most this many 3-character terms go into one index query."""

MAX_CANDIDATES = 20_000
"""The index is used only when it names at most this many rows (a word that
is everywhere is faster found by scanning: the first page ends early)."""

_CUT = re.compile(r"[*?\x00-\x1f\x7f]")


class FtsHint:
    """What a filter compile may use of the index.

    ``upto``       every row with an id up to this one is in the index
    ``selective``  ``selective(query) -> bool``: does the index name few
                   enough rows for this query to be worth using?
    """

    __slots__ = ("upto", "_selective", "_known")

    def __init__(self, upto, selective):
        self.upto = int(upto)
        self._selective = selective
        self._known = {}

    def selective(self, query):
        known = self._known.get(query)

        if known is None:
            known = self._known[query] = bool(self._selective(query))

        return known


def match_query(folded_needle):
    """The FTS5 query for an already folded ASCII needle, or None when it has
    no literal run of 3 characters.  Every row that contains the needle
    contains each of the terms, so the answer is a superset of the matches."""
    terms = []

    for piece in _CUT.split(folded_needle):
        for i in range(len(piece) - 2):
            term = piece[i:i + 3]

            if term not in terms:
                terms.append(term)

                if len(terms) >= MAX_TERMS:
                    break

        if len(terms) >= MAX_TERMS:
            break

    if not terms:
        return None

    return " AND ".join('"' + term.replace('"', '""') + '"' for term in terms)
