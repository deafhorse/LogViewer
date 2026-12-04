# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Smart entities and payloads for the detail inspector.

A log line is plain text, but it is full of useful handles: an IP address can
be filtered on, a SIP Call-ID can be copied, a JSON payload can be shown as a
tree.  This module finds those handles without a custom parser and turns a
JSON or XML payload into something readable.  It is plain Python, so the
behaviour is unit-tested without a screen.

Nothing here treats log text as instructions: it is only searched and parsed.
"""

import ipaddress
import json
import re
import xml.etree.ElementTree as ET

MAX_ENTITIES = 24
"""Never offer more than this many entities for one row."""

MAX_FLAT_FIELDS = 24
"""Default cap for the top-level JSON fields shown as chips."""

MAX_ENTITY_LABEL = 64
"""A chip label is shortened to this many characters."""

_IPV4_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_IPV4_RE = re.compile(
    r"(?<![\d.])"
    + _IPV4_OCTET
    + r"(?:\."
    + _IPV4_OCTET
    + r"){3}(?!\d|\.\d)"
)
_IPV4_PORT_RE = re.compile(
    r"(?<![\d.])("
    + _IPV4_OCTET
    + r"(?:\."
    + _IPV4_OCTET
    + r"){3}):(\d{1,5})(?!\d)"
)

_IPV6_CANDIDATE_RE = re.compile(
    r"(?<![0-9A-Fa-f:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}"
    r"(?![0-9A-Fa-f:]|\.\d)"
)
_IPV6_MAPPED_RE = re.compile(
    r"(?i)(?<![0-9a-f:.])(?:::ffff:(?:\d{1,3}\.){3}\d{1,3})(?![0-9a-f:]|\.\d)"
)

_CALL_ID_RE = re.compile(
    r"(?i)\b(?:call[-_ ]?id|callid)\b[\"']?\s*[=:]\s*[\"'<]?"
    r"([^\s,;<>\"']{3,})"
)
_ASTERISK_CALL_ID_RE = re.compile(r"(?i)\b(C-[0-9A-F]{8,})\b")

_UUID_RE = re.compile(
    r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-"
    r"[0-9a-f]{4}-[0-9a-f]{12}\b"
)

_URL_RE = re.compile(r"(?i)\bhttps?://[^\s<>\"'`]+")

_SIP_STATUS_RE = re.compile(r"(?i)\bSIP/2\.0\s+([1-6]\d{2})\b")
_HTTP_STATUS_RE = re.compile(r"(?i)\bHTTP/\d(?:\.\d)?\s+([1-5]\d{2})\b")
_STATUS_VALUE_RE = re.compile(r"(?i)\bstatus\s*[=:]\s*([1-5]\d{2})\b")
_STATUS_JSON_RE = re.compile(r"(?i)\"status\"\s*:\s*([1-5]\d{2})\b")

_URL_TRAILING = ".,;:!?"


def _short(value):
    return value if len(value) <= MAX_ENTITY_LABEL else value[: MAX_ENTITY_LABEL - 3] + "..."


def _valid_ipv6(value):
    try:
        ipaddress.IPv6Address(value)
    except ValueError:
        return False

    groups = [group for group in value.split(":") if group]

    return len(groups) >= 2 or value == "::1"


def _add(found, start, end, kind, value, label):
    if not value:
        return

    found.append(
        {
            "start": start,
            "end": end,
            "kind": kind,
            "value": value,
            "label": label or f"{kind} {_short(value)}",
        }
    )


def _collect(message):
    """All candidate entities with their spans (not yet ordered or capped)."""
    found = []

    for match in _IPV6_MAPPED_RE.finditer(message):
        _add(
            found,
            match.start(),
            match.end(),
            "ipv6",
            match.group(0),
            f"IPv6 {_short(match.group(0))}",
        )

    for match in _IPV6_CANDIDATE_RE.finditer(message):
        value = match.group(0)

        if not re.search(r"[0-9A-Fa-f]", value) or not _valid_ipv6(value):
            continue

        _add(
            found,
            match.start(),
            match.end(),
            "ipv6",
            value,
            f"IPv6 {_short(value)}",
        )

    for match in _IPV4_PORT_RE.finditer(message):
        port = match.group(2)

        try:
            if not 0 < int(port) <= 65535:
                continue
        except ValueError:
            continue

        _add(
            found,
            match.start(),
            match.end(),
            "ipv4_port",
            match.group(0),
            f"IPv4:port {_short(match.group(0))}",
        )

    for match in _IPV4_RE.finditer(message):
        _add(
            found,
            match.start(),
            match.end(),
            "ipv4",
            match.group(0),
            f"IPv4 {_short(match.group(0))}",
        )

    for match in _CALL_ID_RE.finditer(message):
        _add(
            found,
            match.start(1),
            match.end(1),
            "sip_call_id",
            match.group(1),
            f"Call-ID {_short(match.group(1))}",
        )

    for match in _ASTERISK_CALL_ID_RE.finditer(message):
        _add(
            found,
            match.start(1),
            match.end(1),
            "sip_call_id",
            match.group(1),
            f"Call-ID {_short(match.group(1))}",
        )

    for match in _UUID_RE.finditer(message):
        _add(
            found,
            match.start(),
            match.end(),
            "uuid",
            match.group(0),
            f"UUID {_short(match.group(0))}",
        )

    for match in _URL_RE.finditer(message):
        value = match.group(0).rstrip(_URL_TRAILING)

        if value.endswith(")") and "(" not in value:
            value = value[:-1]

        _add(
            found,
            match.start(),
            match.start() + len(value),
            "url",
            value,
            f"URL {_short(value)}",
        )

    for pattern, label in (
        (_SIP_STATUS_RE, "SIP"),
        (_HTTP_STATUS_RE, "HTTP"),
    ):
        for match in pattern.finditer(message):
            _add(
                found,
                match.start(),
                match.end(),
                "status",
                match.group(0),
                f"{label} status {match.group(1)}",
            )

    for match in _STATUS_VALUE_RE.finditer(message):
        _add(
            found,
            match.start(),
            match.end(),
            "status",
            match.group(0),
            f"Status {match.group(1)}",
        )

    for match in _STATUS_JSON_RE.finditer(message):
        _add(
            found,
            match.start(),
            match.end(),
            "status",
            match.group(0),
            f"Status {match.group(1)}",
        )

    return found


def extract_entities(message):
    """Actionable entities in ``message``, in order of appearance.

    Returns ``[{"kind", "value", "label"}]``; the same kind and value appear
    once, and at most :data:`MAX_ENTITIES` entries are returned.
    """
    if not isinstance(message, str) or not message:
        return []

    found = sorted(_collect(message), key=lambda entry: entry["start"])
    result = []
    seen = set()

    for entry in found:
        key = (entry["kind"], entry["value"])

        if key in seen:
            continue

        seen.add(key)
        result.append(
            {"kind": entry["kind"], "value": entry["value"], "label": entry["label"]}
        )

        if len(result) >= MAX_ENTITIES:
            break

    return result


def _json_object(text):
    """The first JSON dict/list found in ``text``, or None."""
    if not isinstance(text, str) or not text.strip():
        return None

    stripped = text.strip()

    try:
        parsed = json.loads(stripped)

        if isinstance(parsed, (dict, list)):
            return parsed
    except (TypeError, ValueError):
        pass

    decoder = json.JSONDecoder()

    for index, char in enumerate(text):
        if char not in "{[":
            continue

        try:
            parsed, _end = decoder.raw_decode(text[index:])
        except ValueError:
            continue

        if isinstance(parsed, (dict, list)):
            return parsed

    return None


def _pretty_xml(text):
    """A pretty-printed XML payload from ``text``, or None.

    A document type declaration is refused outright: it is the usual vehicle
    for entity-expansion tricks and never belongs in a log payload.  Malformed
    XML returns None; nothing here raises for a bad payload.
    """
    if not isinstance(text, str) or not text.strip():
        return None

    start = text.find("<")

    if start < 0:
        return None

    candidate = text[start:].strip()

    if "<!DOCTYPE" in candidate.upper() or "<!ENTITY" in candidate.upper():
        return None

    try:
        root = ET.fromstring(candidate)
    except (ET.ParseError, ValueError, TypeError, RecursionError):
        return None

    try:
        ET.indent(root)
    except AttributeError:
        pass

    try:
        return ET.tostring(root, encoding="unicode")
    except (TypeError, ValueError, RecursionError):
        return None


def try_pretty_payload(message, extra_json):
    """``(parsed_json_obj, pretty_text)`` for a row's payload.

    ``extra_json`` is the record parser's JSON text; when it parses as an
    object or array it wins.  Otherwise an inline JSON object/array in
    ``message`` is used, and an XML payload in the message is pretty-printed.
    A malformed payload never raises; the answer is ``(None, None)``.
    """
    if isinstance(extra_json, (dict, list)):
        parsed = extra_json
    elif isinstance(extra_json, str) and extra_json.strip():
        parsed = _json_object(extra_json)
    else:
        parsed = None

    if isinstance(parsed, (dict, list)):
        try:
            pretty = json.dumps(parsed, ensure_ascii=False, indent=2)
        except (TypeError, ValueError):
            pretty = None

        return parsed, pretty

    inline = _json_object(message)

    if isinstance(inline, (dict, list)):
        try:
            pretty = json.dumps(inline, ensure_ascii=False, indent=2)
        except (TypeError, ValueError):
            pretty = None

        return inline, pretty

    return None, _pretty_xml(message)


def _scalar_text(value):
    if value is None:
        return "null"

    if isinstance(value, bool):
        return "true" if value else "false"

    if isinstance(value, str):
        return value

    return str(value)


def flat_json_fields(obj, limit=MAX_FLAT_FIELDS):
    """Top-level scalar ``(key, value)`` pairs of a parsed JSON object.

    Nested objects and arrays are left to the JSON viewer; only values that
    make sense on a small chip are returned.  ``limit`` caps the list.
    """
    if not isinstance(obj, dict):
        return []

    try:
        limit = max(0, int(limit))
    except (TypeError, ValueError, OverflowError):
        limit = MAX_FLAT_FIELDS

    if limit <= 0:
        return []

    fields = []

    for key, value in obj.items():
        if isinstance(value, (dict, list)):
            continue

        fields.append((str(key), _scalar_text(value)))

        if len(fields) >= limit:
            break

    return fields
