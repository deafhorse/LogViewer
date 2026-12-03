# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Step 3.8: the full-text index (FTS5 trigram) is a PRE-FILTER only.

Every result must be the same with and without it.  Synthetic data only.
"""

import random
import sqlite3
import threading

import pytest

from logview.core import storage
from logview.core.filter import AppFilterEngine
from logview.core.filter import fts as fts_mod
from logview.services.session import LogSession

pytestmark = pytest.mark.skipif(
    not storage.fts_supported(), reason="this SQLite has no FTS5 trigram"
)

E = AppFilterEngine()
WORDS = ("alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf")
FILES = ("/v/a.log", "/v/b.log", "/v/Cäse.log")


def make_rows(count=3000, seed=5):
    rnd = random.Random(seed)
    rows = []

    for i in range(count):
        word = rnd.choice(WORDS)
        text = f"{word} job {i} from 192.0.2.{i % 250} ok"

        if i % 700 == 3:
            text += " RARE-needle_77"

        if i % 900 == 5:
            text += " Müller said \"hi\" AND NEAR(x) -y ^z a:b [c] {d}"

        rows.append((
            f"2026-12-02 {i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}.000",
            rnd.choice(("INFO", "WARNING", "ERROR", "DEBUG")),
            FILES[i % 3],
            text,
            i + 1,
            None,
        ))

    return rows


ROWS = make_rows()


def new_session(tmp_path, name="app", rows=ROWS):
    session = LogSession.for_app(tmp_path / name)
    session.db.insert(rows)

    return session


@pytest.fixture
def pair(tmp_path):
    """Two sessions with the same rows: one with the index built, one off."""
    on = new_session(tmp_path, "on")
    off = new_session(tmp_path, "off")
    on.db.fts_build_all()
    off.db.use_fts = False
    yield on, off
    on.close()
    off.close()


FILTERS = [
    "alpha", "ALPHA", "RARE-needle_77", "rare-NEEDLE", "needle_77", "rare*77",
    "r?re-needle", "192.0.2.17", "192.0.2.*", "job 17 from", '"job 17 from"',
    "ok", "al", "a*b", "*", "?", "message=*delta job*", "message=alpha job 5*",
    "source=*a.log", "source=*b.log", "level=ERROR", "level=err*", "ERROR",
    "warning", "2026-12-02 00:01", "00:01:0", "alpha OR bravo",
    "alpha AND level=ERROR", "alpha NOT bravo", "NOT alpha", "NOT RARE-needle_77",
    "alpha OR level=ERROR", "(alpha OR bravo) 192.0.2.1", "alpha message!=*job*",
    "message!=*alpha*", "müller", "MÜLLER", "Müller", "Cäse", "source=*Cäse*",
    "cäse", '"hi"', 'said "hi" AND', "AND", "NEAR(x)", "NEAR", "-y", "^z", "a:b",
    "[c]", "{d}", "x'; DROP TABLE logs; --", "\"; --", "100%", "a_b", "\\",
    "OR", "NOT", "ab\"cd", 'ab""cd', "*****", "a*****bcd", "abc*def*ghi",
    "level>=WARNING alpha", 'time>="2026-12-02 00:10:00" RARE-needle_77',
    "line=5", "id=5 alpha", "alpha OR line=5",
]


@pytest.mark.parametrize("order", ["desc", "asc"])
@pytest.mark.parametrize("context", [0, 2])
def test_search_count_and_positions_are_the_same(pair, order, context):
    on, off = pair
    assert on.db.fts_hint() is not None and off.db.fts_hint() is None

    for text in FILTERS:
        a = on.search(text, 0, 400, order, context)
        b = off.search(text, 0, 400, order, context)
        assert a.error == b.error, text
        assert [r["id"] for r in a.rows] == [r["id"] for r in b.rows], text
        assert a.context_capped == b.context_capped, text
        assert on.count(text, context).total == off.count(text, context).total, text

        if a.rows:
            last = a.rows[-1]
            assert (
                on.position_of_row(text, order, last["time"], last["id"], context).index
                == off.position_of_row(text, order, last["time"], last["id"], context).index
            ), text

        assert (
            on.position_of_time(text, "2026-12-02 00:20", order, context).index
            == off.position_of_time(text, "2026-12-02 00:20", order, context).index
        ), text

        # a deeper page too
        assert [r["id"] for r in on.search(text, 5, 50, order, context).rows] == [
            r["id"] for r in off.search(text, 5, 50, order, context).rows
        ], text


def test_the_index_is_really_used_for_a_rare_word(pair):
    on, off = pair
    where, params = on._compile("RARE-needle_77")[:2]
    assert "MATCH" in where and "logs_fts" in where
    assert params[0].startswith('"') and " AND " in params[0]
    assert "MATCH" not in off._compile("RARE-needle_77")[0]
    assert on.count("RARE-needle_77").total == len([r for r in ROWS if "RARE" in r[3]])


def where_of(session, text):
    return session._compile(text)[0]


def test_where_the_index_is_not_used(pair):
    on, _ = pair
    assert "MATCH" not in where_of(on, "NOT RARE-needle_77")
    assert "MATCH" not in where_of(on, "message!=*RARE-needle*")
    assert "MATCH" not in where_of(on, "müller")  # a Unicode needle
    assert "MATCH" not in where_of(on, "ok")  # shorter than 3 characters
    assert "MATCH" not in where_of(on, "a*b?c")  # no literal run of 3
    assert "MATCH" not in where_of(on, "line=5")
    assert "MATCH" not in where_of(on, "level>=WARNING")
    assert "MATCH" not in where_of(on, "level=ERROR")  # the level aliases
    # an OR with a branch that cannot use it uses it nowhere
    assert "MATCH" not in where_of(on, "RARE-needle_77 OR level=ERROR")
    assert "MATCH" not in where_of(on, "RARE-needle_77 OR ok")
    assert where_of(on, "RARE-needle_77 OR needle_77").count("MATCH") == 2
    assert where_of(on, "RARE-needle_77 level=ERROR").count("MATCH") == 1
    assert "MATCH" in where_of(on, "message=*RARE-needle*")
    assert "MATCH" in where_of(on, "NOT x RARE-needle_77")


def test_a_word_that_is_everywhere_is_not_pre_filtered(pair, monkeypatch):
    on, _ = pair
    monkeypatch.setattr(fts_mod, "MAX_CANDIDATES", 100)
    on.db._fts_known.clear()
    assert "MATCH" not in where_of(on, "alpha")  # ~430 rows
    assert "MATCH" in where_of(on, "RARE-needle_77")


# ---- the FTS query text -----------------------------------------------------


@pytest.mark.parametrize(
    "needle, expect",
    [
        ("abc", '"abc"'),
        ("abcd", '"abc" AND "bcd"'),
        ("ab", None),
        ("", None),
        ("a*b?c", None),
        ("abc*xyz", '"abc" AND "xyz"'),
        ("ab?cde", '"cde"'),
        ('ab"c', '"ab""" AND "b""c"'),
        ("aaaa", '"aaa"'),
        ("a\x00bcd\x01efg", '"bcd" AND "efg"'),
        ("NEAR(x)", '"NEA" AND "EAR" AND "AR(" AND "R(x" AND "(x)"'),
    ],
)
def test_match_query_is_quoted_terms_only(needle, expect):
    assert fts_mod.match_query(needle) == expect


def test_match_query_is_capped():
    query = fts_mod.match_query("abcdefghijklmnopqrstuvwxyz0123456789")
    assert query.count(" AND ") == fts_mod.MAX_TERMS - 1


@pytest.mark.parametrize(
    "needle",
    ['"', '""', "a\"b", "NEAR", "NEAR(a b)", "a AND b", "a OR b", "NOT a",
     "-abc", "^abc", "abc:def", "{a b}", "(abc)", "abc*", "col:abc", "a+b+c",
     "'", "a'b'c", "\\", "%%%", "___"],
)
def test_hostile_needles_are_only_text(needle):
    query = fts_mod.match_query(needle.lower())

    if query is None:
        return

    conn = sqlite3.connect(":memory:")
    conn.execute(storage.FTS_CREATE_SQL.replace("content='logs', content_rowid='id', ", ""))
    conn.execute(f"INSERT INTO logs_fts(rowid, {storage.FTS_COLUMNS}) VALUES (1, 'a','b','c', ?)", (needle,))
    found = conn.execute("SELECT rowid FROM logs_fts WHERE logs_fts MATCH ?", (query,)).fetchall()
    assert found == [(1,)]  # parsed as plain terms, and the text itself is found


# ---- unindexed rows, deletes, clear ---------------------------------------


def test_rows_added_after_the_build_are_found(pair):
    on, off = pair
    extra = [("2026-12-03 00:00:01.000", "INFO", "/v/new.log", "fresh RARE-needle_77 row", 1, None)]
    on.db.insert(extra)
    off.db.insert(extra)
    hint = on.db.fts_hint()
    assert hint is not None and hint.upto < on.db.read_query("SELECT MAX(id) FROM logs")[1][0][0]
    assert on.count("RARE-needle_77").total == off.count("RARE-needle_77").total
    ids = [r["id"] for r in on.search("fresh").rows]
    assert ids and ids == [r["id"] for r in off.search("fresh").rows]


def test_a_big_gap_turns_the_index_off_for_the_search(tmp_path, monkeypatch):
    s = new_session(tmp_path)
    s.db.fts_build_all()
    monkeypatch.setattr(storage, "FTS_MAX_UNINDEXED", 10)
    s.db.insert(make_rows(50, seed=9))
    assert s.db.fts_hint() is None
    assert s.count("alpha").ok
    s.close()


def test_reloading_a_source_leaves_no_stale_entries(tmp_path):
    s = new_session(tmp_path)
    s.db.fts_build_all()
    upto = s.db.fts_upto
    ids = {r[0] for r in s.db.query("SELECT id FROM logs WHERE source = ?", (FILES[0],))[1]}
    s.db.delete_source(FILES[0])
    stale = s.db.query(
        "SELECT rowid FROM logs_fts WHERE logs_fts MATCH ?", ('"job"',)
    )[1]
    assert not ({r[0] for r in stale} & ids)  # deleted rows are out of the index
    assert s.db.fts_upto <= upto
    s.db.insert([("2026-12-04 00:00:00.000", "INFO", FILES[0], "again RARE-needle_77", 1, None)])
    s.db.fts_build_all()
    assert s.count("again").total == 1
    expected = len([r for r in ROWS if "RARE-needle_77" in r[3] and r[2] != FILES[0]]) + 1
    assert s.count("RARE-needle_77").total == expected
    s.close()


def test_clear_empties_the_index_and_it_is_rebuilt(tmp_path):
    s = new_session(tmp_path)
    s.db.fts_build_all()
    s.db.clear()
    assert s.db.fts_upto == 0
    assert s.db.query("SELECT COUNT(*) FROM logs_fts WHERE logs_fts MATCH ?", ('"job"',))[1][0][0] == 0
    assert s.count("job").total == 0
    s.db.insert(ROWS[:100])
    assert s.count("RARE-needle_77").total == len([r for r in ROWS[:100] if "RARE" in r[3]])
    s.db.fts_build_all()
    assert s.db.fts_upto == s.db.query("SELECT MAX(id) FROM logs")[1][0][0]
    assert s.count('"job 17 from"').total == 1
    s.close()


def test_a_second_build_is_a_no_op_and_steps_resume(tmp_path):
    s = new_session(tmp_path)
    steps = 0

    while s.db.fts_build_step(chunk=700):
        steps += 1

    assert steps >= 3
    assert s.db.fts_build_step() is False
    assert s.db.fts_upto == len(ROWS)
    assert s.count("RARE-needle_77").total > 0
    s.close()


def test_progress_shows_only_for_a_big_build(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "FTS_SHOW_MIN", 1000)
    s = new_session(tmp_path)
    seen = []

    while True:
        more = s.db.fts_build_step(chunk=500)
        seen.append(s.index_progress())

        if not more:
            break

    assert seen[0] is not None and 0 <= seen[0] < 99
    assert seen[-1] is None
    assert [p for p in seen if p is not None] == sorted(p for p in seen if p is not None)
    s.close()


def test_small_builds_report_nothing(tmp_path):
    s = new_session(tmp_path)
    s.db.fts_build_step(chunk=100)
    assert s.index_progress() is None
    s.close()


# ---- no FTS, switch, failure -----------------------------------------------


def test_without_fts5_nothing_is_built_and_everything_works(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "fts_supported", lambda: False)
    s = new_session(tmp_path)
    assert s.db.fts_capable is False
    assert s.db.fts_active() is False
    assert s.db.fts_build_step() is False
    s.ingest.start_indexing()
    assert s.ingest._index_thread is None
    assert s.db.fts_hint() is None
    assert s.index_progress() is None
    assert "MATCH" not in where_of(s, "RARE-needle_77")
    assert s.count("RARE-needle_77").total == len([r for r in ROWS if "RARE" in r[3]])
    assert s.db.query(
        "SELECT COUNT(*) FROM sqlite_master WHERE name = 'logs_fts'"
    )[1][0][0] == 0
    s.close()


def test_the_switch_stops_building_and_using(tmp_path):
    s = new_session(tmp_path)
    s.db.use_fts = False
    assert s.db.fts_build_step() is False
    assert s.db.fts_hint() is None
    s.db.use_fts = True
    s.db.fts_build_all()
    assert s.db.fts_hint() is not None
    s.db.use_fts = False
    assert s.db.fts_hint() is None
    assert s.count("RARE-needle_77").total > 0
    s.close()


def test_a_failing_index_switches_itself_off_and_searches_go_on(tmp_path):
    s = new_session(tmp_path)
    s.db.fts_build_step(chunk=1000)
    s.db.db.execute("DROP TABLE logs_fts")  # break it from outside
    s.db.db.commit()
    assert s.db.fts_build_step() is False
    assert s.db.fts_capable is False
    assert s.db.fts_hint() is None
    assert s.count("RARE-needle_77").total > 0
    assert s.db.delete_source(FILES[0]) > 0  # deleting still works
    s.db.clear()
    s.close()


def test_an_index_left_by_an_earlier_run_is_dropped(tmp_path):
    first = new_session(tmp_path)
    first.db.fts_build_all()
    path = first.db.db.execute("PRAGMA database_list").fetchone()[2]
    first.close()
    db = storage.Database(path, fast=True, records=True)
    assert db.query(
        "SELECT COUNT(*) FROM sqlite_master WHERE name = 'logs_fts'"
    )[1][0][0] == 0
    assert db.fts_upto == 0
    db.close()


def test_the_index_is_for_the_app_mode_only(tmp_path):
    db = storage.Database(tmp_path / "plain.db")
    assert db.fts_capable is False and db.fts_hint() is None
    db.close()
    db = storage.Database(tmp_path / "fast.db", fast=True)
    assert db.fts_capable is False
    db.close()


# ---- the loader's helper thread ---------------------------------------------


def write_logs(tmp_path, files=2, lines=400):
    names = []

    for f in range(files):
        path = tmp_path / f"f{f}.log"
        path.write_text(
            "\n".join(
                f"2026-12-02 11:{i // 60 % 60:02d}:{i % 60:02d}.000 INFO f{f} entry {i}"
                + (" ZEBRA-77" if i == 11 else "")
                for i in range(lines)
            )
            + "\n",
            encoding="utf-8",
        )
        names.append(str(path))

    return names


def test_the_loader_indexes_after_a_load(tmp_path):
    s = LogSession.for_app(tmp_path / "app")

    try:
        s.ingest.add(write_logs(tmp_path), "Auto Detect")
        assert s.ingest.wait_idle(30)
        thread = s.ingest._index_thread

        if thread is not None:
            thread.join(30)

        last = s.db.query("SELECT MAX(id) FROM logs")[1][0][0]
        assert s.db.fts_upto == last == 800
        assert s.db.fts_hint() is not None
        assert "MATCH" in where_of(s, "ZEBRA-77")
        assert s.count("ZEBRA-77").total == 2
        assert [r["line"] for r in s.search("ZEBRA-77", 0, 10, "asc").rows] == [12, 12]
    finally:
        s.close()


def test_the_index_waits_while_a_load_runs_and_stops_on_close(tmp_path):
    s = LogSession.for_app(tmp_path / "app")
    s.db.insert(ROWS)
    s.ingest._busy = True  # a load is running
    s.ingest.start_indexing()
    assert s.ingest._index_thread is None and s.db.fts_upto == 0
    s.ingest._busy = False
    s.ingest.start_indexing()
    s.ingest._index_thread.join(30)
    assert s.db.fts_upto == len(ROWS)
    s.close()  # also joins and closes without error

    t = LogSession.for_app(tmp_path / "second")
    t.db.insert(ROWS)
    t.ingest.cancel()
    t.ingest.start_indexing()
    assert t.ingest._index_thread is None
    t.close()


def test_new_rows_are_indexed_in_the_next_round(tmp_path):
    s = LogSession.for_app(tmp_path / "app")
    s.db.insert(ROWS[:1000])
    s.ingest.start_indexing()
    s.ingest._index_thread.join(30)
    assert s.db.fts_upto == 1000
    s.db.insert(ROWS[1000:1500])  # like a tail batch
    s.ingest.start_indexing()
    thread = s.ingest._index_thread

    if thread is not None:
        thread.join(30)

    assert s.db.fts_upto == 1500
    s.close()


def test_searching_while_the_index_is_built_never_fails(tmp_path):
    s = LogSession.for_app(tmp_path / "app")
    s.db.insert(make_rows(20000, seed=3))
    errors = []
    stop = threading.Event()

    def searcher():
        while not stop.is_set():
            for text in ("RARE-needle_77", "alpha", "NOT bravo job"):
                result = s.search(text, 0, 50)
                counted = s.count(text)

                if not result.ok or not counted.ok:
                    errors.append((text, result.error, counted.error))

    thread = threading.Thread(target=searcher)
    thread.start()

    try:
        s.db.fts_build_all(chunk=1500)
        s.db.delete_source(FILES[1])
        s.db.insert(make_rows(300, seed=4))
        s.db.fts_build_all(chunk=1500)
    finally:
        stop.set()
        thread.join(30)

    assert errors == []
    off = s.count("RARE-needle_77").total
    s.db.use_fts = False
    assert s.count("RARE-needle_77").total == off
    s.close()


def test_random_filters_agree_with_and_without_the_index(pair):
    on, off = pair
    rnd = random.Random(8)
    atoms = ["alpha", "RARE-needle_77", "192.0.2.1*", "job 1?", "level=ERROR",
             "source=*b.log", "message=*golf*", "delta", "Müller", "x?y", "NEAR",
             "line=7", "ok"]

    def build(depth):
        pick = rnd.random()

        if depth <= 0 or pick < 0.3:
            return rnd.choice(atoms)

        if pick < 0.45:
            return "NOT " + build(depth - 1)

        if pick < 0.55:
            return "(" + build(depth - 1) + ")"

        return build(depth - 1) + rnd.choice([" AND ", " OR ", " "]) + build(depth - 1)

    for _ in range(150):
        text = build(3)
        assert on.count(text).total == off.count(text).total, text
        assert [r["id"] for r in on.search(text, 0, 100).rows] == [
            r["id"] for r in off.search(text, 0, 100).rows
        ], text
