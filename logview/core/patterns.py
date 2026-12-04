# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Log message fingerprints, pattern grouping and "What's New?" comparison.

A *template* is one message with its volatile parts replaced by placeholders
(``<TIME>``, ``<IP>``, ``<NUM>`` ...).  Messages that only differ in a time,
an address, a port or an id then share one template, so the patterns panel can
show "this line happened 1,284 times" instead of 1,284 near-identical rows.

Everything in this module is pure standard library and works on plain data:
no database, no screen.  The streaming :class:`PatternAggregator` keeps its
memory bounded even when a scan sees a million *different* messages, which is
what makes the panel safe to run over a whole log store.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

DEFAULT_SCAN_LIMIT = 250_000
"""Rows the panel reads by default; "Scan all" passes ``None``."""

MAX_TEMPLATES = 5_000
"""Distinct templates kept in memory; the rest share one overflow bucket."""

MAX_LINE_CHARS = 400
"""Only the first non-empty line, up to this many characters, is fingerprinted."""

MIN_MUTE_LITERAL_LEN = 8
"""A mute rule must keep at least this many literal characters to be safe."""

OTHER_TEMPLATE = "<other rare patterns>"
"""The one bucket that holds every template beyond :data:`MAX_TEMPLATES`."""

MUTE_TOO_GENERIC = (
    "This pattern is too generic to mute safely — refine with the filter box."
)

_MAX_TEMPLATE_CHARS = 240
"""A template longer than this is cut (the panel is a summary, not a copy)."""

MAX_DIFF_ENTRIES = 200
"""At most this many entries per "What's New?" section, best first."""

_PLACEHOLDER_TOKEN = re.compile(r"<(?:TIME|UUID|IP|PORT|IPV6|ID|STR|NUM)>")
"""The placeholders :func:`fingerprint` writes and :func:`template_to_wildcard` reads."""

# ONE alternation for the whole scan: the C regex engine walks the line once.
# Order matters: a UUID must win over its hex pieces, an IPv4:port over the
# bare IPv4, and so on.  The status branch deliberately keeps "SIP/2.0 486",
# "HTTP/1.1 503" and "status=404" intact - troubleshooters read those codes.
_VOLATILE = re.compile(
    r"""
    (?P<time>
        \b\d{4}-\d{2}-\d{2}
        (?:[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,9})?(?:Z|[+-]\d{2}:?\d{2})?)?
        \b
      | \b[A-Z][a-z]{2}\s{1,2}\d{1,2}\s+\d{2}:\d{2}:\d{2}\b
      | \b\d{2}:\d{2}:\d{2}(?:[.,]\d{1,9})?\b
    )
    | (?P<uuid>
        \b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-
        [0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b
    )
    | (?P<ipv4port>\b(?:\d{1,3}\.){3}\d{1,3}:\d{1,5}\b)
    | (?P<ipv4>\b(?:\d{1,3}\.){3}\d{1,3}\b)
    | (?P<ipv6>
        (?<![0-9A-Za-z:])
        (?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}
        (?![0-9A-Za-z:])
    )
    | (?P<status>
        (?:SIP/2\.0|HTTP/\d(?:\.\d)?|status=|code=)\s?\d{3}\b
    )
    | (?P<quoted>"[^"\r\n\s][^"\r\n]{11,}")
    | (?P<hex>\b[0-9a-fA-F]{8,}\b)
    | (?P<number>\d+(?:\.\d+)?)
    """,
    re.VERBOSE,
)

_PLACEHOLDER_BY_GROUP = {
    "time": "<TIME>",
    "uuid": "<UUID>",
    "ipv4port": "<IP>:<PORT>",
    "ipv4": "<IP>",
    "ipv6": "<IPV6>",
    "hex": "<ID>",
    "number": "<NUM>",
}

_WHITESPACE = re.compile(r"\s+")
_REPEATED_STARS = re.compile(r"\*+")


def _first_non_empty_line(message):
    """The first non-empty line of ``message``, capped, or ``""``."""
    text = "" if message is None else str(message)

    for line in text.splitlines():
        line = line.strip()

        if line:
            return line[:MAX_LINE_CHARS]

    return ""


def _replace_volatile(match):
    """Regex replacement: mask one volatile token, keep status codes."""
    group = match.lastgroup

    if group == "status":
        return match.group(0)  # SIP/2.0 486, HTTP/1.1 503, status=404 ...

    if group == "quoted":
        return '"<STR>"'

    return _PLACEHOLDER_BY_GROUP.get(group, match.group(0))


def fingerprint(message):
    """The stable template of a log message.

    Pure and deterministic: the same text always gives the same result.  Only
    the first non-empty line is used, whitespace is collapsed and the result is
    capped to 240 characters.
    """
    line = _first_non_empty_line(message)

    if not line:
        return ""

    masked = _VOLATILE.sub(_replace_volatile, line)
    collapsed = _WHITESPACE.sub(" ", masked).strip()

    return collapsed[:_MAX_TEMPLATE_CHARS]


def _literal_run(template):
    """The longest invariant text between placeholders (whitespace trimmed)."""
    best = ""

    for piece in _PLACEHOLDER_TOKEN.split(template):
        piece = piece.casefold().strip()

        if len(piece) > len(best):
            best = piece

    return best


def _escape_for_filter(pattern):
    """Escape a wildcard so it can stand inside ``message="..."``.

    The filter language reads ``\\"`` as a quote and ``\\\\`` as one
    backslash; doubling both keeps every other character literal.
    """
    return pattern.replace("\\", "\\\\").replace('"', '\\"')


def template_to_wildcard(template):
    """``(wildcard, "")`` for a mute rule, or ``(None, reason)`` when unsafe.

    Placeholders become ``*`` (runs of ``*`` are collapsed) and quotes /
    backslashes are escaped for the filter language.  The quality guard keeps
    a rule such as ``OK`` or ``<NUM>`` from muting almost every row: the
    longest literal part must have at least :data:`MIN_MUTE_LITERAL_LEN`
    characters and at least two letters or digits.
    """
    template = "" if template is None else str(template)
    literal = _literal_run(template)

    if (
        len(literal) < MIN_MUTE_LITERAL_LEN
        or sum(1 for char in literal if char.isalnum()) < 2
    ):
        return None, MUTE_TOO_GENERIC

    wildcard = _REPEATED_STARS.sub("*", _PLACEHOLDER_TOKEN.sub("*", template))
    wildcard = _escape_for_filter(wildcard.strip())

    if not wildcard:
        return None, MUTE_TOO_GENERIC

    return wildcard, ""


def filter_clause_for(wildcard_pattern, negate=False):
    """A filter clause that shows only (or hides) rows matching the wildcard.

    The wildcard must already be escaped by :func:`template_to_wildcard`; the
    returned text parses with ``AppFilterEngine`` (``message="..."`` or
    ``message!="..."``).
    """
    operator = "!=" if negate else "="

    return f'message{operator}"{wildcard_pattern}"'


@dataclass
class PatternGroup:
    """One repeated template and the numbers the panel shows for it."""

    template: str
    count: int = 0
    pct: float = 0.0
    levels: dict[str, int] = field(default_factory=dict)
    first_seen: str | None = None
    last_seen: str | None = None
    sample_id: int | None = None
    sample_message: str = ""
    can_mute: bool = False
    mute_reason: str = ""
    wildcard: str | None = None


def _level_of(value):
    """The level as the panel groups it (empty / missing -> INFO)."""
    text = "" if value is None else str(value).strip()

    return text.upper() if text else "INFO"


def _timestamp_of(value):
    """A timestamp usable for min / max comparison, or None."""
    if value is None:
        return None

    text = str(value)

    return text or None


class PatternAggregator:
    """Bounded-memory streaming accumulator of templates.

    ``add`` is called once per row while the service streams the database.
    After :data:`MAX_TEMPLATES` distinct templates, every new message goes
    into one :data:`OTHER_TEMPLATE` bucket (which can never be muted), so
    memory stays flat even for a log where every line is unique.
    """

    def __init__(self, max_templates=MAX_TEMPLATES):
        try:
            limit = int(max_templates)
        except (TypeError, ValueError, OverflowError):
            limit = MAX_TEMPLATES

        self.max_templates = max(1, limit)
        self._groups = {}
        self._total = 0
        self._overflow = None
        self.overflow_count = 0  # rows folded into the overflow bucket

    # ---- accepting rows ----------------------------------------------------

    def add(self, row_id, timestamp, level, message):
        """Count one row under its fingerprint."""
        self._total += 1
        template = fingerprint(message)
        group = self._groups.get(template)

        if group is None:
            if len(self._groups) < self.max_templates:
                wildcard, reason = template_to_wildcard(template)
                group = PatternGroup(
                    template=template,
                    can_mute=wildcard is not None,
                    mute_reason=reason,
                    wildcard=wildcard,
                )
                self._groups[template] = group
            else:
                group = self._overflow

                if group is None:
                    group = PatternGroup(
                        template=OTHER_TEMPLATE,
                        can_mute=False,
                        mute_reason=(
                            "Too many different patterns to build a safe mute "
                            "rule; narrow the rows with the filter first."
                        ),
                    )
                    self._overflow = group

                self.overflow_count += 1

        self._update(group, row_id, timestamp, level, message)

    def _update(self, group, row_id, timestamp, level, message):
        group.count += 1
        level = _level_of(level)
        group.levels[level] = group.levels.get(level, 0) + 1

        stamp = _timestamp_of(timestamp)

        if stamp:
            if group.first_seen is None or stamp < group.first_seen:
                group.first_seen = stamp

            if group.last_seen is None or stamp > group.last_seen:
                group.last_seen = stamp

        if group.sample_id is None:
            try:
                group.sample_id = None if row_id is None else int(row_id)
            except (TypeError, ValueError, OverflowError):
                group.sample_id = None

            group.sample_message = _first_non_empty_line(message)

    # ---- reading the result ------------------------------------------------

    @property
    def total_rows(self):
        """Every row added (including the overflow bucket)."""
        return self._total

    @property
    def distinct_templates(self):
        """Templates kept individually (the overflow bucket is not counted)."""
        return len(self._groups)

    def groups(self, top_n=200):
        """Groups by descending count, then template.

        ``top_n=None`` returns every retained group (used by the diff engine).
        The overflow bucket is included as a normal group, ranked by its rows.
        """
        groups = list(self._groups.values())

        if self._overflow is not None:
            groups.append(self._overflow)

        total = self._total or 1

        for group in groups:
            group.pct = 100.0 * group.count / total

        groups.sort(key=lambda item: (-item.count, item.template))

        if top_n is not None:
            try:
                groups = groups[: max(0, int(top_n))]
            except (TypeError, ValueError, OverflowError):
                groups = groups[:200]

        return [
            replace(group, levels=dict(group.levels))
            for group in groups
        ]


@dataclass
class PatternDiffEntry:
    """One template in a "What's New?" section."""

    template: str
    status: str  # "new" | "spiking" | "disappeared"
    baseline_count: int
    target_count: int
    ratio: float | None
    sample_id: int | None
    can_mute: bool
    wildcard: str | None


@dataclass
class PatternDiff:
    """The three operationally useful answers of a baseline comparison."""

    new: list[PatternDiffEntry] = field(default_factory=list)
    spiking: list[PatternDiffEntry] = field(default_factory=list)
    disappeared: list[PatternDiffEntry] = field(default_factory=list)


def _diff_entry(template, status, baseline_count, target_count, ratio, group):
    return PatternDiffEntry(
        template=template,
        status=status,
        baseline_count=baseline_count,
        target_count=target_count,
        ratio=ratio,
        sample_id=group.sample_id if group is not None else None,
        can_mute=bool(group.can_mute) if group is not None else False,
        wildcard=group.wildcard if group is not None else None,
    )


def compare_patterns(
    baseline_groups,
    target_groups,
    baseline_total=0,
    target_total=0,
    spike_ratio=3.0,
    min_spike_count=5,
    min_disappeared_count=5,
):
    """Differences between a baseline and a target set of pattern groups.

    ``ratio`` is ``target_count / baseline_count``: a 3x badge means three
    times as many occurrences.  ``baseline_total`` / ``target_total`` are
    accepted so callers can state the window sizes; the comparison itself is
    on the absolute counts that troubleshooting reads.  A template is
    "spiking" when its target count is at least ``min_spike_count`` and its
    ratio reaches ``spike_ratio``.  A template is "disappeared" when it was
    at least ``min_disappeared_count`` rows in the baseline and is absent from
    the target.  The overflow bucket is ignored: it is a memory device, not a
    real message shape.
    """
    baseline = {
        group.template: group
        for group in baseline_groups or []
        if group.template != OTHER_TEMPLATE
    }
    target = {
        group.template: group
        for group in target_groups or []
        if group.template != OTHER_TEMPLATE
    }

    try:
        spike_ratio = float(spike_ratio)
    except (TypeError, ValueError, OverflowError):
        spike_ratio = 3.0

    try:
        min_spike_count = max(0, int(min_spike_count))
    except (TypeError, ValueError, OverflowError):
        min_spike_count = 5

    try:
        min_disappeared_count = max(0, int(min_disappeared_count))
    except (TypeError, ValueError, OverflowError):
        min_disappeared_count = 5

    new = []
    spiking = []

    for template, group in target.items():
        base = baseline.get(template)

        if base is None:
            new.append(
                _diff_entry(
                    template,
                    "new",
                    0,
                    group.count,
                    None,
                    group,
                )
            )
            continue

        ratio = group.count / base.count if base.count else None

        if (
            ratio is not None
            and group.count >= min_spike_count
            and ratio >= spike_ratio
        ):
            spiking.append(
                _diff_entry(
                    template,
                    "spiking",
                    base.count,
                    group.count,
                    ratio,
                    group,
                )
            )

    disappeared = []

    for template, group in baseline.items():
        if template in target or group.count < min_disappeared_count:
            continue

        disappeared.append(
            _diff_entry(
                template,
                "disappeared",
                group.count,
                0,
                None,
                group,
            )
        )

    new.sort(key=lambda entry: (-entry.target_count, entry.template))
    spiking.sort(
        key=lambda entry: (
            -(entry.ratio if entry.ratio is not None else 0.0),
            -entry.target_count,
            entry.template,
        )
    )
    disappeared.sort(
        key=lambda entry: (-entry.baseline_count, entry.template)
    )

    return PatternDiff(
        new=new[:MAX_DIFF_ENTRIES],
        spiking=spiking[:MAX_DIFF_ENTRIES],
        disappeared=disappeared[:MAX_DIFF_ENTRIES],
    )


__all__ = [
    "DEFAULT_SCAN_LIMIT",
    "MAX_TEMPLATES",
    "MAX_LINE_CHARS",
    "MIN_MUTE_LITERAL_LEN",
    "OTHER_TEMPLATE",
    "PatternAggregator",
    "PatternDiff",
    "PatternDiffEntry",
    "PatternGroup",
    "compare_patterns",
    "filter_clause_for",
    "fingerprint",
    "template_to_wildcard",
]
