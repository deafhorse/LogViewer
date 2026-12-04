# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Tests of the shared dialog result type in ``native_dialog``.

The tkinter, kdialog and zenity pickers were retired (ADR-0004), so their tests
were removed with them.  What is left is the result type every dialog returns
and the default-extension helper the window's Save As uses.  No test opens a
window.
"""

from logview.ui import native_dialog as nd


# ---- the result type -------------------------------------------------------


def test_results_distinguish_selection_cancel_and_unavailable():
    picked = nd.DialogResult.picked(["/logs/a.log", "/logs/b.log"])
    assert picked.ok and not picked.cancelled and not picked.unavailable
    assert picked.paths == ("/logs/a.log", "/logs/b.log")
    assert picked.path == "/logs/a.log"

    assert nd.DialogResult.picked([]).cancelled
    assert nd.DialogResult.cancel().cancelled
    unavailable = nd.DialogResult.not_available("no display")
    assert unavailable.unavailable
    assert unavailable.message == "no display"


def test_default_extension_comes_from_the_first_file_type():
    assert nd.default_extension([("Log files", "*.log")]) == ".log"
    assert nd.default_extension([("All", "*"), ("Text", "*.txt")]) == ".txt"
    assert nd.default_extension([("No glob", "*")]) == ""
