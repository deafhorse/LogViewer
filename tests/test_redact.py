# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Safe-Share redaction and its export integration.

All addresses are the RFC 5737 documentation ranges; names and secrets are
invented.  Nothing here needs NiceGUI.
"""

import csv
import json

import pytest

from logview.core.redact import (
    MAX_CUSTOM_PATTERN_LENGTH,
    MAX_CUSTOM_PATTERNS,
    SECRET_TOKEN,
    RedactionProfile,
    Redactor,
)
from logview.services.export import export, export_csv, export_json
from logview.services.session import LogSession


@pytest.fixture
def session(tmp_path):
    app = tmp_path / "app"
    session = LogSession.for_app(app)
    session.db.insert(
        [
            (
                "2026-12-02 10:00:00.000",
                "INFO",
                "/logs/a.log",
                "=CMD(192.0.2.10) password=hunter2",
                1,
                '{"host": "198.51.100.7", "password": "topsecret", '
                '"nested": {"ip": "203.0.113.9"}}',
            ),
            (
                "2026-12-02 10:00:01.000",
                "INFO",
                "/logs/a.log",
                "contact alice@example.test from 203.0.113.5",
                2,
                None,
            ),
        ]
    )
    yield session
    session.close()


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


# ---- stable pseudonyms ------------------------------------------------------


def test_same_value_gets_the_same_pseudonym_within_one_redactor():
    redactor = Redactor(salt="stable")
    text = (
        "a 192.0.2.10 b 192.0.2.10 c 198.51.100.7 "
        "v6 2001:db8::1 v6 2001:db8::1 "
        "mail alice@example.test mail alice@example.test "
        "mac aa:bb:cc:dd:ee:ff mac aa:bb:cc:dd:ee:ff"
    )
    result = redactor.redact_text(text)

    assert result.count("IP_001") == 2
    assert "IP_002" in result and "198.51.100.7" not in result
    assert result.count("IPV6_001") == 2
    assert result.count("MAIL_001") == 2
    assert result.count("MAC_001") == 2
    assert "aa:bb:cc:dd:ee:ff" not in result
    assert "alice@example.test" not in result


def test_sip_uri_keeps_user_and_host_aliases_stable():
    redactor = Redactor(salt="stable")
    first = redactor.redact_text("sip:alice@host.example:5060")
    second = redactor.redact_text("sips:alice@host.example")

    assert first == "sip:USER_001@HOST_001:5060"
    assert second == "sips:USER_001@HOST_001"


def test_keep_private_ips_leaves_rfc1918_and_loopback_alone():
    redactor = Redactor(RedactionProfile(keep_private_ips=True))
    result = redactor.redact_text("10.0.0.1 172.16.5.4 192.168.1.9 127.0.0.1 192.0.2.10")

    assert "10.0.0.1" in result
    assert "172.16.5.4" in result
    assert "192.168.1.9" in result
    assert "127.0.0.1" in result
    assert "192.0.2.10" not in result  # documentation range: still redacted
    assert "IP_001" in result


def test_ipv4_is_redacted_before_sentence_punctuation():
    result = Redactor().redact_text("from 192.0.2.10, then 198.51.100.7.")

    assert "192.0.2.10" not in result
    assert "198.51.100.7" not in result
    assert result == "from IP_001, then IP_002."


def test_private_ips_are_redacted_by_default():
    result = Redactor().redact_text("from 10.0.0.1")

    assert "10.0.0.1" not in result
    assert "IP_001" in result


def test_ipv6_is_redacted_and_timestamps_are_not():
    result = Redactor().redact_text(
        "v6=2001:db8::1 loop=::1 at 10:00:00 std::vector"
    )

    assert "2001:db8::1" not in result
    assert "loop=IPV6_" in result
    assert "10:00:00" in result
    assert "std::vector" in result


# ---- secrets ----------------------------------------------------------------


def test_secrets_always_become_the_redacted_token():
    text = (
        "Authorization: Bearer abc.def-ghi "
        "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijkl "
        "password=hunter2 secret=s3cr3t api_key=key-123 token=tok-456"
    )
    result = Redactor().redact_text(text)

    for raw in (
        "abc.def-ghi",
        "eyJhbGciOiJIUzI1NiJ9",
        "hunter2",
        "s3cr3t",
        "key-123",
        "tok-456",
    ):
        assert raw not in result

    assert result.count(SECRET_TOKEN) >= 5


@pytest.mark.parametrize(
    "text",
    [
        "Bearer abc.def-ghi",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijkl",
        "password=hunter2",
        "secret=s3cr3t",
        "api_key=key-123",
        "token=tok-456",
    ],
)
def test_each_secret_form_becomes_exactly_the_token(text):
    assert Redactor().redact_text(text) == SECRET_TOKEN


def test_json_credential_keys_are_scrubbed_as_a_whole():
    value = {
        "user": "alice",
        "password": "anything at all",
        "nested": {"api_key": "abc", "count": 7},
        "ticket": "ACME-1",
    }
    result = Redactor().redact_json_value(value)

    assert result["password"] == SECRET_TOKEN
    assert result["nested"]["api_key"] == SECRET_TOKEN
    assert result["nested"]["count"] == 7
    assert result["ticket"] == "ACME-1"


# ---- salts and the flat-memory fallback ------------------------------------


def test_random_salts_differ_and_a_custom_salt_reproduces():
    random_one = Redactor(max_sequential=0)
    random_two = Redactor(max_sequential=0)
    custom_one = Redactor(salt="reusable-salt", max_sequential=0)
    custom_two = Redactor(salt="reusable-salt", max_sequential=0)
    custom_other = Redactor(salt="another-salt", max_sequential=0)

    assert random_one.salt_mode == "random"
    assert custom_one.salt_mode == "custom"
    # 8 hex characters: the chance of two random salts giving the same suffix
    # is 1 in 4 billion; this is the intended difference.
    assert random_one.redact_text("192.0.2.10") != random_two.redact_text("192.0.2.10")
    assert custom_one.redact_text("192.0.2.10") == custom_two.redact_text("192.0.2.10")
    assert custom_one.redact_text("192.0.2.10") != custom_other.redact_text("192.0.2.10")


def test_hmac_fallback_when_the_sequential_map_is_full():
    redactor = Redactor(salt="fixed", max_sequential=3)
    aliases = [redactor.redact_text(f"192.0.2.{i}") for i in range(1, 4)]

    assert aliases == ["IP_001", "IP_002", "IP_003"]

    first_fallback = redactor.redact_text("192.0.2.200")
    assert first_fallback.startswith("IP_h")
    assert len(first_fallback) == len("IP_h") + 8
    assert redactor.redact_text("192.0.2.200") == first_fallback
    assert redactor.redact_text("192.0.2.201") != first_fallback
    assert len(redactor._aliases["IP"]) == 3  # flat memory: no fourth entry
    assert redactor.redact_text("192.0.2.1") == "IP_001"  # known value stays


def test_salt_mode_hmac_forces_the_flat_memory_fallback():
    redactor = Redactor(salt="fixed", salt_mode="hmac")

    assert redactor.salt_mode == "hmac"
    assert redactor.redact_text("192.0.2.10").startswith("IP_h")


# ---- custom patterns and phones --------------------------------------------


def test_custom_patterns_are_pseudonymised_and_invalid_ones_are_skipped():
    redactor = Redactor(
        RedactionProfile(custom_patterns=(r"ACME-\d+", "[", "x" * 200))
    )
    result = redactor.redact_text("ticket ACME-1 and ACME-2")

    assert "ACME-1" not in result and "ACME-2" not in result
    assert result == "ticket CUSTOM_001 and CUSTOM_002"


def test_custom_pattern_count_and_length_are_capped():
    patterns = tuple(f"T{i}-\\d+" for i in range(MAX_CUSTOM_PATTERNS + 10))
    profile = RedactionProfile(
        custom_patterns=patterns + ("y" * (MAX_CUSTOM_PATTERN_LENGTH + 1),)
    )
    redactor = Redactor(profile)

    assert len(redactor._custom) == MAX_CUSTOM_PATTERNS


def test_phone_is_opt_in_and_avoids_timestamps_and_ports():
    default = Redactor().redact_text(
        "call +49 30 12345678 at 10:00:00 port 5060"
    )
    assert "+49 30 12345678" in default

    enabled = Redactor(RedactionProfile(phone=True)).redact_text(
        "call +49 30 12345678 or (555) 123-4567 at 10:00:00 port 5060"
    )
    assert "+49 30 12345678" not in enabled
    assert "(555) 123-4567" not in enabled
    assert "PHONE_001" in enabled and "PHONE_002" in enabled
    assert "10:00:00" in enabled and "5060" in enabled


# ---- rows and structured payloads ------------------------------------------


def test_redact_row_copies_and_redacts_message_source_file_and_extra():
    row = {
        "id": 1,
        "time": "2026-12-02 10:00:00.000",
        "level": "INFO",
        "file": "a.log",
        "source": "//192.0.2.10/share/a.log",
        "message": "from 192.0.2.11",
        "line": 3,
        "extra": '{"host": "198.51.100.7", "password": "topsecret", "n": 7}',
    }
    result = Redactor(salt="row").redact_row(row)

    assert result is not row
    assert result["id"] == 1 and result["line"] == 3
    assert "192.0.2.11" not in result["message"]
    assert "192.0.2.10" not in result["source"]
    extra = json.loads(result["extra"])
    assert extra["host"].startswith("IP_")
    assert extra["password"] == SECRET_TOKEN
    assert extra["n"] == 7
    assert row["message"] == "from 192.0.2.11"  # the original is untouched


def test_malformed_extra_is_redacted_as_plain_text():
    result = Redactor().redact_row({"message": "x", "extra": "{bad 192.0.2.10"})

    assert "192.0.2.10" not in result["extra"]
    assert "IP_001" in result["extra"]


# ---- streaming exports ------------------------------------------------------


def test_csv_export_redacts_before_the_formula_guard(session, tmp_path):
    dest = tmp_path / "safe.csv"
    redactor = Redactor(salt="csv")
    result = export_csv(session, dest, order="asc", redactor=redactor)

    assert result.rows == 2
    rows = read_csv(dest)
    assert rows[0]["message"].startswith("'=CMD(")
    assert "IP_001" in rows[0]["message"]
    assert SECRET_TOKEN in rows[0]["message"]
    assert "192.0.2.10" not in rows[0]["message"]
    assert "hunter2" not in rows[0]["message"]

    text = dest.read_text(encoding="utf-8")
    for raw in ("192.0.2.10", "198.51.100.7", "203.0.113.9", "203.0.113.5"):
        assert raw not in text
    assert "topsecret" not in text


def test_json_export_redacts_messages_and_parsed_extras(session, tmp_path):
    dest = tmp_path / "safe.json"
    redactor = Redactor(salt="json")
    result = export_json(session, dest, order="asc", redactor=redactor)

    assert result.rows == 2
    entries = read_json(dest)
    raw = dest.read_text(encoding="utf-8")

    for address in ("192.0.2.", "198.51.100.", "203.0.113."):
        assert address not in raw

    assert "hunter2" not in entries[0]["message"]
    assert SECRET_TOKEN in entries[0]["message"]
    extra = entries[0]["extra"]
    assert extra["host"].startswith("IP_")
    assert extra["password"] == SECRET_TOKEN
    assert extra["nested"]["ip"].startswith("IP_")
    assert extra["nested"] != {} and extra["nested"]["ip"] != "203.0.113.9"


def test_export_by_name_accepts_a_redactor(session, tmp_path):
    csv_dest = tmp_path / "named.csv"
    json_dest = tmp_path / "named.json"
    redactor = Redactor(salt="named")

    export(session, csv_dest, "csv", redactor=redactor)
    export(session, json_dest, "json", redactor=redactor)

    assert "192.0.2.10" not in csv_dest.read_text(encoding="utf-8")
    assert "198.51.100.7" not in json_dest.read_text(encoding="utf-8")


def test_export_without_a_redactor_is_unchanged(session, tmp_path):
    dest = tmp_path / "plain.csv"
    export_csv(session, dest, order="asc")
    rows = read_csv(dest)

    assert rows[0]["message"] == "'=CMD(192.0.2.10) password=hunter2"
