# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Context entries (step 3.3b3): N rows before and after every match, in the
same file, found by row id.  Synthetic data only."""

import threading

import pytest

from logview.services.session import (
    CONTEXT_CAPPED_NOTE,
    CONTEXT_MAX_MATCHES,
    LogSession,
)

FILE_A, FILE_B, FILE_C = "/v/a.log", "/v/b.log", "/v/c.log"
PER_FILE = 20
MARK = "BOOM"
# (file, position inside the file) of the rows that match "BOOM"
MATCHES = [
    (FILE_A, 0),   # first row of the first file
    (FILE_A, 10),
    (FILE_B, 1),   # near the start of a file
    (FILE_B, 4),   # 3 after the one before: windows overlap for N=2
    (FILE_B, 19),  # last row of a file
    (FILE_C, 0),   # first row of a file that follows another one
    (FILE_C, 19),
]


def stamp(i):
    return f"2026-12-02 {i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}.000"


def make_rows():
    rows = []

    for f, name in enumerate((FILE_A, FILE_B, FILE_C)):
        for p in range(PER_FILE):
            index = f * PER_FILE + p
            text = f"{MARK} {index}" if (name, p) in MATCHES else f"quiet {index}"
            rows.append((stamp(index), "INFO", name, text))

    return rows


ROWS = make_rows()  # row i has id i + 1 (a fresh database)


def expected_ids(n, matches=MATCHES):
    """The ids that context N must show, worked out by position (independent
    of the SQL): a window inside the match's own file only."""
    wanted = set()

    for name, p in matches:
        file_index = (FILE_A, FILE_B, FILE_C).index(name)

        for q in range(max(0, p - n), min(PER_FILE - 1, p + n) + 1):
            wanted.add(file_index * PER_FILE + q + 1)

    return wanted


def match_ids(matches=MATCHES):
    return {(FILE_A, FILE_B, FILE_C).index(name) * PER_FILE + p + 1 for name, p in matches}


@pytest.fixture(params=["plain", "fts"])
def s(tmp_path, request):
    """Every test on this session runs without and with the full-text index
    (it only narrows the rows, so nothing may differ)."""
    session = LogSession.for_app(tmp_path / "app")
    session.db.insert(ROWS)

    if request.param == "fts":
        session.db.fts_build_all()
        assert session.db.fts_hint() is not None
    else:
        session.db.use_fts = False

    yield session
    session.close()


def ordered(ids, order):
    """Ids in grid order (row i has the i-th second, so id order = time order)."""
    return sorted(ids, reverse=(order == "desc"))


# ---- rows and flags -----------------------------------------------------------


@pytest.mark.parametrize("n", [1, 2, 5, 10])
@pytest.mark.parametrize("order", ["desc", "asc"])
def test_rows_and_match_flags(s, n, order):
    result = s.search(MARK, 0, 500, order, n)
    assert result.ok and not result.context_capped
    assert [r["id"] for r in result.rows] == ordered(expected_ids(n), order)

    for row in result.rows:
        assert row["is_match"] == (row["id"] in match_ids())
        assert (MARK in row["message"]) == row["is_match"]


def test_context_never_crosses_into_another_file(s):
    result = s.search(MARK, 0, 500, "asc", 10)

    for row in result.rows:
        # a row shown only as context belongs to the file of a match near it
        ids_of_file = range(
            (row["id"] - 1) // PER_FILE * PER_FILE + 1,
            (row["id"] - 1) // PER_FILE * PER_FILE + PER_FILE + 1,
        )
        assert any(m in ids_of_file for m in match_ids())

    # the first row of b.log is not context of the last match of a.log (its
    # window would end at id 20 anyway) and the last row of b.log is not
    # context of c.log's first match: with N=10 both stay inside their file
    one = s.search('message="*BOOM 40*"', 0, 500, "asc", 10)  # only c.log row 0
    ids = [r["id"] for r in one.rows]
    assert min(ids) == 2 * PER_FILE + 1 and max(ids) == 2 * PER_FILE + 11


def test_only_the_edge_of_a_file_is_shown_at_the_boundary(s):
    # the match on the last row of a.log... use b.log's last row (id 40)
    result = s.search('message="*BOOM 39*"', 0, 500, "asc", 5)
    ids = [r["id"] for r in result.rows]
    assert ids == list(range(35, 41))  # not 41.. (c.log)


def test_overlapping_windows_have_no_duplicates(s):
    result = s.search(MARK, 0, 500, "asc", 2)
    ids = [r["id"] for r in result.rows]
    assert len(ids) == len(set(ids))
    # b.log row 1 and row 4 overlap: ids 22..26 (positions 0..5) once each
    assert {22, 23, 24, 25, 26, 27}.issubset(ids)


def test_count_equals_the_rows(s):
    for n in (0, 2, 5, 10):
        rows = s.search(MARK, 0, 5000, "desc", n).rows
        assert s.count(MARK, n).total == len(rows)

    assert s.count(MARK, 2).total == len(expected_ids(2))


def test_count_with_a_second_connection_agrees_after_more_rows(s):
    assert s.count(MARK, 2).total == len(expected_ids(2))
    s.db.insert([(stamp(100), "INFO", FILE_C, f"{MARK} late")])  # the cache must not be stale
    assert s.count(MARK, 2).total == len(expected_ids(2)) + 1 + 0
    assert s.search(MARK, 0, 500, "desc", 2).rows[0]["message"] == f"{MARK} late"


# ---- positions ----------------------------------------------------------------


@pytest.mark.parametrize("order", ["desc", "asc"])
@pytest.mark.parametrize("n", [2, 5])
def test_position_of_row_matches_the_list(s, n, order):
    rows = s.search(MARK, 0, 500, order, n).rows

    for index, row in enumerate(rows):
        found = s.position_of_row(MARK, order, row["time"], row["id"], n)
        assert found.ok and found.index == index


@pytest.mark.parametrize("order", ["desc", "asc"])
def test_position_of_time_inside_the_context_set(s, order):
    n = 2
    rows = s.search(MARK, 0, 500, order, n).rows
    times = [r["time"] for r in rows]

    for row in rows:
        text = row["time"][:19]  # whole second: every row has its own second
        found = s.position_of_time(MARK, text, order, n)
        assert found.ok
        # desc: rows newer than the second; asc: rows older than it
        if order == "desc":
            assert found.index == sum(t > row["time"] for t in times)
        else:
            assert found.index == sum(t < row["time"] for t in times)

    # a time between two shown rows lands between them
    gap = s.position_of_time(MARK, stamp(31)[:19], "asc", n)  # id 32: not shown (b.log 5..)
    assert gap.index == sum(t < stamp(31) for t in times)


def test_time_without_a_date_uses_the_newest_row_of_the_context_set(s):
    found = s.position_of_time(MARK, "00:00:00", "asc", 2)
    assert found.ok and found.index == 0


# ---- the cap, N = 0, no filter ----------------------------------------------------


def test_context_is_dropped_above_the_cap(tmp_path):
    session = LogSession.for_app(tmp_path / "app")

    try:
        session.db.insert(
            [(stamp(i % 80000), "INFO", FILE_A, f"{MARK} {i}") for i in range(CONTEXT_MAX_MATCHES + 1)]
            + [(stamp(1), "INFO", FILE_B, "quiet")]
        )
        capped = session.search(MARK, 0, 50, "asc", 5)
        assert capped.ok and capped.context_capped
        assert all("is_match" not in r for r in capped.rows)
        assert session.count(MARK, 5).total == CONTEXT_MAX_MATCHES + 1  # the plain filter
        assert session.count(MARK, 5).context_capped
        assert session.search(MARK, 0, 50, "asc", 5).rows == session.search(MARK, 0, 50, "asc", 0).rows
        assert session.position_of_row(MARK, "asc", stamp(0), 1, 5).ok
        assert "10,000" in CONTEXT_CAPPED_NOTE and "narrow" in CONTEXT_CAPPED_NOTE
    finally:
        session.close()


def test_exactly_the_cap_still_gets_context(tmp_path):
    session = LogSession.for_app(tmp_path / "app")

    try:
        session.db.insert(
            [(stamp(i), "INFO", FILE_A, f"{MARK} {i}") for i in range(CONTEXT_MAX_MATCHES)]
            + [(stamp(i), "INFO", FILE_B, "quiet") for i in range(5)]
        )
        result = session.search(MARK, 0, 5, "asc", 2)
        assert not result.context_capped
        assert all(r["is_match"] for r in result.rows)  # every row of a.log matches
        assert session.count(MARK, 2).total == CONTEXT_MAX_MATCHES  # b.log is not near
    finally:
        session.close()


def test_context_zero_is_the_plain_filter(s):
    plain = s.search(MARK, 0, 500, "desc")
    zero = s.search(MARK, 0, 500, "desc", 0)
    assert plain.rows == zero.rows
    assert all("is_match" not in r for r in zero.rows)
    assert s.count(MARK).total == s.count(MARK, 0).total == len(match_ids())
    assert not zero.context_capped


def test_context_without_a_filter_does_nothing(s):
    plain = s.search("", 0, 500, "asc")
    with_context = s.search("", 0, 500, "asc", 5)
    assert plain.rows == with_context.rows
    assert all("is_match" not in r for r in with_context.rows)
    assert s.count("", 5).total == len(ROWS)
    assert not with_context.context_capped


def test_a_filter_with_no_match_gives_no_rows(s):
    assert s.search("nothing-like-this", 0, 50, "asc", 5).rows == []
    assert s.count("nothing-like-this", 5).total == 0


def test_bad_context_sizes_are_refused_in_plain_words(s):
    for bad in (-1, 10_000, "x", None, True, 2.5e30):
        assert not s.search(MARK, 0, 5, "asc", bad).ok
        assert not s.count(MARK, bad).ok
        assert not s.position_of_row(MARK, "asc", stamp(1), 1, bad).ok
        assert not s.position_of_time(MARK, "10:00", "asc", bad).ok


def test_a_bad_filter_still_gives_its_own_error(s):
    assert not s.search("level=", 0, 5, "asc", 2).ok
    assert not s.count("(", 2).ok


def test_filter_values_stay_bound_parameters(s):
    evil = "x' OR 1=1 --"
    assert s.search(f'message="{evil}"', 0, 50, "asc", 5).rows == []
    assert s.count(f'message="{evil}"', 5).total == 0


# ---- real loads and a load that is running --------------------------------------------


def test_context_on_files_loaded_by_the_loader(tmp_path):
    names = []

    for letter in "xy":
        path = tmp_path / f"{letter}.log"
        lines = [
            f"2026-12-02 11:{i // 60:02d}:{i % 60:02d}.000 INFO {letter} line {i}"
            + (" BOOM" if i == 7 else "")
            for i in range(30)
        ]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        names.append(str(path))

    session = LogSession.for_app(tmp_path / "app")

    try:
        session.ingest.add(names, "Auto Detect")
        assert session.ingest.wait_idle(20)
        result = session.search("BOOM", 0, 100, "asc", 2)
        assert len(result.rows) == 10  # 2 files x (2 before + match + 2 after)
        assert [r["is_match"] for r in result.rows].count(True) == 2

        for name in names:
            mine = [r for r in result.rows if r["source"] == name]
            assert len(mine) == 5
            assert [r["line"] for r in mine] == [6, 7, 8, 9, 10]
    finally:
        session.close()


def test_searching_while_rows_are_added_never_fails(tmp_path):
    session = LogSession.for_app(tmp_path / "app")
    stop = threading.Event()
    failures = []

    def writer():
        batch = 0

        while not stop.is_set() and batch < 60:
            session.db.insert(
                [
                    (stamp(batch * 50 + i), "INFO", f"/v/w{batch % 3}.log",
                     f"{MARK} {i}" if i % 7 == 0 else f"quiet {i}")
                    for i in range(50)
                ]
            )
            batch += 1

    thread = threading.Thread(target=writer)
    thread.start()

    try:
        for _ in range(40):
            for result in (
                session.search(MARK, 0, 300, "desc", 2),
                session.search(MARK, 0, 300, "asc", 2),
            ):
                if not result.ok:
                    failures.append(result.error)
                    continue

                ids = [r["id"] for r in result.rows]

                if len(ids) != len(set(ids)):
                    failures.append("duplicate rows")

            counted = session.count(MARK, 2)

            if not counted.ok:
                failures.append(counted.error)
    finally:
        stop.set()
        thread.join()

    assert failures == []

    # once the writer is done every call agrees again (the cache followed the data)
    rows = session.search(MARK, 0, 5000, "asc", 2).rows
    assert session.count(MARK, 2).total == len(rows)
    assert len({r["id"] for r in rows}) == len(rows)

    for index in (0, len(rows) // 2, len(rows) - 1):
        found = session.position_of_row(MARK, "asc", rows[index]["time"], rows[index]["id"], 2)
        assert found.index == index

    session.close()


def test_reloading_a_file_replaces_its_rows_in_the_context(tmp_path):
    session = LogSession.for_app(tmp_path / "app")

    try:
        session.db.insert(ROWS)
        before = session.count(MARK, 2).total
        session.db.delete_source(FILE_B)
        after = session.count(MARK, 2).total
        assert after < before
        assert all(r["source"] != FILE_B for r in session.search(MARK, 0, 500, "asc", 2).rows)
    finally:
        session.close()


# ---- the finished set: order, paging, rows without a time -------------------------


def oracle(session, ids, order):
    """The ids in the order the plain ORDER BY gives them (independent of the set)."""
    direction = "ASC" if order == "asc" else "DESC"
    marks = ",".join("?" * len(ids))
    _, found = session.db.read_query(
        f"SELECT id FROM logs WHERE id IN ({marks}) "
        f"ORDER BY timestamp {direction}, id {direction}",
        list(ids),
    )
    return [r[0] for r in found]


@pytest.fixture
def odd(tmp_path):
    """Rows with equal times and rows without a time, in two files."""
    session = LogSession.for_app(tmp_path / "app")
    rows = []

    for i in range(40):
        name = FILE_A if i < 20 else FILE_B
        when = None if i % 9 == 0 else stamp(i // 3)  # three rows per second
        rows.append((when, "INFO", name, f"{MARK} {i}" if i % 6 == 0 else f"quiet {i}"))

    session.db.insert(rows)
    yield session
    session.close()


@pytest.mark.parametrize("order", ["desc", "asc"])
def test_set_order_matches_the_plain_order_by(odd, order):
    rows = odd.search(MARK, 0, 500, order, 2).rows
    ids = [r["id"] for r in rows]
    assert ids == oracle(odd, ids, order)
    assert any(r["time"] is None for r in rows)


@pytest.mark.parametrize("order", ["desc", "asc"])
def test_pages_are_slices_of_the_whole_list(odd, order):
    whole = [r["id"] for r in odd.search(MARK, 0, 500, order, 2).rows]

    for offset in (0, 1, 5, len(whole) - 1, len(whole), len(whole) + 7):
        for limit in (0, 1, 4, 100):
            page = [r["id"] for r in odd.search(MARK, offset, limit, order, 2).rows]
            assert page == whole[offset:offset + limit], (offset, limit)


@pytest.mark.parametrize("order", ["desc", "asc"])
def test_position_of_row_with_equal_times(odd, order):
    rows = odd.search(MARK, 0, 500, order, 2).rows

    for index, row in enumerate(rows):
        if row["time"] is None:
            assert not odd.position_of_row(MARK, order, row["time"], row["id"], 2).ok
            continue

        found = odd.position_of_row(MARK, order, row["time"], row["id"], 2)
        assert found.index == index

    # the same answers as the plain query for the rows that are in the set
    plain_rows = odd.search(MARK, 0, 500, order, 0).rows

    for row in plain_rows:
        if row["time"] is None:
            continue

        in_set = [r["id"] for r in rows]
        before = odd.position_of_row(MARK, order, row["time"], row["id"], 2).index
        expected = sum(
            1
            for r in rows
            if (r["time"] is None and order == "asc")
            or (r["time"] is not None and (
                (r["time"] > row["time"] or (r["time"] == row["time"] and r["id"] > row["id"]))
                if order == "desc"
                else (r["time"] < row["time"] or (r["time"] == row["time"] and r["id"] < row["id"]))
            ))
        )
        assert before == expected, (row["id"], in_set)


@pytest.mark.parametrize("order", ["desc", "asc"])
def test_position_of_time_counts_rows_without_a_time_like_the_plain_query(odd, order):
    rows = odd.search(MARK, 0, 500, order, 2).rows

    for probe in ("2026-12-02 00:00:03", "2026-12-02 00:00:05", "2026-12-02 00:00:00", "2026-12-02 00:01:00"):
        found = odd.position_of_time(MARK, probe, order, 2)
        target = found.target
        if order == "desc":
            expected = sum(1 for r in rows if r["time"] is not None and r["time"] > target)
        else:
            expected = sum(1 for r in rows if r["time"] is None or r["time"] < target)
        assert found.index == expected, (probe, order)

    assert odd.position_of_time(MARK, "00:00:04", "asc", 2).ok  # date taken from the set


# ---- the caps ----------------------------------------------------------------------


def test_too_many_rows_with_context_fall_back_to_the_plain_filter(s, monkeypatch):
    from logview.services import session as session_mod

    monkeypatch.setattr(session_mod, "CONTEXT_MAX_ROWS", len(expected_ids(2)) - 1)
    result = s.search(MARK, 0, 500, "asc", 2)
    assert result.context_capped and result.context_note == session_mod.CONTEXT_TOO_MANY_NOTE
    assert "narrow the filter or pick fewer" in result.context_note
    assert all("is_match" not in r for r in result.rows)
    counted = s.count(MARK, 2)
    assert counted.total == len(match_ids()) and counted.context_capped
    assert result.rows == s.search(MARK, 0, 500, "asc", 0).rows

    monkeypatch.setattr(session_mod, "CONTEXT_MAX_ROWS", len(expected_ids(2)))
    s._ctx_sets.clear()  # (the limit is a constant in real use; the cache does not key on it)
    assert not s.search(MARK, 0, 500, "asc", 2).context_capped  # exactly the limit is fine


def test_count_and_search_agree_when_the_filter_crosses_the_match_cap(s, monkeypatch):
    from logview.services import session as session_mod

    limit = len(match_ids()) + 2
    monkeypatch.setattr(session_mod, "CONTEXT_MAX_MATCHES", limit)

    before_search = s.search(MARK, 0, 500, "asc", 2)
    before_count = s.count(MARK, 2)
    assert not before_search.context_capped and not before_count.context_capped
    assert before_count.total == len(before_search.rows)

    s.db.insert([(stamp(200 + i), "INFO", FILE_C, f"{MARK} more {i}") for i in range(3)])

    after_search = s.search(MARK, 0, 500, "asc", 2)
    after_count = s.count(MARK, 2)
    assert after_search.context_capped and after_count.context_capped
    assert after_search.context_note == after_count.context_note == session_mod.CONTEXT_CAPPED_NOTE
    assert after_count.total == len(after_search.rows) == len(match_ids()) + 3
    assert all("is_match" not in r for r in after_search.rows)
