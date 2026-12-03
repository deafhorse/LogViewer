# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Streaming CSV and JSON export (step 3.7).

All data is synthetic.  The tests use a real ``LogSession`` in records mode
(the app's mode), so the filter, the order, the context rows and the extra
JSON fields are exactly what the screen would show.  Nothing here needs
NiceGUI.
"""

import csv
import json
import threading

import pytest

from logview.services.export import (
    EXPORT_CHUNK_SIZE,
    ExportError,
    ExportResult,
    export,
    export_csv,
    export_json,
    guard_csv_cell,
)
from logview.services.session import LogSession

COLUMNS = ["time", "level", "file", "line", "message"]


# ---- helpers ----------------------------------------------------------------


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def temp_files(folder):
    """Leftover files of this module's atomic write (``.<name>.<random>.tmp``)."""
    return sorted(folder.glob("*.tmp"))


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
                "first",
                1,
                '{"user": "alice", "code": 7}',
            ),
            ("2026-12-02 10:00:01.000", "ERROR", "/logs/a.log", "second", 2, None),
            (
                "2026-12-02 10:00:02.000",
                "WARNING",
                "/logs/b.log",
                "third",
                3,
                "{bad json",
            ),
            (
                "2026-12-02 10:00:03.000",
                "ERROR",
                "/logs/b.log",
                "fourth",
                4,
                '{"nested": {"x": 1}}',
            ),
        ]
    )
    yield session
    session.close()


@pytest.fixture
def exports(tmp_path):
    folder = tmp_path / "exports"
    folder.mkdir()
    return folder


# ---- the formula guard ------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "=1+1",
        "+cmd|' /C calc'!A0",
        "-2+3",
        "@SUM(A1:A2)",
        "\t=cmd",
        "\r=cmd",
        "\n=cmd",
        "  =1+1",
        "   +SUM(A1)",
        "\x01=1+1",  # an invisible control character before the formula
        "\ufeff=1+1",  # a byte-order mark before the formula
        "\u200b@SUM(A1)",  # a zero-width space before the formula
    ],
)
def test_guard_marks_formula_starts(value):
    assert guard_csv_cell(value) == "'" + value


@pytest.mark.parametrize(
    "value",
    [
        "",
        "normal text",
        "2026-12-02 10:00:00.000",
        "ERROR",
        "  indented text",
        "tab\tinside",
        "line\nbreak",
        "a -5 degrees day",  # a dash inside the text is harmless
        "value=1+1",
        "already '=quoted'",
    ],
)
def test_guard_leaves_normal_text_alone(value):
    assert guard_csv_cell(value) == value


def test_guard_leaves_non_text_values_alone():
    assert guard_csv_cell(5) == 5
    assert guard_csv_cell(-5) == -5
    assert guard_csv_cell(True) is True
    assert guard_csv_cell(None) is None


# ---- CSV and JSON with a filter and both orders -----------------------------


@pytest.mark.parametrize("order", ["desc", "asc"])
def test_csv_filter_and_order(session, exports, order):
    dest = exports / f"errors-{order}.csv"
    result = export_csv(session, dest, filter_text="level=ERROR", order=order)

    assert isinstance(result, ExportResult)
    assert result.path == dest
    assert result.rows == 2
    assert result.format == "csv"

    rows = read_csv(dest)
    assert [row["message"] for row in rows] == (
        ["fourth", "second"] if order == "desc" else ["second", "fourth"]
    )
    assert all(row["level"] == "ERROR" for row in rows)
    assert list(rows[0]) == COLUMNS + ["extra"]  # records mode has extras
    assert rows[0]["file"] == ("b.log" if order == "desc" else "a.log")


@pytest.mark.parametrize("order", ["desc", "asc"])
def test_json_filter_and_order(session, exports, order):
    dest = exports / f"errors-{order}.json"
    result = export_json(session, dest, filter_text="level=ERROR", order=order)

    assert result.rows == 2
    assert result.format == "json"

    entries = read_json(dest)
    assert [entry["message"] for entry in entries] == (
        ["fourth", "second"] if order == "desc" else ["second", "fourth"]
    )
    assert all(entry["level"] == "ERROR" for entry in entries)
    assert all(
        {"time", "level", "file", "source", "line", "message"} <= set(entry)
        for entry in entries
    )
    assert entries[0]["source"] == (
        "/logs/b.log" if order == "desc" else "/logs/a.log"
    )


def test_csv_has_the_base_columns_and_utf8_text(session, exports):
    session.db.insert(
        [("2026-12-02 10:00:09.000", "INFO", "/logs/a.log", "Grüße €")]
    )
    dest = exports / "unicode.csv"
    export_csv(session, dest)

    rows = read_csv(dest)
    assert len(rows) == 5
    assert list(rows[0]) == COLUMNS + ["extra"]
    assert rows[0]["message"] == "Grüße €"


def test_json_extra_is_parsed_and_bad_json_stays_text(session, exports):
    dest = exports / "all.json"
    export_json(session, dest, order="asc")

    entries = read_json(dest)
    assert [entry["message"] for entry in entries] == [
        "first",
        "second",
        "third",
        "fourth",
    ]
    assert entries[0]["extra"] == {"user": "alice", "code": 7}
    assert entries[2]["extra"] == "{bad json"  # malformed: the raw text stays
    assert entries[3]["extra"] == {"nested": {"x": 1}}
    assert "extra" not in entries[1]  # no extra fields on this record


def test_csv_extra_is_the_raw_json_text(session, exports):
    dest = exports / "extras.csv"
    export_csv(session, dest, order="asc")

    rows = read_csv(dest)
    assert rows[0]["extra"] == '{"user": "alice", "code": 7}'
    assert rows[1]["extra"] == ""
    assert rows[2]["extra"] == "{bad json"


# ---- end-to-end formula guard ----------------------------------------------


def test_csv_guards_hostile_messages_end_to_end(exports):
    hostile = [
        "=1+1",
        "+cmd|' /C calc'!A0",
        "-2+3",
        "@SUM(A1:A2)",
        "\t=cmd",
        "\r=cmd",
        "  =1+1",
        'quotes " and commas, and a newline\nsecond line',
        "normal text",
    ]
    app = exports.parent / "guard-app"
    session = LogSession.for_app(app)

    try:
        session.db.insert(
            [
                (f"2026-12-02 10:00:{i:02d}.000", "INFO", "/logs/a.log", text)
                for i, text in enumerate(hostile)
            ]
        )
        dest = exports / "guarded.csv"
        export_csv(session, dest, order="asc")
        rows = read_csv(dest)
        assert [row["message"] for row in rows] == [
            guard_csv_cell(text) for text in hostile
        ]
        # the seven formula-like rows carry the protective quote ...
        assert all(row["message"].startswith("'") for row in rows[:7])
        # ... and ordinary text is left exactly as it was
        assert rows[7]["message"] == (
            'quotes " and commas, and a newline\nsecond line'
        )
        assert rows[8]["message"] == "normal text"
    finally:
        session.close()


# ---- context entries --------------------------------------------------------


@pytest.fixture
def context_session(tmp_path):
    session = LogSession.for_app(tmp_path / "context-app")
    session.db.insert(
        [
            (
                f"2026-12-02 10:00:{i:02d}.000",
                "INFO",
                "/v/a.log",
                "BOOM" if i == 10 else f"quiet {i}",
            )
            for i in range(20)
        ]
    )
    yield session
    session.close()


def test_context_is_excluded_by_default(context_session, exports):
    csv_path = exports / "matches.csv"
    json_path = exports / "matches.json"
    export_csv(context_session, csv_path, filter_text="BOOM", order="asc")
    export_json(context_session, json_path, filter_text="BOOM", order="asc")

    csv_rows = read_csv(csv_path)
    json_rows = read_json(json_path)
    assert [row["message"] for row in csv_rows] == ["BOOM"]
    assert [row["message"] for row in json_rows] == ["BOOM"]
    assert "match" not in json_rows[0]


def test_context_included_with_match_flags_in_csv(context_session, exports):
    dest = exports / "with-context.csv"
    result = export_csv(
        context_session,
        dest,
        filter_text="BOOM",
        order="asc",
        context=2,
        include_context=True,
    )

    rows = read_csv(dest)
    assert result.rows == 5
    assert [row["message"] for row in rows] == [
        "quiet 8",
        "quiet 9",
        "BOOM",
        "quiet 11",
        "quiet 12",
    ]
    assert list(rows[0]) == COLUMNS + ["extra", "match"]
    assert [row["match"] for row in rows] == ["False", "False", "True", "False", "False"]


def test_context_included_with_match_flags_in_json(context_session, exports):
    dest = exports / "with-context.json"
    result = export_json(
        context_session,
        dest,
        filter_text="BOOM",
        order="asc",
        context=2,
        include_context=True,
    )

    entries = read_json(dest)
    assert result.rows == 5
    assert [entry["match"] for entry in entries] == [False, False, True, False, False]
    assert [entry["message"] for entry in entries if entry["match"]] == ["BOOM"]


def test_include_context_with_zero_context_flags_everything_as_a_match(
    context_session, exports
):
    dest = exports / "context-zero.json"
    export_json(
        context_session,
        dest,
        filter_text="BOOM",
        context=0,
        include_context=True,
    )

    entries = read_json(dest)
    assert len(entries) == 1
    assert entries[0]["match"] is True


# ---- chunked streaming ------------------------------------------------------


def test_chunked_export_writes_every_row_once_in_order(exports):
    app = exports.parent / "chunk-app"
    session = LogSession.for_app(app)
    total = 55

    try:
        session.db.insert(
            [
                (
                    f"2026-12-02 10:{i // 60:02d}:{i % 60:02d}.000",
                    "INFO",
                    "/logs/many.log",
                    f"m{i:02d}",
                )
                for i in range(total)
            ]
        )

        calls = []
        real_search = session.search

        def spy(*args, **kwargs):
            calls.append((args, dict(kwargs)))
            return real_search(*args, **kwargs)

        session.search = spy
        progress = []
        dest = exports / "many.csv"
        result = export_csv(
            session,
            dest,
            order="asc",
            chunk_size=10,
            on_progress=progress.append,
        )

        rows = read_csv(dest)
        assert result.rows == total
        assert [row["message"] for row in rows] == [
            f"m{i:02d}" for i in range(total)
        ]
        assert progress == [10, 20, 30, 40, 50, 55]
        assert [kwargs["limit"] for _args, kwargs in calls] == [10] * len(calls)
        assert [kwargs["offset"] for _args, kwargs in calls] == [
            0,
            10,
            20,
            30,
            40,
            50,
            55,
        ]
        # never a single unbounded read: the default chunk is small
        assert max(kwargs["limit"] for _args, kwargs in calls) < EXPORT_CHUNK_SIZE
    finally:
        session.close()


def test_json_is_streamed_chunk_by_chunk(exports):
    app = exports.parent / "json-chunk-app"
    session = LogSession.for_app(app)

    try:
        session.db.insert(
            [
                (f"2026-12-02 10:00:{i:02d}.000", "INFO", "/logs/a.log", f"m{i}")
                for i in range(23)
            ]
        )
        progress = []
        dest = exports / "many.json"
        result = export_json(
            session,
            dest,
            order="asc",
            chunk_size=5,
            on_progress=progress.append,
        )
        assert result.rows == 23
        assert progress == [5, 10, 15, 20, 23]
        assert [entry["message"] for entry in read_json(dest)] == [
            f"m{i}" for i in range(23)
        ]
    finally:
        session.close()


# ---- errors, cancellation and atomicity ------------------------------------


def test_bad_filter_leaves_no_file_and_no_temp_file(session, exports):
    dest = exports / "bad.csv"

    with pytest.raises(ExportError) as info:
        export_csv(session, dest, filter_text="level=ERROR AND")

    assert "could not run" in str(info.value)
    assert not dest.exists()
    assert list(exports.iterdir()) == []


def test_mid_write_failure_removes_the_temp_file(session, exports):
    dest = exports / "broken.csv"
    real_search = session.search
    calls = {"count": 0}

    def broken(*args, **kwargs):
        calls["count"] += 1

        if calls["count"] == 2:
            raise OSError("the disk went away")

        return real_search(*args, **kwargs)

    session.search = broken

    try:
        with pytest.raises(ExportError) as info:
            export_csv(session, dest, chunk_size=2, order="asc")
    finally:
        session.search = real_search

    assert "Cannot write" in str(info.value)
    assert not dest.exists()
    assert list(exports.iterdir()) == []


def test_missing_destination_folder_raises_a_plain_error(session, tmp_path):
    dest = tmp_path / "no-such-folder" / "out.csv"

    with pytest.raises(ExportError) as info:
        export_csv(session, dest)

    assert "does not exist" in str(info.value)
    assert not dest.exists()
    assert not dest.parent.exists()


def test_destination_that_is_a_folder_leaves_no_temp_file(session, exports):
    dest = exports / "a-folder"
    dest.mkdir()

    with pytest.raises(ExportError) as info:
        export_csv(session, dest)

    assert "folder" in str(info.value)
    assert dest.is_dir()
    assert list(exports.iterdir()) == [dest]
    assert temp_files(exports) == []


def test_cancelled_export_writes_nothing(session, exports):
    dest = exports / "cancelled.csv"
    event = threading.Event()
    event.set()

    with pytest.raises(ExportError) as info:
        export_csv(session, dest, cancelled=event)

    assert "cancelled" in str(info.value)
    assert not dest.exists()
    assert list(exports.iterdir()) == []


def test_cancelled_callable_stops_a_running_export(exports):
    app = exports.parent / "cancel-app"
    session = LogSession.for_app(app)

    try:
        session.db.insert(
            [
                (f"2026-12-02 10:00:{i:02d}.000", "INFO", "/logs/a.log", f"m{i:02d}")
                for i in range(40)
            ]
        )
        dest = exports / "cancelled-midway.csv"
        seen = []

        def cancelled():
            return len(seen) >= 2

        with pytest.raises(ExportError) as info:
            export_csv(
                session,
                dest,
                order="asc",
                chunk_size=10,
                on_progress=seen.append,
                cancelled=cancelled,
            )

        assert "cancelled" in str(info.value)
        assert not dest.exists()
        assert temp_files(exports) == []
    finally:
        session.close()


def test_empty_result_is_a_valid_file(session, exports):
    csv_dest = exports / "empty.csv"
    json_dest = exports / "empty.json"
    csv_result = export_csv(session, csv_dest, filter_text="nothing-matches")
    json_result = export_json(session, json_dest, filter_text="nothing-matches")

    assert csv_result.rows == 0 and json_result.rows == 0
    assert read_csv(csv_dest) == []
    assert read_json(json_dest) == []


def test_export_by_name_reaches_both_formats(session, exports):
    csv_result = export(session, exports / "a.csv", "csv")
    json_result = export(session, exports / "a.json", "json")

    assert csv_result.format == "csv" and csv_result.rows == 4
    assert json_result.format == "json" and json_result.rows == 4

    with pytest.raises(ExportError):
        export(session, exports / "a.txt", "xml")
