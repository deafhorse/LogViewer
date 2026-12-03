# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The click-built filter: chips, time range and right-click choices turned
into filter text (no NiceGUI, so tests can run it).

Everything the user clicks becomes ordinary filter text that is joined with
the typed filter by AND; the text is shown under the filter bar, so people
learn the syntax by seeing it.

Values that come from log text (a level, a file path, a piece of a message)
are never pasted into the filter as they are: ``quote_value`` puts them in
quotes and escapes the quote and the backslash, which are the only two
characters that mean anything inside quotes.  So a message like
``x" OR level=DEBUG`` stays one piece of text and is never read as syntax.

Wildcards: the filter language has no way to write a literal ``*`` or ``?``.
In a clicked value they therefore still act as wildcards (they match
themselves and other text).  "Show only this" can then show a few more rows
than the clicked text, and "Hide this" can hide a few more.  The right-click
dialog says so when the text has one of them.
"""

import re
from datetime import datetime, timedelta

from logview.core import levels
from logview.core.filter import textmatch
from logview.core.filter.timevalue import parse_jump_time

MAX_PICK_CHARS = 200
"""Longest piece of a message that a right-click choice puts in the filter."""

MAX_CHIPS = 30
"""At most this many level chips and this many file chips are drawn."""

QUICK_RANGES = ((15, "Last 15 min"), (60, "Last 1 h"), (24 * 60, "Last 24 h"))
"""Quick time-range buttons: minutes back from the newest row."""

_SPLIT_PATH = re.compile(r"[\\/]+")
_TIME_TEXT = "%Y-%m-%d %H:%M:%S.%f"


def quote_value(text):
    """``text`` as a quoted filter value: ``"..."``.  Inside quotes the
    language reads ``\\"`` as a quote and ``\\\\`` as one backslash; any other
    backslash is literal.  So a backslash is doubled only where it would be
    misread: before another backslash, before a quote, or at the end (before
    the closing quote).  ``C:\\Users\\me\\a.log`` therefore stays readable."""
    text = str(text).replace("\x00", "")
    out = []
    last = len(text) - 1

    for i, char in enumerate(text):
        if char == '"':
            out.append('\\"')
        elif char == "\\":
            needs = i == last or text[i + 1] in ('\\', '"')
            out.append("\\\\" if needs else "\\")
        else:
            out.append(char)

    return '"' + "".join(out) + '"'


def has_wildcard(text):
    """True if the text has ``*`` or ``?`` (they act as wildcards in a filter)."""
    return "*" in str(text) or "?" in str(text)


def level_order(values):
    """Level words, most severe first (then by name)."""
    return sorted(values, key=lambda v: (-levels.rank_of(v), v))


def level_clause(level, negate=False):
    """``level="ERROR"`` / ``level!="ERROR"`` (``level!=""`` for rows without one)."""
    return f"level{'!=' if negate else '='}{quote_value(level)}"


def file_clause(source, negate=False):
    """``file="C:\\logs\\a.log"`` / ``file!=...`` (the whole stored path)."""
    return f"file{'!=' if negate else '='}{quote_value(source)}"


def contains_clause(text, negate=False):
    """``message="*text*"``: the message holds this text (any case);
    with ``negate`` the opposite."""
    clause = f"message={quote_value('*' + str(text) + '*')}"

    return f"NOT {clause}" if negate else clause


def pick_text(message, selection=""):
    """The piece of a message a right-click choice works with: the text the
    user selected if it really is part of this message, else the first line
    of the message.  Cut to ``MAX_PICK_CHARS``.  Empty when there is none."""
    message = "" if message is None else str(message)
    selection = "" if selection is None else str(selection)

    for candidate in _lines(selection):
        if candidate in message:
            return candidate[:MAX_PICK_CHARS]

    for candidate in _lines(message):
        return candidate[:MAX_PICK_CHARS]

    return ""


def _lines(text):
    """The non-empty lines of a text, stripped (first line first)."""
    pieces = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")

    return [p.strip() for p in pieces if p.strip()]


def resolve_bound(text, newest, is_from):
    """Canonical time (``YYYY-MM-DD HH:MM:SS.mmm``) of a typed From / To
    value, or None for an empty text.  A time without a date uses the date of
    ``newest`` (the newest row's time).  A time typed with less precision
    covers its span: From takes its start, To its end.  Raises ``ValueError``
    with a plain message."""
    text = (text or "").strip()

    if not text:
        return None

    date, first, last = parse_jump_time(text)

    if date is None:
        if not newest:
            raise ValueError(
                "There are no rows with a date yet, so a time without a date "
                "cannot be placed. Type the date too, e.g. 2026-12-02 10:30."
            )

        date = str(newest)[:10]

    return f"{date} {first if is_from else last}"


def minutes_back(newest, minutes):
    """Canonical time ``minutes`` before ``newest`` (``YYYY-MM-DD HH:MM:SS.mmm``)."""
    text = str(newest)[:23]

    try:
        moment = datetime.strptime(text, _TIME_TEXT)
    except ValueError:  # a time without milliseconds
        moment = datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S")

    moment -= timedelta(minutes=int(minutes))

    return moment.strftime("%Y-%m-%d %H:%M:%S.") + f"{moment.microsecond // 1000:03d}"


def level_key(level):
    """The group a level belongs to, by the rule of ``level="..."`` in a
    filter: case does not matter and the short names (WARN, ERR, CRIT) are the
    same level as the full ones.  ``error``, ``ERR`` and ``ERROR`` are one
    group, named ``ERROR``."""
    level = level if isinstance(level, str) else ""

    if level.isascii():
        return levels.canonical(levels.ascii_upper(level))

    return level.casefold()


def file_key(source):
    """The group a file belongs to, by the rule of ``file="..."``: two paths
    that differ only in case are one file."""
    return textmatch.fold_needle(source if isinstance(source, str) else "")


def group_levels(rows):
    """``[(key, name, count)]`` from ``[(level, count)]``: one entry per
    ``level_key`` group, most severe first; ``name`` is what the chip shows."""
    groups = {}

    for level, count in rows:
        key = level_key(level)
        entry = groups.setdefault(key, [0, 0, key])
        entry[0] += count

        if not key.isascii() and count > entry[1]:  # a non-ASCII name: the commonest spelling
            entry[1], entry[2] = count, level

    ordered = sorted(groups, key=lambda k: (-levels.rank_of(k), k))

    return [(k, groups[k][2], groups[k][0]) for k in ordered]


def group_files(rows):
    """``[(key, source, count)]`` from ``[(source, count)]``: one entry per
    ``file_key`` group, by name; ``source`` is the commonest spelling."""
    groups = {}

    for source, count in rows:
        key = file_key(source)
        entry = groups.setdefault(key, [0, 0, source])
        entry[0] += count

        if count > entry[1]:
            entry[1], entry[2] = count, source

    ordered = sorted(
        groups, key=lambda k: (_SPLIT_PATH.split(groups[k][2])[-1].casefold(), k)
    )

    return [(k, groups[k][2], groups[k][0]) for k in ordered]


class ChipSet:
    """Which groups of one chip row are on.

    Normally every chip is on and the user switches some off (``hidden``): a
    group that appears later stays visible.  "Show only this" instead lists
    the groups to show (``only``): a positive filter, however many files
    there are.  Keys are ``level_key`` / ``file_key`` values."""

    def __init__(self, hidden=(), only=None):
        self.hidden = set(hidden)
        self.only = None if only is None else set(only)

    def copy(self):
        return ChipSet(self.hidden, self.only)

    def active(self):
        return bool(self.hidden) or self.only is not None

    def is_on(self, key):
        if self.only is not None:
            return key in self.only

        return key not in self.hidden

    def toggle(self, key, all_keys=()):
        if self.only is not None:
            self.only ^= {key}

            if self.only >= set(all_keys) and self.only:  # everything is on again
                self.only = None
                self.hidden = set()
        else:
            self.hidden ^= {key}

    def show_only(self, key):
        self.only = {key}
        self.hidden = set()

    def hide(self, key):
        if self.only is not None:
            self.only.discard(key)
        else:
            self.hidden.add(key)

    def keys(self):
        """Every key this set names (to keep their chips drawn)."""
        return set(self.hidden) | (self.only or set())

    def clauses(self, field, names=None, sort=None):
        """Filter pieces: ``level!="DEBUG"`` for each hidden group, or one
        positive piece for ``only`` (``level="A"``, ``(level="A" OR level="B")``;
        nothing on is ``NOT level="*"``, which no row satisfies)."""
        names = names or {}
        sort = sort or (lambda k: (k.casefold(), k))
        word = lambda key: quote_value(names.get(key, key))  # noqa: E731

        if self.only is not None:
            keys = sorted(self.only, key=sort)

            if not keys:
                return [f'NOT {field}="*"']

            pieces = [f"{field}={word(k)}" for k in keys]

            return pieces if len(pieces) == 1 else ["(" + " OR ".join(pieces) + ")"]

        return [f"{field}!={word(k)}" for k in sorted(self.hidden, key=sort)]


def level_sort(key):
    return (-levels.rank_of(key), key)


def chip_entries(groups, chips, cap=MAX_CHIPS):
    """The chips to draw: the first ``cap`` groups, plus every group that is
    switched off or named by "only" (even past the cap, or gone from the
    data: count 0), so nothing that filters can be left without a chip."""
    shown = list(groups[:cap])
    have = {key for key, _, _ in shown}

    for key, name, count in groups[cap:]:
        if not chips.is_on(key) or key in chips.keys():
            shown.append((key, name, count))
            have.add(key)

    for key in sorted(chips.keys() - have):
        shown.append((key, key, 0))

    return shown


def compose_filter(
    typed="",
    levels=None,
    files=None,
    time_from="",
    time_to="",
    extras=(),
    newest=None,
    file_names=None,
    saved="",
):
    """The whole filter as text: chips, time range, right-click choices and
    the typed filter joined by AND.

    ``levels`` / ``files``: ``ChipSet`` objects (or None); ``file_names``:
    ``{file key: path to write in the filter}``; ``time_from`` / ``time_to``:
    what the user typed (may be empty); ``extras``: ready filter pieces
    (``contains_clause``); ``newest``: time of the newest row, for a time typed
    without a date.  Raises ``ValueError`` (plain message) for an unreadable
    From / To.

    Times are compared as text, so only rows stored as
    ``YYYY-MM-DD HH:MM:SS.mmm`` (what every built-in parser writes) compare
    right; a time stored without milliseconds or with a ``T`` may be placed
    wrongly by a few milliseconds.

    ``saved``: the ready text of the active saved filters (``compose_saved``);
    it comes right after the typed filter, before the chips."""
    parts = []
    typed = (typed or "").strip()

    if saved:
        parts.append(saved)

    if levels is not None:
        parts.extend(levels.clauses("level", sort=level_sort))

    if files is not None:
        parts.extend(files.clauses("file", names=file_names))

    for text, is_from, name in ((time_from, True, "From"), (time_to, False, "To")):
        try:
            bound = resolve_bound(text, newest, is_from)
        except ValueError as exc:
            raise ValueError(f"{name}: {exc}") from None

        if bound:
            parts.append(f"time{'>=' if is_from else '<='}{quote_value(bound)}")

    parts.extend(extras)

    if not parts:
        return typed

    if typed:
        return f"({typed}) " + " ".join(parts)

    return " ".join(parts)


def range_warning(time_from, time_to, newest):
    """A warning text when From lies after To (nothing can match), else None.
    Unreadable times give None (``compose_filter`` reports them)."""
    try:
        low = resolve_bound(time_from, newest, True)
        high = resolve_bound(time_to, newest, False)
    except ValueError:
        return None

    if low and high and low > high:
        return (
            "From is later than To, so no row can match. "
            "Check the two times (a time without a date uses the newest row's date)."
        )

    return None


def has_click_filters(
    levels=None, files=None, time_from="", time_to="", extras=(), saved=""
):
    """True if anything besides the typed filter narrows the rows."""
    return bool(
        saved or
        (levels is not None and levels.active())
        or (files is not None and files.active())
        or (time_from or "").strip()
        or (time_to or "").strip()
        or extras
    )


def active_filter_text(text, context=0):
    """The "Active filter" line: the whole filter, plus a note when entries of
    context around each match are shown too."""
    line = "Active filter: " + text

    if context > 0:
        line += f"  (+ {context} entries of context)"

    return line


def compose_saved(items, mode="all"):
    """The active saved filters as one piece of filter text.

    ``items``: ``[(text, negate)]``; ``mode``: ``"all"`` (AND) or ``"any"``
    (OR).  Every text is put in brackets, so ``a OR b`` inside one saved
    filter cannot bind to its neighbours; a NOT one becomes ``NOT (text)``.
    Several are joined and bracketed again so the whole thing joins the rest
    of the bar (by AND) as one unit.  Empty for no items.  The texts must
    compile on their own (the page checks that when it loads them)."""
    pieces = []

    for text, negate in items:
        text = (text or "").strip()

        if text:
            pieces.append(f"NOT ({text})" if negate else f"({text})")

    if not pieces:
        return ""

    if len(pieces) == 1:
        return pieces[0]

    return "(" + (" OR " if mode == "any" else " AND ").join(pieces) + ")"


def saved_history_label(items, mode="all"):
    """A short name for the saved filters in use, for the history menu:
    ``"Errors"``, ``"NOT Errors"``, ``"Errors + Warn"`` (AND) or
    ``"Errors or Warn"`` (OR).  Empty when no names are given."""
    parts = []

    for name, negate in items:
        name = (name or "").strip()

        if name:
            parts.append(f"NOT {name}" if negate else name)

    if not parts:
        return ""

    if len(parts) == 1:
        return parts[0]

    return (" or " if mode == "any" else " + ").join(parts)


def shorten(text, limit=100):
    """One line of at most ``limit`` characters (for a menu entry or a chip)."""
    text = " ".join(str(text).split())

    return text if len(text) <= limit else text[: limit - 3] + "..."


def show_only(value, all_values):
    """The hidden set that leaves only ``value`` visible."""
    return frozenset(v for v in all_values if v != value)

def file_labels(sources):
    """``{source: label}``: the file name; where two files share a name, the
    shortest tail of their paths that tells them apart."""
    parts = {s: [p for p in _SPLIT_PATH.split(str(s)) if p] or [str(s)] for s in sources}
    labels = {}
    by_name = {}

    for source, pieces in parts.items():
        by_name.setdefault(pieces[-1].casefold(), []).append(source)

    for group in by_name.values():
        if len(group) == 1:
            labels[group[0]] = parts[group[0]][-1]
            continue

        depth = 2

        while True:
            tails = {s: "/".join(parts[s][-depth:]) for s in group}

            if len(set(t.casefold() for t in tails.values())) == len(group) or depth > 12:
                labels.update(tails)
                break

            depth += 1

    return labels


def level_label(level):
    return level if level else "(no level)"


def level_color(level):
    """Quasar colour of a level chip (same families as the grid's level column)."""
    word = str(level).upper()

    for color, words in (
        ("negative", ("FATAL", "CRITICAL", "ERROR", "EMERG", "EMERGENCY", "ALERT", "ERR", "CRIT")),
        ("warning", ("WARNING", "WARN")),
        ("info", ("NOTICE",)),
    ):
        if word in words:
            return color

    return "grey-7"


def chip_text_color(color):
    """Text colour for a filled chip: white on the dark colours, dark on the
    light ones (the yellow warning and the light-blue notice)."""
    return "dark" if color in ("warning", "info") else "white"


def marker_name(text):
    """A test marker part from any text (letters, digits and ``_`` only)."""
    return re.sub(r"[^0-9A-Za-z_]", "_", str(text)) or "none"
