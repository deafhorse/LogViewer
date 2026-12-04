# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Smoke test of the NiceGUI page without a real browser.

Uses NiceGUI's simulated user.  The pytest plugin of NiceGUI is not loaded
(it needs pytest-asyncio, which is not installed); instead the test runs the
simulation itself inside ``asyncio.run`` so no other test is affected.
"""

import asyncio
import csv
import json
import os
import shutil
import threading
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx2
import pytest

pytest.importorskip("nicegui")

from nicegui import ElementFilter, core, run, ui  # noqa: E402
from nicegui.storage import Storage  # noqa: E402
from nicegui.testing.general import nicegui_reset_globals, prepare_simulation  # noqa: E402
from nicegui.testing.user import User  # noqa: E402

from logview.services.events import Event, EventHub  # noqa: E402
from logview.services.session import LogSession  # noqa: E402
from logview.ui import filter_logic, logic, native_dialog  # noqa: E402
from logview.ui import window_dialog as wd  # noqa: E402
from logview.ui.main_page import register_pages  # noqa: E402

DATA = Path(__file__).resolve().parent / "data"


@asynccontextmanager
async def simulated_app(app_dir):
    hub = EventHub()
    session = LogSession.for_app(app_dir, **hub.callbacks())
    storage_dir = Path(tempfile.mkdtemp(prefix="logview-test-storage-"))
    old_storage_path = Storage.path
    Storage.path = storage_dir

    try:
        with nicegui_reset_globals():
            os.environ["NICEGUI_USER_SIMULATION"] = "true"

            try:
                prepare_simulation()
                register_pages(session, hub)
                ui.run(storage_secret="simulated secret")

                async with core.app.router.lifespan_context(core.app):
                    async with httpx2.AsyncClient(
                        transport=httpx2.ASGITransport(core.app),
                        base_url="http://test",
                    ) as client:
                        yield User(client), hub, session
            finally:
                os.environ.pop("NICEGUI_USER_SIMULATION", None)
    finally:
        session.close()
        Storage.path = old_storage_path
        shutil.rmtree(storage_dir, ignore_errors=True)


async def wait_for(check, seconds=10.0):
    end = asyncio.get_event_loop().time() + seconds

    while asyncio.get_event_loop().time() < end:
        if check():
            return True

        await asyncio.sleep(0.1)

    return check()


async def shown_rows(user):
    """The rows the grid would get for its first block (what the browser's
    datasource asks for), through the server side of the datasource."""
    lg = next(iter(user.find(marker="grid").elements)).log_grid
    block = await lg.fetch_block(lg.key, 0, 500)
    return block["rows"]


def label_text(user, marker):
    return next(iter(user.find(marker=marker).elements)).text


async def scenario(app_dir):
    saved_recent = logic.recent_folders()

    try:
        await _scenario(app_dir)
    finally:
        logic._recent_folders[:] = saved_recent


async def _scenario(app_dir):
    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        await user.should_see("Browse...")
        await user.should_see("Open")
        await user.should_see(marker="filter")
        await user.should_see(marker="grid")
        assert len(hub) == 1  # this tab has its own mailbox

        # a bad filter gives a plain message, no crash
        user.find(marker="filter").type("level=ERROR AND").trigger("keydown.enter")
        assert await wait_for(lambda: "ends with AND" in label_text(user, "count"))
        assert "Filter not applied" in label_text(user, "count")

        # a missing path gives a plain message
        user.find(marker="path").type(str(DATA / "no_such_file.log"))
        user.find(marker="open").click()
        assert await wait_for(lambda: "Not found" in label_text(user, "status"))

        # opening a synthetic sample log shows its rows
        user.find(marker="filter").clear()
        user.find(marker="filter").trigger("keydown.enter")
        user.find(marker="path").clear()
        user.find(marker="path").type(str(DATA / "asterisk.log"))
        user.find(marker="open").click()
        ok = await wait_for(lambda: label_text(user, "rows-label") == "11 rows")
        assert ok, (label_text(user, "status"), label_text(user, "count"), label_text(user, "rows-label"))
        rows = await shown_rows(user)
        assert len(rows) == 11
        assert {"time", "level", "file", "message"} <= set(rows[0])
        assert rows[0]["file"] == "asterisk.log"
        assert (rows[0]["time"] or "") >= (rows[-1]["time"] or "")  # newest first
        assert await wait_for(lambda: "Done: 11 rows" in label_text(user, "status"))

        # opening the same file again does not load it twice
        user.find(marker="open").click()
        assert await wait_for(lambda: "already open" in label_text(user, "status"))
        assert len(await shown_rows(user)) == 11

        # a filter narrows the rows
        user.find(marker="filter").clear()
        user.find(marker="filter").type("level=ERROR").trigger("keydown.enter")
        assert await wait_for(lambda: label_text(user, "rows-label").endswith("matching rows"))
        rows = await shown_rows(user)
        assert 0 < len(rows) < 11
        assert all(r["level"] == "ERROR" for r in rows)

        # Clear all empties the grid and the file list
        user.find(marker="filter").clear()
        user.find(marker="filter").trigger("keydown.enter")
        user.find(marker="clear").click()
        assert await wait_for(lambda: label_text(user, "rows-label") == "No rows.")
        assert len(await shown_rows(user)) == 0
        assert session.ingest.sources == []
        assert "0 files open" in label_text(user, "status")

        # the grid asks the server for blocks of rows.  The browser's
        # JavaScript is not run here, so the server side of the datasource is
        # called directly and the calls into the browser are recorded.
        grid_element = next(iter(user.find(marker="grid").elements))
        lg = grid_element.log_grid
        sent = []
        lg._js = sent.append
        assert await wait_for(lambda: label_text(user, "rows-label") == "No rows.")
        session.db.insert(
            [
                (f"2026-12-02 10:{i // 60:02d}:{i % 60:02d}.000", "INFO", "p.log", f"m{i}")
                for i in range(2500)
            ]
        )
        hub.put(Event("refresh"))
        assert await wait_for(lambda: label_text(user, "rows-label") == "2,500 rows"), label_text(user, "rows-label")
        assert lg.total == 2500
        assert any(c.startswith(f"setTotal({lg.element.id}, 2500, true)") for c in sent)

        # newest first by default; a block in the middle and the short last block
        key = lg.key
        block = await lg.fetch_block(key, 0, logic.BLOCK_SIZE)
        assert len(block["rows"]) == logic.BLOCK_SIZE
        assert block["rows"][0]["message"] == "m2499" and block["last"] == -1
        tail = await lg.fetch_block(key, 2400, 2700)
        assert [r["message"] for r in tail["rows"]][0] == "m99" and len(tail["rows"]) == 100
        assert tail["last"] == 2500
        assert await lg.fetch_block(key + 1, 0, 10) is None  # not the current view

        # the browser's request event: answer goes back as a JavaScript call
        sent.clear()
        await lg.on_rows(SimpleNamespace(args={"id": 7, "key": key, "start": 0, "end": 3}))
        assert sent[-1].startswith(f"resolve(7, {key}, [{{") and sent[-1].endswith(", -1)")
        assert '"m2499"' in sent[-1]
        await lg.on_rows(SimpleNamespace(args={"id": 8, "key": key + 5, "start": 0, "end": 3}))
        assert sent[-1] == "fail(8)"
        await lg.on_rows(SimpleNamespace(args={"id": "x"}))  # garbage: ignored
        assert sent[-1] == "fail(8)"

        # the order toggle: oldest first, same count, new view
        sent.clear()
        user.find(marker="order").elements.copy().pop().set_value("asc")
        assert await wait_for(lambda: lg.order == "asc")
        assert lg.key == key + 1
        assert any(c.startswith("reset(") for c in sent)
        block = await lg.fetch_block(lg.key, 0, 2)
        assert [r["message"] for r in block["rows"]] == ["m0", "m1"]
        assert label_text(user, "rows-label") == "2,500 rows"

        # jump to a time (oldest first: row 30 is 10:00:30)
        user.find(marker="jump").type("2026-12-02 10:00:30").trigger("keydown.enter")
        assert await wait_for(
            lambda: f'jump({lg.element.id}, 30, "2026-12-02 10:00:30.000")' in sent
        ), sent
        assert "Jumped to 2026-12-02 10:00:30.000" in label_text(user, "count")

        # a bad time gives a plain message and does not move the grid
        sent.clear()
        user.find(marker="jump").clear()
        user.find(marker="jump").type("25:99").trigger("keydown.enter")
        assert await wait_for(lambda: "not a real time" in label_text(user, "count"))
        assert not any(c.startswith("jump(") for c in sent)

        # Top / Bottom
        user.find(marker="go-top").click()
        user.find(marker="go-bottom").click()
        assert await wait_for(
            lambda: f"top({lg.element.id})" in sent and f"bottom({lg.element.id})" in sent
        )

        # a bad filter leaves filter, view and count as they were
        key = lg.key
        user.find(marker="filter").clear()
        user.find(marker="filter").type("level=ERROR AND").trigger("keydown.enter")
        assert await wait_for(lambda: "Filter not applied" in label_text(user, "count"))
        assert lg.filter == "" and lg.key == key
        assert label_text(user, "rows-label") == "2,500 rows"

        # a filter starts a new view with its own count
        user.find(marker="filter").clear()
        user.find(marker="filter").type("m12").trigger("keydown.enter")
        assert await wait_for(lambda: lg.filter == "m12" and lg.key == key + 1)
        assert await wait_for(
            lambda: label_text(user, "rows-label").endswith("matching rows")
        ), label_text(user, "rows-label")
        assert lg.total == 111  # m12, m120-m129, m1200-m1299
        assert label_text(user, "count") == ""

        # race: a filter is still being checked when the order is toggled; the
        # filter must not be undone.  (Gate the first read of "zz" by hand.)
        gate = threading.Event()
        real_search = session.search

        def gated_search(text, *a, **k):
            if text == "m13" and not gate.is_set():
                gate.wait(5)
            return real_search(text, *a, **k)

        session.search = gated_search
        try:
            first = asyncio.create_task(lg.apply(filter_text="m13"))
            await asyncio.sleep(0.2)
            gate.set()  # (the second call is not held back)
            second = await lg.apply(order="desc")
            _res, _chg, committed = await first
            assert committed is False  # overtaken
            assert second[2] is True
            assert (lg.filter, lg.order) == ("m13", "desc")
        finally:
            session.search = real_search

        # a jump whose answer arrives after the view changed is dropped
        sent.clear()
        jump_gate = threading.Event()
        real_position = session.position_of_time

        def slow_position(*a, **k):
            jump_gate.wait(5)
            return real_position(*a, **k)

        session.position_of_time = slow_position
        try:
            user.find(marker="jump").clear()
            user.find(marker="jump").type("2026-12-02 10:00:30").trigger("keydown.enter")
            await asyncio.sleep(0.3)
            await lg.apply(filter_text="m12")  # new view while the jump is computed
            jump_gate.set()
            await asyncio.sleep(0.5)
            assert not any(c.startswith("jump(") for c in sent), sent
        finally:
            session.position_of_time = real_position
            jump_gate.set()

        # "where is this row now?" (keeps the view on the same row while rows arrive)
        sent.clear()
        row = (await lg.fetch_block(lg.key, 5, 6))["rows"][0]
        await lg.on_locate(
            SimpleNamespace(args={"key": lg.key, "seq": 3, "id": row["id"], "time": row["time"]})
        )
        assert sent == [f"relocate({lg.key}, 3, 5)"], sent
        sent.clear()
        await lg.on_locate(  # a pinned time (after a jump)
            SimpleNamespace(args={"key": lg.key, "seq": 5, "pin": row["time"]})
        )
        assert len(sent) == 1 and sent[0].startswith(f"relocate({lg.key}, 5, ")
        sent.clear()
        await lg.on_locate(  # an old view is ignored
            SimpleNamespace(args={"key": lg.key - 1, "seq": 4, "id": row["id"], "time": row["time"]})
        )
        await lg.on_locate(SimpleNamespace(args={"key": lg.key}))  # garbage
        assert sent == []

        # at most two block reads at once; the rest is told to fail
        release = asyncio.Event()

        async def slow_block(key, start, end):
            await release.wait()
            return {"rows": [], "last": 0}

        real_fetch = lg.fetch_block
        lg.fetch_block = slow_block
        sent.clear()
        try:
            tasks = [
                asyncio.create_task(
                    lg.on_rows(SimpleNamespace(args={"id": n, "key": lg.key, "start": 0, "end": 10}))
                )
                for n in (1, 2, 3)
            ]
            await asyncio.sleep(0.2)
            assert sent == ["fail(3)"]
            release.set()
            await asyncio.gather(*tasks)
            assert sorted(sent) == ["fail(3)", f"resolve(1, {lg.key}, [], 0)", f"resolve(2, {lg.key}, [], 0)"]
            assert lg._inflight == 0
        finally:
            lg.fetch_block = real_fetch

        # a failing read answers fail(id) instead of leaving the grid waiting
        async def broken_block(key, start, end):
            raise RuntimeError("boom")

        lg.fetch_block = broken_block
        sent.clear()
        try:
            await lg.on_rows(SimpleNamespace(args={"id": 9, "key": lg.key, "start": 0, "end": 10}))
            assert sent == ["fail(9)"] and lg._inflight == 0
        finally:
            lg.fetch_block = real_fetch

        # back to all rows, then empty the database: the view restarts
        user.find(marker="filter").clear()
        user.find(marker="filter").trigger("keydown.enter")
        assert await wait_for(lambda: label_text(user, "rows-label") == "2,500 rows")
        await run.io_bound(session.db.clear)
        hub.put(Event("sources_cleared"))
        assert await wait_for(lambda: label_text(user, "rows-label") == "No rows.")

        # during a load the count (and so the scrollbar) follows the database
        # by the clock, although the loader sends no note per batch
        gate = threading.Event()
        real_loaded = session.ingest.on_loaded
        session.ingest.on_loaded = lambda total: (gate.wait(15), real_loaded(total))
        try:
            user.find(marker="path").clear()
            user.find(marker="path").type(str(DATA / "asterisk.log"))
            user.find(marker="open").click()
            assert await wait_for(lambda: label_text(user, "rows-label") == "11 rows")
            session.db.insert([("2026-12-02 11:00:00.000", "INFO", "p.log", "late")] * 100)
            assert await wait_for(
                lambda: label_text(user, "rows-label") == "111 rows", seconds=8
            ), label_text(user, "rows-label")
            assert lg.total == 111
        finally:
            gate.set()
            session.ingest.on_loaded = real_loaded

        assert await wait_for(lambda: "Done:" in label_text(user, "status"))
        user.find(marker="clear").click()
        assert await wait_for(lambda: session.ingest.sources == [])

        # the Explorer-style dialog: type a folder, double click a file
        user.find(marker="path").clear()
        user.find(marker="browse").click()
        await user.should_see(marker="fb-address")
        user.find(marker="fb-address").clear()
        user.find(marker="fb-address").type(str(DATA)).trigger("keydown.enter")

        def dialog_rows():
            return next(iter(user.find(marker="fb-table").elements)).rows

        assert await wait_for(lambda: len(dialog_rows()) == len(list(DATA.iterdir())))
        row = next(r for r in dialog_rows() if r["name"] == "syslog.log")
        assert row["is_dir"] is False and row["size"] and row["modified"]

        user.find(marker="fb-filter").type("*.txt")
        assert await wait_for(lambda: [r["name"] for r in dialog_rows()] == ["mixed.txt"])

        user.find(marker="fb-table").trigger("rowDblclick", row)
        assert await wait_for(lambda: len(session.ingest.sources) == 1)
        assert session.ingest.sources[0].endswith("syslog.log")
        assert logic.recent_folders()[0] == str(DATA)



def test_page_smoke(tmp_path):
    asyncio.run(scenario(tmp_path / "app"))


class _GatedParser:
    """Test parser that waits for ``gate`` after ``stop_at`` rows."""

    name = "Gated"

    def __init__(self, total, stop_at=None):
        self.total, self.stop_at = total, stop_at
        self.reached, self.gate = threading.Event(), threading.Event()

        if stop_at is None:
            self.gate.set()

    def parse(self, line, source):
        return ("2026-12-02 10:00:00.000", "INFO", source, line)

    def parse_lines(self, lines, source):
        for number in range(self.total):
            if number == self.stop_at:
                self.reached.set()
                self.gate.wait(15)

            yield ("2026-12-02 10:00:%02d.000" % (number % 60), "INFO", source, f"row {number}")


async def _cancel_scenario(app_dir, tmp_path):
    parser = _GatedParser(total=40000, stop_at=25000)
    first = tmp_path / "first.log"
    second = tmp_path / "second.log"
    first.write_text("x\n", encoding="utf-8")
    second.write_text("x\n", encoding="utf-8")

    async with simulated_app(app_dir) as (user, hub, session):
        session.parsers.register(parser)
        await user.open("/")
        select = next(iter(user.find(kind=ui.select).elements))
        select.set_value("Gated")
        with user.client:
            cancel = next(iter(ElementFilter(marker="cancel")))

        assert cancel.visible is False  # nothing is loading

        user.find(marker="path").type(str(first))
        user.find(marker="open").click()

        # progress text and the Cancel button follow the loader
        assert await wait_for(lambda: parser.reached.is_set())
        assert await wait_for(lambda: label_text(user, "status").startswith("Loading first.log (1 of 1) - "))
        assert await wait_for(lambda: cancel.visible is True)

        assert session.ingest.busy

        user.find(marker="cancel").click()
        assert await wait_for(lambda: "Cancelling" in label_text(user, "status"))
        parser.gate.set()
        assert await wait_for(lambda: label_text(user, "status").startswith("Cancelled. "))
        status = label_text(user, "status")
        assert "first.log was cut short" in status
        assert await wait_for(lambda: cancel.visible is False)
        loaded_rows = session.db.query("SELECT COUNT(*) FROM logs")[1][0][0]
        assert 0 < loaded_rows < 40000
        assert await wait_for(lambda: label_text(user, "rows-label") == f"{loaded_rows:,} rows")
        assert session.ingest.positions == {}  # the cut file has no saved end position

        # the next load works (the cancel flag is gone)
        parser.total, parser.stop_at = 100, None
        user.find(marker="path").clear()
        user.find(marker="path").type(str(second))
        user.find(marker="open").click()
        assert await wait_for(lambda: "Done: 100 rows" in label_text(user, "status"))
        assert str(second) in session.ingest.positions


def test_cancel_button_and_progress(tmp_path):
    asyncio.run(_cancel_scenario(tmp_path / "app", tmp_path))


def active_line(user):
    """The "Active filter" label (also while it is hidden)."""
    with user.client:
        return next(iter(ElementFilter(marker="active-filter")))


async def _filter_bar_scenario(app_dir):
    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        lg._js = lambda call: None
        rows = []
        MSG = "msg {} " + chr(34) + "q" + chr(34) + " " + chr(92) + " *"  # msg N, a quote, a backslash, a star

        for i in range(60):  # 10:00:00 .. 10:00:59, three levels, two files
            level = ("INFO", "ERROR", "WARNING")[i % 3]
            source = "a.log" if i < 30 else "b.log"
            rows.append((f"2026-12-02 10:00:{i:02d}.000", level, source, MSG.format(i)))

        session.db.insert(rows)
        hub.put(Event("refresh"))
        assert await wait_for(lambda: label_text(user, "rows-label") == "60 rows")

        # one chip per level present, with its row count; one per file
        await user.should_see(marker="level-chip-ERROR")
        await user.should_see(marker="level-chip-INFO")
        await user.should_see(marker="level-chip-WARNING")
        await user.should_see(marker="file-chip-a_log")
        await user.should_see(marker="file-chip-b_log")
        chip = next(iter(user.find(marker="level-chip-ERROR").elements))
        assert chip.text.endswith("20")
        assert lg.filter == ""
        assert not active_line(user).visible

        # clicking a level chip switches that level off; the rows follow
        user.find(marker="level-chip-ERROR").click()
        assert await wait_for(lambda: label_text(user, "rows-label") == "40 matching rows")
        assert lg.filter == 'level!="ERROR"'
        shown = await shown_rows(user)
        assert len(shown) == 40 and all(r["level"] != "ERROR" for r in shown)
        assert label_text(user, "active-filter") == 'Active filter: level!="ERROR"'

        # a file chip as well; the typed filter joins with AND
        user.find(marker="file-chip-b_log").click()
        assert await wait_for(lambda: label_text(user, "rows-label") == "20 matching rows")
        user.find(marker="filter").type("msg").trigger("keydown.enter")
        assert await wait_for(lambda: lg.filter.startswith("(msg) level!="))
        assert all(r["file"] == "a.log" for r in await shown_rows(user))

        # a time range: From (a typed time without a date uses the newest row's date)
        user.find(marker="from").type("10:00:10").trigger("keydown.enter")
        assert await wait_for(lambda: 'time>="2026-12-02 10:00:10.000"' in lg.filter)
        assert await wait_for(lambda: label_text(user, "rows-label") == "13 matching rows")

        # a time that is not a time: plain error, the previous result stays
        before = lg.filter
        user.find(marker="to").type("yesterday").trigger("keydown.enter")
        assert await wait_for(lambda: "Filter not applied" in label_text(user, "count"))
        assert lg.filter == before

        # Clear filters resets everything
        user.find(marker="clear-filters").click()
        assert await wait_for(lambda: label_text(user, "rows-label") == "60 rows")
        assert lg.filter == ""
        assert not active_line(user).visible
        assert (next(iter(user.find(marker="filter").elements)).value or "") == ""

        # "Last 15 min" counts back from the newest row, not from the clock
        user.find(marker="quick-15").click()
        assert await wait_for(lambda: 'time>="2026-12-01 23:' not in lg.filter and "time>=" in lg.filter)
        assert 'time>="2026-12-02 09:45:59.000"' in lg.filter
        assert await wait_for(lambda: label_text(user, "rows-label") == "60 matching rows")
        user.find(marker="clear-filters").click()
        assert await wait_for(lambda: lg.filter == "")

        # right click on a level cell: "Show only this"
        row_id = (await shown_rows(user))[0]["id"]
        level = (await shown_rows(user))[0]["level"]
        with user.client:
            await lg.on_context(SimpleNamespace(args={"id": row_id, "col": "level", "sel": ""}))
        await user.should_see(marker="ctx-only")
        user.find(marker="ctx-only").click()
        assert await wait_for(lambda: lg.filter == f'level="{level}"')  # CHANGED in review: show-only is one positive clause
        assert all(r["level"] == level for r in await shown_rows(user))

        # right click on a message with a hostile selection: the text is quoted
        user.find(marker="clear-filters").click()
        assert await wait_for(lambda: lg.filter == "")
        with user.client:
            await lg.on_context(SimpleNamespace(args={"id": row_id, "col": "message", "sel": 'q" OR level=INFO'}))
        await user.should_see(marker="ctx-hide")
        user.find(marker="ctx-hide").click()
        assert await wait_for(lambda: lg.filter.startswith("NOT message=")), (lg.filter, label_text(user, "count"))
        assert lg.filter.endswith(chr(34))  # one quoted piece, nothing after it
        assert session.search(lg.filter).ok
        assert await wait_for(lambda: label_text(user, "rows-label") != "counting...")

        # garbage from the browser is ignored
        await lg.on_context(SimpleNamespace(args={"id": "x"}))
        await lg.on_context(SimpleNamespace(args={"id": row_id, "col": "no-such-column"}))


def test_filter_bar_page(tmp_path):
    asyncio.run(_filter_bar_scenario(tmp_path / "app"))


async def _rollback_and_race_scenario(app_dir):
    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        lg._js = lambda call: None
        session.db.insert([
            ("2026-12-02 10:00:%02d.000" % i, ("ERROR", "ERR", "INFO")[i % 3], "a.log", f"m{i}")
            for i in range(30)
        ])
        hub.put(Event("refresh"))
        assert await wait_for(lambda: label_text(user, "rows-label") == "30 rows")
        await user.should_see(marker="level-chip-ERROR")
        # ERROR and ERR are one chip
        chip = next(iter(user.find(marker="level-chip-ERROR").elements))
        assert chip.text.endswith("20")

        # show only ERROR (one chip, both spellings)
        user.find(marker="level-chip-INFO").click()
        assert await wait_for(lambda: lg.filter == 'level!="INFO"')
        assert await wait_for(lambda: label_text(user, "rows-label") == "20 matching rows")

        # a typed filter that cannot be read: a chip click is rolled back
        user.find(marker="filter").type("level=ERROR AND")
        user.find(marker="level-chip-ERROR").click()
        assert await wait_for(lambda: "Filter not applied" in label_text(user, "count"))
        assert lg.filter == 'level!="INFO"'
        assert user.find(marker="level-chip-ERROR").elements  # chip still drawn
        assert next(iter(user.find(marker="level-chip-ERROR").elements)).props.get("outline") is None
        user.find(marker="filter").clear()
        user.find(marker="clear-filters").click()
        assert await wait_for(lambda: lg.filter == "")

        # a quick range with an unusable newest time gives a plain note
        session.db.insert([("2026-12-09T10:00:00.000", "INFO", "a.log", "t form")])
        user.find(marker="quick-15").click()
        assert await wait_for(lambda: "cannot be used for a quick range" in label_text(user, "count"))

        # From later than To: a warning, the filter is still applied
        user.find(marker="from").type("2026-12-02 11:00").trigger("keydown.enter")
        user.find(marker="to").type("2026-12-02 10:00").trigger("keydown.enter")
        assert await wait_for(lambda: "later than To" in label_text(user, "count"))


def test_chip_rollback_and_notes(tmp_path):
    asyncio.run(_rollback_and_race_scenario(tmp_path / "app"))


async def _race_scenario(app_dir):
    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        lg._js = lambda call: None
        session.db.insert([
            ("2026-12-02 10:00:%02d.000" % i, "INFO", "a.log", f"m{i}") for i in range(30)
        ])
        hub.put(Event("refresh"))
        assert await wait_for(lambda: label_text(user, "rows-label") == "30 rows")

        gate = threading.Event()
        started = threading.Event()
        real = session.newest_time
        calls = []

        def slow_newest():
            calls.append(1)

            if len(calls) == 1:
                started.set()
                gate.wait(10)  # the first call is held back

            return real()

        session.newest_time = slow_newest
        user.find(marker="from").type("10:00:20")
        first = asyncio.ensure_future(_call_apply(user))
        assert await wait_for(started.is_set)
        user.find(marker="from").clear()
        user.find(marker="from").type("10:00:25")
        await _call_apply(user)  # the newer call finishes first
        gate.set()
        await first
        assert lg.filter == 'time>="2026-12-02 10:00:25.000"'  # the older call did not overwrite it


async def _call_apply(user):
    """Run what Enter in the filter box runs (the page's ``apply_filter``)."""
    box = next(iter(user.find(marker="filter").elements))

    for listener in box._event_listeners.values():
        if listener.type == "keydown.enter":
            with user.client:
                return await listener.handler(None)

    raise AssertionError("no Enter handler on the filter box")


def test_apply_filter_drops_an_overtaken_call(tmp_path):
    asyncio.run(_race_scenario(tmp_path / "app"))


# ---- saved filters and history (3.3b2) ------------------------------------------------


def present(user, marker):
    """True when an element with this marker is on the page."""
    with user.client:
        return bool(list(ElementFilter(marker=marker)))


def visible(user, marker):
    """True when an element with this marker is shown (its parents too)."""
    with user.client:
        return any(
            element.visible and all(parent.visible for parent in element.ancestors())
            for element in ElementFilter(marker=marker)
        )


def chip_of(user, marker):
    return next(iter(user.find(marker=marker).elements))


def history_text(user, index):
    """The visible text of a history menu item (a menu item holds a section)."""
    return chip_of(user, f"history-item-{index}").default_slot.children[0].text


async def type_in_dialog(user, name, ok="name-ok"):
    user.find(marker="name-input").clear()
    user.find(marker="name-input").type(name)
    user.find(marker=ok).click()


async def _saved_filters_scenario(app_dir):
    from logview.services.saved_filters import SavedFilterStore

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        lg._js = lambda call: None
        store = SavedFilterStore(app_dir)
        session.db.insert([
            ("2026-12-02 10:00:%02d.000" % i, ("INFO", "ERROR", "WARNING")[i % 3], "a.log", f"m{i}")
            for i in range(30)
        ])
        hub.put(Event("refresh"))
        assert await wait_for(lambda: label_text(user, "rows-label") == "30 rows")

        # nothing to save yet: a plain note, no dialog
        user.find(marker="save-filter").click()
        assert await wait_for(lambda: "no filter to save" in label_text(user, "count"))

        # save the typed filter under a name
        user.find(marker="filter").type('level="ERROR"').trigger("keydown.enter")
        assert await wait_for(lambda: lg.filter == 'level="ERROR"')
        user.find(marker="save-filter").click()
        await user.should_see(marker="name-input")
        await type_in_dialog(user, "Errors")
        assert await wait_for(lambda: present(user, "saved-chip-Errors"))
        assert [f.name for f in store.load().filters] == ["Errors"]
        assert store.load().filters[0].text == 'level="ERROR"'

        # the same name again: refused, with the offer to replace
        user.find(marker="save-filter").click()
        await user.should_see(marker="name-input")
        await type_in_dialog(user, "errors")
        await user.should_see("already exists")
        assert chip_of(user, "name-replace").visible

        # a name that is free; the combined text (chips + typed) is what is saved
        await type_in_dialog(user, "Errors again")
        assert await wait_for(lambda: present(user, "saved-chip-Errors_again"))
        user.find(marker="clear-filters").click()
        assert await wait_for(lambda: lg.filter == "")
        user.find(marker="level-chip-INFO").click()
        assert await wait_for(lambda: lg.filter == 'level!="INFO"')
        user.find(marker="filter").type("m1").trigger("keydown.enter")
        assert await wait_for(lambda: lg.filter == '(m1) level!="INFO"')
        user.find(marker="save-filter").click()
        await user.should_see(marker="name-input")
        await type_in_dialog(user, "No info m1")
        assert await wait_for(lambda: len(store.load().filters) == 3)
        assert store.load().filters[2].text == '(m1) level!="INFO"'
        user.find(marker="clear-filters").click()
        assert await wait_for(lambda: lg.filter == "")
        assert (chip_of(user, "filter").value or "") == ""
        assert len(store.load().filters) == 3  # Clear filters keeps the saved list

        # warning filter for the combinations below
        user.find(marker="level-chip-ERROR").click()
        user.find(marker="level-chip-INFO").click()
        assert await wait_for(lambda: lg.filter == 'level!="ERROR" level!="INFO"')
        user.find(marker="save-filter").click()
        await user.should_see(marker="name-input")
        await type_in_dialog(user, "Warn")
        assert await wait_for(lambda: present(user, "saved-chip-Warn"))
        user.find(marker="clear-filters").click()
        assert await wait_for(lambda: lg.filter == "")

        # click a saved chip: it is the only one in use (filled), the line shows the text
        user.find(marker="saved-chip-Errors").click()
        assert await wait_for(lambda: lg.filter == '(level="ERROR")')
        assert await wait_for(lambda: label_text(user, "rows-label") == "10 matching rows")
        assert label_text(user, "active-filter") == 'Active filter: (level="ERROR")'
        assert "outline" not in chip_of(user, "saved-chip-Errors").props
        assert chip_of(user, "saved-chip-Warn").props.get("outline") is not None

        # another plain click moves to the other one
        user.find(marker="saved-chip-Warn").click()
        assert await wait_for(lambda: lg.filter == '(level!="ERROR" level!="INFO")')

        # Ctrl + click adds; two active show the Match all / any switch (AND by default)
        assert not present(user, "saved-mode")
        user.find(marker="saved-chip-Errors").trigger("click", {"ctrlKey": True})
        assert await wait_for(
            lambda: lg.filter == '((level!="ERROR" level!="INFO") AND (level="ERROR"))'
        )
        assert await wait_for(lambda: label_text(user, "rows-label") == "No matching rows.")
        user.find(marker="saved-chip-Errors_again").trigger("click", {"shiftKey": True})
        assert await wait_for(lambda: lg.filter.count("AND") == 2)
        user.find(marker="saved-chip-Errors_again").trigger("click", {"shiftKey": True})  # off again
        assert await wait_for(lambda: lg.filter.count("AND") == 1)

        # Match any: OR
        chip_of(user, "saved-mode").set_value("any")
        assert await wait_for(
            lambda: lg.filter == '((level!="ERROR" level!="INFO") OR (level="ERROR"))'
        )
        assert await wait_for(lambda: label_text(user, "rows-label") == "20 matching rows")
        chip_of(user, "saved-mode").set_value("all")
        assert await wait_for(lambda: " AND " in lg.filter)

        # the typed filter and the chips join the saved part with AND
        user.find(marker="filter").type("m4").trigger("keydown.enter")
        assert await wait_for(lambda: lg.filter.startswith("(m4) (("))

        # NOT through the chip's menu: excluded, shown red with the NOT prefix
        user.find(marker="filter").clear()
        user.find(marker="filter").trigger("keydown.enter")
        user.find(marker="saved-chip-Warn").click()  # only Warn
        assert await wait_for(lambda: lg.filter == '(level!="ERROR" level!="INFO")')
        user.find(marker="saved-not-Warn").click()
        assert await wait_for(lambda: lg.filter == 'NOT (level!="ERROR" level!="INFO")')
        assert chip_of(user, "saved-chip-Warn").text == "NOT Warn"
        assert chip_of(user, "saved-chip-Warn").props.get("color") == "negative"
        assert await wait_for(lambda: label_text(user, "rows-label") == "20 matching rows")
        user.find(marker="saved-not-Warn").click()  # take the exclusion off
        assert await wait_for(lambda: lg.filter == '(level!="ERROR" level!="INFO")')
        user.find(marker="saved-chip-Warn").click()  # the only active one: click switches it off
        assert await wait_for(lambda: lg.filter == "")

        # History: typed filters keep their raw text; saved-filter clicks are
        # recorded under the saved names (newest first, no duplicates)
        warn_text = '(level!="ERROR" level!="INFO")'
        assert await wait_for(lambda: store.load().history[0] == warn_text)
        assert await wait_for(lambda: history_text(user, 0) == "Warn")
        state = store.load()
        assert {
            '(level="ERROR")': "Errors",
            warn_text: "Warn",
            '((level!="ERROR" level!="INFO") AND (level="ERROR"))': "Warn + Errors",
            '((level!="ERROR" level!="INFO") OR (level="ERROR"))': "Warn or Errors",
            'NOT (level!="ERROR" level!="INFO")': "NOT Warn",
        }.items() <= state.history_labels.items()
        assert "m4" not in state.history_labels and "m1" not in state.history_labels
        assert all(state.history.count(t) == 1 for t in state.history)

        # a chip click alone adds nothing; a saved-chip click records its name
        before_chip = list(store.load().history)
        user.find(marker="level-chip-INFO").click()
        assert await wait_for(lambda: lg.filter == 'level!="INFO"')
        assert store.load().history == before_chip
        user.find(marker="saved-chip-Errors").click()
        assert await wait_for(lambda: lg.filter == '(level="ERROR") level!="INFO"')
        assert await wait_for(
            lambda: store.load().history[0] == '(level="ERROR") level!="INFO"'
        )
        assert store.load().history_labels['(level="ERROR") level!="INFO"'] == "Errors"
        assert await wait_for(lambda: history_text(user, 0) == "Errors")

        # a typed filter goes on top with its raw text; the same text does not repeat
        pick = 'level="WARNING"'
        user.find(marker="filter").type(pick).trigger("keydown.enter")
        assert await wait_for(lambda: lg.filter.startswith("(" + pick + ")"))
        assert await wait_for(lambda: store.load().history[0] == pick)
        assert store.load().history.count(pick) == 1
        assert pick not in store.load().history_labels
        assert await wait_for(lambda: history_text(user, 0) == pick)

        # choosing a legacy raw-text entry: it goes into the filter box,
        # chips and saved set are cleared, and it moves to the top unchanged
        before_pick = len(store.load().history)
        index = store.load().history.index("m1")
        user.find(marker=f"history-item-{index}").click()
        assert await wait_for(lambda: lg.filter == "m1")
        assert (chip_of(user, "filter").value or "") == "m1"
        assert chip_of(user, "level-chip-INFO").props.get("outline") is None  # chips back on
        assert not present(user, "saved-mode")
        assert chip_of(user, "saved-chip-Errors").props.get("outline") is not None  # no saved in use
        assert await wait_for(lambda: store.load().history[0] == "m1")
        assert len(store.load().history) == before_pick
        assert "m1" not in store.load().history_labels

        # choosing a named entry re-applies its text and keeps its name
        index = store.load().history.index('(level="ERROR")')
        user.find(marker=f"history-item-{index}").click()
        assert await wait_for(lambda: lg.filter == '(level="ERROR")')
        assert (chip_of(user, "filter").value or "") == '(level="ERROR")'
        assert await wait_for(lambda: store.load().history[0] == '(level="ERROR")')
        assert store.load().history_labels['(level="ERROR")'] == "Errors"
        assert await wait_for(lambda: history_text(user, 0) == "Errors")

        # Edit text puts the saved text in the filter box; a chip in use is switched off
        user.find(marker="filter").clear()
        user.find(marker="filter").type("m1").trigger("keydown.enter")
        assert await wait_for(lambda: lg.filter == "m1")
        user.find(marker="saved-chip-Errors").click()
        assert await wait_for(lambda: lg.filter == '(m1) (level="ERROR")')
        user.find(marker="saved-edit-Errors").click()
        assert await wait_for(lambda: (chip_of(user, "filter").value or "") == 'level="ERROR"')
        assert await wait_for(lambda: lg.filter == 'level="ERROR"')  # applied once, not twice
        assert chip_of(user, "saved-chip-Errors").props.get("outline") is not None

        # Rename: keeps the filter in use under its new name
        user.find(marker="clear-filters").click()
        assert await wait_for(lambda: lg.filter == "")
        user.find(marker="saved-chip-Errors").click()
        assert await wait_for(lambda: lg.filter == '(level="ERROR")')
        user.find(marker="saved-rename-Errors").click()
        await user.should_see(marker="name-input")
        await type_in_dialog(user, "Errors only")
        assert await wait_for(lambda: present(user, "saved-chip-Errors_only"))
        assert not present(user, "saved-chip-Errors")
        assert lg.filter == '(level="ERROR")'
        assert "Errors only" in [f.name for f in store.load().filters]

        # Delete asks first; Cancel changes nothing, Delete removes it (and its use)
        user.find(marker="saved-delete-Errors_only").click()
        await user.should_see("cannot be undone")
        with user.client:  # the dialog's Cancel is the newest "Cancel" button on the page
            cancel = max((b for b in ElementFilter(kind=ui.button) if b.text == "Cancel"), key=lambda b: b.id)

        from nicegui import events as nicegui_events

        for listener in list(cancel._event_listeners.values()):
            if listener.type == "click":
                with user.client:
                    nicegui_events.handle_event(
                        listener.handler,
                        nicegui_events.GenericEventArguments(sender=cancel, client=user.client, args=None),
                    )

        await asyncio.sleep(0.3)
        assert "Errors only" in [f.name for f in store.load().filters]
        user.find(marker="saved-delete-Errors_only").click()
        await user.should_see("cannot be undone")
        user.find(marker="delete-ok").click()
        assert await wait_for(lambda: "Errors only" not in [f.name for f in store.load().filters])
        assert await wait_for(lambda: not present(user, "saved-chip-Errors_only"))
        assert await wait_for(lambda: lg.filter == "")  # it was in use: the filter follows


def test_saved_filters_and_history_page(tmp_path):
    asyncio.run(_saved_filters_scenario(tmp_path / "app"))


async def _saved_filters_file_scenario(app_dir):
    """A saved text that no longer compiles, and a damaged file."""
    from logview.core import paths

    app_dir.mkdir(parents=True)
    paths.filters_file(app_dir).write_text(
        '{"version": 1, "filters": ['
        '{"name": "Good", "text": "level=ERROR"},'
        '{"name": "Broken", "text": "level=ERROR AND"}], "history": []}',
        encoding="utf-8",
    )

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        assert await wait_for(lambda: present(user, "saved-chip-Broken"))
        broken = chip_of(user, "saved-chip-Broken")
        assert broken.props.get("disable") is True or "disable" in broken.props
        assert not chip_of(user, "saved-chip-Good").props.get("disable")


def test_saved_filter_that_does_not_compile_is_a_disabled_chip(tmp_path):
    asyncio.run(_saved_filters_file_scenario(tmp_path / "app"))


async def _history_names_file_scenario(app_dir):
    """Named and legacy raw-text history entries loaded from an existing file."""
    from logview.core import paths
    from logview.services.saved_filters import SavedFilterStore

    app_dir.mkdir(parents=True)
    paths.filters_file(app_dir).write_text(
        json.dumps({
            "version": 1,
            "filters": [{"name": "Errors", "text": 'level="ERROR"'}],
            "history": [
                'level="WARNING"',
                {"text": '(level="ERROR")', "label": "Errors"},
            ],
        }),
        encoding="utf-8",
    )
    store = SavedFilterStore(app_dir)

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        lg._js = lambda call: None
        assert await wait_for(lambda: present(user, "history-item-1"))

        # the newest entry is first; the named one shows its label, the legacy one its text
        assert history_text(user, 0) == 'level="WARNING"'
        assert history_text(user, 1) == "Errors"

        # picking the named entry re-applies its text and keeps its name
        user.find(marker="history-item-1").click()
        assert await wait_for(lambda: lg.filter == '(level="ERROR")')
        assert (chip_of(user, "filter").value or "") == '(level="ERROR")'
        assert await wait_for(lambda: store.load().history[0] == '(level="ERROR")')
        assert await wait_for(lambda: history_text(user, 0) == "Errors")
        assert store.load().history_labels['(level="ERROR")'] == "Errors"

        # picking the legacy raw-text entry re-applies it, with no label
        user.find(marker="history-item-1").click()
        assert await wait_for(lambda: lg.filter == 'level="WARNING"')
        assert (chip_of(user, "filter").value or "") == 'level="WARNING"'
        assert await wait_for(lambda: store.load().history[0] == 'level="WARNING"')
        assert 'level="WARNING"' not in store.load().history_labels
        assert await wait_for(
            lambda: history_text(user, 0) == 'level="WARNING"'
        )


def test_named_and_legacy_history_entries_page(tmp_path):
    asyncio.run(_history_names_file_scenario(tmp_path / "app"))


async def _saved_filters_damaged_scenario(app_dir):
    from logview.core import paths

    app_dir.mkdir(parents=True)
    bad = paths.filters_file(app_dir)
    bad.write_text("{this is not json", encoding="utf-8")

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        await user.should_see("filters.json is damaged")
        assert not present(user, "saved-chip-Good")
        await user.should_see("none yet")

    assert bad.read_text(encoding="utf-8") == "{this is not json"  # left as it was


def test_damaged_saved_filters_file_gives_a_notice_and_is_kept(tmp_path):
    asyncio.run(_saved_filters_damaged_scenario(tmp_path / "app"))


async def _context_scenario(app_dir):
    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        calls = []
        lg._js = calls.append
        rows = []

        for i in range(60):  # a.log: 0..29, b.log: 30..59; HIT on rows 10 and 45
            source = "/v/a.log" if i < 30 else "/v/b.log"
            text = f"hit {i}" if i in (10, 45) else f"quiet {i}"
            rows.append((f"2026-12-02 10:00:{i:02d}.000", "INFO", source, text))

        session.db.insert(rows)
        hub.put(Event("refresh"))
        assert await wait_for(lambda: label_text(user, "rows-label") == "60 rows")

        user.find(marker="filter").type("hit").trigger("keydown.enter")
        assert await wait_for(lambda: label_text(user, "rows-label") == "2 matching rows")
        assert lg.context == 0
        assert all("dim" not in r for r in await shown_rows(user))

        # Context 2: every match plus 2 rows before and after it, same file
        context = next(iter(user.find(marker="context").elements))
        context.set_value(2)
        assert await wait_for(lambda: lg.context == 2)
        assert await wait_for(lambda: label_text(user, "rows-label") == "10 matching rows")
        shown = await shown_rows(user)
        assert len(shown) == 10
        assert [bool(r.get("dim")) for r in shown].count(True) == 8  # grey rows
        assert {r["message"] for r in shown if not r.get("dim")} == {"hit 10", "hit 45"}
        assert await wait_for(
            lambda: "(+ 2 entries of context)" in label_text(user, "active-filter")
        )
        assert active_line(user).visible

        context.set_value(5)
        assert await wait_for(lambda: label_text(user, "rows-label") == "22 matching rows")

        # Show in context: right click on a grey row, on a cell that has no filter choices
        grey = next(r for r in await shown_rows(user) if r.get("dim"))
        calls.clear()

        with user.client:
            await lg.on_context(SimpleNamespace(args={"id": grey["id"], "col": "line", "sel": ""}))

        await user.should_see(marker="ctx-show")
        user.find(marker="ctx-show").click()
        assert await wait_for(lambda: lg.filter == "")
        assert await wait_for(lambda: label_text(user, "rows-label") == "60 rows")
        assert (next(iter(user.find(marker="filter").elements)).value or "") == ""
        assert not active_line(user).visible
        assert await wait_for(lambda: any("jump(" in c for c in calls))
        assert any(f"flash(" in c and str(grey["id"]) in c for c in calls)
        jump = next(c for c in calls if "jump(" in c)
        # newest first: the row's position is the number of newer rows
        assert f", {60 - grey['id']}," in jump
        assert "hit" not in label_text(user, "count")


def test_context_selector_and_show_in_context(tmp_path):
    asyncio.run(_context_scenario(tmp_path / "app"))


async def _context_state_scenario(app_dir, monkeypatch):
    from logview.services import session as session_mod

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        calls = []
        lg._js = calls.append
        rows = [
            (f"2026-12-02 10:00:{i:02d}.000", "INFO", "/v/a.log", f"hit {i}" if i in (10, 30) else f"quiet {i}")
            for i in range(50)
        ]
        rows.append((None, "INFO", "/v/a.log", "notime row"))
        session.db.insert(rows)
        hub.put(Event("refresh"))
        assert await wait_for(lambda: label_text(user, "rows-label") == "51 rows")
        context = next(iter(user.find(marker="context").elements))

        # context with no filter: nothing to show, so the view is not reset
        key = lg.key
        context.set_value(2)
        assert await wait_for(lambda: lg.context == 2)
        assert lg.key == key and label_text(user, "rows-label") == "51 rows"

        # a bad typed filter: not applied, and the toggle goes back to its old value
        context.set_value(0)
        assert await wait_for(lambda: lg.context == 0)
        user.find(marker="filter").type("level=").trigger("keydown.enter")
        assert await wait_for(lambda: "Filter not applied" in label_text(user, "count"))
        context.set_value(5)
        assert await wait_for(lambda: context.value == 0)
        assert lg.context == 0

        # a good filter, then context 2: rows follow
        next(iter(user.find(marker="filter").elements)).set_value("hit")
        user.find(marker="filter").trigger("keydown.enter")
        assert await wait_for(lambda: lg.filter == "hit")
        context.set_value(2)
        assert await wait_for(lambda: label_text(user, "rows-label") == "10 matching rows")

        # the filter crosses the cap while rows are added: the view flips to the
        # plain filter, with the note, and flips back when it falls under the cap
        monkeypatch.setattr(session_mod, "CONTEXT_MAX_MATCHES", 3)
        key = lg.key
        session.db.insert([(f"2026-12-02 10:01:0{i}.000", "INFO", "/v/a.log", f"hit more {i}") for i in range(3)])
        hub.put(Event("refresh"))
        assert await wait_for(lambda: lg.capped)
        assert lg.key > key
        assert await wait_for(lambda: label_text(user, "rows-label") == "5 matching rows")
        assert "Context is shown only when" in label_text(user, "count")
        assert not active_line(user).visible  # no context to announce

        # Show in context on a row without a time: filters are kept, a note says why
        monkeypatch.setattr(session_mod, "CONTEXT_MAX_MATCHES", 10_000)
        next(iter(user.find(marker="filter").elements)).set_value("notime")
        user.find(marker="filter").trigger("keydown.enter")
        assert await wait_for(lambda: lg.filter == "notime")
        context.set_value(0)
        assert await wait_for(lambda: lg.context == 0)
        row_id = (await shown_rows(user))[0]["id"]

        with user.client:
            await lg.on_context(SimpleNamespace(args={"id": row_id, "col": "message", "sel": ""}))

        await user.should_see(marker="ctx-show")
        user.find(marker="ctx-show").click()
        assert await wait_for(lambda: "has no time" in label_text(user, "count"))
        assert lg.filter == "notime"
        assert (next(iter(user.find(marker="filter").elements)).value or "") == "notime"


def test_context_view_state(tmp_path, monkeypatch):
    asyncio.run(_context_state_scenario(tmp_path / "app", monkeypatch))


# ---- the 4-zone shell (sidebar, grid, bottom drawer) -----------------------


async def _shell_scenario(app_dir):
    from logview.services.saved_filters import SavedFilterStore

    app_dir.mkdir(parents=True, exist_ok=True)
    SavedFilterStore(app_dir).save("Errors", 'level="ERROR"')

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")

        with user.client:
            sidebar = next(iter(ElementFilter(marker="sidebar")))
            drawer = next(iter(ElementFilter(marker="bottom-drawer")))

        grid = next(iter(user.find(marker="grid").elements))

        # all four zones exist; the sidebar is open and the drawer is hidden
        await user.should_see(marker="toolbar")
        await user.should_see(marker="grid")
        await user.should_see(marker="sidebar-toggle")
        await user.should_see(marker="bottom-drawer-toggle")
        await user.should_see("Open Files")
        await user.should_see("Saved Filters")
        assert sidebar.visible is True
        assert drawer.visible is False
        assert grid.visible is True

        # saved filter chips live in the sidebar
        assert await wait_for(lambda: present(user, "saved-chip-Errors"))
        assert any(el is sidebar for el in chip_of(user, "saved-chip-Errors").ancestors())

        # file chips (Open Files) live in the sidebar too
        session.db.insert([
            ("2026-12-02 10:00:00.000", "INFO", "a.log", "hello"),
            ("2026-12-02 10:00:01.000", "ERROR", "a.log", "boom"),
        ])
        hub.put(Event("refresh"))
        assert await wait_for(lambda: present(user, "file-chip-a_log"))
        assert any(el is sidebar for el in chip_of(user, "file-chip-a_log").ancestors())

        # the sidebar hides (the grid gets the width back) and comes back
        user.find(marker="sidebar-toggle").click()
        assert await wait_for(lambda: not sidebar.visible)
        assert grid.visible is True
        user.find(marker="sidebar-toggle").click()
        assert await wait_for(lambda: sidebar.visible)

        # the drawer starts hidden, opens and closes again without losing the grid
        user.find(marker="bottom-drawer-toggle").click()
        assert await wait_for(lambda: drawer.visible)
        assert grid.visible is True
        user.find(marker="bottom-drawer-toggle").click()
        assert await wait_for(lambda: not drawer.visible)
        assert grid.visible is True
        assert user.find(marker="grid").elements


def test_four_zone_shell_and_toggles(tmp_path):
    asyncio.run(_shell_scenario(tmp_path / "app"))


# ---- native OS dialogs and the in-app fallback (4b; window pickers ADR-0004) -


class FakeWindowPicker:
    """Answers like the desktop window's own pickers; no window opens.

    ``available`` says whether a desktop window "exists": False is browser mode,
    where the page must use the in-app browser without asking any picker.
    """

    def __init__(self):
        self.available = True
        self.files = native_dialog.DialogResult.cancel()
        self.folder = native_dialog.DialogResult.cancel()
        self.save = native_dialog.DialogResult.cancel()
        self.calls = []

    async def pick_files(self, initial_dir=None, title="Open Log Files"):
        self.calls.append(("files", initial_dir, title))
        return self.files

    async def pick_folder(self, initial_dir=None, title="Open Log Folder"):
        self.calls.append(("folder", initial_dir, title))
        return self.folder

    async def pick_save_path(
        self, initial_dir=None, filename="", filetypes=None, title="Export Logs"
    ):
        self.calls.append(("save", initial_dir, filename, filetypes, title))
        return self.save


def install_window_picker(fake):
    """Let ``window_dialog`` answer from ``fake`` (patched, so no window opens).

    Returns the patcher; the test calls ``.stop()`` when it is done.
    """
    patcher = mock.patch.multiple(
        wd,
        is_available=lambda: fake.available,
        pick_files=fake.pick_files,
        pick_folder=fake.pick_folder,
        pick_save_path=fake.pick_save_path,
    )
    patcher.start()

    return patcher


async def _close_open_dialog(user):
    """Click the newest "Cancel" button (the folder dialog's own)."""
    from nicegui import events as nicegui_events

    with user.client:
        cancel = max(
            (b for b in ElementFilter(kind=ui.button) if b.text == "Cancel"),
            key=lambda b: b.id,
        )

    for listener in list(cancel._event_listeners.values()):
        if listener.type == "click":
            with user.client:
                nicegui_events.handle_event(
                    listener.handler,
                    nicegui_events.GenericEventArguments(
                        sender=cancel, client=user.client, args=None
                    ),
                )

    await asyncio.sleep(0.3)


async def _native_dialogs_scenario(app_dir, logs_dir):
    fake = FakeWindowPicker()
    saved_recent = logic.recent_folders()
    logic._recent_folders[:] = []
    window = install_window_picker(fake)

    try:
        async with simulated_app(app_dir) as (user, hub, session):
            await user.open("/")
            lg = next(iter(user.find(marker="grid").elements)).log_grid
            lg._js = lambda call: None
            alpha = str(logs_dir / "alpha.log")
            beta = str(logs_dir / "beta.log")
            ready = label_text(user, "status")

            # Cancel does nothing at all: no load, no note, no dialog.
            fake.files = native_dialog.DialogResult.cancel()
            user.find(marker="open-files").click()
            await asyncio.sleep(0.3)
            assert session.ingest.sources == []
            assert label_text(user, "status") == ready
            assert label_text(user, "count") == ""
            assert not present(user, "fb-table")

            fake.folder = native_dialog.DialogResult.cancel()
            user.find(marker="open-folder").click()
            await asyncio.sleep(0.3)
            assert session.ingest.sources == []
            assert label_text(user, "status") == ready
            assert not present(user, "fb-table")

            # Open Files...: both selected synthetic files load.
            fake.files = native_dialog.DialogResult.picked([alpha, beta])
            user.find(marker="open-files").click()
            assert await wait_for(lambda: len(session.ingest.sources) == 2)
            assert await wait_for(lambda: label_text(user, "rows-label") == "22 rows")
            assert {Path(p).name for p in session.ingest.sources} == {
                "alpha.log",
                "beta.log",
            }
            assert logic.recent_folders()[0] == str(logs_dir)
            assert fake.calls[-1][0] == "files"

            user.find(marker="clear").click()
            assert await wait_for(lambda: session.ingest.sources == [])
            assert await wait_for(lambda: label_text(user, "rows-label") == "No rows.")

            # Open Folder...: the folder is loaded and remembered.
            fake.folder = native_dialog.DialogResult.picked([str(logs_dir)])
            user.find(marker="open-folder").click()
            assert await wait_for(lambda: len(session.ingest.sources) == 2)
            assert await wait_for(lambda: label_text(user, "rows-label") == "22 rows")
            assert logic.recent_folders()[0] == str(logs_dir)
            assert fake.calls[-1][0] == "folder"
            assert fake.calls[-1][1] == str(logs_dir)  # starts in the right folder

            user.find(marker="clear").click()
            assert await wait_for(lambda: session.ingest.sources == [])

            # The window cannot answer: the in-app folder browser opens by itself.
            fake.folder = native_dialog.DialogResult.not_available("no picker")
            user.find(marker="open-folder").click()
            await user.should_see(marker="fb-table")
            await user.should_see(marker="fb-address")
            await _close_open_dialog(user)
            assert not present(user, "fb-table")
            assert session.ingest.sources == []  # the dialog was only cancelled

            # Browser mode (no window): Open Files goes straight to the in-app
            # folder browser, and no window picker is asked.
            fake.available = False
            calls_before = len(fake.calls)
            user.find(marker="open-files").click()
            await user.should_see(marker="fb-table")
            await _close_open_dialog(user)
            assert not present(user, "fb-table")
            assert len(fake.calls) == calls_before
            assert session.ingest.sources == []
    finally:
        window.stop()
        logic._recent_folders[:] = saved_recent


def test_native_open_and_in_app_fallback(tmp_path):
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    shutil.copyfile(DATA / "asterisk.log", logs_dir / "alpha.log")
    shutil.copyfile(DATA / "asterisk.log", logs_dir / "beta.log")
    asyncio.run(_native_dialogs_scenario(tmp_path / "app", logs_dir))


# ---- the Global Library (3.6): settings survive a restart and Clear all ----


async def _global_library_scenario(app_dir):
    from logview.services.saved_filters import SavedFilterStore
    from logview.services.settings import SettingsStore

    saved_recent = logic.recent_folders()
    app_dir.mkdir(parents=True, exist_ok=True)
    SavedFilterStore(app_dir).save("Keep", 'level="ERROR"')
    folder = str(DATA)
    store = SettingsStore(app_dir)

    try:
        async with simulated_app(app_dir) as (user, hub, session):
            await user.open("/")
            with user.client:
                sidebar = next(iter(ElementFilter(marker="sidebar")))
            lg = next(iter(user.find(marker="grid").elements)).log_grid
            lg._js = lambda call: None

            # defaults on a fresh app folder (but the saved filter is there)
            assert sidebar.visible is True
            assert lg.order == "desc"
            assert store.load().notice == ""

            # collapsing the sidebar is remembered
            user.find(marker="sidebar-toggle").click()
            assert await wait_for(lambda: not sidebar.visible)
            assert await wait_for(lambda: store.load().sidebar_visible is False)

            # oldest first is remembered
            user.find(marker="order").elements.copy().pop().set_value("asc")
            assert await wait_for(lambda: lg.order == "asc")
            assert await wait_for(lambda: store.load().sort_order == "asc")

            # opening a log remembers its folder (recent + the browse start)
            user.find(marker="path").type(str(DATA / "asterisk.log"))
            user.find(marker="open").click()
            assert await wait_for(lambda: label_text(user, "rows-label") == "11 rows")
            assert await wait_for(lambda: store.load().recent_folders[:1] == [folder])
            assert store.load().last_dialog_dir == folder

            # Clear all empties the workspace only: the Global Library and the
            # saved filters stay exactly as they are
            user.find(marker="clear").click()
            assert await wait_for(lambda: session.ingest.sources == [])
            state = store.load()
            assert state.recent_folders[0] == folder
            assert state.sidebar_visible is False
            assert state.sort_order == "asc"
            assert state.last_dialog_dir == folder
            assert [f.name for f in SavedFilterStore(app_dir).load().filters] == ["Keep"]

        # the same app folder, a new process: everything is still there
        async with simulated_app(app_dir) as (user, hub, session):
            await user.open("/")
            with user.client:
                sidebar = next(iter(ElementFilter(marker="sidebar")))
            lg = next(iter(user.find(marker="grid").elements)).log_grid
            lg._js = lambda call: None

            assert sidebar.visible is False
            assert lg.order == "asc"
            assert next(iter(user.find(marker="order").elements)).value == "asc"
            # the saved filter is still there (the sidebar itself is collapsed)
            assert await wait_for(lambda: present(user, "saved-chip-Keep"))

            # Browse... opens at the remembered folder and lists it as Recent
            user.find(marker="browse").click()
            await user.should_see(marker="fb-address")
            assert await wait_for(lambda: present(user, "fb-recent-0"))
            assert chip_of(user, "fb-recent-0").text == folder
            assert next(iter(user.find(marker="fb-address").elements)).value == folder

            # Clear all still leaves the Global Library alone
            user.find(marker="fb-cancel").click()
            user.find(marker="clear").click()
            assert await wait_for(lambda: session.ingest.sources == [])
            state = store.load()
            assert state.recent_folders[0] == folder
            assert state.sidebar_visible is False and state.sort_order == "asc"
    finally:
        logic._recent_folders[:] = saved_recent


def test_global_library_survives_restart_and_clear(tmp_path):
    asyncio.run(_global_library_scenario(tmp_path / "app"))


async def _damaged_settings_scenario(app_dir):
    from logview.services.settings import settings_file

    app_dir.mkdir(parents=True)
    bad = settings_file(app_dir)
    bad.write_text("{this is not json", encoding="utf-8")

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        # the page starts with the defaults and says what happened
        await user.should_see("settings.json is damaged")
        with user.client:
            sidebar = next(iter(ElementFilter(marker="sidebar")))
        assert sidebar.visible is True
        assert session.ingest.sources == []

    assert bad.read_text(encoding="utf-8") == "{this is not json"  # left as it was


def test_damaged_settings_file_gives_a_notice_and_is_kept(tmp_path):
    asyncio.run(_damaged_settings_scenario(tmp_path / "app"))


# ---- Export: streaming CSV / JSON through the native Save As (3.7) ---------


def read_csv_rows(path):
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


async def _export_scenario(app_dir, export_dir):
    fake = FakeWindowPicker()
    saved_recent = logic.recent_folders()
    window = install_window_picker(fake)

    try:
        async with simulated_app(app_dir) as (user, hub, session):
            await user.open("/")
            lg = next(iter(user.find(marker="grid").elements)).log_grid
            lg._js = lambda call: None
            session.db.insert(
                [
                    (
                        "2026-12-02 10:00:00.000",
                        "INFO",
                        "/logs/a.log",
                        "=1+1",
                        1,
                        '{"user": "alice"}',
                    ),
                    ("2026-12-02 10:00:01.000", "ERROR", "/logs/a.log", "boom one", 2, None),
                    ("2026-12-02 10:00:02.000", "ERROR", "/logs/b.log", "+cmd", 3, '{"code": 7}'),
                    ("2026-12-02 10:00:03.000", "ERROR", "/logs/b.log", "quiet", 4, None),
                ]
            )
            hub.put(Event("refresh"))
            assert await wait_for(lambda: label_text(user, "rows-label") == "4 rows")

            user.find(marker="filter").type("level=ERROR").trigger("keydown.enter")
            assert await wait_for(lambda: label_text(user, "rows-label") == "3 matching rows")
            user.find(marker="order").elements.copy().pop().set_value("asc")
            assert await wait_for(lambda: lg.order == "asc")

            expected = session.search(lg.filter, order=lg.order).rows
            assert [r["message"] for r in expected] == ["boom one", "+cmd", "quiet"]

            # A cancelled window Save As stays silent and writes nothing.
            fake.save = native_dialog.DialogResult.cancel()
            user.find(marker="export").click()
            await user.should_see(marker="export-format")
            user.find(marker="export-go").click()
            assert await wait_for(lambda: not present(user, "export-format"))
            assert "cancel" not in label_text(user, "status").lower()
            assert list(export_dir.iterdir()) == []

            # CSV: the rows on screen, in the order on screen, formula guarded.
            csv_path = export_dir / "shown.csv"
            fake.save = native_dialog.DialogResult.picked([str(csv_path)])
            user.find(marker="export").click()
            await user.should_see(marker="export-format")
            user.find(marker="export-go").click()
            assert await wait_for(
                lambda: csv_path.is_file()
                and "Exported 3 rows" in label_text(user, "status")
            ), (label_text(user, "status"), label_text(user, "export-status"))
            csv_rows = read_csv_rows(csv_path)
            assert [row["message"] for row in csv_rows] == [
                "boom one",
                "'+cmd",
                "quiet",
            ]
            assert all(row["level"] == "ERROR" for row in csv_rows)
            assert fake.calls[-1][0] == "save"
            assert fake.calls[-1][2].endswith(".csv")
            assert fake.calls[-1][3][0][1] == "*.csv"

            # JSON from the same open dialog.
            json_path = export_dir / "shown.json"
            fake.save = native_dialog.DialogResult.picked([str(json_path)])
            chip_of(user, "export-format").set_value("json")
            user.find(marker="export-go").click()
            assert await wait_for(
                lambda: json_path.is_file()
                and "Exported 3 rows" in label_text(user, "status")
            ), (label_text(user, "status"), label_text(user, "export-status"))
            entries = json.loads(json_path.read_text(encoding="utf-8"))
            assert [entry["message"] for entry in entries] == [
                "boom one",
                "+cmd",
                "quiet",
            ]
            assert entries[1]["extra"] == {"code": 7}
            assert fake.calls[-1][2].endswith(".json")
            assert fake.calls[-1][3][0][1] == "*.json"
            user.find(marker="export-close").click()
            assert await wait_for(lambda: not present(user, "export-format"))

            # Context entries: the checkbox is shown only when context is on,
            # is unchecked by default, and adds the grey rows with match flags.
            context = next(iter(user.find(marker="context").elements))
            context.set_value(2)
            assert await wait_for(lambda: lg.context == 2)
            assert await wait_for(
                lambda: label_text(user, "rows-label") == "4 matching rows"
            )
            context_path = export_dir / "context.csv"
            fake.save = native_dialog.DialogResult.picked([str(context_path)])
            user.find(marker="export").click()
            await user.should_see(marker="export-context")
            assert chip_of(user, "export-context").visible is True
            assert not chip_of(user, "export-context").value
            chip_of(user, "export-context").set_value(True)
            user.find(marker="export-go").click()
            assert await wait_for(lambda: context_path.is_file())
            rows = read_csv_rows(context_path)
            assert len(rows) == 4
            assert [row["match"] for row in rows] == [
                "False",
                "True",
                "True",
                "True",
            ]
            assert rows[0]["message"] == "'=1+1"
    finally:
        window.stop()
        logic._recent_folders[:] = saved_recent


def test_export_csv_and_json_from_the_screen(tmp_path):
    export_dir = tmp_path / "exports"
    export_dir.mkdir()
    asyncio.run(_export_scenario(tmp_path / "app", export_dir))


async def _export_fallback_scenario(app_dir, export_dir):
    fake = FakeWindowPicker()
    window = install_window_picker(fake)

    try:
        async with simulated_app(app_dir) as (user, hub, session):
            await user.open("/")
            lg = next(iter(user.find(marker="grid").elements)).log_grid
            lg._js = lambda call: None
            session.db.insert(
                [
                    ("2026-12-02 10:00:00.000", "INFO", "/logs/a.log", "hello"),
                    ("2026-12-02 10:00:01.000", "ERROR", "/logs/a.log", "boom"),
                ]
            )
            hub.put(Event("refresh"))
            assert await wait_for(lambda: label_text(user, "rows-label") == "2 rows")

            # The window cannot answer: the in-app path box takes over.
            fake.save = native_dialog.DialogResult.not_available("no window picker")
            user.find(marker="export").click()
            await user.should_see(marker="export-format")
            chip_of(user, "export-format").set_value("json")
            user.find(marker="export-go").click()

            await user.should_see(marker="export-path-input")
            target = export_dir / "fallback.json"
            user.find(marker="export-path-input").clear()
            user.find(marker="export-path-input").type(str(target))
            user.find(marker="export-path-ok").click()

            assert await wait_for(
                lambda: target.is_file()
                and "Exported 2 rows" in label_text(user, "status")
            ), (label_text(user, "status"), label_text(user, "export-status"))
            entries = json.loads(target.read_text(encoding="utf-8"))
            assert [entry["message"] for entry in entries] == ["boom", "hello"]

            # Browser mode (no window): the path box opens without asking any window.
            user.find(marker="export-close").click()
            assert await wait_for(lambda: not present(user, "export-format"))
            fake.available = False
            calls_before = len(fake.calls)
            user.find(marker="export").click()
            await user.should_see(marker="export-format")
            user.find(marker="export-go").click()

            await user.should_see(marker="export-path-input")
            csv_target = export_dir / "browser.csv"
            user.find(marker="export-path-input").clear()
            user.find(marker="export-path-input").type(str(csv_target))
            user.find(marker="export-path-ok").click()

            assert await wait_for(lambda: csv_target.is_file())
            assert len(fake.calls) == calls_before  # no window was asked
            rows = read_csv_rows(csv_target)
            assert [row["message"] for row in rows] == ["boom", "hello"]
    finally:
        window.stop()


def test_export_falls_back_to_the_in_app_path_box(tmp_path):
    export_dir = tmp_path / "exports"
    export_dir.mkdir()
    asyncio.run(_export_fallback_scenario(tmp_path / "app", export_dir))


# ---- the persistent Log Store and the resumed Workspace (3.6) -------------


async def _workspace_resume_scenario(app_dir):
    from logview.services.saved_filters import SavedFilterStore
    from logview.services.workspace import WorkspaceState, WorkspaceStore

    # The Global Library: a saved filter that must survive a new Workspace.
    filters = SavedFilterStore(app_dir)
    filters.save("Errors", 'level="ERROR"')
    workspace = WorkspaceStore(app_dir)
    log = DATA / "asterisk.log"

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        await user.should_see("New Workspace")
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        lg._js = lambda call: None

        # Open a synthetic log, then leave a filter, an order and context set.
        user.find(marker="path").type(str(log))
        user.find(marker="open").click()
        assert await wait_for(lambda: label_text(user, "rows-label") == "11 rows")
        user.find(marker="filter").type("level=ERROR").trigger("keydown.enter")
        assert await wait_for(lambda: lg.filter == "level=ERROR")
        assert await wait_for(lambda: label_text(user, "rows-label").endswith("matching rows"))

        chip_of(user, "order").set_value("asc")
        assert await wait_for(lambda: lg.order == "asc")
        chip_of(user, "context").set_value(2)
        assert await wait_for(lambda: lg.context == 2)
        assert await wait_for(lambda: lg.total is not None)
        assert await wait_for(lambda: label_text(user, "rows-label").endswith("matching rows"))

        # The auto-save wrote the whole Workspace (off the event loop).
        def saved():
            state = workspace.load()
            return (
                state.filter_text == "level=ERROR"
                and state.order == "asc"
                and state.context == 2
                and len(state.sources) == 1
                and state.sources[0].path == str(log)
            )

        assert await wait_for(saved), workspace.load()
        assert workspace.load().sources[0].size == log.stat().st_size
        assert workspace.load().sources[0].mtime_ns == log.stat().st_mtime_ns

    # Reopen the app on the same app_dir: the rows are there at once and the
    # filter, order and context come back from the Workspace.
    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        lg._js = lambda call: None

        assert await wait_for(
            lambda: lg.filter == "level=ERROR" and lg.order == "asc" and lg.context == 2
        ), (lg.filter, lg.order, lg.context)
        assert (next(iter(user.find(marker="filter").elements)).value or "") == "level=ERROR"
        assert chip_of(user, "order").value == "asc"
        assert chip_of(user, "context").value == 2
        assert await wait_for(lambda: lg.total is not None)
        counted = await run.io_bound(session.count, lg.filter, lg.context)
        assert counted.ok and lg.total == counted.total
        assert await wait_for(lambda: label_text(user, "rows-label").endswith("matching rows"))
        # rows, count and the restored source list all came from the Log Store
        assert session.count("").total == 11
        assert len(session.ingest.sources) == 1
        assert session.ingest.is_open(str(log))
        rows = await shown_rows(user)
        assert rows and all("level" in row for row in rows)
        assert await wait_for(lambda: present(user, "saved-chip-Errors"))

        # New Workspace: empty Log Store and Workspace, same saved filters and
        # Global Library sort preference ("asc" was saved earlier).
        user.find(marker="clear").click()
        assert await wait_for(lambda: label_text(user, "rows-label") == "No rows.")
        assert session.ingest.sources == []
        assert session.count("").total == 0
        assert lg.filter == "" and lg.order == "asc" and lg.context == 0
        assert await wait_for(lambda: workspace.load().sources == [])
        cleared = workspace.load()
        assert cleared.filter_text == "" and cleared.context == 0 and cleared.sources == []
        kept = SavedFilterStore(app_dir).load().filters
        assert [item.name for item in kept] == ["Errors"]
        assert kept[0].text == 'level="ERROR"'
        assert await wait_for(lambda: present(user, "saved-chip-Errors"))


def test_workspace_and_rows_resume_after_reopen(tmp_path):
    asyncio.run(_workspace_resume_scenario(tmp_path / "app"))


async def _damaged_workspace_scenario(app_dir):
    from logview.services.workspace import workspace_file

    app_dir.mkdir(parents=True)
    workspace_file(app_dir).write_text("{not json", encoding="utf-8")

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        await user.should_see("workspace could not be read")
        # the first auto-save backs the damaged file up and starts a fresh one
        # (the backup is written just before the atomic replace, so both are
        # waited for together; checking them one after the other is racy)
        assert await wait_for(
            lambda: bool(list(app_dir.glob("workspace.json.damaged-*")))
            and workspace_file(app_dir).read_text(encoding="utf-8") != "{not json"
        )


def test_damaged_workspace_file_gives_a_plain_notice(tmp_path):
    asyncio.run(_damaged_workspace_scenario(tmp_path / "app"))


# ---- stale and missing files on Workspace resume (issue #7) ----------------

STALE_A_ROWS = [
    "2026-12-02 10:00:00.000 INFO alpha one",
    "2026-12-02 10:00:01.000 ERROR alpha oldneedle",
    "2026-12-02 10:00:02.000 WARNING alpha two",
]
STALE_B_ROWS = [
    "2026-12-02 10:00:03.000 INFO bravo one",
    "2026-12-02 10:00:04.000 ERROR bravo needle",
]
ROTATED_A_ROWS = [
    "2026-12-02 10:00:00.000 INFO rotated alpha",
    "2026-12-02 10:00:01.000 ERROR rotated needle",
]


def write_log(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def spy_workspace_check(session):
    """Wrap the disk check so a test knows the page has asked (it runs in a
    worker thread, so a thread Event is safe)."""
    called = threading.Event()
    original = session.check_workspace_sources

    def check():
        try:
            return original()
        finally:
            called.set()

    session.check_workspace_sources = check
    return called


async def open_two_logs(user, first, second):
    user.find(marker="path").type(str(first))
    user.find(marker="open").click()
    assert await wait_for(lambda: label_text(user, "rows-label") == "3 rows")
    user.find(marker="path").clear()
    user.find(marker="path").type(str(second))
    user.find(marker="open").click()
    assert await wait_for(lambda: label_text(user, "rows-label") == "5 rows")


async def _stale_unchanged_scenario(app_dir, folder):
    from logview.services.workspace import WorkspaceStore

    first, second = folder / "a.log", folder / "b.log"
    write_log(first, STALE_A_ROWS)
    write_log(second, STALE_B_ROWS)
    workspace = WorkspaceStore(app_dir)

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        lg._js = lambda call: None
        await open_two_logs(user, first, second)
        assert await wait_for(lambda: len(workspace.load().sources) == 2)

    # Reopen with every file exactly as it was: no banner, no missing badge.
    async with simulated_app(app_dir) as (user, hub, session):
        checked = spy_workspace_check(session)
        await user.open("/")
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        lg._js = lambda call: None

        assert await wait_for(checked.is_set)
        await asyncio.sleep(0.2)  # let the page apply the result
        assert await wait_for(lambda: label_text(user, "rows-label") == "5 rows")
        assert visible(user, "stale-banner") is False
        assert not present(user, "file-missing-a_log")
        assert not present(user, "file-missing-b_log")
        assert session.ingest.sources == [str(first), str(second)]


def test_resume_with_unchanged_files_shows_no_stale_banner(tmp_path):
    asyncio.run(_stale_unchanged_scenario(tmp_path / "app", tmp_path))


async def _stale_changed_scenario(app_dir, folder):
    from logview.services.workspace import WorkspaceStore

    first, second = folder / "a.log", folder / "b.log"
    write_log(first, STALE_A_ROWS)
    write_log(second, STALE_B_ROWS)
    workspace = WorkspaceStore(app_dir)

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        lg._js = lambda call: None
        await open_two_logs(user, first, second)
        user.find(marker="filter").type("level=ERROR").trigger("keydown.enter")
        assert await wait_for(lambda: lg.filter == "level=ERROR")
        assert await wait_for(lambda: label_text(user, "rows-label") == "2 matching rows")

        def saved():
            state = workspace.load()
            return (
                state.filter_text == "level=ERROR"
                and len(state.sources) == 2
            )

        assert await wait_for(saved), workspace.load()

    # One of the two files is rotated while the app is closed.
    write_log(first, ROTATED_A_ROWS)

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        lg._js = lambda call: None

        # The resumed rows are on screen at once; the banner names the file.
        assert await wait_for(lambda: visible(user, "stale-banner"))
        assert chip_of(user, "stale-text").text == "Changed on disk: a.log"
        assert await wait_for(lambda: lg.total == 2)
        assert len(await shown_rows(user)) == 2

        user.find(marker="reload-changed").click()
        assert await wait_for(lambda: not visible(user, "stale-banner"))
        assert await wait_for(lambda: session.count("").total == 4)
        # the active filter stayed, and only the changed file was re-read
        assert lg.filter == "level=ERROR"
        assert await wait_for(lambda: lg.total == 2)
        assert session.count("oldneedle").total == 0
        assert session.count("bravo").total == 2

        rows = await shown_rows(user)
        messages = sorted(row["message"] for row in rows)

        assert len(messages) == 2
        assert any("rotated needle" in text for text in messages)
        assert any("bravo needle" in text for text in messages)
        assert [item.status for item in session.check_workspace_sources()] == [
            "unchanged",
            "unchanged",
        ]


def test_resume_after_a_changed_file_reloads_only_that_file(tmp_path):
    asyncio.run(_stale_changed_scenario(tmp_path / "app", tmp_path))


async def _stale_dismissed_scenario(app_dir, folder):
    from logview.services.workspace import WorkspaceStore

    first, second = folder / "a.log", folder / "b.log"
    write_log(first, STALE_A_ROWS)
    write_log(second, STALE_B_ROWS)
    workspace = WorkspaceStore(app_dir)

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        lg._js = lambda call: None
        await open_two_logs(user, first, second)
        assert await wait_for(lambda: len(workspace.load().sources) == 2)

    write_log(first, ROTATED_A_ROWS)

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        assert await wait_for(lambda: visible(user, "stale-banner"))

        user.find(marker="dismiss-stale").click()
        assert await wait_for(lambda: not visible(user, "stale-banner"))
        # the cached rows are still the ones from before the change
        assert session.count("").total == 5
        assert session.count("oldneedle").total == 1
        assert len(await shown_rows(user)) == 5


def test_dismiss_keeps_the_cached_rows_on_screen(tmp_path):
    asyncio.run(_stale_dismissed_scenario(tmp_path / "app", tmp_path))


async def _stale_missing_scenario(app_dir, folder):
    from logview.services.workspace import WorkspaceStore

    first, second = folder / "a.log", folder / "b.log"
    write_log(first, STALE_A_ROWS)
    write_log(second, STALE_B_ROWS)
    workspace = WorkspaceStore(app_dir)

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        lg._js = lambda call: None
        await open_two_logs(user, first, second)
        assert await wait_for(lambda: len(workspace.load().sources) == 2)

    # One file is deleted while the app is closed: its cached rows stay.
    second.unlink()

    async with simulated_app(app_dir) as (user, hub, session):
        checked = spy_workspace_check(session)
        await user.open("/")
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        lg._js = lambda call: None

        assert await wait_for(checked.is_set)
        assert await wait_for(lambda: label_text(user, "rows-label") == "5 rows")
        assert len(await shown_rows(user)) == 5
        assert visible(user, "stale-banner") is False
        assert await wait_for(lambda: present(user, "file-chip-b_log"))
        assert await wait_for(lambda: visible(user, "file-missing-b_log"))

        user.find(marker="remove-missing-b_log").click()
        assert await wait_for(lambda: session.count("").total == 3)
        assert await wait_for(lambda: label_text(user, "rows-label") == "3 rows")
        assert await wait_for(lambda: not present(user, "file-missing-b_log"))
        assert session.ingest.sources == [str(first)]
        assert session.count("bravo").total == 0
        assert session.count("alpha").total == 3
        assert [item.path for item in workspace.load().sources] == [str(first)]


def test_resume_after_a_missing_file_offers_removal(tmp_path):
    asyncio.run(_stale_missing_scenario(tmp_path / "app", tmp_path))


# ---- S1: Studio Shell v2 (welcome, rail, theme, palette, inspector) --------


def toolbar_page(user):
    """The MainPage behind the toolbar (the smoke tests' handle)."""
    return next(iter(user.find(marker="toolbar").elements)).main_page


async def _studio_shell_scenario(app_dir):
    from logview.services.settings import SettingsStore
    from logview.ui.theme import next_theme

    store = SettingsStore(app_dir)

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        page = toolbar_page(user)

        # ---- the empty-state welcome screen is an overlay over the grid --
        await user.should_see(marker="welcome-screen")
        assert visible(user, "welcome-screen") is True
        assert visible(user, "grid") is True  # mounted underneath, never removed
        await user.should_see("Open local log files or folders to start investigating.")
        await user.should_see("Recent Files")
        await user.should_see("Recent Folders")
        await user.should_see("Named Workspaces")
        await user.should_see("Command Palette")

        # ---- the activity rail switches views and toggles the panels ------
        assert page.sidebar.active == "sources"
        assert visible(user, "file-row") is True
        assert visible(user, "saved-row") is True

        user.find(marker="rail-filters").click()
        assert page.sidebar.active == "filters"
        assert visible(user, "saved-row") is True
        assert visible(user, "file-row") is False

        user.find(marker="rail-sources").click()
        assert page.sidebar.active == "sources"
        assert visible(user, "file-row") is True

        # clicking the active rail button collapses / expands the panels
        user.find(marker="rail-sources").click()
        assert await wait_for(lambda: page.sidebar.visible is False)
        user.find(marker="rail-sources").click()
        assert await wait_for(lambda: page.sidebar.visible is True)

        # ---- the theme button cycles and is saved -------------------------
        assert page.theme.mode == "system"
        assert page.theme.dark.value is None

        user.find(marker="theme-toggle").click()
        assert page.theme.mode == "light"
        assert page.theme.dark.value is False
        assert await wait_for(lambda: store.load().theme == "light")

        user.find(marker="theme-toggle").click()
        assert page.theme.mode == "dark"
        assert page.theme.dark.value is True
        assert page.toolbar.theme_button.props.get("icon") == "dark_mode"
        assert await wait_for(lambda: store.load().theme == "dark")

        user.find(marker="theme-toggle").click()
        assert page.theme.mode == "system"
        assert page.theme.dark.value is None
        assert await wait_for(lambda: store.load().theme == "system")

        # ---- the Command Palette: open, search, execute -------------------
        assert len(page.commands.all_commands()) >= 16
        user.find(marker="palette-button").click()
        assert page.palette.is_open is True
        await user.should_see(marker="palette-input")
        assert present(user, "palette-cmd-theme.cycle")

        page.palette.refresh("sidebar")
        assert present(user, "palette-cmd-view.toggle_sidebar")
        assert not present(user, "palette-cmd-theme.cycle")

        user.find(marker="palette-cmd-view.toggle_sidebar").click()
        assert await wait_for(lambda: not page.palette.is_open)
        assert await wait_for(lambda: page.sidebar.visible is False)

        # Enter runs the top result for the typed text
        before = page.theme.mode
        user.find(marker="palette-button").click()
        user.find(marker="palette-input").type("cycle theme")
        user.find(marker="palette-input").trigger("keydown.enter")
        assert await wait_for(lambda: page.theme.mode == next_theme(before))
        assert not page.palette.is_open

        # restore the sidebar for the rest of the scenario
        user.find(marker="rail-sources").click()
        assert await wait_for(lambda: page.sidebar.visible is True)

        # ---- the four-tab inspector drawer --------------------------------
        assert page.bottom_drawer.visible is False
        user.find(marker="status-tab-chart").click()
        assert await wait_for(lambda: page.bottom_drawer.visible is True)
        assert page.bottom_drawer.tabs.value == "chart"
        assert await wait_for(lambda: store.load().drawer_tab == "chart")
        assert visible(user, "bottom-panel-chart") is True

        user.find(marker="status-tab-patterns").click()
        assert await wait_for(lambda: page.bottom_drawer.tabs.value == "patterns")
        user.find(marker="status-tab-sql").click()
        assert await wait_for(lambda: page.bottom_drawer.tabs.value == "sql")
        user.find(marker="status-tab-detail").click()
        assert await wait_for(lambda: page.bottom_drawer.tabs.value == "detail")
        assert visible(user, "bottom-panel-detail") is True

        user.find(marker="bottom-drawer-toggle").click()
        assert await wait_for(lambda: page.bottom_drawer.visible is False)

        # ---- the status bar carries the row count and jump buttons --------
        with user.client:
            rows_el = next(iter(ElementFilter(marker="rows-label")))
            ancestor_markers = {m for a in rows_el.ancestors() for m in a._markers}
        assert "status-bar" in ancestor_markers

        # ---- welcome hides when rows arrive and comes back on New Workspace
        session.db.insert(
            [
                ("2026-12-02 10:00:00.000", "INFO", "a.log", "hello"),
                ("2026-12-02 10:00:01.000", "ERROR", "a.log", "boom"),
                ("2026-12-02 10:00:02.000", "INFO", "a.log", "bye"),
            ]
        )
        hub.put(Event("refresh"))
        assert await wait_for(lambda: label_text(user, "rows-label") == "3 rows")
        assert await wait_for(lambda: visible(user, "welcome-screen") is False)
        assert visible(user, "grid") is True

        user.find(marker="clear").click()
        assert await wait_for(lambda: label_text(user, "rows-label") == "No rows.")
        assert await wait_for(lambda: visible(user, "welcome-screen") is True)
        assert visible(user, "grid") is True

        # ---- an opened file lands in Recent Files and on the welcome card --
        user.find(marker="path").clear()
        user.find(marker="path").type(str(DATA / "asterisk.log"))
        user.find(marker="open").click()
        assert await wait_for(lambda: label_text(user, "rows-label") == "11 rows")
        assert await wait_for(
            lambda: store.load().recent_files[:1] == [str(DATA / "asterisk.log")]
        )
        assert await wait_for(lambda: visible(user, "welcome-screen") is False)

        user.find(marker="clear").click()
        assert await wait_for(lambda: visible(user, "welcome-screen") is True)
        assert present(user, "welcome-recent-file-0")
        assert chip_of(user, "welcome-recent-file-0").text == "asterisk.log"

        # ---- the chosen theme survives a restart --------------------------
        page.theme.set_mode("dark", persist=True)
        assert await wait_for(lambda: store.load().theme == "dark")

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        page = toolbar_page(user)

        assert page.theme.mode == "dark"
        assert page.theme.dark.value is True
        await user.should_see(marker="welcome-screen")


def test_studio_shell_welcome_rail_theme_palette_and_inspector(tmp_path):
    asyncio.run(_studio_shell_scenario(tmp_path / "app"))


async def _palette_arrow_scenario(app_dir):
    """Down arrow keeps its selection when Enter runs the command."""
    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        page = toolbar_page(user)
        assert page.sidebar.visible is True
        assert page.bottom_drawer.visible is False

        user.find(marker="palette-button").click()
        assert page.palette.is_open is True
        user.find(marker="palette-input").type("toggle")

        # The list is ranked by title: drawer, Live Tail, sidebar, order.
        assert [command.id for command in page.palette.results][:4] == [
            "view.toggle_drawer",
            "tail.toggle",
            "view.toggle_sidebar",
            "view.toggle_order",
        ]
        assert page.palette._last_query == "toggle"

        user.find(marker="palette-input").trigger("keydown.down.prevent")
        user.find(marker="palette-input").trigger("keydown.down.prevent")
        assert page.palette.selected == 2

        page.palette.execute_selected()  # Enter must not reset to the top

        assert await wait_for(lambda: page.sidebar.visible is False)
        assert page.bottom_drawer.visible is False  # the first item was not run
        assert page.palette.is_open is False


def test_palette_down_arrow_runs_the_selected_command(tmp_path):
    asyncio.run(_palette_arrow_scenario(tmp_path / "app"))


async def _splitter_debounce_scenario(app_dir):
    """A drag writes the final width / height once, not every tick."""
    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        page = toolbar_page(user)
        calls = []
        page.settings.set_sidebar_width = lambda width: calls.append(
            ("sidebar", width)
        )
        page.settings.set_drawer_height = lambda height: calls.append(
            ("drawer", height)
        )

        with user.client:
            page.sidebar_resized(SimpleNamespace(value=300))
            page.sidebar_resized(SimpleNamespace(value=310))
            page.sidebar_resized(SimpleNamespace(value=320))

        page.bottom_drawer.set_visible(True)

        with user.client:
            page.drawer_resized(SimpleNamespace(value=300))
            page.drawer_resized(SimpleNamespace(value=320))

        await asyncio.sleep(0.5)

        assert ("sidebar", 300) not in calls and ("sidebar", 310) not in calls
        assert calls.count(("sidebar", 320)) == 1
        assert ("drawer", 300) not in calls
        assert calls.count(("drawer", 320)) == 1
        assert page._sidebar_save_timer is None
        assert page._drawer_save_timer is None


def test_splitter_resize_saves_are_debounced(tmp_path):
    asyncio.run(_splitter_debounce_scenario(tmp_path / "app"))


# ---- S6: the interactive ECharts timeline ---------------------------------


async def _timeline_panel_scenario(app_dir):
    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        page = toolbar_page(user)
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        calls = []
        lg._js = calls.append

        session.db.insert(
            [
                (
                    f"2026-12-02 10:00:0{i}.000",
                    ("INFO", "ERROR", "WARNING")[i % 3],
                    "a.log",
                    f"message {i}",
                )
                for i in range(6)
            ]
        )
        hub.put(Event("refresh"))
        assert await wait_for(lambda: label_text(user, "rows-label") == "6 rows")

        # opening the Timeline tab reads the timeline and shows the summary
        user.find(marker="status-tab-chart").click()
        assert await wait_for(lambda: page.bottom_drawer.visible is True)
        assert page.bottom_drawer.tabs.value == "chart"
        assert await wait_for(
            lambda: "timed rows" in label_text(user, "chart-summary")
        ), label_text(user, "chart-summary")
        assert "1 s buckets" in label_text(user, "chart-summary")
        assert visible(user, "chart-panel") is True

        chart_element = next(iter(user.find(marker="timeline-chart").elements))
        buckets = chart_element.options["xAxis"]["data"]
        assert buckets == [f"2026-12-02 10:00:0{i}" for i in range(6)]
        assert [series["name"] for series in chart_element.options["series"]] == [
            "INFO",
            "WARNING",
            "ERROR",
        ]

        # a bar click jumps the grid to that bucket and pins it
        calls.clear()
        with user.client:
            await page.chart_panel.handle_bar_click("2026-12-02 10:00:02")

        assert any(call.startswith("jump(") for call in calls), calls
        assert await wait_for(
            lambda: "Jumped to 2026-12-02 10:00:02.999"
            in label_text(user, "count")
        ), label_text(user, "count")
        assert (next(iter(user.find(marker="jump").elements)).value) == (
            "2026-12-02 10:00:02"
        )

        # a brush range fills From / To and applies the filter
        with user.client:
            await page.chart_panel.handle_range_select(
                "2026-12-02 10:00:01", "2026-12-02 10:00:03"
            )

        assert await wait_for(lambda: lg.filter != "")
        assert 'time>="2026-12-02 10:00:01.000"' in lg.filter
        assert 'time<="2026-12-02 10:00:03.999"' in lg.filter
        assert next(iter(user.find(marker="from").elements)).value == (
            "2026-12-02 10:00:01"
        )
        assert next(iter(user.find(marker="to").elements)).value == (
            "2026-12-02 10:00:03"
        )
        assert await wait_for(
            lambda: label_text(user, "rows-label") == "3 matching rows"
        ), label_text(user, "rows-label")

        # Reset time range clears both boxes and shows everything again
        user.find(marker="chart-reset-zoom").click()
        assert await wait_for(lambda: lg.filter == "")
        assert (next(iter(user.find(marker="from").elements)).value or "") == ""
        assert (next(iter(user.find(marker="to").elements)).value or "") == ""
        assert await wait_for(lambda: label_text(user, "rows-label") == "6 rows")

        # a theme switch redraws the chart with the dark text colour
        page.theme.set_mode("dark")
        assert await wait_for(
            lambda: chart_element.options["yAxis"]["splitLine"]["lineStyle"][
                "color"
            ]
            == "#2d3945"
        ), chart_element.options["yAxis"]["splitLine"]["lineStyle"]["color"]


def test_timeline_panel_click_brush_and_theme(tmp_path):
    asyncio.run(_timeline_panel_scenario(tmp_path / "app"))


# ---- the SQL console (Lane D, S8) --------------------------------------


async def _sql_console_scenario(app_dir):
    from logview.core.sql_console import STARTER_RECIPES

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        page = toolbar_page(user)

        session.db.insert(
            [
                ("2026-12-02 10:00:00.000", "INFO", "synthetic-ui.log", "started", 1, None),
                ("2026-12-02 10:00:01.000", "ERROR", "synthetic-ui.log", "timeout", 2, None),
                ("2026-12-02 10:00:02.000", "WARNING", "synthetic-ui.log", "slow", 3, None),
                ("2026-12-02 10:00:03.000", "ERROR", "synthetic-ui.log", "boom", 4, None),
            ]
        )
        hub.put(Event("refresh"))
        assert await wait_for(lambda: label_text(user, "rows-label") == "4 rows")

        # ---- the panel is mounted in the SQL drawer tab -------------------
        user.find(marker="status-tab-sql").click()
        assert await wait_for(lambda: page.bottom_drawer.tabs.value == "sql")
        assert present(user, "sql-panel")
        assert present(user, "sql-editor")
        assert present(user, "sql-run")
        assert present(user, "sql-cap")
        assert present(user, "sql-export")
        assert visible(user, "sql-stop") is False
        assert present(user, "sql-recipe-errors-by-file")

        # ---- the editor follows the page light / dark mode ----------------
        page.theme.set_mode("dark")
        assert page.sql_panel.editor.theme == "basicDark"
        page.theme.set_mode("system")
        assert page.sql_panel.editor.theme == "basicLight"

        for recipe in STARTER_RECIPES:
            assert present(user, f"sql-recipe-{recipe.id}")

        # ---- a recipe click loads and runs it -----------------------------
        user.find(marker="sql-recipe-recent-errors").click()
        assert await wait_for(lambda: page.sql_panel.last_result is not None)

        result = page.sql_panel.last_result
        assert result.error is None
        assert result.columns[0] == "id"
        assert sorted(row[2] for row in result.rows) == ["ERROR", "ERROR"]
        assert "rows" in label_text(user, "sql-status")
        assert "ms" in label_text(user, "sql-status")
        assert visible(user, "sql-results") is True

        # ---- the row cap select changes the limit -------------------------
        assert page.sql_panel.row_cap() == 1000
        page.sql_panel.cap_select.set_value(5000)
        assert page.sql_panel.row_cap() == 5000

        # ---- clicking a result row jumps and flashes the main grid --------
        calls = []
        page.log_grid._js = calls.append
        row_id = result.rows[0][0]

        with user.client:
            jumped = await page.sql_panel.handle_row_click({"id": row_id})

        assert jumped is True
        assert any(call.startswith("jump(") for call in calls)
        assert any(call.startswith("flash(") for call in calls)
        assert f"Jumped to log entry {row_id}" in label_text(user, "sql-status")
        assert f"Jumped to log entry {row_id}" in label_text(user, "count")

        # ---- a result exports as a CSV download ---------------------------
        with user.client:
            page.sql_panel.export_csv()

        assert "Exported" in label_text(user, "sql-status")

        # ---- a row hidden by the active filter gets a clear note ----------
        info_id = session.search("level=INFO").rows[0]["id"]
        previous_filter, previous_key = page.log_grid.filter, page.log_grid.key
        page.log_grid.filter = "level=ERROR"
        page.log_grid.key += 1

        try:
            with user.client:
                hidden = await page.jump_to_row_id(info_id)
        finally:
            page.log_grid.filter = previous_filter
            page.log_grid.key = previous_key

        assert hidden is False
        assert "hidden by the active filter" in label_text(user, "count")

        # ---- a refused statement gives a plain status, no crash -----------
        previous = page.sql_panel.last_result
        page.sql_panel.editor.set_value("PRAGMA journal_mode=DELETE")
        user.find(marker="sql-run").click()
        assert await wait_for(
            lambda: page.sql_panel.last_result is not previous
            and page.sql_panel.last_result.error
        )
        assert "read-only" in label_text(user, "sql-status")
        assert session.db.query("PRAGMA journal_mode")[1][0][0] == "wal"


def test_sql_console_recipe_and_click_through(tmp_path):
    asyncio.run(_sql_console_scenario(tmp_path / "app"))


# ---- S2: pinned lenses and saved Named Workspaces -------------------------


async def _s2_lenses_and_named_workspaces_scenario(app_dir):
    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        page = toolbar_page(user)

        # a real synthetic log gives rows to save
        user.find(marker="path").clear()
        user.find(marker="path").type(str(DATA / "asterisk.log"))
        user.find(marker="open").click()
        assert await wait_for(lambda: label_text(user, "rows-label") == "11 rows")

        # a filter in the box, then pinned as a lens
        user.find(marker="filter").clear()
        user.find(marker="filter").type("level=ERROR").trigger("keydown.enter")
        assert await wait_for(
            lambda: label_text(user, "rows-label").endswith("matching rows")
        )
        user.find(marker="pin-lens").click()
        await user.should_see(marker="lens-name-input")
        user.find(marker="lens-name-input").clear()
        user.find(marker="lens-name-input").type("Errors")
        user.find(marker="lens-name-save").click()

        assert await wait_for(lambda: page.lenses and page.lenses[0]["name"] == "Errors")
        safe = filter_logic.marker_name(page.lenses[0]["id"])
        assert await wait_for(lambda: present(user, f"lens-item-{safe}"))

        # the live match count replaces the "..." badge
        assert await wait_for(
            lambda: label_text(user, f"lens-count-{safe}") not in ("", "...")
        )
        assert label_text(user, f"lens-count-{safe}").replace(",", "").isdigit()

        # a lens applies its filter text with one click
        user.find(marker="clear-filters").click()
        assert await wait_for(lambda: label_text(user, "rows-label") == "11 rows")
        user.find(marker=f"lens-item-{safe}").click()
        assert await wait_for(
            lambda: (next(iter(user.find(marker="filter").elements)).value or "")
            == "level=ERROR"
        )
        assert await wait_for(
            lambda: label_text(user, "rows-label").endswith("matching rows")
        )

        # unpin removes the row and the Workspace saves the shorter list
        user.find(marker=f"lens-unpin-{safe}").click()
        assert await wait_for(lambda: page.lenses == [])
        assert not present(user, f"lens-item-{safe}")

        # Save Workspace As... snapshots rows + filter under a name
        user.find(marker="workspace-save-as").click()
        await user.should_see(marker="workspace-name-input")
        user.find(marker="workspace-name-input").clear()
        user.find(marker="workspace-name-input").type("S2 Investigation")
        user.find(marker="workspace-name-save").click()
        assert await wait_for(lambda: len(page.named_list) == 1)
        assert page.named_list[0].name == "S2 Investigation"
        saved_id = page.named_list[0].id
        safe_ws = filter_logic.marker_name(saved_id)

        # New Workspace: empty grid, welcome card for the saved one
        user.find(marker="clear").click()
        assert await wait_for(lambda: label_text(user, "rows-label") == "No rows.")
        assert await wait_for(lambda: visible(user, "welcome-screen") is True)
        assert present(user, f"workspace-card-{safe_ws}")
        assert (
            chip_of(user, f"workspace-card-{safe_ws}") is not None
        )

        # Open restores the saved rows and the saved filter
        user.find(marker=f"workspace-open-{safe_ws}").click()
        assert await wait_for(
            lambda: (next(iter(user.find(marker="filter").elements)).value or "")
            == "level=ERROR"
        )
        assert await wait_for(
            lambda: label_text(user, "rows-label").endswith("matching rows")
        )
        rows = await shown_rows(user)

        assert rows and all(row["level"] == "ERROR" for row in rows)
        assert page.workspace_name == "S2 Investigation"
        assert page.workspace_id == saved_id
        assert await wait_for(lambda: visible(user, "welcome-screen") is False)

        # New Workspace from a named one leaves that saved snapshot intact
        user.find(marker="clear").click()
        assert await wait_for(lambda: label_text(user, "rows-label") == "No rows.")
        assert await wait_for(lambda: page.workspace_id == "")

        import sqlite3

        connection = sqlite3.connect(str(app_dir / "workspaces" / f"{saved_id}.db"))

        try:
            assert connection.execute("SELECT COUNT(*) FROM logs").fetchone()[0] == 11
        finally:
            connection.close()


def test_s2_pinned_lenses_and_named_workspaces(tmp_path):
    asyncio.run(_s2_lenses_and_named_workspaces_scenario(tmp_path / "app"))


async def _s2_file_color_dot_scenario(app_dir):
    from logview.core import colors
    from logview.services.workspace import WorkspaceStore

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        page = toolbar_page(user)
        source = "C:/logs/colour.log"
        session.db.insert(
            [
                ("2026-12-02 10:00:00.000", "INFO", source, "hello"),
                ("2026-12-02 10:00:01.000", "ERROR", source, "boom"),
            ]
        )
        hub.put(Event("refresh"))
        assert await wait_for(lambda: present(user, "file-chip-colour_log"))
        assert present(user, "file-color-colour_log")

        rows = await shown_rows(user)
        first = rows[0]["file_color"]

        assert colors.is_valid_hex_color(first)
        assert first == colors.file_color(source)

        # the File column carries the 4 px tag style
        from logview.ui.main_page import COLUMNS

        file_column = next(
            column for column in COLUMNS if column["headerName"] == "File"
        )

        assert "borderLeft" in file_column[":cellStyle"]

        # clicking the dot cycles the palette colour and saves it
        user.find(marker="file-color-colour_log").click()
        expected = colors.next_file_color(first)

        assert await wait_for(lambda: page.file_colors.get(source) == expected)
        assert await wait_for(
            lambda: WorkspaceStore(app_dir).load().file_colors.get(source) == expected
        )
        rows = await shown_rows(user)
        assert rows[0]["file_color"] == expected


def test_s2_per_file_colour_dot_cycles_and_saves(tmp_path):
    asyncio.run(_s2_file_color_dot_scenario(tmp_path / "app"))

# ---- S7: the Patterns panel ("Noise Killer" and "What's New?") -------------


async def _patterns_panel_scenario(app_dir):
    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        page = toolbar_page(user)
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        calls = []
        lg._js = calls.append

        rows = []

        for i in range(12):
            rows.append(
                (
                    f"2026-12-02 10:00:{i:02d}.000",
                    "ERROR",
                    "a.log",
                    f"Connection to 192.0.2.10:5060 failed after {i + 3} tries",
                )
            )

        for i in range(8):
            rows.append(
                (
                    f"2026-12-02 10:01:{i:02d}.000",
                    "INFO",
                    "a.log",
                    f"User {1000 + i} logged in",
                )
            )

        for i in range(3):
            rows.append(
                (f"2026-12-02 10:02:{i:02d}.000", "INFO", "a.log", "OK")
            )

        session.db.insert(rows)
        hub.put(Event("refresh"))
        assert await wait_for(lambda: label_text(user, "rows-label") == "23 rows")

        # opening the Patterns tab scans the rows and groups their templates
        user.find(marker="status-tab-patterns").click()
        assert await wait_for(lambda: page.bottom_drawer.visible is True)
        assert page.bottom_drawer.tabs.value == "patterns"
        assert await wait_for(
            lambda: "23 rows" in label_text(user, "patterns-summary")
            and "3 patterns" in label_text(user, "patterns-summary")
        ), label_text(user, "patterns-summary")
        assert visible(user, "patterns-panel") is True
        assert visible(user, "patterns-list") is True
        await user.should_see(marker="pattern-row-0")
        assert label_text(user, "pattern-template-0") == (
            "Connection to <IP>:<PORT> failed after <NUM> tries"
        )
        assert label_text(user, "pattern-template-1") == "User <NUM> logged in"

        # "OK" is too generic to mute: its button is disabled with the reason
        generic = chip_of(user, "pattern-mute-2")
        assert generic.props.get("disable") is True or "disable" in generic.props

        # Sample jumps the grid to a real row of the first pattern
        calls.clear()
        user.find(marker="pattern-sample-0").click()
        assert await wait_for(
            lambda: any(call.startswith("jump(") for call in calls)
        ), calls
        assert any(call.startswith("flash(") for call in calls), calls

        # Mute appends the NOT clause and hides exactly those rows
        user.find(marker="pattern-mute-0").click()
        assert await wait_for(
            lambda: lg.filter
            == 'message!="Connection to *:* failed after * tries"'
        ), lg.filter
        assert page.extras == [
            'message!="Connection to *:* failed after * tries"'
        ]
        assert await wait_for(
            lambda: label_text(user, "rows-label") == "11 matching rows"
        )
        shown = await shown_rows(user)
        assert len(shown) == 11
        assert all("Connection to" not in row["message"] for row in shown)
        assert await wait_for(
            lambda: "11 rows" in label_text(user, "patterns-summary")
        ), label_text(user, "patterns-summary")

        # clear the mute and the data, then build a clean before / after set
        user.find(marker="clear-filters").click()
        assert await wait_for(lambda: lg.filter == "")
        await run.io_bound(session.db.clear)
        hub.put(Event("sources_cleared"))
        assert await wait_for(lambda: label_text(user, "rows-label") == "No rows.")

        window_rows = []

        for i in range(5):
            window_rows.append(
                (
                    f"2026-12-02 09:00:{i:02d}.000",
                    "INFO",
                    "a.log",
                    "heartbeat from 192.0.2.5 ok",
                )
            )

        for i in range(5):
            window_rows.append(
                (
                    f"2026-12-02 09:01:{i:02d}.000",
                    "INFO",
                    "a.log",
                    "old task finished",
                )
            )

        for i in range(15):
            window_rows.append(
                (
                    f"2026-12-02 10:30:{i:02d}.000",
                    "INFO",
                    "a.log",
                    "heartbeat from 192.0.2.5 ok",
                )
            )

        for i in range(6):
            window_rows.append(
                (
                    f"2026-12-02 10:31:{i:02d}.000",
                    "INFO",
                    "a.log",
                    f"brand new event with marker {i + 7}",
                )
            )

        session.db.insert(window_rows)
        hub.put(Event("refresh"))
        assert await wait_for(lambda: label_text(user, "rows-label") == "31 rows")

        # What's New? compares before / after the split time
        chip_of(user, "patterns-mode").set_value("diff")
        assert await wait_for(lambda: visible(user, "patterns-diff-panel") is True)
        assert visible(user, "patterns-list") is False

        user.find(marker="patterns-split-time").type("2026-12-02 10:30")
        user.find(marker="patterns-compare").click()
        assert await wait_for(
            lambda: "1 new" in label_text(user, "patterns-diff-summary")
            and "1 spiking" in label_text(user, "patterns-diff-summary")
            and "1 disappeared" in label_text(user, "patterns-diff-summary")
        ), label_text(user, "patterns-diff-summary")

        await user.should_see("New in Incident")
        await user.should_see("Spiking (3×+)")
        await user.should_see("Disappeared")
        await user.should_see("brand new event with marker <NUM>")
        await user.should_see("heartbeat from <IP> ok")
        await user.should_see("old task finished")

        # the diff's Mute button works on the live filter too
        user.find(marker="pattern-diff-mute-new-0").click()
        assert await wait_for(
            lambda: lg.filter == 'message!="brand new event with marker *"'
        ), lg.filter
        assert await wait_for(
            lambda: label_text(user, "rows-label") == "25 matching rows"
        )


def test_patterns_panel_mute_and_whats_new(tmp_path):
    asyncio.run(_patterns_panel_scenario(tmp_path / "app"))


# ---- S3: Smart Detail Inspector and Safe-Share export -----------------------


async def _detail_inspector_scenario(app_dir, export_dir):
    fake = FakeWindowPicker()
    window = install_window_picker(fake)
    message = (
        "=CMD(192.0.2.10:5060)\r\n"
        "Call-ID: C-0000000a1b2c3d4e\r\n"
        "Status: SIP/2.0 486 Busy Here\r\n"
        "password=hunter2\r\n"
        'payload {"code": 7, "user": "alice"}'
    )

    try:
        async with simulated_app(app_dir) as (user, hub, session):
            await user.open("/")
            page = toolbar_page(user)
            lg = page.log_grid
            lg._js = lambda call: None
            session.db.insert(
                [
                    (
                        "2026-12-02 10:00:00.000",
                        "ERROR",
                        "/logs/a.log",
                        message,
                        1,
                        '{"token": "abc", "host": "198.51.100.7"}',
                    ),
                    (
                        "2026-12-02 10:00:01.000",
                        "INFO",
                        "/logs/b.log",
                        "other row from 203.0.113.5",
                        2,
                        None,
                    ),
                ]
            )
            hub.put(Event("refresh"))
            assert await wait_for(lambda: label_text(user, "rows-label") == "2 rows")

            first = session.search("", order="asc").rows[0]

            with user.client:
                row = await page.select_row(first["id"])

            assert row is not None
            await user.should_see(marker="detail-pane")
            assert present(user, "detail-structured")
            assert label_text(user, "detail-message") == message
            assert "Line: 1" in label_text(user, "detail-line")
            assert "Time: 2026-12-02 10:00:00.000" in label_text(user, "detail-time")

            # entities: the IP:port is the first one in the message
            assert present(user, "detail-entity-0")
            assert present(user, "detail-entity-1")
            assert "192.0.2.10:5060" in chip_of(user, "detail-entity-0").text
            assert any(
                "Call-ID" in chip_of(user, f"detail-entity-{index}").text
                for index in range(4)
            )

            # JSON fields: the record parser's extra object wins over the
            # inline payload, exactly as in the export
            assert present(user, "detail-json-field-0")
            assert present(user, "detail-json-field-1")

            # clicking an entity chip opens the Only / Hide / Copy menu
            user.find(marker="detail-entity-0").click()
            await user.should_see(marker="detail-entity-only")
            user.find(marker="detail-entity-only").click()
            assert await wait_for(lambda: "192.0.2.10:5060" in lg.filter)
            assert await wait_for(lambda: label_text(user, "rows-label") == "1 matching row")

            # a JSON field has its own Only action (the record parser's extra
            # object wins over the inline payload, exactly as in the export)
            assert "token: abc" in chip_of(user, "detail-json-field-0").text
            user.find(marker="detail-json-only-0").click()
            assert await wait_for(lambda: "*abc*" in lg.filter)

            # Copy Safe never contains the raw values
            with user.client:
                safe = await page.detail_pane.copy_safe()

            assert "192.0.2.10" not in safe
            assert "hunter2" not in safe
            assert "IP_" in safe
            assert "<REDACTED_SECRET>" in safe

            # export with Safe-Share on: redacted, and the formula guard still runs
            user.find(marker="clear-filters").click()
            assert await wait_for(lambda: lg.filter == "")
            assert await wait_for(lambda: label_text(user, "rows-label") == "2 rows")

            csv_path = export_dir / "safe-share.csv"
            fake.save = native_dialog.DialogResult.picked([str(csv_path)])
            user.find(marker="export").click()
            await user.should_see(marker="export-format")
            assert chip_of(user, "export-redact").value is False
            assert visible(user, "export-redact-salt") is False
            chip_of(user, "export-redact").set_value(True)
            assert await wait_for(lambda: visible(user, "export-redact-salt"))

            user.find(marker="export-go").click()
            assert await wait_for(
                lambda: csv_path.is_file()
                and "Exported 2 rows" in label_text(user, "status")
            ), (label_text(user, "status"), label_text(user, "export-status"))

            rows = read_csv_rows(csv_path)
            assert any(row["message"].startswith("'=CMD(") for row in rows)
            assert any("<REDACTED_SECRET>" in row["message"] for row in rows)
            assert all("IP_" in row["message"] for row in rows)
            text = csv_path.read_text(encoding="utf-8")

            for raw in ("192.0.2.10", "198.51.100.7", "203.0.113.5", "hunter2"):
                assert raw not in text

            user.find(marker="export-close").click()
            assert await wait_for(lambda: not present(user, "export-format"))

            # a real grid click goes through the same inspector
            second = session.search("", order="asc").rows[1]
            with user.client:
                await page._on_grid_cell_clicked(
                    SimpleNamespace(
                        args={
                            "data": {
                                "id": second["id"],
                                "time": second["time"],
                                "level": second["level"],
                                "file": second["file"],
                                "message": second["message"],
                                "line": second["line"],
                            }
                        }
                    )
                )

            assert page.selected_row_id == second["id"]
            assert label_text(user, "detail-message") == second["message"]

            # Clear all empties the inspector again
            user.find(marker="clear").click()
            assert await wait_for(lambda: page.detail_pane.row is None)
            assert await wait_for(lambda: visible(user, "detail-empty"))
            with user.client:
                empty_text = label_text(user, "detail-empty")
            assert empty_text == (
                "Click any log row to inspect its full message, parsed fields, "
                "and clickable entities."
            )
            assert not present(user, "detail-message")
    finally:
        window.stop()


def test_smart_detail_inspector_and_safe_share_export(tmp_path):
    export_dir = tmp_path / "exports"
    export_dir.mkdir()
    asyncio.run(
        _detail_inspector_scenario(tmp_path / "app", export_dir)
    )


# ---- Lane E / S9: Live Tail follow, pause and resume ----------------------


async def _live_tail_scenario(app_dir, tmp_path):
    log = tmp_path / "tail.log"
    log.write_text(
        "2026-12-02 10:00:00.000 INFO first\n"
        "2026-12-02 10:00:01.000 INFO second\n",
        encoding="utf-8",
    )

    async with simulated_app(app_dir) as (user, hub, session):
        # One tail pass is run by hand, so the test never waits for the
        # background polling loop (the UI path is the same).
        session.ingest.start_tail = lambda: None

        await user.open("/")
        page = toolbar_page(user)
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        sent = []
        lg._js = sent.append

        # the palette / keyboard commands are registered (Alt+L toggles)
        assert page.commands.by_shortcut("Alt+L").id == "tail.toggle"
        assert page.commands.get("tail.resume") is not None

        user.find(marker="path").clear()
        user.find(marker="path").type(str(log))
        user.find(marker="open").click()
        assert await wait_for(lambda: label_text(user, "rows-label") == "2 rows")
        assert label_text(user, "tail-status") == "Tail: Off"

        # Live Tail ON: the toolbar dot shows, the status says Following
        sent.clear()
        user.find(marker="tail-toggle").click()
        assert await wait_for(
            lambda: session.live_tail_enabled
            and page.tail_controls.state == "FOLLOWING"
        )
        assert label_text(user, "tail-status") == "Tail: Following"
        assert visible(user, "tail-dot")

        # appending two lines updates the rows and keeps the live edge (top)
        with open(log, "a", encoding="utf-8", newline="") as handle:
            handle.write(
                "2026-12-02 10:00:02.000 INFO third\n"
                "2026-12-02 10:00:03.000 INFO fourth\n"
            )

        assert session.ingest._tail_source(str(log)) == 2
        assert await wait_for(lambda: label_text(user, "rows-label") == "4 rows")
        assert await wait_for(
            lambda: any(call.startswith(f"top({lg.element.id})") for call in sent)
        ), sent

        # the file chip gets the 30 s "new data" pulse
        assert await wait_for(lambda: visible(user, "file-pulse-tail_log"))

        # the reader scrolls away: following pauses, nothing is yanked
        sent.clear()
        page.tail_controls.on_user_scroll()
        assert page.tail_controls.state == "PAUSED_FOLLOW"

        with open(log, "a", encoding="utf-8", newline="") as handle:
            handle.write(
                "2026-12-02 10:00:04.000 INFO fifth\n"
                "2026-12-02 10:00:05.000 INFO sixth\n"
            )

        assert session.ingest._tail_source(str(log)) == 2
        assert await wait_for(lambda: label_text(user, "rows-label") == "6 rows")
        assert await wait_for(
            lambda: page.tail_controls.pending_rows == 2
        )
        assert await wait_for(lambda: visible(user, "tail-resume-pill"))
        assert label_text(user, "tail-resume-pill") == "+2 new rows \u00b7 Resume Follow"
        assert label_text(user, "tail-status") == "Tail: Paused (+2 new)"
        assert not any(call.startswith(f"top({lg.element.id})") for call in sent)

        # the pill resumes following and jumps back to the live edge
        sent.clear()
        user.find(marker="tail-resume-pill").click()
        assert await wait_for(lambda: page.tail_controls.state == "FOLLOWING")
        assert await wait_for(
            lambda: any(call.startswith(f"top({lg.element.id})") for call in sent)
        ), sent
        assert page.tail_controls.pending_rows == 0
        assert not visible(user, "tail-resume-pill")
        assert label_text(user, "tail-status") == "Tail: Following"

        # the toolbar toggle turns it off again
        user.find(marker="tail-toggle").click()
        assert await wait_for(lambda: not session.live_tail_enabled)
        assert page.tail_controls.state == "OFF"
        assert label_text(user, "tail-status") == "Tail: Off"
        assert not visible(user, "tail-dot")


def test_live_tail_page(tmp_path):
    asyncio.run(_live_tail_scenario(tmp_path / "app", tmp_path))


# ---- S4: highlights everywhere and the inline Find bar ----------------------


async def _highlights_and_find_scenario(app_dir):
    from logview.services.highlights import HighlightStore

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        page = lg.highlight_provider.__self__  # the MainPage that owns the grid
        sent = []
        lg._js = sent.append

        assert await wait_for(lambda: page.highlights_loaded)
        user.find(marker="rail-highlights").click()
        assert await wait_for(lambda: page.sidebar.active == "highlights")
        await user.should_see(marker="hl-pattern")
        await user.should_see(marker="hl-list")

        session.db.insert(
            [
                ("2026-12-02 10:00:00.000", "INFO", "a.log", "needle one"),
                ("2026-12-02 10:00:01.000", "ERROR", "a.log", "needle two"),
                ("2026-12-02 10:00:02.000", "INFO", "a.log", "plain text"),
                ("2026-12-02 10:00:03.000", "ERROR", "a.log", "target row"),
                ("2026-12-02 10:00:04.000", "INFO", "a.log", "nothing here"),
                ("2026-12-02 10:00:05.000", "ERROR", "a.log", "needle three"),
            ]
        )
        hub.put(Event("refresh"))
        assert await wait_for(
            lambda: label_text(user, "rows-label") == "6 rows"
        ), label_text(user, "rows-label")

        # ---- adding a Workspace rule tags the fetched block ---------------
        user.find(marker="hl-pattern").type("needle")
        user.find(marker="hl-add").click()
        assert await wait_for(lambda: len(page.highlight_rules) == 1)

        rows = (await lg.fetch_block(lg.key, 0, 50))["rows"]
        tagged = [row for row in rows if row.get("hl_spans")]

        assert len(tagged) == 3
        assert all(
            span[2] == "#f59e0b" and span[3] in ("#000000", "#ffffff")
            for row in tagged
            for span in row["hl_spans"]
        )
        assert all(
            row["hl_spans"] == sorted(row["hl_spans"], key=lambda span: span[0])
            for row in tagged
        )
        assert any(call.startswith("refreshHighlights(") for call in sent)

        # ---- a whole-row rule tints the row --------------------------------
        user.find(marker="hl-pattern").type("target")
        page.highlight_panel.scope_toggle.set_value("row")
        user.find(marker="hl-add").click()
        assert await wait_for(lambda: len(page.highlight_rules) == 2)

        rows = (await lg.fetch_block(lg.key, 0, 50))["rows"]
        row_backs = [row.get("hl_row_bg") for row in rows]
        assert "#f59e0b" in row_backs
        target_row = next(row for row in rows if row["message"] == "target row")
        assert target_row["hl_row_bg"] == "#f59e0b"
        assert target_row["hl_spans"] == []

        # ---- Promote to Global writes the Global Library -------------------
        workspace_rule = next(
            rule for rule in page.highlight_rules if rule.pattern == "needle"
        )
        user.find(marker=f"hl-promote-{workspace_rule.id}").click()
        assert await wait_for(
            lambda: any(
                rule.pattern == "needle"
                for rule in HighlightStore(app_dir).load().rules
            )
        )
        assert await wait_for(
            lambda: all(
                rule.pattern != "needle" for rule in page.highlight_rules
            )
        )

        # the promoted preset still highlights the block
        rows = (await lg.fetch_block(lg.key, 0, 50))["rows"]
        assert sum(1 for row in rows if row.get("hl_spans")) == 3

        # ---- Ctrl+F opens the overlay; F3 seeks without hiding rows --------
        before_label = label_text(user, "rows-label")
        assert page.run_shortcut("Ctrl+F") is True
        assert await wait_for(lambda: page.find_bar.is_open)

        user.find(marker="find-input").type("needle")
        assert await wait_for(
            lambda: page.find_spec is not None
            and page.find_spec.get("pattern") == "needle"
        )
        live = (await lg.fetch_block(lg.key, 0, 50))["rows"]
        assert any(
            span[4] for row in live for span in row.get("hl_spans", [])
        )
        sent.clear()
        assert page.run_shortcut("F3") is True
        assert await wait_for(
            lambda: any(call.startswith("jump(") for call in sent)
        ), sent
        assert any(call.startswith("flash(") for call in sent)
        assert any(call.startswith("select(") for call in sent)
        assert "Match at row 1" in label_text(user, "find-status")

        # next match after the newest one is row 5 in newest-first order
        sent.clear()
        assert page.run_shortcut("F3") is True
        assert await wait_for(
            lambda: "Match at row 5" in label_text(user, "find-status")
        ), label_text(user, "find-status")

        # Shift+F3 goes back
        sent.clear()
        assert page.run_shortcut("Shift+F3") is True
        assert await wait_for(
            lambda: "Match at row 1" in label_text(user, "find-status")
        )

        # the rows did not change: Find never filters
        assert label_text(user, "rows-label") == before_label
        assert len((await lg.fetch_block(lg.key, 0, 50))["rows"]) == 6
        assert page.log_grid.filter == ""

        # ---- no more matches gives the plain status -----------------------
        user.find(marker="find-input").clear()
        user.find(marker="find-input").type("absent-needle")
        user.find(marker="find-next").click()
        assert await wait_for(
            lambda: "No more matches" in label_text(user, "find-status")
        )

        # ---- closing removes the inline find highlight, rows stay ----------
        user.find(marker="find-close").click()
        assert await wait_for(lambda: not page.find_bar.is_open)
        assert page.find_spec is None
        assert len((await lg.fetch_block(lg.key, 0, 50))["rows"]) == 6


def test_highlights_everywhere_and_inline_find(tmp_path):
    asyncio.run(_highlights_and_find_scenario(tmp_path / "app"))


# ---- S10: per-file clock-skew offsets --------------------------------------

S10_A_ROWS = [
    "2026-12-02 10:00:00.000 INFO alpha zero",
    "2026-12-02 10:00:01.000 ERROR alpha one",
    "2026-12-02 10:00:02.000 WARNING alpha two",
]
S10_B_ROWS = [
    "2026-12-02 10:00:03.000 INFO bravo three",
    "2026-12-02 10:00:04.000 ERROR bravo four",
]


async def _clock_offset_scenario(app_dir, folder):
    from logview.services.workspace import WorkspaceStore

    first, second = folder / "a.log", folder / "b.log"
    write_log(first, S10_A_ROWS)
    write_log(second, S10_B_ROWS)
    workspace = WorkspaceStore(app_dir)

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        page = toolbar_page(user)
        lg = page.log_grid
        lg._js = lambda call: None
        await open_two_logs(user, first, second)

        rows = await shown_rows(user)
        assert [r["file"] for r in rows] == [
            "b.log", "b.log", "a.log", "a.log", "a.log"
        ]
        assert rows[0]["time"] == "2026-12-02 10:00:04.000"

        # the command palette offers the new action
        assert page.commands.get("time.offset") is not None
        assert page.commands.get("time.offset").title == "Set Per-File Clock Offset..."

        # Applying +1h to a.log reorders its rows at once.
        with user.client:
            assert await page.apply_source_offset(str(first), 3_600_000)

        assert await wait_for(lambda: present(user, "file-offset-a_log"))
        badge = chip_of(user, "file-offset-a_log")
        assert getattr(badge, "text", "") == "+1h"

        rows = await shown_rows(user)
        assert [r["file"] for r in rows] == [
            "a.log", "a.log", "a.log", "b.log", "b.log"
        ]
        assert [r["time"] for r in rows[:3]] == [
            "2026-12-02 11:00:02.000",
            "2026-12-02 11:00:01.000",
            "2026-12-02 11:00:00.000",
        ]
        assert "raw_time" in session.search("", 0, 5, "asc").rows[2]

        # the Detail inspector shows the shifted time and the original one
        with user.client:
            row = await page.select_row(rows[0]["id"])

        assert row is not None
        await user.should_see(marker="detail-raw-time")
        assert "Time: 2026-12-02 11:00:02.000" == label_text(user, "detail-time")
        assert (
            "Original: 2026-12-02 10:00:02.000"
            == label_text(user, "detail-raw-time")
        )

        # the status bar names the shifted file
        assert await wait_for(lambda: visible(user, "offset-indicator"))
        indicator = label_text(user, "offset-indicator")
        assert "a.log" in indicator and "+1h" in indicator

        # the offset is saved in the Workspace
        assert await wait_for(
            lambda: workspace.load().file_offsets.get(str(first)) == 3_600_000
        )

        # the dialog opens with the three click-first modes
        with user.client:
            page.open_offset_dialog(str(first))

        assert present(user, "offset-relative")
        assert present(user, "offset-tz-hours")
        assert present(user, "offset-align-source")
        assert present(user, "offset-align-target")

        # the live preview follows a typed shift and a quick hour preset
        user.find(marker="offset-relative").clear()
        user.find(marker="offset-relative").type("+3.5s")
        assert await wait_for(
            lambda: "11:00:02.000 -> 11:00:05.500" in label_text(user, "offset-preview")
        ), label_text(user, "offset-preview")

        user.find(marker="offset-preset-plus-1h").click()
        assert await wait_for(
            lambda: "11:00:02.000 -> 12:00:02.000" in label_text(user, "offset-preview")
        ), label_text(user, "offset-preview")

        # align mode computes the same offset from two timestamps
        user.find(marker="offset-align-source").clear()
        user.find(marker="offset-align-source").type("2026-12-02 10:00:00.000")
        user.find(marker="offset-align-target").clear()
        user.find(marker="offset-align-target").type("2026-12-02 10:00:03.500")
        assert await wait_for(
            lambda: "11:00:02.000 -> 11:00:05.500" in label_text(user, "offset-preview")
        ), label_text(user, "offset-preview")
        page.offset_dialog.close()

        # Reverting to 0 restores the original order and drops raw_time.
        with user.client:
            assert await page.apply_source_offset(str(first), 0)

        assert await wait_for(lambda: not visible(user, "offset-indicator"))
        assert await wait_for(lambda: workspace.load().file_offsets == {})

        rows = await shown_rows(user)
        assert [r["file"] for r in rows] == [
            "b.log", "b.log", "a.log", "a.log", "a.log"
        ]
        assert rows[0]["time"] == "2026-12-02 10:00:04.000"

        restored = session.search("", 0, 5, "asc")

        assert all("raw_time" not in row for row in restored.rows)


def test_clock_offset_page(tmp_path):
    asyncio.run(_clock_offset_scenario(tmp_path / "app", tmp_path))


# ---- S5: bookmarks, Δt, fixed density and promoted JSON columns -------------


async def _s5_bookmarks_columns_scenario(app_dir):
    from logview.services.bookmarks import BookmarkStore
    from logview.services.settings import SettingsStore
    from logview.services.workspace import WorkspaceStore

    async with simulated_app(app_dir) as (user, hub, session):
        await user.open("/")
        lg = next(iter(user.find(marker="grid").elements)).log_grid
        page = lg.page
        sent = []
        lg._js = sent.append

        session.db.insert(
            [
                (
                    "2026-12-02 10:00:00.000",
                    "INFO",
                    "a.log",
                    "first",
                    1,
                    json.dumps({"request_id": "r1"}),
                ),
                (
                    "2026-12-02 10:00:01.000",
                    "ERROR",
                    "a.log",
                    "second",
                    2,
                    json.dumps({"request_id": "r2", "user": "ana"}),
                ),
                (
                    "2026-12-02 10:00:02.000",
                    "INFO",
                    "a.log",
                    "target row",
                    3,
                    json.dumps({"request_id": "r3", "user": "bob"}),
                ),
                (
                    "2026-12-02 10:00:03.500",
                    "WARNING",
                    "a.log",
                    "gap row",
                    4,
                    json.dumps({"request_id": "r4"}),
                ),
                ("2026-12-02 10:00:05.000", "INFO", "a.log", "fifth", 5, None),
                ("2026-12-02 10:00:06.000", "ERROR", "a.log", "sixth", 6, None),
            ]
        )
        hub.put(Event("refresh"))
        assert await wait_for(
            lambda: label_text(user, "rows-label") == "6 rows"
        ), label_text(user, "rows-label")

        # Δt is computed with no extra index: one block carries its deltas
        rows = (await lg.fetch_block(lg.key, 0, 50))["rows"]
        assert any(row["delta_ms"] is not None for row in rows)
        assert any(row["delta_text"].endswith("s") for row in rows)
        target = next(row for row in rows if row["message"] == "target row")

        # select the row and star it with B; F9 is the alias, then B again
        assert await page.select_row(target["id"]) is not None
        assert page.run_shortcut("B") is True
        assert await wait_for(lambda: len(page.bookmarks) == 1)
        assert page.run_shortcut("F9") is True
        assert await wait_for(lambda: len(page.bookmarks) == 0)
        assert page.run_shortcut("B") is True
        assert await wait_for(lambda: len(page.bookmarks) == 1)

        bookmark = page.bookmarks[0]
        assert bookmark.line == target["line"] == 3
        assert bookmark.timestamp_hint == target["time"]

        # the star column of the fetched block shows the O(1) flag
        rows = (await lg.fetch_block(lg.key, 0, 50))["rows"]
        tagged = next(row for row in rows if row["id"] == target["id"])
        assert tagged["bookmarked"] is True

        # a click on the ★ cell (the browser event) toggles it too
        await lg.on_star(SimpleNamespace(args={"id": target["id"]}))
        assert await wait_for(lambda: len(page.bookmarks) == 0)
        await lg.on_star(SimpleNamespace(args={"id": target["id"]}))
        assert await wait_for(lambda: len(page.bookmarks) == 1)

        # the sidebar panel appears with the chronological entry and a note box
        user.find(marker="rail-bookmarks").click()
        assert await wait_for(lambda: page.sidebar.active == "bookmarks")
        await user.should_see(marker="bookmarks-panel")
        await user.should_see(marker="bm-list")
        await user.should_see(marker="bm-jump-0")

        # an inline note is stored with the Workspace's bookmark file
        user.find(marker="bm-note-0").type("check this")
        assert await wait_for(lambda: page.bookmarks[0].note == "check this")
        assert await wait_for(
            lambda: BookmarkStore(app_dir).load(page.workspace_id)[0].note
            == "check this"
        )

        # click-to-jump moves the grid
        sent.clear()
        user.find(marker="bm-jump-0").click()
        assert await wait_for(
            lambda: any(call.startswith("jump(") for call in sent)
        ), sent

        # the toolbar Δt switch updates the columns in place
        sent.clear()
        next(iter(user.find(marker="toggle-delta").elements)).set_value(True)
        assert await wait_for(lambda: page.show_delta is True)
        assert await wait_for(
            lambda: any("delta_text" in call for call in sent)
        ), sent
        assert any(
            column.get("field") == "delta_text"
            for column in page.log_grid.column_defs()
        )

        # the fixed density selector: Wrap Preview is 62 px and a CSS class,
        # never AG Grid autoHeight
        next(iter(user.find(marker="density-select").elements)).set_value(
            "preview"
        )
        assert await wait_for(lambda: page.settings_state.density == "preview")
        assert page.log_grid.density == "preview"
        assert await wait_for(
            lambda: any("setDensity(" in call and "62" in call for call in sent)
        ), sent
        assert await wait_for(
            lambda: SettingsStore(app_dir).load().density == "preview"
        )
        assert "autoHeight" not in json.dumps(page.log_grid.nicegui_column_defs())

        # pin a JSON field from the Detail inspector as a grid column
        assert await page.select_row(target["id"]) is not None
        assert await wait_for(
            lambda: bool(
                list(user.find(marker="detail-pin-col-request_id").elements)
            )
        )
        user.find(marker="detail-pin-col-request_id").click()
        assert await wait_for(lambda: "request_id" in page.json_columns)
        assert await wait_for(
            lambda: any("json_request_id" in call for call in sent)
        ), sent

        rows = (await lg.fetch_block(lg.key, 0, 50))["rows"]
        assert any(row.get("json_request_id") == "r3" for row in rows)

        # the pin is saved in the existing Workspace column_state
        assert await wait_for(
            lambda: any(
                column.get("colId") == "json_request_id"
                for column in WorkspaceStore(app_dir).load().column_state
            )
        )

        # Reset columns removes the promoted columns again
        user.find(marker="columns-reset").click()
        assert await wait_for(lambda: page.json_columns == [])
        assert not any(
            column.get("field", "").startswith("json_")
            for column in page.log_grid.column_defs()
        )


def test_s5_bookmarks_delta_density_and_json_columns(tmp_path):
    asyncio.run(_s5_bookmarks_columns_scenario(tmp_path / "app"))
