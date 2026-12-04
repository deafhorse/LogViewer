# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""S5: bookmarks, merged-view Δt, fixed density and promoted JSON columns."""

import asyncio
import csv
import io
import json
import os
from types import SimpleNamespace

import pytest

from logview.core.bookmarks import (
    Bookmark,
    DEFAULT_BOOKMARK_COLOR,
    attach_deltas,
    bookmark_key,
    compute_message_hash,
    export_bookmarks_csv,
    export_bookmarks_markdown,
    format_delta_ms,
    parse_canonical_ms,
)
from logview.services.bookmarks import BookmarkResolver, BookmarkStore, bookmarks_file
from logview.services.session import LogSession
from logview.ui.log_grid import (
    DENSITY_PRESETS,
    LogGrid,
    annotate_rows,
    sanitize_json_columns,
)
from logview.ui.main_page import COLUMNS


def make_bookmark(**changes):
    values = {
        "id": "bm1",
        "source": "C:/logs/a.log",
        "line": 2,
        "timestamp_hint": "2026-12-02 10:00:01.000",
        "message_hash": compute_message_hash("second"),
        "snippet": "second",
        "note": "",
        "color": DEFAULT_BOOKMARK_COLOR,
        "created_at": "2026-12-02T10:00:01",
    }
    values.update(changes)
    return Bookmark(**values)


# ---- pure bookmark model ---------------------------------------------------


def test_bookmark_key_normalizes_source_and_line():
    source = "C:/Logs/A.LOG"

    assert bookmark_key(source, 3) == (os.path.normcase(source), 3)
    assert bookmark_key(source, "7") == (os.path.normcase(source), 7)
    assert bookmark_key(source, None) == (os.path.normcase(source), None)
    assert bookmark_key(source, "x") == (os.path.normcase(source), None)


def test_compute_message_hash_is_short_stable_and_utf8_safe():
    first = compute_message_hash("hello")
    assert first == compute_message_hash("hello")
    assert first != compute_message_hash("hello!")
    assert len(first) == 12 and all(char in "0123456789abcdef" for char in first)
    assert compute_message_hash("Grüße 🚀") == compute_message_hash("Grüße 🚀")


def test_csv_export_guards_every_formula_cell():
    bookmark = make_bookmark(
        source="@C:/logs/evil.log",
        note="+ sum this",
        snippet="=cmd|' /C calc'!A0",
        created_at="-2026-12-02",
    )
    rows = list(csv.reader(io.StringIO(export_bookmarks_csv([bookmark]))))
    header, cells = rows[0], rows[1]

    assert header[0] == "time"
    assert cells[header.index("file")].startswith("'@")
    assert cells[header.index("note")].startswith("'+")
    assert cells[header.index("snippet")].startswith("'=")
    assert cells[header.index("created_at")].startswith("'-")


def test_markdown_export_is_chronological_and_escapes_pipes():
    later = make_bookmark(
        id="later",
        timestamp_hint="2026-12-02 10:00:09.000",
        note="after",
        snippet="last",
        line=9,
    )
    earlier = make_bookmark(
        id="earlier",
        timestamp_hint="2026-12-02 10:00:01.000",
        note="a|b",
        snippet="first",
        line=1,
    )
    text = export_bookmarks_markdown([later, earlier])

    assert text.index("2026-12-02 10:00:01.000") < text.index("2026-12-02 10:00:09.000")
    assert "a\\|b" in text
    assert "| Time | File | Line | Note | Message |" in text
    assert "a.log" in text and "C:/logs" not in text


def test_markdown_export_of_an_empty_list_is_plain():
    assert "No bookmarks yet." in export_bookmarks_markdown([])


# ---- persistence -----------------------------------------------------------


def test_store_round_trip_default_and_named_workspace(tmp_path):
    store = BookmarkStore(tmp_path / "app")
    first = make_bookmark(note="remember me")
    second = make_bookmark(id="bm2", line=4, note="other")

    assert store.save([first, second])[0].note == "remember me"
    loaded = BookmarkStore(tmp_path / "app").load()
    assert [bookmark.id for bookmark in loaded] == ["bm1", "bm2"]
    assert loaded[0].note == "remember me"
    assert loaded[0].stale is False

    named = make_bookmark(id="named", note="named workspace")
    store.save([named], workspace_id="ws-1")
    named_path = tmp_path / "app" / "workspaces" / "ws-1.bookmarks.json"
    assert bookmarks_file(tmp_path / "app", "ws-1") == named_path
    assert named_path.is_file()
    assert [bookmark.id for bookmark in store.load(workspace_id="ws-1")] == ["named"]
    assert [bookmark.id for bookmark in store.load()] == ["bm1", "bm2"]

    assert store.clear(workspace_id="ws-1") is True
    assert store.load(workspace_id="ws-1") == []
    assert [bookmark.id for bookmark in store.load()] == ["bm1", "bm2"]
    assert store.clear() is True
    assert store.load() == []


def test_store_validates_values_and_never_persists_stale(tmp_path):
    store = BookmarkStore(tmp_path / "app")
    bookmark = make_bookmark(
        id="",
        line=0,
        note="n" * 2500,
        snippet="s" * 200,
        color="red; background:url(x)",
        message_hash="not-a-hash",
        stale=True,
    )

    saved = store.save([bookmark])[0]
    assert saved.id
    assert saved.line is None
    assert len(saved.note) == 2000
    assert len(saved.snippet) == 120
    assert saved.color == DEFAULT_BOOKMARK_COLOR
    assert saved.message_hash == compute_message_hash(saved.snippet)
    assert saved.stale is False

    data = json.loads((tmp_path / "app" / "bookmarks.json").read_text("utf-8"))
    assert data["version"] == 1
    assert "stale" not in data["bookmarks"][0]


def test_store_backs_up_a_damaged_file_and_keeps_it(tmp_path):
    store = BookmarkStore(tmp_path / "app")
    store.path.parent.mkdir(parents=True)
    store.path.write_text("{ not json", encoding="utf-8")

    assert store.load() == []
    assert store.path.is_file()  # never deleted
    backups = list(store.path.parent.glob("bookmarks.json.damaged-*"))
    assert backups and backups[0].read_text("utf-8") == "{ not json"
    assert "damaged" in store.last_notice


# ---- merged-view Δt --------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("2026-12-02 10:00:00.250", 1796205600250),
        ("2026-12-02 10:00:00", 1796205600000),
        ("2026-12-02T10:00:00.001", 1796205600001),
        ("", None),
        ("2026-13-02 10:00:00", None),
        ("yesterday", None),
        (None, None),
    ],
)
def test_parse_canonical_ms(text, expected):
    assert parse_canonical_ms(text) == expected


def test_parse_canonical_ms_uses_the_same_clock_for_differences():
    first = parse_canonical_ms("2026-12-02 10:00:00.000")
    second = parse_canonical_ms("2026-12-02 10:00:02.500")

    assert second - first == 2500


@pytest.mark.parametrize(
    "value,text",
    [
        (None, ""),
        (0, "+0ms"),
        (42, "+42ms"),
        (999, "+999ms"),
        (1000, "+1s"),
        (1250, "+1.25s"),
        (60_000, "+1m 0s"),
        (135_000, "+2m 15s"),
        (3_900_000, "+1h 05m"),
        (-42, "-42ms"),
        (-1250, "-1.25s"),
        (-135_000, "-2m 15s"),
    ],
)
def test_format_delta_ms(value, text):
    assert format_delta_ms(value) == text


def _delta_row(second, message=None, stamp=True):
    row = {"id": second, "message": message or f"m{second}"}
    if stamp:
        row["time"] = f"2026-12-02 10:00:{second:02d}.000"
    return row


def test_attach_deltas_desc_across_a_block_boundary():
    rows = [_delta_row(10), _delta_row(9), _delta_row(8)]
    neighbor = _delta_row(7)

    attach_deltas(rows, neighbor, "desc")

    assert [row["delta_ms"] for row in rows] == [1000, 1000, 1000]
    assert [row["delta_text"] for row in rows] == ["+1s", "+1s", "+1s"]


def test_attach_deltas_asc_across_a_block_boundary():
    rows = [_delta_row(8), _delta_row(9), _delta_row(10)]
    neighbor = _delta_row(7)

    attach_deltas(rows, neighbor, "asc")

    assert [row["delta_ms"] for row in rows] == [1000, 1000, 1000]
    assert rows[0]["delta_text"] == "+1s"


def test_attach_deltas_at_the_start_and_end_of_the_result():
    start = [_delta_row(0), _delta_row(1)]
    attach_deltas(start, None, "asc")
    assert start[0]["delta_ms"] is None and start[0]["delta_text"] == ""
    assert start[1]["delta_ms"] == 1000

    end = [_delta_row(9), _delta_row(8)]
    attach_deltas(end, None, "desc")
    assert end[0]["delta_ms"] == 1000
    assert end[-1]["delta_ms"] is None and end[-1]["delta_text"] == ""


def test_attach_deltas_handles_missing_times_and_negative_gaps():
    missing = [_delta_row(8, stamp=False), _delta_row(9)]
    attach_deltas(missing, _delta_row(7), "asc")
    assert missing[0]["delta_ms"] is None and missing[0]["delta_text"] == ""

    backwards = [_delta_row(10), _delta_row(9)]
    attach_deltas(backwards, _delta_row(8), "asc")
    assert backwards[0]["delta_ms"] == 2000
    assert backwards[1]["delta_ms"] == -1000
    assert backwards[1]["delta_text"] == "-1s"


def test_attach_deltas_accepts_the_timestamp_key_too():
    rows = [
        {"timestamp": "2026-12-02 10:00:00.500"},
        {"timestamp": "2026-12-02 10:00:01.000"},
    ]
    attach_deltas(rows, None, "asc")
    assert rows[0]["delta_ms"] is None
    assert rows[1]["delta_ms"] == 500


# ---- resolver --------------------------------------------------------------


@pytest.fixture
def resolver_session(tmp_path):
    session = LogSession(tmp_path / "app", records=True, fast=True)
    session.db.insert(
        [
            ("2026-12-02 10:00:00.000", "INFO", "C:/logs/a.log", "first", 1, None),
            ("2026-12-02 10:00:01.000", "ERROR", "C:/logs/a.log", "second", 2, None),
            ("2026-12-02 10:00:02.000", "INFO", "C:/logs/a.log", "third", 3, None),
        ]
    )

    yield session, BookmarkResolver(session)
    session.close()


def test_resolver_fast_path_uses_the_timestamp_id_index(resolver_session):
    session, resolver = resolver_session
    indexes = {
        row[1] for row in session.db.db.execute("PRAGMA index_list('logs')")
    }
    assert "idx_logs_timestamp_id" in indexes

    bookmark = make_bookmark(
        source="C:/logs/a.log",
        line=2,
        timestamp_hint="2026-12-02 10:00:01.000",
        message_hash=compute_message_hash("second"),
    )
    row_id, timestamp, stale = resolver.resolve(bookmark)

    assert row_id is not None and stale is False
    assert timestamp == "2026-12-02 10:00:01.000"
    assert session.db.read_query(
        "SELECT message FROM logs WHERE id = ?", [row_id]
    )[1][0]["message"] == "second"


def test_resolver_falls_back_to_source_and_line_after_a_reload(resolver_session):
    session, resolver = resolver_session
    session.db.db.execute(
        "UPDATE logs SET timestamp = ? WHERE source = ? AND line = ?",
        ("2026-12-02 11:00:00.000", "C:/logs/a.log", 2),
    )
    session.db.db.commit()

    bookmark = make_bookmark(
        source="C:/logs/a.log",
        line=2,
        timestamp_hint="2026-12-02 10:00:01.000",  # the old time
    )
    row_id, timestamp, stale = resolver.resolve(bookmark)

    assert row_id is not None and stale is False
    assert timestamp == "2026-12-02 11:00:00.000"


def test_resolver_marks_a_removed_row_stale(resolver_session):
    session, resolver = resolver_session
    session.db.db.execute("DELETE FROM logs")
    session.db.db.commit()

    row_id, timestamp, stale = resolver.resolve(make_bookmark())

    assert (row_id, timestamp, stale) == (None, None, True)


def test_resolver_line_less_fallback_matches_the_message_hash(resolver_session):
    session, resolver = resolver_session
    session.db.insert(
        [
            (
                "2026-12-02 10:00:05.000",
                "INFO",
                "C:/logs/no-line.log",
                "hash me",
                None,
                None,
            )
        ]
    )
    bookmark = make_bookmark(
        source="C:/logs/no-line.log",
        line=None,
        timestamp_hint="2026-12-02 10:00:05.000",
        message_hash=compute_message_hash("hash me"),
    )
    row_id, timestamp, stale = resolver.resolve(bookmark)

    assert row_id is not None and stale is False
    assert timestamp == "2026-12-02 10:00:05.000"

    session.db.db.execute(
        "UPDATE logs SET message = ? WHERE source = ?",
        ("changed", "C:/logs/no-line.log"),
    )
    session.db.db.commit()
    assert resolver.resolve(bookmark) == (None, None, True)


# ---- grid: fetch_block, stars, Δt, JSON columns and density ---------------


class FakeSession:
    """A tiny stand-in for ``LogSession.search`` with the exact page args."""

    def __init__(self, rows):
        self.rows = list(rows)
        self.calls = []

    def search(self, text, offset=0, limit=300, order="desc", context=0):
        self.calls.append((offset, limit, order))
        return SimpleNamespace(
            ok=True,
            error=None,
            rows=self.rows[offset : offset + limit],
            context_capped=False,
        )


def _raw(second, line=None, extra=None):
    row = {
        "id": second + 1,
        "time": f"2026-12-02 10:00:{second:02d}.000",
        "level": "INFO",
        "file": "a.log",
        "source": "C:/logs/a.log",
        "message": f"m{second}",
    }
    if line is not None:
        row["line"] = line
    if extra is not None:
        row["extra"] = extra
    return row


def _fetch(order, rows, start, end, json_columns=None, bookmarks=None):
    async def run():
        session = FakeSession(rows)
        grid = LogGrid(session, COLUMNS)
        grid.order = order
        grid.key = 0
        grid.json_columns = list(json_columns or [])
        grid.bookmark_keys_provider = lambda: set(bookmarks or [])

        return session, await grid.fetch_block(0, start, end)

    return asyncio.run(run())


def test_fetch_block_desc_asks_for_one_extra_neighbour_row():
    rows = [_raw(second) for second in range(20, 0, -1)]
    session, block = _fetch("desc", rows, 10, 15)

    assert session.calls[-1] == (10, 6, "desc")
    assert [row["message"] for row in block["rows"]] == [
        "m10", "m9", "m8", "m7", "m6"
    ]
    assert block["last"] == -1
    assert [row["delta_ms"] for row in block["rows"]] == [1000] * 5
    assert [row["delta_text"] for row in block["rows"]] == ["+1s"] * 5


def test_fetch_block_asc_asks_for_the_row_above_the_block():
    rows = [_raw(second) for second in range(1, 21)]
    session, block = _fetch("asc", rows, 10, 15)

    assert session.calls[-1] == (9, 6, "asc")
    assert [row["message"] for row in block["rows"]] == [
        "m11", "m12", "m13", "m14", "m15"
    ]
    assert [row["delta_ms"] for row in block["rows"]] == [1000] * 5


def test_fetch_block_asc_at_the_top_has_no_neighbour():
    rows = [_raw(second) for second in range(1, 21)]
    session, block = _fetch("asc", rows, 0, 5)

    assert session.calls[-1] == (0, 6, "asc")
    assert block["rows"][0]["delta_ms"] is None
    assert block["rows"][1]["delta_ms"] == 1000


def test_fetch_block_keeps_last_exact_with_the_extra_row():
    rows = [_raw(second) for second in range(1, 13)]  # 12 rows
    _session, tail = _fetch("asc", rows, 10, 15)

    assert [row["message"] for row in tail["rows"]] == ["m11", "m12"]
    assert tail["last"] == 12

    desc_rows = [_raw(second) for second in range(12, 0, -1)]
    _session, desc_tail = _fetch("desc", desc_rows, 10, 15)

    assert [row["message"] for row in desc_tail["rows"]] == ["m2", "m1"]
    assert desc_tail["last"] == 12


def test_fetch_block_tags_bookmarks_in_o_one_without_sql():
    bookmarks = {
        bookmark_key("C:/logs/a.log", 2),
        bookmark_key("C:/LOGS/A.LOG", 4),
    }
    rows = [_raw(5, line=1, extra='{"request_id": "r1"}'), _raw(4, line=2)]
    _session, block = _fetch("desc", rows, 0, 10, bookmarks=bookmarks)

    assert block["rows"][0]["bookmarked"] is False
    assert block["rows"][1]["bookmarked"] is True


def test_fetch_block_extracts_promoted_json_values():
    long_text = "x" * 300
    rows = [
        _raw(2, line=1, extra=json.dumps({"request_id": "r1", "user": "ana"})),
        _raw(1, line=2, extra=json.dumps({"request_id": long_text})),
        _raw(0, line=3),
    ]
    _session, block = _fetch(
        "desc", rows, 0, 10, json_columns=["request_id", "user"]
    )

    assert block["rows"][0]["json_request_id"] == "r1"
    assert block["rows"][0]["json_user"] == "ana"
    assert len(block["rows"][1]["json_request_id"]) == 120
    assert block["rows"][1]["json_request_id"].endswith("…")
    assert block["rows"][2]["json_request_id"] == ""


def test_annotate_rows_ignores_broken_extra_json_and_caps_values():
    rows = [
        {"source": "C:/logs/a.log", "line": 1, "extra": "{broken"},
        {"source": "C:/logs/a.log", "line": 2, "extra": '{"a": 1, "b": true}'},
    ]
    annotate_rows(rows, set(), ["a", "b"])
    assert rows[0]["json_a"] == ""
    assert rows[1]["json_a"] == "1"
    assert rows[1]["json_b"] == "true"


def test_sanitize_json_columns_refuses_dots_and_duplicates():
    assert sanitize_json_columns(
        ["request_id", "bad.key", "request_id", 7, "user", "a@b", "x" * 80]
    ) == ["request_id", "user", "a@b"]


def test_density_presets_are_fixed_and_never_auto_height():
    assert DENSITY_PRESETS == {"compact": 24, "normal": 30, "preview": 62}

    grid = LogGrid(FakeSession([]), COLUMNS)
    sent = []
    grid.element = SimpleNamespace(id=42)
    grid._js = sent.append

    assert grid.set_density("preview") == "preview"
    assert grid.density == "preview"
    assert sent == ["setDensity(42, 62, true)"]
    assert "autoHeight" not in json.dumps(grid.nicegui_column_defs())
    assert grid.set_density("nonsense") == "normal"
    assert sent[-1] == "setDensity(42, 30, false)"


def test_set_columns_config_rebuilds_star_delta_json_and_message():
    grid = LogGrid(FakeSession([]), COLUMNS)
    sent = []
    grid.element = SimpleNamespace(id=7, options={})
    grid._js = sent.append

    defs = grid.set_columns_config(True, ["request_id", "bad.key", "user"])
    fields = [definition.get("field") for definition in defs]

    assert fields[0] == "bookmarked"
    assert defs[0]["pinned"] == "left"
    assert defs[0]["width"] == 34
    assert fields.index("time") + 1 == fields.index("delta_text")
    assert "json_request_id" in fields and "json_user" in fields
    assert "json_bad.key" not in fields
    assert fields[-1] == "message"
    assert defs[-1]["__renderer"] == "message"
    assert grid.json_columns == ["request_id", "user"]
    assert any(call.startswith("setColumns(7, ") for call in sent)
    assert '"delta_text"' in sent[-1]

    defs = grid.set_columns_config(False, [])
    assert "delta_text" not in [definition.get("field") for definition in defs]


def test_nicegui_column_defs_carry_dom_renderers_only():
    grid = LogGrid(FakeSession([]), COLUMNS)
    defs = grid.nicegui_column_defs()

    star = defs[0]
    message = defs[-1]
    assert star[":cellRenderer"] == "window.logview.renderStar"
    assert message[":cellRenderer"] == "window.logview.renderMessage"
    assert "html" not in json.dumps(defs).lower()
