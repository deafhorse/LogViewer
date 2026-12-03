# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Filter language: parse, compile to SQL, match rows in Python.

FilterEngine is a facade with the same public methods as logp.py's class;
the work is done in syntax.py, to_sql.py, match.py and wildcard.py.
"""

from . import lang as _lang
from . import lang_match as _lang_match
from . import lang_sql as _lang_sql
from . import match as _match
from . import to_sql as _to_sql
from . import wildcard as _wildcard
from .lang import FilterSyntaxError
from .syntax import FIELDS, FilterParser


class FilterEngine:
    FIELDS = FIELDS

    def parse(self, expression):
        return FilterParser(expression).parse()

    @staticmethod
    def wildcard(value):
        return _wildcard.to_like_pattern(value)

    def compile(self, expression):
        ast = self.parse(expression)

        if ast is None:
            return "", []

        return self.compile_node(ast)

    def compile_node(self, node):
        return _to_sql.compile_node(node)

    def compile_condition(self, node):
        return _to_sql.compile_condition(node)

    def matches(self, ast, row):
        return _match.matches(ast, row)


class AppFilterEngine:
    """The filter language of the app (see ``lang.py``): NOT, implicit AND,
    unquoted ``ip:port`` and times, level aliases and ``level>=WARNING``,
    one wildcard rule for SQL and Python.  Same public methods as
    ``FilterEngine``; a bad filter raises ``FilterSyntaxError`` (a
    ``ValueError`` with a plain-language message)."""

    FIELDS = _lang.FIELDS

    def parse(self, expression):
        return _lang.parse(expression)

    def compile(self, expression, fts=None):
        """``(where, params)``.  ``fts`` (an ``fts.FtsHint``) allows the
        full-text index as a pre-filter; the rows found are the same."""
        ast = self.parse(expression)

        if ast is None:
            return "", []

        return self.compile_node(ast, fts)

    def compile_node(self, node, fts=None):
        return _lang_sql.compile_node(node, fts)

    def compile_condition(self, node, fts=None):
        return _lang_sql.compile_condition(node, fts)

    def matches(self, ast, row):
        return _lang_match.matches(ast, row)


__all__ = [
    "FIELDS",
    "AppFilterEngine",
    "FilterEngine",
    "FilterParser",
    "FilterSyntaxError",
]
