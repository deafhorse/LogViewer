# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Open Files / Open Folder use the window's picker when a window exists (ADR-0004).

Without a window (browser mode) they go straight to the in-app folder browser.
The page's harness (simulated user, in-app browser check) comes from
``test_ui_smoke.py``.  The window picker itself is replaced by an async fake;
no real window opens.
"""

import asyncio
import shutil

import pytest

pytest.importorskip("nicegui")

from test_ui_smoke import (  # noqa: E402
    DATA,
    _close_open_dialog,
    simulated_app,
    wait_for,
)

from logview.ui import logic, native_dialog  # noqa: E402
from logview.ui import window_dialog as wd  # noqa: E402


async def _callsite_scenario(app_dir, logs_dir, monkeypatch):
    window_calls = []
    answers = {
        "files": native_dialog.DialogResult.cancel(),
        "folder": native_dialog.DialogResult.cancel(),
    }

    async def window_pick_files(initial_dir=None, title="Open Log Files"):
        window_calls.append("files")
        return answers["files"]

    async def window_pick_folder(initial_dir=None, title="Open Log Folder"):
        window_calls.append("folder")
        return answers["folder"]

    monkeypatch.setattr(wd, "is_available", lambda: True)
    monkeypatch.setattr(wd, "pick_files", window_pick_files)
    monkeypatch.setattr(wd, "pick_folder", window_pick_folder)
    saved_recent = logic.recent_folders()
    logic._recent_folders[:] = []

    try:
        async with simulated_app(app_dir) as (user, hub, session):
            await user.open("/")
            lg = next(iter(user.find(marker="grid").elements)).log_grid
            lg._js = lambda call: None
            alpha = str(logs_dir / "alpha.log")
            beta = str(logs_dir / "beta.log")

            # Open Files with a window: the window picker is used.
            answers["files"] = native_dialog.DialogResult.picked([alpha, beta])
            user.find(marker="open-files").click()
            assert await wait_for(lambda: len(session.ingest.sources) == 2)
            assert window_calls == ["files"]

            user.find(marker="clear").click()
            assert await wait_for(lambda: session.ingest.sources == [])

            # Open Folder with a window that says "not available": the in-app
            # folder browser opens instead.
            answers["folder"] = native_dialog.DialogResult.not_available("no picker")
            user.find(marker="open-folder").click()
            await user.should_see(marker="fb-table")
            await _close_open_dialog(user)
            assert window_calls == ["files", "folder"]
            assert session.ingest.sources == []

            # Browser mode (no window): Open Files goes straight to the in-app
            # folder browser, and no window picker is asked.
            monkeypatch.setattr(wd, "is_available", lambda: False)
            user.find(marker="open-files").click()
            await user.should_see(marker="fb-table")
            await _close_open_dialog(user)
            assert window_calls == ["files", "folder"]
            assert session.ingest.sources == []
    finally:
        logic._recent_folders[:] = saved_recent


def test_open_buttons_use_the_window_picker_when_there_is_one(tmp_path, monkeypatch):
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    shutil.copyfile(DATA / "asterisk.log", logs_dir / "alpha.log")
    shutil.copyfile(DATA / "asterisk.log", logs_dir / "beta.log")
    asyncio.run(_callsite_scenario(tmp_path / "app", logs_dir, monkeypatch))
