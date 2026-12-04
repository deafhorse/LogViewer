# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Highlight rules without any window code.

Moved out of logp.py's HighlightManager. What stays in the UI: the colour
picker, Tk tag ids ("tag" / "tree_id" in logp.py's rule dicts) and turning the
spans below into text-widget tags.

The rule is a dict-compatible object: ``rule["expression"]``, ``rule["color"]``
and ``rule["enabled"]`` work like on logp.py's plain dict. Plain dicts are
accepted everywhere too (logp.py's rules carry an extra "tag" key).
"""

import re
from dataclasses import dataclass
from functools import lru_cache

from logview.core.filter import AppFilterEngine


@dataclass
class HighlightRule:
    """One highlight rule (no Tk ids). Dict-style read access for compatibility."""

    expression: str
    color: str
    enabled: bool = True

    def __getitem__(self, key):
        if key in ("expression", "color", "enabled"):
            return getattr(self, key)
        raise KeyError(key)

    def __setitem__(self, key, value):
        if key not in ("expression", "color", "enabled"):
            raise KeyError(key)
        setattr(self, key, value)

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default


def conditions(node):
    """All ("COND", field, operator, pattern) leaves of a filter tree, in expression order."""
    if node is None:
        return []

    if node[0] == "COND":
        return [node]

    if node[0] == "NOT":  # app filter language: a left-out text is not coloured
        return []

    return (
        conditions(node[1])
        + conditions(node[2])
    )


def regex(pattern, case_sensitive=False):
    """Compiled regex for a highlight pattern, or None.

    Not the same as logview.core.filter.wildcard.to_regex: that returns regex
    *source* text (not compiled), expects a str (this one converts with str()),
    and does not catch re.error (this one returns None). Output text is the same
    for strings, but the contract differs, so the two are kept separate.
    '*' -> '.*', '?' -> '.', everything else escaped.  ``case_sensitive`` is
    an additive Studio option; its default keeps logp.py's behaviour.
    """
    parts = []

    for char in str(pattern):
        if char == "*":
            parts.append(".*")
        elif char == "?":
            parts.append(".")
        else:
            parts.append(re.escape(char))

    try:
        return re.compile(
            "".join(parts),
            0 if case_sensitive else re.I,
        )
    except re.error:
        return None


@lru_cache(maxsize=512)
def _piece(piece, case_sensitive=False):
    """Regex for a part of a pattern without '*' ('?' = one character)."""
    return re.compile(
        "".join("." if c == "?" else re.escape(c) for c in piece),
        0 if case_sensitive else re.I,
    )


def wildcard_spans(text, pattern, case_sensitive=False):
    """The matches of a pattern that has a '*', as (start, end) pairs: the
    same matches as ``regex(pattern).finditer(text)`` (leftmost, longest
    within a line, none across a line break), found in linear time.  The
    regex ``a.*a.*a.*b`` backtracks for ages on a long line; this cuts the
    pattern at '*' and looks for the pieces one after the other."""
    pieces = pattern.split("*")
    first, last = pieces[0], pieces[-1]
    middle = [p for p in pieces[1:-1] if p]
    found = []
    base = 0

    for line in text.split("\n"):
        line_end = base + len(line)
        pos = base

        while pos <= line_end:
            if first:
                match = _piece(first, case_sensitive).search(text, pos, line_end)

                if not match:
                    break

                start, cur = match.start(), match.end()
            else:
                start = cur = pos

            for piece in middle:
                match = _piece(piece, case_sensitive).search(text, cur, line_end)

                if not match:
                    break

                cur = match.end()
            else:
                if last:
                    size = len(last)
                    end = -1

                    for at in range(line_end - size, cur - 1, -1):
                        if _piece(last, case_sensitive).match(text, at, at + size):
                            end = at + size
                            break
                else:
                    end = line_end

                if end >= 0:
                    if end > start:
                        found.append((start, end))
                        pos = end
                    else:
                        pos = start + 1

                    continue

            break

        base = line_end + 1

    return found


def contrast(color):
    """Black or white text colour for a "#rrggbb" background."""
    try:
        color = color.lstrip("#")

        r = int(color[0:2], 16)
        g = int(color[2:4], 16)
        b = int(color[4:6], 16)

        brightness = (
            0.299 * r
            + 0.587 * g
            + 0.114 * b
        )

        return (
            "#000000"
            if brightness > 150
            else "#ffffff"
        )

    except Exception:
        return "#ffffff"


def spans(text, rules, filters):
    """What HighlightManager.apply colours: a list of (start, end, rule).

    start/end are character offsets into text. Order is exactly the order in
    which apply() adds tag ranges: rule by rule, condition by condition (in
    expression order), match by match. Disabled rules, rules whose expression
    does not parse and empty matches are skipped.

    Kept as in logp.py (bugs included): field names and '!=' are ignored - the
    pattern of every condition is highlighted anywhere in the text (B15).
    filters is an object with parse(expression), e.g. FilterEngine().
    """
    result = []

    for rule in rules:
        if not rule["enabled"]:
            continue

        try:
            ast = filters.parse(
                rule["expression"]
            )
        except Exception:
            continue

        for condition in conditions(ast):
            pattern = condition[3]

            if not pattern or condition[2] in ("<", "<=", ">", ">="):
                continue  # level>=WARNING has no text to colour

            text_pattern = str(pattern)

            if "*" in text_pattern and "\n" not in text_pattern:
                found = wildcard_spans(text, text_pattern)
            else:
                compiled = regex(pattern)

                if not compiled:
                    continue

                found = [
                    (m.start(), m.end())
                    for m in compiled.finditer(text)
                    if m.start() != m.end()
                ]

            for start, end in found:
                result.append((start, end, rule))

    return result


# ---------------------------------------------------------------------------
# Studio highlights (Spec #2 / S4): plain data, still no window code.
# ---------------------------------------------------------------------------

MAX_SPANS_PER_ROW = 50
"""A single grid row never gets more highlighted pieces than this."""

MAX_REGEX_CHARS = 256
"""Longer patterns are refused before any regex engine sees them."""

VALID_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
"""The only colour form the browser side accepts (``#rrggbb``)."""

DEFAULT_HIGHLIGHT_COLOR = "#f59e0b"
"""Amber: the starting colour of a new rule."""

FIND_COLOR = "#22d3ee"
"""Bright cyan for the inline Ctrl+F match (distinct from rule colours)."""

RULE_MODES = ("text", "wildcard", "regex", "filter")
RULE_SCOPES = ("span", "row")


def is_valid_hex(color):
    """True for exactly ``#rrggbb`` (six hex digits, leading ``#``)."""
    return isinstance(color, str) and VALID_HEX_RE.fullmatch(color) is not None


def contrast_fg(hex_bg):
    """Black or white text for a ``#rrggbb`` background, by luminance.

    The value is always one of the two colours the browser can show safely
    on top of a coloured ``<mark>`` in both light and dark modes.
    """
    if not is_valid_hex(hex_bg):
        return "#ffffff"

    return contrast(hex_bg)


@dataclass(frozen=True)
class AppHighlightRule:
    """One Studio highlight rule (Global Library preset or Workspace rule).

    ``scope="span"`` colours the matching text; ``scope="row"`` tints the
    whole grid row.  ``mode="filter"`` reads the pattern with the app filter
    language and highlights every text condition in it.
    """

    id: str
    pattern: str
    mode: str = "text"
    color: str = DEFAULT_HIGHLIGHT_COLOR
    scope: str = "span"
    case_sensitive: bool = False
    enabled: bool = True
    is_global: bool = False

    def __post_init__(self):
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("A highlight rule needs an id.")

        object.__setattr__(self, "id", self.id.strip())

        if not isinstance(self.pattern, str):
            object.__setattr__(self, "pattern", str(self.pattern))

        if self.mode not in RULE_MODES:
            raise ValueError(
                "The highlight mode must be text, wildcard, regex or filter."
            )

        if self.scope not in RULE_SCOPES:
            raise ValueError("The highlight scope must be span or row.")

        if not is_valid_hex(self.color):
            raise ValueError("The highlight colour must be written as #rrggbb.")

        for name in ("case_sensitive", "enabled", "is_global"):
            object.__setattr__(self, name, bool(getattr(self, name)))


def validate_rule_pattern(pattern, mode):
    """``None`` when the pattern is usable, else a plain-language message."""
    text = pattern if isinstance(pattern, str) else ("" if pattern is None else str(pattern))

    if not text.strip():
        return "Type a pattern to highlight."

    if len(text) > MAX_REGEX_CHARS:
        return f"The pattern is too long (at most {MAX_REGEX_CHARS} characters)."

    if mode == "filter":
        try:
            AppFilterEngine().compile(text)
        except Exception as exc:
            return f"The filter is not valid: {exc}"

        return None

    if mode == "regex":
        try:
            re.compile(text)
        except Exception as exc:
            return f"The regular expression is not valid: {exc}"

        return None

    if mode not in ("text", "wildcard"):
        return "Choose text, wildcard, regex or filter."

    return None


@lru_cache(maxsize=256)
def _compiled_regex(pattern, case_sensitive):
    """Compiled Studio regex (long patterns never reach here)."""
    return re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)


def _folded_with_map(text):
    """``(folded, starts, ends)``: casefold text plus original indices.

    ``casefold`` can turn one character into several (``ß`` -> ``ss``), which
    breaks direct index arithmetic.  Each folded character records the
    original character it came from, so a match can be mapped back exactly.
    """
    pieces = []
    starts = []
    ends = []

    for index, char in enumerate(text):
        piece = char.casefold()

        if not piece:
            piece = char

        pieces.append(piece)
        starts.extend([index] * len(piece))
        ends.extend([index + 1] * len(piece))

    return "".join(pieces), starts, ends


def _folded_find_spans(text, needle, max_spans):
    """Case-insensitive find that survives expanding casefold characters."""
    folded, starts, ends = _folded_with_map(text)
    wanted = needle.casefold()

    if not wanted or not folded:
        return []

    def boundary(at):
        return (
            at == 0
            or at == len(starts)
            or starts[at] != starts[at - 1]
        )

    found = []
    position = 0

    while len(found) < max_spans:
        at = folded.find(wanted, position)

        if at < 0:
            break

        end = at + len(wanted)

        if boundary(at) and boundary(end):
            found.append((starts[at], ends[end - 1]))
            position = end
        else:
            position = at + 1

    return found


def _text_find_spans(text, needle, case_sensitive, max_spans):
    """Linear ``str.find`` loop with case folding.

    ``str.casefold`` can change a string's length (``ß`` -> ``ss``).  When it
    does, the folded indices no longer map to the original text, so that rare
    case uses a folded copy with an index map (still left to right, no regex).
    """
    if not needle:
        return []

    haystack, wanted = text, needle

    if not case_sensitive:
        folded_text = text.casefold()
        folded_needle = needle.casefold()

        if len(folded_text) == len(text) and len(folded_needle) == len(needle):
            haystack, wanted = folded_text, folded_needle
        else:
            return _folded_find_spans(text, needle, max_spans)

    found = []
    position = 0

    while len(found) < max_spans:
        start = haystack.find(wanted, position)

        if start < 0:
            break

        end = start + len(wanted)
        found.append((start, end))
        position = end if end > start else start + 1

    return found


def _filter_find_spans(text, pattern, case_sensitive, max_spans, engine=None):
    """Spans of every text condition of a filter expression, in line order."""
    engine = engine or AppFilterEngine()

    try:
        ast = engine.parse(pattern)
    except Exception:
        return []

    found = []

    for condition in conditions(ast):
        value = condition[3]

        if not value or condition[2] in ("<", "<=", ">", ">="):
            continue

        value = str(value)

        if "*" in value:
            pieces = wildcard_spans(text, value, case_sensitive)
        else:
            compiled = regex(value, case_sensitive)

            if not compiled:
                continue

            pieces = [
                (match.start(), match.end())
                for match in compiled.finditer(text)
                if match.start() != match.end()
            ]

        found.extend(pieces)

        if len(found) >= max_spans:
            break

    # two conditions can name the same word; show it once
    return sorted(set(found))[:max_spans]


def find_spans(
    text,
    pattern,
    mode="text",
    case_sensitive=False,
    max_spans=MAX_SPANS_PER_ROW,
):
    """Character spans where ``pattern`` matches ``text`` (``(start, end)``).

    ``mode`` is text, wildcard, regex or filter.  The result is capped at
    ``max_spans`` and never contains an empty span.  Soft-regex errors simply
    find nothing here; ``validate_rule_pattern`` gives the user the reason.
    """
    text = "" if text is None else str(text)
    pattern = "" if pattern is None else str(pattern)

    try:
        max_spans = max(0, int(max_spans))
    except (TypeError, ValueError, OverflowError):
        max_spans = MAX_SPANS_PER_ROW

    if not text or not pattern or max_spans <= 0:
        return []

    if mode == "text":
        return _text_find_spans(text, pattern, bool(case_sensitive), max_spans)

    if mode == "wildcard":
        return wildcard_spans(text, pattern, bool(case_sensitive))[:max_spans]

    if mode == "regex":
        if len(pattern) > MAX_REGEX_CHARS:
            return []

        try:
            compiled = _compiled_regex(pattern, bool(case_sensitive))
        except Exception:
            return []

        found = []

        for match in compiled.finditer(text):
            if match.start() != match.end():
                found.append((match.start(), match.end()))

            if len(found) >= max_spans:
                break

        return found

    if mode == "filter":
        return _filter_find_spans(
            text, pattern, bool(case_sensitive), max_spans
        )

    return []


def _clean_find_spec(find_spec):
    """A defensive copy of the inline Find state, or None."""
    if not isinstance(find_spec, dict):
        return None

    pattern = find_spec.get("pattern")

    if not isinstance(pattern, str) or not pattern:
        return None

    mode = find_spec.get("mode", "text")

    if mode not in ("text", "regex"):
        mode = "text"

    return {
        "pattern": pattern,
        "mode": mode,
        "case_sensitive": bool(find_spec.get("case_sensitive")),
    }


def _rule_find_spans(rule, text, filter_engine):
    if rule.mode == "filter":
        return _filter_find_spans(
            text,
            rule.pattern,
            rule.case_sensitive,
            MAX_SPANS_PER_ROW,
            filter_engine,
        )

    return find_spans(
        text,
        rule.pattern,
        rule.mode,
        rule.case_sensitive,
        MAX_SPANS_PER_ROW,
    )


def resolve_row_highlights(
    row,
    display_message,
    rules,
    find_spec=None,
    filter_engine=None,
):
    """``(row_bg, spans)`` for one grid row, ready for the XSS-safe renderer.

    ``row`` is accepted for symmetry with the grid rows (it is not mutated).
    ``display_message`` is the capped text the browser will show, so every
    span index is valid for that exact string.  ``spans`` are
    ``[start, end, bg, fg, is_find]``, strictly sorted and non-overlapping.

    Priority: the inline Find match first, then the rules in list order.  An
    overlapping lower-priority span is clipped to the parts that stay free.
    A disabled rule and a missing/empty Find spec cost nothing: with no
    active rule at all the function returns ``(None, [])`` immediately.
    """
    text = "" if display_message is None else str(display_message)
    active = [
        rule
        for rule in (rules or [])
        if isinstance(rule, AppHighlightRule) and rule.enabled
    ]
    find = _clean_find_spec(find_spec)

    if not active and find is None:
        return None, []

    candidates = []  # (priority, start, end, bg, fg, is_find)
    row_bg = None

    if find is not None:
        for start, end in find_spans(
            text,
            find["pattern"],
            find["mode"],
            find["case_sensitive"],
            MAX_SPANS_PER_ROW,
        ):
            candidates.append(
                (0, start, end, FIND_COLOR, contrast_fg(FIND_COLOR), True)
            )

    for index, rule in enumerate(active):
        if rule.scope == "row":
            if row_bg is None and _rule_find_spans(rule, text, filter_engine):
                row_bg = rule.color

            continue

        for start, end in _rule_find_spans(rule, text, filter_engine):
            candidates.append(
                (index + 1, start, end, rule.color, contrast_fg(rule.color), False)
            )

    candidates.sort(key=lambda item: (item[0], item[1], item[2]))

    accepted = []  # (start, end, bg, fg, is_find)

    for _priority, start, end, bg, fg, is_find in candidates:
        start = max(0, start)
        end = min(len(text), end)

        if end <= start:
            continue

        pieces = [(start, end)]

        for kept_start, kept_end, _bg, _fg, _find in accepted:
            if kept_end <= start or kept_start >= end:
                continue

            remaining = []

            for piece_start, piece_end in pieces:
                if piece_end <= kept_start or piece_start >= kept_end:
                    remaining.append((piece_start, piece_end))
                    continue

                if piece_start < kept_start:
                    remaining.append((piece_start, kept_start))

                if piece_end > kept_end:
                    remaining.append((kept_end, piece_end))

            pieces = remaining

            if not pieces:
                break

        for piece_start, piece_end in pieces:
            accepted.append((piece_start, piece_end, bg, fg, is_find))

            if len(accepted) >= MAX_SPANS_PER_ROW:
                break

        if len(accepted) >= MAX_SPANS_PER_ROW:
            break

    accepted.sort(key=lambda item: item[0])

    return row_bg, [
        [start, end, bg, fg, is_find]
        for start, end, bg, fg, is_find in accepted
    ]
