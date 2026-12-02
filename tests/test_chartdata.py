"""Protects ChartData.build: per-minute buckets of level counts plus highlight overlays."""

import pytest

pytestmark = pytest.mark.dual

COLOR_INFO = "#2ecc71"
COLOR_ERROR = "#e74c3c"
COLOR_WARNING = "#f39c12"
COLOR_UNKNOWN = "#607d8b"


def row(timestamp, level, message="m", source="s.log", row_id=0):
    return {"id": row_id, "timestamp": timestamp, "level": level, "source": source, "message": message}


ROWS = [
    row("2026-12-02 10:15:03", "INFO", "service started"),
    row("2026-12-02 10:15:40", "ERROR", "connection timeout"),
    row("2026-12-02 10:15:59", "ERROR", "disk full"),
    row("2026-12-02 10:16:01", "WARNING", "slow timeout warning"),
    row("2026-12-02T10:16:30Z", None, "timeout again"),   # 'T' separator, level None -> INFO
    row(None, "ERROR", "no timestamp: skipped"),
    row("garbage", "ERROR", "unparseable timestamp: skipped"),
    row("2026-12-02 10:17:00", "weird", "unknown level"),  # unknown level -> grey colour
    row("2026-12-02 10:17:10", "error", "lower case level"),
]


def k_level(level, color):
    return ("level", level, level, color)


LEVEL_ONLY = {
    "2026-12-02 10:15": {k_level("INFO", COLOR_INFO): 1, k_level("ERROR", COLOR_ERROR): 2},
    "2026-12-02 10:16": {k_level("WARNING", COLOR_WARNING): 1, k_level("INFO", COLOR_INFO): 1},
    "2026-12-02 10:17": {k_level("WEIRD", COLOR_UNKNOWN): 1, k_level("ERROR", COLOR_ERROR): 1},
}


def test_empty_rows_give_empty_result(logp):
    assert logp.ChartData([], [], logp.FilterEngine()).build() == {}


def test_level_series_without_highlights(logp):
    chart = logp.ChartData(ROWS, [], logp.FilterEngine())
    assert chart.build() == LEVEL_ONLY


def test_highlights_none_and_filters_none(logp):
    assert logp.ChartData(ROWS).build() == LEVEL_ONLY


def test_result_structure(logp):
    result = logp.ChartData(ROWS, [], logp.FilterEngine()).build()
    assert list(result) == ["2026-12-02 10:15", "2026-12-02 10:16", "2026-12-02 10:17"]
    for bucket, series in result.items():
        assert len(bucket) == 16
        for key, count in series.items():
            assert key[0] in ("level", "highlight")
            assert len(key) == 4
            assert isinstance(count, int)


def test_level_colors_come_from_linegraph_constant(logp, is_new):
    # ChartData reads LineGraph.COLORS (a UI class) - to be moved out in Phase 2
    colors = dict(logp.LineGraph.COLORS)
    if is_new:
        # Phase 3.1: two Asterisk levels got a colour; the rest is unchanged
        assert colors.pop("VERBOSE") == "#95a5a6"
        assert colors.pop("SECURITY") == "#d35400"
    assert colors == {
        "TRACE": "#9b59b6",
        "DEBUG": "#3498db",
        "INFO": "#2ecc71",
        "NOTICE": "#1abc9c",
        "WARN": "#f39c12",
        "WARNING": "#f39c12",
        "ERROR": "#e74c3c",
        "CRITICAL": "#c0392b",
        "FATAL": "#8e0000",
    }


HIGHLIGHTS = [
    {"expression": "timeout", "color": "#ff0000", "enabled": True},
    {"expression": "disk", "color": "#00ff00", "enabled": False},
    {"expression": "level=ERROR", "color": "#0000ff", "enabled": True},
]


def test_highlight_overlays(logp):
    result = logp.ChartData(ROWS, HIGHLIGHTS, logp.FilterEngine()).build()
    expected = {bucket: dict(series) for bucket, series in LEVEL_ONLY.items()}
    # 'timeout' (index 0 among ENABLED rules) matches rows in 10:15 (1x) and 10:16 (2x)
    expected["2026-12-02 10:15"][("highlight", 0, "timeout", "#ff0000")] = 1
    expected["2026-12-02 10:16"][("highlight", 0, "timeout", "#ff0000")] = 2
    # 'level=ERROR' (index 1: the disabled rule is not counted) matches 2 rows in 10:15
    # and the lower-case 'error' row in 10:17 (matches() is case-insensitive)
    expected["2026-12-02 10:15"][("highlight", 1, "level=ERROR", "#0000ff")] = 2
    expected["2026-12-02 10:17"][("highlight", 1, "level=ERROR", "#0000ff")] = 1
    assert result == expected


def test_disabled_highlight_is_ignored(logp):
    rules = [{"expression": "disk", "color": "#00ff00", "enabled": False}]
    assert logp.ChartData(ROWS, rules, logp.FilterEngine()).build() == LEVEL_ONLY


def test_rule_without_enabled_key_is_ignored(logp):
    rules = [{"expression": "disk", "color": "#00ff00"}]
    assert logp.ChartData(ROWS, rules, logp.FilterEngine()).build() == LEVEL_ONLY


def test_invalid_highlight_expression_is_silently_skipped(logp):
    rules = [
        {"expression": "error AND", "color": "#111111", "enabled": True},  # TypeError inside parse
        {"expression": "(error", "color": "#222222", "enabled": True},    # ValueError inside parse
        {"expression": "disk", "color": "#333333", "enabled": True},
    ]
    result = logp.ChartData(ROWS, rules, logp.FilterEngine()).build()
    expected = {bucket: dict(series) for bucket, series in LEVEL_ONLY.items()}
    # the index of 'disk' is 2: broken rules still occupy an index
    expected["2026-12-02 10:15"][("highlight", 2, "disk", "#333333")] = 1
    assert result == expected


def test_highlights_without_filter_engine_draw_only_levels(logp):
    # filters=None: parsing raises AttributeError (swallowed) and the overlay loop is skipped
    result = logp.ChartData(ROWS, HIGHLIGHTS, None).build()
    assert result == LEVEL_ONLY


def test_empty_highlight_expression_never_matches_anything_extra(logp):
    # an empty expression parses to None -> skipped (no overlay, no crash)
    rules = [{"expression": "", "color": "#444444", "enabled": True}]
    assert logp.ChartData(ROWS, rules, logp.FilterEngine()).build() == LEVEL_ONLY


def test_chart_uses_all_rows_given_not_a_filter(logp):
    # ChartData has no row limit and no filter of its own: it counts exactly what it is given
    rows = [row("2026-12-02 10:15:00", "INFO") for _ in range(25000)]
    result = logp.ChartData(rows, [], logp.FilterEngine()).build()
    assert result == {"2026-12-02 10:15": {k_level("INFO", COLOR_INFO): 25000}}


@pytest.mark.parametrize(
    "timestamp, bucket",
    [
        ("2026-12-02 10:15:03", "2026-12-02 10:15"),
        ("2026-12-02T10:15:03.123Z", "2026-12-02 10:15"),
        ("2026-12-02 10:15", "2026-12-02 10:15"),
        ("2026-12-02T23:59:59+01:00", "2026-12-02 23:59"),
    ],
)
def test_bucket_from_timestamp_formats(logp, timestamp, bucket):
    result = logp.ChartData([row(timestamp, "INFO")]).build()
    assert list(result) == [bucket]


@pytest.mark.parametrize(
    "timestamp",
    [None, "", "garbage", "[2026-12-02 10:15:03]", " 2026-12-02 10:15:03", "1764670508", "Dec  2 10:15:03"],
)
def test_rows_without_leading_iso_timestamp_are_skipped(logp, timestamp):
    assert logp.ChartData([row(timestamp, "INFO")]).build() == {}


def test_level_none_or_empty_counts_as_info(logp):
    rows = [row("2026-12-02 10:15:00", None), row("2026-12-02 10:15:01", "")]
    assert logp.ChartData(rows).build() == {"2026-12-02 10:15": {k_level("INFO", COLOR_INFO): 2}}


def test_works_with_sqlite_rows_from_the_database(logp, db):
    db.insert([("2026-12-02 10:15:03", "ERROR", "a.log", "boom"), (None, "INFO", "a.log", "x")])
    _, rows = db.query("SELECT id, timestamp, level, source, message FROM logs ORDER BY id")
    assert logp.ChartData(rows).build() == {"2026-12-02 10:15": {k_level("ERROR", COLOR_ERROR): 1}}
