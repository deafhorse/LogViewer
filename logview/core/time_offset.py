# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Pure wall-clock timestamp shifts for the per-file clock offset (S10).

No time zone, no daylight saving and no system clock: a timestamp is shifted
by a fixed number of milliseconds and written back in the same canonical form
the parsers store (``YYYY-MM-DD HH:MM:SS.mmm``).  The arithmetic is
reversible: applying ``+3500`` and then ``-3500`` gives the original text
back, millisecond for millisecond.  Standard library only.
"""

import re
from datetime import datetime, timedelta

MAX_OFFSET_MS = 365 * 24 * 60 * 60 * 1000
"""Largest offset the app accepts: one year of milliseconds."""

_CANONICAL = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})(?:\.(\d{3}))?$"
)
_DURATION_TERM = re.compile(r"(\d+(?:\.\d+)?)\s*(ms|s|m|h|d)", re.IGNORECASE)
_CLOCK = re.compile(r"^([+-]?)(\d{1,6}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?$")

_UNIT_MS = {
    "ms": 1,
    "s": 1000,
    "m": 60 * 1000,
    "h": 60 * 60 * 1000,
    "d": 24 * 60 * 60 * 1000,
}

_HELP = (
    "Enter an offset such as +3.5s, -500ms, +2m, +1h 30m, +01:00:00 "
    "or 0."
)
_TOO_BIG = (
    f"That offset is larger than {MAX_OFFSET_MS // (24 * 60 * 60 * 1000)} "
    "days; choose a smaller one."
)


def _parse_canonical(ts):
    """``datetime`` of a canonical timestamp (with or without milliseconds),
    or None when the text is not exactly that shape."""
    if not isinstance(ts, str):
        return None

    match = _CANONICAL.match(ts)

    if match is None:
        return None

    year, month, day, hour, minute, second, milli = match.groups()

    try:
        return datetime(
            int(year),
            int(month),
            int(day),
            int(hour),
            int(minute),
            int(second),
            int(milli or 0) * 1000,
        )
    except ValueError:
        return None


def _canonical_text(stamp):
    """``YYYY-MM-DD HH:MM:SS.mmm`` exactly (always 23 characters)."""
    return stamp.strftime("%Y-%m-%d %H:%M:%S.") + f"{stamp.microsecond // 1000:03d}"


def shift_canonical_timestamp(ts, offset_ms):
    """Shift one canonical timestamp by ``offset_ms`` milliseconds.

    A ``None`` / empty / non-canonical timestamp and an offset of 0 are
    returned unchanged (the same object for text).  A canonical timestamp
    without milliseconds is accepted and comes back in the 23-character
    canonical form.  The shift is pure wall-clock arithmetic; there is no
    time zone involved.
    """
    if not isinstance(ts, str) or not ts:
        return ts

    try:
        offset_ms = int(offset_ms or 0)
    except (TypeError, ValueError, OverflowError):
        return ts

    if offset_ms == 0:
        return ts

    stamp = _parse_canonical(ts)

    if stamp is None:
        return ts

    try:
        shifted = stamp + timedelta(milliseconds=offset_ms)
    except (OverflowError, ValueError):
        return ts

    return _canonical_text(shifted)


def _parse_duration_terms(rest):
    """Milliseconds of ``1h 30m`` / ``3.5s`` / ``500ms`` (no sign here)."""
    total = 0.0
    found = False
    position = 0
    length = len(rest)

    while position < length:
        if rest[position].isspace():
            position += 1
            continue

        term = _DURATION_TERM.match(rest, position)

        if term is None:
            raise ValueError(_HELP)

        total += float(term.group(1)) * _UNIT_MS[term.group(2).lower()]
        found = True
        position = term.end()

    if not found:
        raise ValueError(_HELP)

    return int(round(total))


def parse_offset_text(text):
    """Milliseconds for a human offset such as ``+3.5s`` or ``-01:30:00``.

    Accepted: an optional overall sign; unit terms ``ms``, ``s``, ``m``,
    ``h`` and ``d`` in any order (``+1h 30m``, ``1h30m``); a clock form
    ``[+-]HH:MM:SS[.mmm]``; and ``0``.  Raises ``ValueError`` with a plain
    message for anything else and for offsets beyond one year.
    """
    if not isinstance(text, str):
        raise ValueError(_HELP)

    value = text.strip()

    if not value:
        raise ValueError(_HELP)

    if value in ("0", "+0", "-0"):
        return 0

    clock = _CLOCK.match(value)

    if clock is not None:
        sign, hours, minutes, seconds, fraction = clock.groups()
        minutes = int(minutes)
        seconds = int(seconds)

        if minutes > 59 or seconds > 59:
            raise ValueError(_HELP)

        millis = (
            int(hours) * 3_600_000 + minutes * 60_000 + seconds * 1000
        )

        if fraction:
            millis += int(round(float("0." + fraction) * 1000))

        if sign == "-":
            millis = -millis

        if abs(millis) > MAX_OFFSET_MS:
            raise ValueError(_TOO_BIG)

        return millis

    sign = 1
    rest = value

    if rest[0] in "+-":
        sign = -1 if rest[0] == "-" else 1
        rest = rest[1:]

    try:
        millis = _parse_duration_terms(rest)
    except ValueError:
        raise ValueError(_HELP) from None

    millis *= sign

    if abs(millis) > MAX_OFFSET_MS:
        raise ValueError(_TOO_BIG)

    return millis


def _trim_seconds(seconds):
    """``3.2`` / ``45`` / ``90.5``: seconds without trailing zeros."""
    text = f"{seconds:.3f}".rstrip("0").rstrip(".")

    return text or "0"


def format_offset_short(offset_ms):
    """Compact badge text for an offset; ``""`` when there is none.

    ``+3.2s``, ``-500ms``, ``+2m``, ``+1h`` and ``-01:30:00`` are examples
    of the shapes used.
    """
    try:
        value = int(offset_ms or 0)
    except (TypeError, ValueError, OverflowError):
        return ""

    if value == 0:
        return ""

    sign = "+" if value > 0 else "-"
    size = abs(value)

    if size < 1000:
        return f"{sign}{size}ms"

    if size < 60_000:
        return f"{sign}{_trim_seconds(size / 1000)}s"

    if size < 3_600_000:
        if size % 60_000 == 0:
            return f"{sign}{size // 60_000}m"

        return f"{sign}{_trim_seconds(size / 1000)}s"

    if size % 3_600_000 == 0:
        return f"{sign}{size // 3_600_000}h"

    hours, rest = divmod(size, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, millis = divmod(rest, 1000)
    text = f"{sign}{hours:02d}:{minutes:02d}:{seconds:02d}"

    if millis:
        text += f".{millis:03d}"

    return text


def offset_between(source_ts, target_ts):
    """Milliseconds to add to ``source_ts`` so it reads as ``target_ts``.

    Both must be canonical timestamps (``YYYY-MM-DD HH:MM:SS.mmm`` or
    without milliseconds), else ``ValueError`` with a plain message.
    """
    source = _parse_canonical(source_ts)
    target = _parse_canonical(target_ts)

    if source is None or target is None:
        raise ValueError(
            "Both timestamps must look like 2026-12-02 10:00:00.000 "
            "(or without milliseconds)."
        )

    delta = target - source

    return (
        (delta.days * 86_400 + delta.seconds) * 1000
        + delta.microseconds // 1000
    )
