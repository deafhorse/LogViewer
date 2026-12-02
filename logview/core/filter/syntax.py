# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Filter language: field alias table, tokenizer and parser (expression -> tree).

Faithful copy of logp.py's FilterParser. Known bugs are kept on purpose
(bug B6/B12: a trailing operator raises TypeError in clean(None), values
containing ':' or '=' need quotes, unterminated quotes are not detected,
there is no NOT and no implicit AND).

Tree shape: ("OR"|"AND", left, right) or ("COND", field, operator, pattern)
where field is a lower-case name or None and operator is one of
"=", "!=", ":" or "contains".
"""

import re

# Field aliases usable in a filter -> real column name.
FIELDS = {
    "time": "timestamp",
    "timestamp": "timestamp",
    "date": "timestamp",
    "level": "level",
    "severity": "level",
    "source": "source",
    "file": "source",
    "host": "source",
    "message": "message",
    "msg": "message",
    "text": "message",
    "id": "id",
}


def clean(value):
    """Strip one pair of matching surrounding quotes (" or ')."""
    if len(value) >= 2 and value[0] == value[-1]:
        if value[0] in "\"'":
            return value[1:-1]

    return value


class FilterParser:
    TOKEN_RE = re.compile(
        r"""
        \s*
        (
            \(
            |
            \)
            |
            !=
            |
            =
            |
            :
            |
            "(?:\\.|[^"])*"
            |
            '(?:\\.|[^'])*'
            |
            [^\s():=!]+
        )
        """,
        re.VERBOSE,
    )

    def __init__(self, expression):
        self.tokens = self.tokenize(expression.strip())
        self.position = 0

    @classmethod
    def tokenize(cls, expression):
        if not expression:
            return []

        tokens = []
        position = 0

        while position < len(expression):
            match = cls.TOKEN_RE.match(
                expression,
                position,
            )

            if not match:
                raise ValueError(
                    f"Invalid filter near: {expression[position:]}"
                )

            tokens.append(match.group(1))
            position = match.end()

        return tokens

    def peek(self):
        return (
            self.tokens[self.position]
            if self.position < len(self.tokens)
            else None
        )

    def consume(self):
        token = self.peek()

        if token is not None:
            self.position += 1

        return token

    def parse(self):
        if not self.tokens:
            return None

        node = self.parse_or()

        if self.peek() is not None:
            raise ValueError(
                f"Unexpected token: {self.peek()}"
            )

        return node

    def parse_or(self):
        node = self.parse_and()

        while self.peek() and self.peek().upper() == "OR":
            self.consume()

            node = (
                "OR",
                node,
                self.parse_and(),
            )

        return node

    def parse_and(self):
        node = self.parse_factor()

        while self.peek() and self.peek().upper() == "AND":
            self.consume()

            node = (
                "AND",
                node,
                self.parse_factor(),
            )

        return node

    def parse_factor(self):
        if self.peek() == "(":
            self.consume()

            node = self.parse_or()

            if self.consume() != ")":
                raise ValueError(
                    "Missing closing ')'"
                )

            return node

        return self.parse_condition()

    def parse_condition(self):
        field = self.consume()
        operator = self.peek()

        if operator in ("=", "!=", ":"):
            self.consume()

            value = self.consume()

            if value is None:
                raise ValueError(
                    f"Missing value after {field}{operator}"
                )

            return (
                "COND",
                field.lower(),
                operator,
                self.clean(value),
            )

        return (
            "COND",
            None,
            "contains",
            self.clean(field),
        )

    @staticmethod
    def clean(value):
        return clean(value)
