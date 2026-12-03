# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Time stamps: recognise the common log formats, store ONE canonical format.

Canonical stored format: ``YYYY-MM-DD HH:MM:SS.mmm`` (always 23 characters).
Text order is then time order, so ``ORDER BY timestamp`` is correct (B13).

Recognised:
  * ISO:    ``2026-12-02T10:15:03.123Z``, ``2026-12-02 10:15:03,456``,
            ``2026-12-02T10:15:03+01:00`` (also ``+0100``).  A time zone is
            dropped; the wall-clock time stays as written (no UTC conversion).
  * Syslog / Asterisk: ``Dec  2 10:15:03`` (month name in any case, day may
            be space padded, optional fraction).  There is no year in the
            line.  Year rule: take the newest year, searching back from the
            year of "now" over at most 8 earlier years (9 candidates), in which
            the date exists and the moment is not later than "now" + 1 day.
            So a December line read in January gets the previous year, and
            one day of clock skew is tolerated.  The search back is what finds
            Feb 29 (the newest leap year, at most 8 years back, also over
            2100); an impossible date (Feb 30) gives None.
  * A time must not be followed by a digit or a letter (``10:15:0312``,
            ``10:15:03xyz`` are no time stamps).  Zones: ``Z``, ``+hh``,
            ``+hhmm``, ``+hh:mm``.

The reference date is injectable (``now`` argument: a datetime, a callable that
returns one, or None for the current time) so tests are deterministic.  A
time-zone-aware "now" is accepted: its tzinfo is dropped (wall-clock time).
Patterns are anchored by the caller (``match``) and have no nested
quantifiers, so very long lines cannot cause catastrophic backtracking.
"""

import re
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_MONTH_NUMBER = {name.lower(): number for number, name in enumerate(MONTHS, 1)}

# Regex fragments shared with the parsers.  Use each fragment at most once per
# compiled regex (named groups).  Compile with re.I (month names).
ISO_PATTERN = (
    r"(?P<y>\d{4})-(?P<mo>\d\d)-(?P<d>\d\d)[T ]"
    r"(?P<h>\d\d):(?P<mi>\d\d):(?P<s>\d\d)"
    # atomic group: no backtracking into a shorter fraction/zone, so the
    # right edge below cannot be satisfied by a partial match
    r"(?>(?:[.,](?P<f>\d+))?(?:Z|[+-]\d\d(?::?\d\d)?)?)"
    r"(?![0-9A-Za-z])"
)
SYSLOG_PATTERN = (
    r"(?P<mon>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) {1,2}"
    r"(?P<sd>\d{1,2}) "
    r"(?P<sh>\d\d):(?P<smi>\d\d):(?P<ss>\d\d)"
    r"(?>(?:[.,](?P<sf>\d+))?)"
    r"(?![0-9A-Za-z])"
)
TIMESTAMP_PATTERN = f"(?:{ISO_PATTERN}|{SYSLOG_PATTERN})"

_FULL_RE = re.compile(TIMESTAMP_PATTERN + r"\Z", re.I)


def current_time():
    """The default reference date.  Tests may replace this function."""
    return datetime.now()


_local = threading.local()


@contextmanager
def reference_time(moment):
    """For this thread, "now" (when a parser was given no ``now`` of its
    own) is ``moment`` instead of the clock: the loader uses the file's
    modification time, so a year-less syslog date is read with the year the
    file was written in, not the year it is opened in.  ``None`` changes
    nothing."""
    previous = getattr(_local, "now", None)
    _local.now = moment if moment is not None else previous

    try:
        yield
    finally:
        _local.now = previous


def _reference(now):
    if now is None:
        now = getattr(_local, "now", None) or current_time()
    elif callable(now):
        now = now()
    if now.tzinfo is not None:
        now = now.replace(tzinfo=None)
    return now


def _fraction(text):
    return (text or "")[:3].ljust(3, "0")


def _canonical(dt, fraction):
    if dt.year >= 1000:
        # the same text as the strftime below, but several times faster;
        # years before 1000 keep strftime (its padding differs by platform)
        return dt.isoformat(" ", "seconds") + "." + fraction

    return dt.strftime("%Y-%m-%d %H:%M:%S") + "." + fraction


_ISO_GROUPS = ("y", "mo", "d", "h", "mi", "s", "f")

_VALID_12 = frozenset(f"{i:02d}" for i in range(1, 13))
_VALID_28 = frozenset(f"{i:02d}" for i in range(1, 29))
_VALID_24 = frozenset(f"{i:02d}" for i in range(24))
_VALID_60 = frozenset(f"{i:02d}" for i in range(60))
_DAYS_30 = frozenset(("04", "06", "09", "11"))

_FAST = {}
"""Per compiled pattern: tuple of integer group indices for ``_ISO_GROUPS``
when the pattern has all ISO groups, else ``False``.  (``match.re.groupindex``
builds a new mapping on every access, and integer group lookups are faster
than named lookups.)  Patterns that have only some of the groups (a plugin's
own regex) use the general path."""


def _is_valid_ascii_date(year, month, day):
    """True if ``(year, month, day)`` is a valid Gregorian calendar date
    (assumes ``year`` is 4 ASCII digits >= '1000' and ``month`` is in
    ``_VALID_12``)."""
    if day in _VALID_28:
        return True
    if day == "29":
        if month != "02":
            return True
        y = int(year)
        return (y % 4 == 0 and y % 100 != 0) or y % 400 == 0
    if day == "30":
        return month != "02"
    if day == "31":
        return month != "02" and month not in _DAYS_30
    return False


def fast_iso_prefix(line):
    """Fast path for a leading ASCII ISO timestamp at index 0 followed by a
    single space and a non-bracket/non-whitespace character: returns
    ``(canonical, end)`` or ``None`` (caller falls back to the full regex)."""
    n = len(line)
    if (
        n < 21
        or line[4] != "-"
        or line[7] != "-"
        or (line[10] != " " and line[10] != "T")
        or line[13] != ":"
        or line[16] != ":"
    ):
        return None

    c19 = line[19]
    if c19 == "." or c19 == ",":
        if n < 25 or line[23] != " ":
            return None
        c_next = line[24]
        if c_next == " " or c_next == "\t" or c_next == "]":
            return None
        frac = line[20:23]
        if not (frac.isascii() and frac.isdigit()):
            return None
        end = 23
    elif c19 == " ":
        c_next = line[20]
        if c_next == " " or c_next == "\t" or c_next == "]":
            return None
        frac = "000"
        end = 19
    else:
        return None

    year = line[0:4]
    if year < "1000" or not (year.isascii() and year.isdigit()):
        return None

    month = line[5:7]
    if month not in _VALID_12:
        return None

    day = line[8:10]
    if not _is_valid_ascii_date(year, month, day):
        return None

    hour = line[11:13]
    if hour not in _VALID_24:
        return None
    minute = line[14:16]
    if minute not in _VALID_60:
        return None
    second = line[17:19]
    if second not in _VALID_60:
        return None

    if end == 23 and line[10] == " " and c19 == ".":
        return line[:23], 23

    return f"{year}-{month}-{day} {hour}:{minute}:{second}.{frac}", end


def from_match(match, now=None):
    """Canonical string for a regex match that used TIMESTAMP_PATTERN,
    ISO_PATTERN or SYSLOG_PATTERN; None if the date or time does not exist."""
    pattern = match.re
    fast = _FAST.get(pattern)

    if fast is None:
        names = pattern.groupindex
        if all(name in names for name in _ISO_GROUPS):
            fast = _FAST[pattern] = tuple(names[name] for name in _ISO_GROUPS)
        else:
            fast = _FAST[pattern] = False

    if not fast:
        return _from_match_general(match, now)

    year, month, day, hour, minute, second, fraction = match.group(*fast)

    if year is not None:
        if (
            len(year) == 4
            and year >= "1000"
            and year.isascii()
            and year.isdigit()
            and month in _VALID_12
            and hour in _VALID_24
            and minute in _VALID_60
            and second in _VALID_60
            and len(day) == 2
            and day.isascii()
            and day.isdigit()
        ):
            if not _is_valid_ascii_date(year, month, day):
                return None
            if fraction is None:
                frac = "000"
            elif len(fraction) == 3:
                frac = fraction
            else:
                frac = fraction[:3].ljust(3, "0")
            return f"{year}-{month}-{day} {hour}:{minute}:{second}.{frac}"

        try:
            dt = datetime(
                int(year), int(month), int(day),
                int(hour), int(minute), int(second),
            )
            return _canonical(dt, _fraction(fraction))
        except ValueError:
            return None

    return _from_match_general(match, now)


def _from_match_general(match, now):
    groups = match.groupdict()

    try:
        if groups.get("y") is not None:
            dt = datetime(
                int(groups["y"]), int(groups["mo"]), int(groups["d"]),
                int(groups["h"]), int(groups["mi"]), int(groups["s"]),
            )
            return _canonical(dt, _fraction(groups.get("f")))

        if groups.get("mon") is None:
            return None

        # .get: a letter that only matches case-insensitively ("ſep") is no month
        month = _MONTH_NUMBER.get(groups["mon"].lower())

        if month is None:
            return None

        return _syslog_canonical(
            month, int(groups["sd"]),
            int(groups["sh"]), int(groups["smi"]), int(groups["ss"]),
            _fraction(groups.get("sf")), now,
        )
    except ValueError:
        return None


def _syslog_canonical(month, day, hour, minute, second, fraction, now):
    reference = _reference(now)
    limit = reference + timedelta(days=1)

    # Newest year that gives a valid date not after "now + 1 day".  Looking back
    # a few years also finds Feb 29 when the reference year is no leap year.
    for year in range(reference.year, reference.year - 9, -1):
        try:
            dt = datetime(year, month, day, hour, minute, second)
        except ValueError:
            if month == 2 and day == 29:
                continue
            raise
        if dt <= limit:
            return _canonical(dt, fraction)

    return None


def normalize(text, now=None):
    """Canonical form of a standalone time stamp string, or None if ``text``
    is not (completely) a recognised time stamp."""
    if not isinstance(text, str):
        return None

    match = _FULL_RE.match(text.strip())
    if not match:
        return None

    return from_match(match, now)


_EPOCH_UNITS = (1, 1000, 1_000_000, 1_000_000_000)
"""Units per second of a number since 1970: seconds, ms, us, ns."""

_EPOCH_MIN_SECONDS = 946_684_800     # 2000-01-01 00:00:00 UTC
_EPOCH_MAX_SECONDS = 4_133_980_800   # 2101-01-01 00:00:00 UTC


def epoch_to_canonical(value):
    """Canonical local time for a number of seconds / milliseconds /
    microseconds / nanoseconds since 1970 (the unit is told by the size of the
    number), or None.  Only a result in the years 2000-2100 is accepted, so
    ordinary numbers (a counter, a port) are never taken for a time.  Booleans
    and numeric strings are not converted.  The time is shown in the local time
    zone of this PC."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None

    try:
        if isinstance(value, float) and value != value:  # NaN
            return None

        for unit in _EPOCH_UNITS:
            # whole milliseconds since 1970 (integers stay exact)
            millis = int(value * 1000 // unit)
            seconds = millis // 1000

            if _EPOCH_MIN_SECONDS <= seconds < _EPOCH_MAX_SECONDS:
                dt = datetime.fromtimestamp(seconds)

                if 2000 <= dt.year <= 2100:
                    return _canonical(dt, f"{millis % 1000:03d}")

                return None
    except (ValueError, OverflowError, OSError):
        return None

    return None


def normalize_or_keep(value, now=None):
    """Like normalize(), but returns ``value`` unchanged when it is not a
    recognised string (numbers, other formats)."""
    canonical = normalize(value, now)
    return value if canonical is None else canonical
