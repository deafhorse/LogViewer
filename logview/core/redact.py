# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Safe-Share redaction: stable pseudonyms for sensitive log values.

Why this module exists, in plain terms
--------------------------------------
A log line can hold IP addresses, e-mail addresses, SIP URIs, MAC addresses
and credentials.  Before such a line leaves the machine ("copy safe", an
export, a support ticket) those values are replaced.  Within one
:class:`Redactor` the same real value always gets the same readable alias, so
a reader can still follow a conversation, while the real value is gone.

Aliases stay readable on purpose: ``192.0.2.10`` becomes ``IP_001``,
``alice@example.test`` becomes ``MAIL_001`` and ``sip:alice@host`` becomes
``sip:USER_001@HOST_001``.  The first ``max_sequential`` distinct values of a
category are numbered this way.  After that the map stops growing (flat memory
for very large exports) and a value gets a deterministic short HMAC suffix
such as ``IP_h3f2a91c0``.  The HMAC uses a per-run random salt by default, so
two runs do not correlate; a reusable salt gives the same suffixes again.

Secrets (``Bearer`` tokens, JWTs, ``password=...`` and friends) are never
pseudonymized: they always become ``<REDACTED_SECRET>``.  They are replaced
first and protected from the later patterns.

This module is part of ``logview.core``: standard library only, no NiceGUI and
no tkinter.
"""

import hashlib
import hmac
import ipaddress
import json
import os
import re
from dataclasses import dataclass

MAX_CUSTOM_PATTERNS = 20
"""At most this many custom regular expressions are compiled."""

MAX_CUSTOM_PATTERN_LENGTH = 128
"""A custom regular expression longer than this is skipped."""

SECRET_TOKEN = "<REDACTED_SECRET>"
"""What every credential is replaced with (never a numbered pseudonym)."""

_CATEGORIES = ("IP", "IPV6", "MAIL", "USER", "HOST", "MAC", "PHONE", "CUSTOM")

_SECRET_KEY_NAMES = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "secret",
        "apikey",
        "accesstoken",
        "authtoken",
        "token",
    }
)
"""JSON keys whose whole value is a credential (normalised: no ``_`` or ``-``)."""

_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
)
"""Addresses that stay untouched when ``keep_private_ips`` is on."""

# A full IPv4 address.  The look-arounds keep it out of longer dotted runs and
# out of numbers such as version strings.
_IPV4_RE = re.compile(
    r"(?<![\d.])(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
    r"(?:\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}(?!\d|\.\d)"
)

# An IPv4-mapped IPv6 address is picked up before the generic IPv6 pattern,
# whose hex-only body would otherwise stop in the middle of it.
_IPV6_MAPPED_RE = re.compile(
    r"(?i)(?<![0-9a-f:.])(?:::ffff:(?:\d{1,3}\.){3}\d{1,3})(?![0-9a-f:]|\.\d)"
)

# A broad IPv6 candidate; every hit is validated with ``ipaddress`` below, so
# a time such as 10:00:00 or a MAC address is not mistaken for IPv6.
_IPV6_RE = re.compile(
    r"(?<![0-9A-Fa-f:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}"
    r"(?![0-9A-Fa-f:]|\.\d)"
)

_EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"
)

_SIP_RE = re.compile(
    r"(?i)\b(sips?):([A-Za-z0-9._%+\-]+)@([A-Za-z0-9.\-]+(?::\d{1,5})?)\b"
)

_MAC_RE = re.compile(
    r"(?i)(?<![0-9a-f])(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}(?![0-9a-f])"
)

_MAC_DOTTED_RE = re.compile(
    r"(?i)(?<![0-9a-f])(?:[0-9a-f]{4}\.){2}[0-9a-f]{4}(?![0-9a-f])"
)

# An international number must start with "+", a North-American one needs the
# 3-3-4 shape and separators.  Colon is deliberately absent, so timestamps and
# host:port pairs are left alone.
_PHONE_INTL_RE = re.compile(
    r"(?<![\w:./-])\+\d{1,3}[\s.\-]?(?:\(\d{1,4}\)[\s.\-]?)?"
    r"\d{2,4}[\s.\-]?\d{3,4}(?:[\s.\-]?\d{2,4})?(?![\w:./-])"
)

_PHONE_NANP_RE = re.compile(
    r"(?<![\w:./-])\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}(?![\w:./-])"
)

_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*")

_JWT_RE = re.compile(
    r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b"
)

_SECRET_KEY = (
    r"(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|"
    r"auth[_-]?token|token)"
)

_SECRET_KV_RE = re.compile(
    r"(?i)\b(" + _SECRET_KEY + r")\b(\s*[=:]\s*)"
    r"(\"[^\"]*\"|'[^']*'|[^\s,;&]+)"
)

_SECRET_JSON_RE = re.compile(
    r"(?i)(\"(?:" + _SECRET_KEY + r")\"\s*:\s*)"
    r"(\"(?:[^\"\\]|\\.)*\"|[^,}\s]+)"
)


@dataclass(frozen=True)
class RedactionProfile:
    """Which kinds of values a :class:`Redactor` replaces.

    The switches are the choices in the export dialog.  ``keep_private_ips``
    leaves RFC 1918 / loopback addresses readable, which is handy for internal
    screenshots.  ``phone`` is off by default because numbers are easy to
    confuse with timestamps and ports.  ``custom_patterns`` are regular
    expressions (at most :data:`MAX_CUSTOM_PATTERNS`, each at most
    :data:`MAX_CUSTOM_PATTERN_LENGTH` characters); an invalid one is skipped.
    """

    ipv4: bool = True
    keep_private_ips: bool = False
    ipv6: bool = True
    email: bool = True
    sip_uri: bool = True
    mac: bool = True
    secrets: bool = True
    phone: bool = False
    custom_patterns: tuple[str, ...] = ()


def _token(index):
    """A placeholder that later patterns cannot reasonably match.

    NUL control characters surround a letters-only word, so a custom pattern
    for digits, an IP address or an e-mail does not touch the placeholder.
    """
    letters = ""
    number = index

    while True:
        letters = chr(ord("A") + number % 26) + letters
        number = number // 26 - 1

        if number < 0:
            break

    return "\x00LVREDACT" + letters + "\x00"


def _is_private_ip(value):
    """True for RFC 1918 / loopback / link-local / unique-local addresses."""
    try:
        address = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False

    return any(
        address.version == network.version and address in network
        for network in _PRIVATE_NETWORKS
    )


def _valid_ipv6(value):
    try:
        ipaddress.IPv6Address(value)
    except ValueError:
        return False

    # A compressed address with a single hextet ("::ba") is also valid, but in
    # a log it is far more likely to be C++/Python scope syntax ("foo::bar").
    # Accept it only for the loopback shorthand "::1"; ordinary addresses in
    # logs (2001:db8::1, fe80::1, ...) carry at least two hextets.
    groups = [group for group in value.split(":") if group]

    return len(groups) >= 2 or value == "::1"


class Redactor:
    """Replace sensitive values with stable, readable pseudonyms.

    ``salt`` is the reusable salt typed by the user, or ``None`` for a fresh
    random 16-byte salt.  The same real value always maps to the same alias
    while one instance lives.  After ``max_sequential`` distinct values of a
    category the map stops growing and new values use a short HMAC suffix.
    """

    def __init__(
        self,
        profile=None,
        salt=None,
        max_sequential=100_000,
        salt_mode=None,
    ):
        self.profile = profile if isinstance(profile, RedactionProfile) else RedactionProfile()

        if salt is None:
            self._salt = os.urandom(16)
            default_mode = "random"
        elif isinstance(salt, bytes):
            self._salt = salt
            default_mode = "custom"
        else:
            self._salt = str(salt).encode("utf-8")
            default_mode = "custom"

        self.salt_mode = "hmac" if salt_mode == "hmac" else default_mode

        try:
            self._max_sequential = max(0, int(max_sequential))
        except (TypeError, ValueError, OverflowError):
            self._max_sequential = 100_000

        if salt_mode == "hmac":
            # Tests and callers that want no numbered aliases at all can ask
            # for the flat-memory fallback directly.
            self._max_sequential = 0

        self._aliases = {category: {} for category in _CATEGORIES}
        self._custom = self._compile_custom(self.profile.custom_patterns)

    # ---- aliases -----------------------------------------------------------

    @staticmethod
    def _compile_custom(patterns):
        """Compile the custom expressions that fit the limits; skip the rest."""
        compiled = []

        if not isinstance(patterns, (tuple, list)):
            return compiled

        for raw in patterns[:MAX_CUSTOM_PATTERNS]:
            if not isinstance(raw, str):
                continue

            text = raw.strip()

            if not text or len(text) > MAX_CUSTOM_PATTERN_LENGTH:
                continue

            try:
                compiled.append(re.compile(text))
            except re.error:
                continue  # a bad expression is skipped, never breaks a run

        return compiled

    def _alias(self, category, value):
        """The alias of one value in one category (stable for this instance)."""
        mapping = self._aliases[category]
        alias = mapping.get(value)

        if alias is not None:
            return alias

        if len(mapping) < self._max_sequential:
            alias = f"{category}_{len(mapping) + 1:03d}"
            mapping[value] = alias
            return alias

        # Flat memory: nothing is stored for the rest of the run.
        digest = hmac.new(
            self._salt, value.encode("utf-8"), hashlib.sha256
        ).hexdigest()[:8]

        return f"{category}_h{digest}"

    # ---- text --------------------------------------------------------------

    def redact_text(self, text):
        """Return ``text`` with the profile's sensitive values replaced."""
        if not isinstance(text, str) or not text:
            return text

        tokens = []

        def protect(replacement):
            if replacement is None:
                return None

            token = _token(len(tokens))
            tokens.append((token, replacement))
            return token

        def replace(pattern, value_of, keep=None):
            nonlocal text

            def callback(match):
                raw = match.group(0)

                if not raw:
                    return raw

                if keep is not None and keep(match):
                    return raw

                return protect(value_of(match)) or raw

            text = pattern.sub(callback, text)

        profile = self.profile

        if profile.secrets:
            replace(_BEARER_RE, lambda _match: SECRET_TOKEN)
            replace(_JWT_RE, lambda _match: SECRET_TOKEN)
            replace(_SECRET_KV_RE, lambda _match: SECRET_TOKEN)
            replace(_SECRET_JSON_RE, lambda _match: SECRET_TOKEN)

        if profile.sip_uri:
            def sip_alias(match):
                user = self._alias("USER", match.group(2))
                host, separator, port = match.group(3).rpartition(":")

                if not separator:
                    host, port = match.group(3), ""

                return (
                    f"{match.group(1)}:{user}@{self._alias('HOST', host)}"
                    + (f":{port}" if separator else "")
                )

            replace(_SIP_RE, sip_alias)

        if profile.email:
            replace(_EMAIL_RE, lambda match: self._alias("MAIL", match.group(0)))

        if profile.ipv6:
            def keep_ipv6(match):
                value = match.group(0)

                if not re.search(r"[0-9A-Fa-f]", value) or not _valid_ipv6(value):
                    return True  # not an address (e.g. a C++ scope "::")

                return profile.keep_private_ips and _is_private_ip(value)

            replace(
                _IPV6_MAPPED_RE,
                lambda match: self._alias("IPV6", match.group(0)),
            )
            replace(
                _IPV6_RE,
                lambda match: self._alias("IPV6", match.group(0)),
                keep=keep_ipv6,
            )

        if profile.ipv4:
            replace(
                _IPV4_RE,
                lambda match: self._alias("IP", match.group(0)),
                keep=(
                    (lambda match: _is_private_ip(match.group(0)))
                    if profile.keep_private_ips
                    else None
                ),
            )

        if profile.mac:
            replace(_MAC_RE, lambda match: self._alias("MAC", match.group(0)))
            replace(
                _MAC_DOTTED_RE,
                lambda match: self._alias("MAC", match.group(0)),
            )

        if profile.phone:
            replace(_PHONE_INTL_RE, lambda match: self._alias("PHONE", match.group(0)))
            replace(_PHONE_NANP_RE, lambda match: self._alias("PHONE", match.group(0)))

        for pattern in self._custom:
            replace(
                pattern,
                lambda match: self._alias("CUSTOM", match.group(0)),
            )

        for token, replacement in tokens:
            text = text.replace(token, replacement)

        return text

    # ---- structured values -------------------------------------------------

    def redact_json_value(self, value):
        """Redact string values inside parsed JSON, keeping keys and scalars.

        A value under a credential-like key (``token``, ``password``,
        ``api_key``, ...) is replaced as a whole, even when the value itself
        does not look like a known secret format.
        """
        if isinstance(value, str):
            return self.redact_text(value)

        if isinstance(value, dict):
            result = {}

            for key, item in value.items():
                if self._is_secret_key(key) and not isinstance(item, (dict, list)):
                    result[key] = SECRET_TOKEN
                else:
                    result[key] = self.redact_json_value(item)

            return result

        if isinstance(value, (list, tuple)):
            return [self.redact_json_value(item) for item in value]

        return value

    @staticmethod
    def _is_secret_key(key):
        if not isinstance(key, str):
            return False

        return (
            key.strip().lower().replace("_", "").replace("-", "")
            in _SECRET_KEY_NAMES
        )

    def redact_row(self, row):
        """Return a redacted copy of a log row.

        ``message``, ``source`` and ``file`` are text.  ``extra`` may be a JSON
        string (a JSON log line's fields) or an already parsed object; its
        string values are redacted recursively.  Every other field keeps its
        value.
        """
        if not isinstance(row, dict):
            return row

        result = dict(row)

        for key in ("message", "source", "file"):
            value = result.get(key)

            if isinstance(value, str):
                result[key] = self.redact_text(value)

        extra = result.get("extra")

        if isinstance(extra, str):
            parsed = None

            if extra.strip():
                try:
                    parsed = json.loads(extra)
                except (TypeError, ValueError):
                    parsed = None

            if isinstance(parsed, (dict, list)):
                result["extra"] = json.dumps(
                    self.redact_json_value(parsed), ensure_ascii=False
                )
            else:
                result["extra"] = self.redact_text(extra)
        elif isinstance(extra, (dict, list)):
            result["extra"] = json.dumps(
                self.redact_json_value(extra), ensure_ascii=False
            )

        return result
