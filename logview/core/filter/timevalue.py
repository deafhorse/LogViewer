# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Reading a time the user typed ("10:30", "2026-12-02 10:30:15", ...).

One reader for "Jump to time", the time range fields and the filter language
(``time>="2026-12-02 10:00"``).  Stored times are the text
``YYYY-MM-DD HH:MM:SS.mmm`` and are compared as text.
"""

import re
from datetime import datetime

_JUMP_TIME = re.compile(
    r"^(?:([0-9]{4})-([0-9]{2})-([0-9]{2})(?:[ T]+([0-9]{1,2}):([0-9]{2})(?::([0-9]{2})(?:[.,]([0-9]{1,3}))?)?)?"
    r"|([0-9]{1,2}):([0-9]{2})(?::([0-9]{2})(?:[.,]([0-9]{1,3}))?)?)$",
    re.ASCII,
)

JUMP_TIME_HELP = (
    "Type a time like 10:30, 10:30:15 or 2026-12-02 10:30[:15]. "
    "With only a time, the date of the newest row is used."
)

DATE_START = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)
"""A stored time that starts with a date (the only kind a time filter uses)."""

DATE_GLOB = "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*"
"""The same rule as an SQLite GLOB (fixed text, no user input)."""


def parse_jump_time(text):
    """Read what the user typed for "jump to time".

    Returns ``(date, first, last)``: ``date`` is ``YYYY-MM-DD`` or None (only
    a time was typed); ``first`` / ``last`` are ``HH:MM:SS.mmm`` - the
    start and the end of the typed precision ("10:30" = 10:30:00.000 to
    10:30:59.999).  Raises ``ValueError`` (with a plain message) when the text
    is not a valid time."""
    match = _JUMP_TIME.match(str(text or "").strip())

    if not match:
        raise ValueError("That is not a time I understand. " + JUMP_TIME_HELP)

    g = match.groups()

    if g[0] is not None:
        date = f"{g[0]}-{g[1]}-{g[2]}"
        hh, mm, ss, ms = g[3], g[4], g[5], g[6]
    else:
        date = None
        hh, mm, ss, ms = g[7], g[8], g[9], g[10]

    if hh is None:  # a date alone: the whole day
        hh, mm = "0", "00"
        last_hh, last_mm = "23", "59"
        whole_day = True
    else:
        last_hh, last_mm = hh, mm
        whole_day = False

    try:
        if date:
            datetime.strptime(date, "%Y-%m-%d")

        h, m = int(hh), int(mm)
        s_ = int(ss) if ss is not None else None

        if h > 23 or m > 59 or (s_ is not None and s_ > 59):
            raise ValueError
    except ValueError:
        raise ValueError(
            "That is not a real time or date. " + JUMP_TIME_HELP
        ) from None

    if ss is None:
        first = f"{h:02d}:{m:02d}:00.000"
        last = f"{int(last_hh):02d}:{int(last_mm):02d}:59.999"

        if whole_day:
            last = "23:59:59.999"
    elif ms is None:
        first = f"{h:02d}:{m:02d}:{s_:02d}.000"
        last = f"{h:02d}:{m:02d}:{s_:02d}.999"
    else:
        first = last = f"{h:02d}:{m:02d}:{s_:02d}.{ms.ljust(3, '0')}"

    return date, first, last


def bound_text(text, operator):
    """The canonical time (``YYYY-MM-DD HH:MM:SS.mmm``) a filter compares
    with.  A time typed with less precision covers its span, so the end that
    keeps the span inside is used: ``>=`` and ``<`` take its start,
    ``>`` and ``<=`` its end (``time<=2026-12-02`` includes the whole day).
    A date is required.  Raises ``ValueError`` with a short reason."""
    date, first, last = parse_jump_time(text)

    if date is None:
        raise ValueError("needs a date as well")

    return f"{date} {first if operator in ('>=', '<') else last}"
