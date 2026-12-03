# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The filter language of the app: tokenizer and parser (text -> tree).

Used only in app mode (``LogSession.for_app``); the old FilterParser in
``syntax.py`` stays as it is for the reference tests.

Grammar (keywords AND, OR, NOT in any case)::

    filter  := or
    or      := and { OR and }
    and     := unary { [AND] unary }        # no AND between two = AND
    unary   := NOT unary | atom
    atom    := "(" or ")" | term | word
    term    := field op value               # field is a known field name
    op      := "=" | "!=" | ":" | ">" | ">=" | "<" | "<="
    word    := text without spaces or brackets | "text with spaces"

NOT binds tighter than AND, AND tighter than OR.  A token ends only at white
space or a bracket, so ``192.0.2.10:5060``, ``10:15:03`` and
``sip:*@example.com`` need no quotes.  ``x=y`` is a field term only if ``x``
is a known field (``FIELDS``); otherwise the whole token is a plain word.
Inside ``"..."`` a quote is written ``\\"`` and a backslash ``\\``; every other
backslash stays as it is.

Tree: ``("OR"|"AND", left, right)``, ``("NOT", child)`` and the leaf
``("COND", field, operator, pattern)`` - ``field`` is the lower-case name as
typed (None for a plain word), ``operator`` one of ``contains`` (plain word),
``=``, ``!=``, ``>``, ``>=``, ``<``, ``<=``.  Every error is a
``FilterSyntaxError`` whose text is a plain-language message.
"""

import re

from logview.core import levels

from . import timevalue
from .syntax import FIELDS as BASE_FIELDS

FIELDS = {**BASE_FIELDS, "line": "line"}
"""Field names usable in a filter -> column (the old table plus ``line``)."""

BARE_COLUMNS = ("timestamp", "level", "source", "message")
"""A plain word is searched in all of these (as in the old filter)."""

COMPARE_OPS = (">", ">=", "<", "<=")
KEYWORDS = ("AND", "OR", "NOT")

MAX_TERMS = 200
MAX_DEPTH = 40
MAX_NEEDLE = 2000


class FilterSyntaxError(ValueError):
    """A filter that cannot be read; ``str(error)`` is the message for the
    user.  ``position`` is the 1-based character it refers to (or None)."""

    def __init__(self, message, position=None):
        super().__init__(message)
        self.position = position


# token kinds
WORD, QUOTED, TERM, LPAREN, RPAREN = "word", "quoted", "term", "(", ")"

_FIELD_OP = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)(!=|>=|<=|=|>|<|:)")


class Token:
    __slots__ = ("kind", "text", "pos", "field", "op")

    def __init__(self, kind, text, pos, field=None, op=None):
        self.kind = kind
        self.text = text
        self.pos = pos  # 1-based
        self.field = field
        self.op = op

    @property
    def keyword(self):
        """AND / OR / NOT for an unquoted word of that name, else None."""
        if self.kind == WORD:
            upper = self.text.upper()

            if upper in KEYWORDS:
                return upper

        return None


def _read_quoted(text, start):
    """Read a quoted text whose opening quote is at ``start``; returns
    ``(value, index after the closing quote)``."""
    out = []
    i = start + 1

    while i < len(text):
        char = text[i]

        if char == "\\" and text[i + 1:i + 2] in ('"', "\\"):
            out.append(text[i + 1])  # \" is a quote, \\ is one backslash
            i += 2
        elif char == '"':
            return "".join(out), i + 1
        else:
            out.append(char)
            i += 1

    raise FilterSyntaxError(
        f"Quote opened at position {start + 1} is never closed. "
        "Add the closing \" or remove the quote.",
        start + 1,
    )


def _check_after_quote(text, end):
    if end < len(text) and not text[end].isspace() and text[end] not in "()":
        raise FilterSyntaxError(
            f"The closing quote at position {end} must be followed by a "
            "space, a bracket or the end of the filter.",
            end,
        )


def _field_prefix(word):
    """``(field, op)`` if ``word`` is exactly ``field`` + operator with a
    known field name, else None."""
    found = _FIELD_OP.fullmatch(word)

    if found and found.group(1).lower() in FIELDS:
        return found.group(1).lower(), found.group(2)

    return None


def tokenize(text):
    tokens = []
    i = 0
    n = len(text)

    while i < n:
        char = text[i]

        if char.isspace():
            i += 1
            continue

        if char == "(":
            tokens.append(Token(LPAREN, char, i + 1))
            i += 1
            continue

        if char == ")":
            tokens.append(Token(RPAREN, char, i + 1))
            i += 1
            continue

        if char == '"':
            value, i2 = _read_quoted(text, i)
            _check_after_quote(text, i2)
            tokens.append(Token(QUOTED, value, i + 1))
            i = i2
            continue

        start = i

        while i < n and not text[i].isspace() and text[i] not in "()":
            if text[i] == '"' and _field_prefix(text[start:i]):
                break  # field="a quoted value"

            i += 1

        word = text[start:i]
        prefix = _field_prefix(word) if i < n and text[i] == '"' else None

        if prefix:
            value, i2 = _read_quoted(text, i)
            _check_after_quote(text, i2)
            tokens.append(Token(TERM, value, start + 1, prefix[0], prefix[1]))
            i = i2
            continue

        found = _FIELD_OP.match(word)

        if found and found.group(1).lower() in FIELDS:
            field, op = found.group(1).lower(), found.group(2)
            value = word[found.end():]

            if not value:
                raise FilterSyntaxError(
                    f"There is no value after '{word}' at position "
                    f"{start + 1}. Put the value right behind it (for "
                    f"example {word}ERROR) or in quotes.",
                    start + 1,
                )

            tokens.append(Token(TERM, value, start + 1, field, op))
        else:
            tokens.append(Token(WORD, word, start + 1))

    return tokens


class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.i = 0
        self.terms = 0

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def previous(self):
        return self.tokens[self.i - 1] if self.i else None

    def parse(self):
        node = self.parse_or(0)
        token = self.peek()

        if token is not None:  # only a ")" can be left over
            raise FilterSyntaxError(
                f"Unexpected ')' at position {token.pos} - there is no "
                "matching '('. Remove it or add the '(' before.",
                token.pos,
            )

        return node

    def parse_or(self, depth):
        node = self.parse_and(depth)

        while True:
            token = self.peek()

            if token is None or token.keyword != "OR":
                return node

            self.i += 1
            node = ("OR", node, self.parse_and(depth))

    def starts_operand(self, token):
        if token is None or token.kind == RPAREN:
            return False

        return token.keyword not in ("AND", "OR")

    def parse_and(self, depth):
        node = self.parse_unary(depth)

        while True:
            token = self.peek()

            if token is not None and token.keyword == "AND":
                self.i += 1
                node = ("AND", node, self.parse_unary(depth))
            elif self.starts_operand(token):
                node = ("AND", node, self.parse_unary(depth))  # implicit AND
            else:
                return node

    def parse_unary(self, depth):
        token = self.peek()

        if token is not None and token.keyword == "NOT":
            self.i += 1

            if depth >= MAX_DEPTH:
                raise FilterSyntaxError(
                    f"Brackets and NOT are nested more than {MAX_DEPTH} deep "
                    f"(at position {token.pos}). Simplify the filter.",
                    token.pos,
                )

            return ("NOT", self.parse_unary(depth + 1))

        return self.parse_atom(depth)

    def missing_operand(self, token):
        """The error for a place where a condition must stand."""
        before = self.previous()
        name = before.keyword if before is not None else None

        if token is None:
            if before is not None and before.kind == LPAREN:
                raise FilterSyntaxError(
                    f"Missing ')'. The '(' at position {before.pos} is never "
                    "closed - put a condition after it and add a ')', or "
                    "remove the '('.",
                    before.pos,
                )

            if name == "NOT":
                raise FilterSyntaxError(
                    "The filter ends with NOT - add what should be left "
                    "out, or remove NOT.",
                    before.pos,
                )

            if name:
                raise FilterSyntaxError(
                    f"The filter ends with {name} - add what should follow, "
                    f"or remove {name}.",
                    before.pos,
                )

            raise FilterSyntaxError("The filter is empty.")  # not reachable

        if token.kind == RPAREN:
            if before is not None and before.kind == LPAREN:
                raise FilterSyntaxError(
                    f"The brackets at position {before.pos} are empty - put "
                    "a condition between '(' and ')'.",
                    before.pos,
                )

            if name:
                raise FilterSyntaxError(
                    f"{name} at position {before.pos} is followed by ')' - "
                    f"add what should follow {name}, or remove it.",
                    before.pos,
                )

            raise FilterSyntaxError(
                f"Unexpected ')' at position {token.pos} - there is no "
                "matching '('. Remove it or add the '(' before.",
                token.pos,
            )

        word = token.keyword

        if name:
            raise FilterSyntaxError(
                f"{name} at position {before.pos} is followed by {word} at "
                f"position {token.pos} - put a condition between them.",
                token.pos,
            )

        raise FilterSyntaxError(
            f"{word} at position {token.pos} needs a condition before it - "
            f"add one, or remove {word}.",
            token.pos,
        )

    def parse_atom(self, depth):
        token = self.peek()

        if token is None or token.kind == RPAREN or token.keyword in ("AND", "OR"):
            self.missing_operand(token)

        self.i += 1

        if token.kind == LPAREN:
            if depth >= MAX_DEPTH:
                raise FilterSyntaxError(
                    f"Brackets and NOT are nested more than {MAX_DEPTH} deep "
                    f"(at position {token.pos}). Simplify the filter.",
                    token.pos,
                )

            node = self.parse_or(depth + 1)
            closing = self.peek()

            if closing is None:
                raise FilterSyntaxError(
                    f"Missing ')'. The '(' at position {token.pos} is never "
                    "closed - add a ')' or remove the '('.",
                    token.pos,
                )

            self.i += 1  # it is the ")"

            return node

        self.terms += 1

        if self.terms > MAX_TERMS:
            raise FilterSyntaxError(
                f"The filter has more than {MAX_TERMS} conditions. "
                "Simplify it."
            )

        return make_condition(token)


def _time_error(field, op, value, pos, exc):
    """Plain message for a time that cannot be compared."""
    shown = f"{field}{op}{value}"

    if str(exc) == "needs a date as well":
        return (
            f"'{shown}' at position {pos} needs a date as well as the time "
            "- write it like time>=\"2026-12-02 10:30\" (with quotes) or "
            "time>=2026-12-02T10:30."
        )

    return (
        f"'{shown}' at position {pos}: that is not a date and time I "
        "understand. Write it like time>=\"2026-12-02 10:30\" (with quotes) "
        "or time>=2026-12-02T10:30[:15]."
    )


def make_condition(token):
    if token.field is None:
        value, field, op = token.text, None, "contains"
    else:
        value, field, op = token.text, token.field, token.op

        if op == ":":
            op = "="

    if "\x00" in value:
        raise FilterSyntaxError(
            f"The text at position {token.pos} contains a null character, "
            "which cannot be searched. Remove it.",
            token.pos,
        )

    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise FilterSyntaxError(
            f"The filter contains a character that cannot be searched "
            f"(at position {token.pos}). Remove it.",
            token.pos,
        ) from None

    if len(value) > MAX_NEEDLE:
        raise FilterSyntaxError(
            f"The text at position {token.pos} is longer than {MAX_NEEDLE} "
            "characters. Use a shorter text.",
            token.pos,
        )

    if op in COMPARE_OPS:
        column = FIELDS[field]

        if column == "timestamp":
            try:
                value = timevalue.bound_text(value, op)
            except ValueError as exc:
                raise FilterSyntaxError(_time_error(field, op, value, token.pos, exc), token.pos) from None
        elif column != "level":
            raise FilterSyntaxError(
                f"'{field}{op}' at position {token.pos} cannot compare: only "
                f"level and time can be used with {op} (examples: "
                "level>=WARNING, time>=\"2026-12-02 10:00\"). "
                "Use = or != for other fields.",
                token.pos,
            )
        elif levels.ascii_upper(value.strip()) not in levels.RANKS:
            raise FilterSyntaxError(
                f"Unknown level '{value}' at position {token.pos} - known "
                f"levels: {levels.known_levels_text()}.",
                token.pos,
            )

    return ("COND", field, op, value)


def parse(text):
    """The tree of a filter text; None for an empty text.  Raises
    ``FilterSyntaxError``."""
    tokens = tokenize(text)

    if not tokens:
        return None

    return _Parser(tokens).parse()
