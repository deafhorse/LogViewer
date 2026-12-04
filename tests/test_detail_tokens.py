# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Smart entities and JSON/XML payload parsing for the detail inspector.

All values are invented; IP addresses use the RFC 5737 documentation ranges.
"""

import json

from logview.ui.tokens import (
    MAX_ENTITIES,
    extract_entities,
    flat_json_fields,
    try_pretty_payload,
)


def kinds(entities):
    return [entity["kind"] for entity in entities]


def values(entities, kind):
    return [entity["value"] for entity in entities if entity["kind"] == kind]


# ---- entities ---------------------------------------------------------------


def test_asterisk_sip_dump_yields_call_id_ip_port_status_and_uuid():
    message = (
        "Call-ID: C-0000000a1b2c3d4e\r\n"
        "From: <sip:100@192.0.2.10:5060>;tag=abc\r\n"
        "To: <sip:200@[2001:db8::1]:5060>\r\n"
        "Status: SIP/2.0 486 Busy Here\r\n"
        "Contact: https://example.test/a?b=1)\r\n"
        "Trace: 123e4567-e89b-12d3-a456-426614174000\r\n"
    )
    entities = extract_entities(message)

    assert "sip_call_id" in kinds(entities)
    assert values(entities, "sip_call_id") == ["C-0000000a1b2c3d4e"]
    assert "ipv4_port" in kinds(entities)
    assert values(entities, "ipv4_port") == ["192.0.2.10:5060"]
    assert "ipv6" in kinds(entities)
    assert values(entities, "ipv6") == ["2001:db8::1"]
    assert "status" in kinds(entities)
    assert values(entities, "status") == ["SIP/2.0 486"]
    assert "url" in kinds(entities)
    assert values(entities, "url") == ["https://example.test/a?b=1"]
    assert "uuid" in kinds(entities)
    assert values(entities, "uuid") == [
        "123e4567-e89b-12d3-a456-426614174000"
    ]


def test_syslog_and_json_lines_are_understood():
    syslog = (
        "Oct 12 host sshd[123]: Failed password for 198.51.100.23 "
        "port 22 from 203.0.113.5"
    )
    assert values(extract_entities(syslog), "ipv4") == [
        "198.51.100.23",
        "203.0.113.5",
    ]

    json_line = (
        '{"url": "https://example.test/x", "status": 500, '
        '"call-id": "abc-123", "n": 7}'
    )
    found = extract_entities(json_line)
    assert values(found, "url") == ["https://example.test/x"]
    assert values(found, "status") == ['"status": 500']
    assert values(found, "sip_call_id") == ["abc-123"]


def test_status_and_port_variants():
    found = extract_entities(
        "HTTP/1.1 503 status=500 from 192.0.2.10:5060 "
        "and 198.51.100.7:99999"
    )

    assert "HTTP/1.1 503" in values(found, "status")
    assert "status=500" in values(found, "status")
    assert "192.0.2.10:5060" in values(found, "ipv4_port")
    # the address is also offered on its own; a port outside 1..65535 adds no
    # ipv4_port chip, and the address itself is deduplicated
    assert values(found, "ipv4") == ["192.0.2.10", "198.51.100.7"]


def test_entities_are_deduplicated_and_capped_in_appearance_order():
    repeated = extract_entities(
        "first 192.0.2.10 then 192.0.2.10 and 198.51.100.7"
    )
    assert values(repeated, "ipv4") == ["192.0.2.10", "198.51.100.7"]

    sentence = extract_entities("from 192.0.2.10, then 198.51.100.7.")
    assert values(sentence, "ipv4") == ["192.0.2.10", "198.51.100.7"]

    many = " ".join(f"192.0.2.{i}" for i in range(1, 40))
    found = extract_entities(many)
    assert len(found) == MAX_ENTITIES
    assert values(found, "ipv4")[0] == "192.0.2.1"
    assert values(found, "ipv4")[-1] == f"192.0.2.{MAX_ENTITIES}"


def test_non_addresses_are_not_entities():
    assert extract_entities("std::vector foo::bar at 10:00:00") == []
    assert extract_entities("mac aa:bb:cc:dd:ee:ff") == []
    assert extract_entities("") == []
    assert extract_entities(None) == []


# ---- JSON and XML payloads --------------------------------------------------


def test_valid_extra_json_is_parsed_and_pretty_printed():
    obj, pretty = try_pretty_payload("ignored", '{"a": 1, "b": [2]}')

    assert obj == {"a": 1, "b": [2]}
    assert json.loads(pretty) == obj
    assert "\n" in pretty


def test_inline_json_in_the_message_is_used_when_extra_is_absent():
    obj, pretty = try_pretty_payload(
        'request done payload {"code": 7, "user": "alice"} after that', None
    )

    assert obj == {"code": 7, "user": "alice"}
    assert json.loads(pretty) == obj

    whole, _pretty = try_pretty_payload("[1, 2, 3]", None)
    assert whole == [1, 2, 3]


def test_malformed_json_does_not_crash():
    assert try_pretty_payload("not a payload", None) == (None, None)
    assert try_pretty_payload("bad {json", None) == (None, None)
    assert try_pretty_payload("x", "{bad json") == (None, None)
    assert try_pretty_payload(None, None) == (None, None)


def test_xml_payload_is_pretty_printed_even_with_leading_text():
    _obj, pretty = try_pretty_payload(
        "response follows <root><a>1</a><b>2</b></root>", None
    )

    assert pretty is not None
    assert "<root>" in pretty and "<a>1</a>" in pretty
    assert "\n" in pretty


def test_malformed_xml_and_doctype_payloads_are_refused():
    assert try_pretty_payload("<root><a>1</root>", None) == (None, None)
    assert try_pretty_payload(
        '<!DOCTYPE x [<!ENTITY y "boom">]><root>&y;</root>', None
    ) == (None, None)


def test_extra_json_wins_over_inline_json():
    obj, _pretty = try_pretty_payload(
        'inline {"a": 1}', '{"b": 2}'
    )

    assert obj == {"b": 2}


# ---- flat fields -----------------------------------------------------------


def test_flat_json_fields_keeps_only_top_level_scalars():
    fields = flat_json_fields(
        {
            "user": "alice",
            "count": 7,
            "enabled": True,
            "missing": None,
            "nested": {"x": 1},
            "items": [1, 2],
        }
    )

    assert fields == [
        ("user", "alice"),
        ("count", "7"),
        ("enabled", "true"),
        ("missing", "null"),
    ]


def test_flat_json_fields_limit_and_non_objects():
    assert flat_json_fields({"a": 1, "b": 2, "c": 3}, limit=2) == [
        ("a", "1"),
        ("b", "2"),
    ]
    assert flat_json_fields({"a": 1}, limit=0) == []
    assert flat_json_fields(["a"]) == []
    assert flat_json_fields(None) == []
