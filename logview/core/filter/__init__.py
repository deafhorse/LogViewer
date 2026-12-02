# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Filter language: parse, compile to SQL, match rows in Python.

FilterEngine is a facade with the same public methods as logp.py's class;
the work is done in syntax.py, to_sql.py, match.py and wildcard.py.
"""

from . import match as _match
from . import to_sql as _to_sql
from . import wildcard as _wildcard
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


__all__ = ["FIELDS", "FilterEngine", "FilterParser"]
