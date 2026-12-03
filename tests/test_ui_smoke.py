# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Smoke test of the NiceGUI page without a real browser.

Uses NiceGUI's simulated user.  The pytest plugin of NiceGUI is not loaded
(it needs pytest-asyncio, which is not installed); instead the test runs the
simulation itself inside ``asyncio.run`` so no other test is affected.
"""

import asyncio
import os
import shutil
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import pytest

pytest.importorskip("nicegui")

from nicegui import core, run, ui  # noqa: E402
from nicegui.storage import Storage  # noqa: E402
from nicegui.testing.general import nicegui_reset_globals, prepare_simulation  # noqa: E402
from nicegui.testing.user import User  # noqa: E402

from logview.services.events import EventHub  # noqa: E402
from logview.services.session import LogSession  # noqa: E402
from logview.ui import logic  # noqa: E402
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


def grid_rows(user):
    grid = next(iter(user.find(marker="grid").elements))
    return grid.options["rowData"]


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
        assert await wait_for(lambda: "could not be read" in label_text(user, "count"))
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
        ok = await wait_for(lambda: len(grid_rows(user)) == 16)
        assert ok, (label_text(user, "status"), label_text(user, "count"), len(grid_rows(user)))
        assert {"time", "level", "file", "message"} <= set(grid_rows(user)[0])
        assert grid_rows(user)[0]["file"] == "asterisk.log"
        # (rows can show before the "loaded" note is handled: the search no
        # longer waits for the loader, so wait for the status text)
        assert await wait_for(lambda: "Done: 16 rows" in label_text(user, "status"))

        # opening the same file again does not load it twice
        user.find(marker="open").click()
        assert await wait_for(lambda: "already open" in label_text(user, "status"))
        assert len(grid_rows(user)) == 16

        # a filter narrows the rows
        user.find(marker="filter").clear()
        user.find(marker="filter").type("level=ERROR").trigger("keydown.enter")
        assert await wait_for(lambda: 0 < len(grid_rows(user)) < 16)
        assert all(r["level"] == "ERROR" for r in grid_rows(user))

        # Clear all empties the grid and the file list
        user.find(marker="filter").clear()
        user.find(marker="filter").trigger("keydown.enter")
        user.find(marker="clear").click()
        assert await wait_for(lambda: len(grid_rows(user)) == 0)
        assert session.ingest.sources == []
        assert "0 files open" in label_text(user, "status")

        # the pager: label, count, Older / Newer / Oldest / Newest
        assert await wait_for(lambda: label_text(user, "pager-label") == "No rows.")
        session.db.insert(
            [
                (f"2026-12-02 10:{i // 60:02d}:{i % 60:02d}.000", "INFO", "p.log", f"m{i}")
                for i in range(2500)
            ]
        )
        user.find(marker="filter").trigger("keydown.enter")
        assert await wait_for(
            lambda: label_text(user, "pager-label") == "rows 1–1,000 of 2,500"
        ), label_text(user, "pager-label")
        assert len(grid_rows(user)) == 1000
        newest_first = grid_rows(user)[0]["id"]

        user.find(marker="pager-older").click()
        assert await wait_for(
            lambda: label_text(user, "pager-label") == "rows 1,001–2,000 of 2,500"
        ), label_text(user, "pager-label")
        assert grid_rows(user)[0]["id"] != newest_first

        user.find(marker="pager-oldest").click()
        assert await wait_for(
            lambda: label_text(user, "pager-label") == "rows 2,001–2,500 of 2,500"
        ), label_text(user, "pager-label")
        assert len(grid_rows(user)) == 500

        user.find(marker="pager-newer").click()
        assert await wait_for(
            lambda: label_text(user, "pager-label") == "rows 1,001–2,000 of 2,500"
        )

        user.find(marker="pager-newest").click()
        assert await wait_for(
            lambda: label_text(user, "pager-label") == "rows 1–1,000 of 2,500"
        )
        assert grid_rows(user)[0]["id"] == newest_first

        # a bad filter leaves page, total and rows as they were
        user.find(marker="pager-older").click()
        assert await wait_for(
            lambda: label_text(user, "pager-label") == "rows 1,001–2,000 of 2,500"
        )
        user.find(marker="filter").clear()
        user.find(marker="filter").type("level=ERROR AND").trigger("keydown.enter")
        assert await wait_for(lambda: "Filter not applied" in label_text(user, "count"))
        assert label_text(user, "pager-label") == "rows 1,001–2,000 of 2,500"
        user.find(marker="pager-newest").click()
        assert await wait_for(
            lambda: label_text(user, "pager-label") == "rows 1–1,000 of 2,500"
        )
        assert label_text(user, "count") == ""

        # a filter jumps back to the newest page and shows its own total
        user.find(marker="pager-older").click()
        assert await wait_for(lambda: "1,001" in label_text(user, "pager-label"))
        user.find(marker="filter").clear()
        user.find(marker="filter").type("m12").trigger("keydown.enter")
        assert await wait_for(
            lambda: label_text(user, "pager-label").startswith("rows 1–")
            and "of 2,500" not in label_text(user, "pager-label")
        ), label_text(user, "pager-label")

        user.find(marker="filter").clear()
        user.find(marker="filter").trigger("keydown.enter")
        await run.io_bound(session.db.clear)
        user.find(marker="filter").trigger("keydown.enter")
        assert await wait_for(lambda: label_text(user, "pager-label") == "No rows.")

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
