# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Tests of the desktop-window file dialogs (ADR-0004).

A fake window stands in for NiceGUI's ``app.native.main_window``; no real
window or dialog is opened.
"""

import asyncio

import webview

from logview.ui import native_dialog as nd
from logview.ui import window_dialog as wd


class FakeWindow:
    def __init__(self, answer=None, error=None):
        self.answer = answer
        self.error = error
        self.calls = []

    async def create_file_dialog(
        self,
        dialog_type=None,
        directory="",
        allow_multiple=False,
        save_filename="",
        file_types=(),
    ):
        self.calls.append(
            {
                "dialog_type": dialog_type,
                "directory": directory,
                "allow_multiple": allow_multiple,
                "save_filename": save_filename,
                "file_types": file_types,
            }
        )

        if self.error is not None:
            raise self.error

        return self.answer


def _use_window(monkeypatch, window):
    monkeypatch.setattr(wd, "_window_getter", lambda: window)


def _run(coro):
    return asyncio.run(coro)


def test_pick_files_returns_every_chosen_path(monkeypatch):
    window = FakeWindow(answer=("/logs/alpha.log", "/logs/beta.log"))
    _use_window(monkeypatch, window)

    result = _run(wd.pick_files("/logs"))

    assert result.ok
    assert result.paths == ("/logs/alpha.log", "/logs/beta.log")
    call = window.calls[0]
    assert call["allow_multiple"] is True
    assert call["directory"] == "/logs"
    assert call["file_types"] == ()


def test_pick_folder_returns_one_folder(monkeypatch):
    window = FakeWindow(answer=("/logs",))
    _use_window(monkeypatch, window)

    result = _run(wd.pick_folder(None))

    assert result.ok and result.path == "/logs"
    call = window.calls[0]
    assert call["allow_multiple"] is False
    assert call["directory"] == ""


def test_a_single_string_answer_is_accepted(monkeypatch):
    _use_window(monkeypatch, FakeWindow(answer="/logs/only.log"))

    result = _run(wd.pick_files())

    assert result.paths == ("/logs/only.log",)


def test_pick_save_path_passes_the_filename_and_filters(monkeypatch):
    window = FakeWindow(answer=("/exports/logview-export.csv",))
    _use_window(monkeypatch, window)
    filetypes = (("CSV files", "*.csv"), ("JSON files", "*.json"))

    result = _run(wd.pick_save_path("/exports", "logview-export.csv", filetypes))

    assert result.path == "/exports/logview-export.csv"
    call = window.calls[0]
    assert call["save_filename"] == "logview-export.csv"
    assert call["directory"] == "/exports"
    assert call["file_types"] == (
        "CSV files (*.csv)",
        "JSON files (*.json)",
        "All files (*.*)",
    )


def test_cancel_as_none_or_empty_tuple_is_a_cancellation(monkeypatch):
    for answer in (None, ()):
        _use_window(monkeypatch, FakeWindow(answer=answer))

        assert _run(wd.pick_files()).cancelled
        assert _run(wd.pick_folder()).cancelled
        assert _run(wd.pick_save_path()).cancelled


def test_an_exception_becomes_unavailable_with_a_plain_message(monkeypatch):
    _use_window(monkeypatch, FakeWindow(error=RuntimeError("boom")))

    result = _run(wd.pick_files())

    assert result.unavailable
    assert "could not be opened" in result.message
    assert "RuntimeError" in result.message


def test_is_available_is_false_without_a_window(monkeypatch):
    _use_window(monkeypatch, None)

    assert wd.is_available() is False


def test_is_available_is_true_with_a_window(monkeypatch):
    _use_window(monkeypatch, FakeWindow())

    assert wd.is_available() is True


def test_is_available_is_false_when_the_lookup_fails(monkeypatch):
    def broken():
        raise AttributeError("no native support")

    monkeypatch.setattr(wd, "_window_getter", broken)

    assert wd.is_available() is False


def test_file_types_are_converted_to_pywebview_strings():
    assert wd.webview_file_types(None) == (
        "Log files (*.log)",
        "All files (*.*)",
    )
    assert wd.webview_file_types((("Logs", "*.log *.txt"),)) == (
        "Logs (*.log;*.txt)",
        "All files (*.*)",
    )
    # an "All files" entry from the caller is not repeated
    assert wd.webview_file_types((("Text", "*.txt"), ("All files", "*"))) == (
        "Text (*.txt)",
        "All files (*.*)",
    )


def test_dialog_kinds_come_from_pywebview():
    open_kind, folder_kind, save_kind = wd._dialog_kinds()

    assert len({open_kind, folder_kind, save_kind}) == 3


def test_the_result_type_is_the_shared_dialog_result(monkeypatch):
    _use_window(monkeypatch, FakeWindow(answer=("/x.log",)))

    assert isinstance(_run(wd.pick_files()), nd.DialogResult)


def test_each_function_asks_for_its_own_dialog_type(monkeypatch):
    window = FakeWindow(answer=("/x.log",))
    _use_window(monkeypatch, window)

    _run(wd.pick_files())
    _run(wd.pick_folder())
    _run(wd.pick_save_path())

    kinds = [call["dialog_type"] for call in window.calls]
    assert kinds == [
        webview.FileDialog.OPEN,
        webview.FileDialog.FOLDER,
        webview.FileDialog.SAVE,
    ]


def test_is_available_is_false_with_the_real_lookup():
    # no window is opened in tests: the real lookup must report no window
    assert wd.is_available() is False


def test_a_filter_label_pywebview_rejects_never_reaches_the_window(monkeypatch):
    window = FakeWindow(answer=("/x.csv",))
    _use_window(monkeypatch, window)

    result = _run(wd.pick_save_path("/exports", "x.csv", (("Log-files", "*.csv"),)))

    assert result.unavailable
    assert "Log-files" in result.message
    assert window.calls == []


def test_labels_pywebview_accepts_are_passed_through(monkeypatch):
    window = FakeWindow(answer=("/exports/x.csv",))
    _use_window(monkeypatch, window)

    result = _run(wd.pick_save_path("/exports", "x.csv", (("CSV files", "*.csv"),)))

    assert result.ok
    assert window.calls[0]["file_types"] == ("CSV files (*.csv)", "All files (*.*)")


def test_a_window_that_never_answers_times_out_to_unavailable(monkeypatch):
    class SilentWindow:
        async def create_file_dialog(self, **options):
            await asyncio.Event().wait()  # never finishes

    _use_window(monkeypatch, SilentWindow())
    monkeypatch.setattr(wd, "WINDOW_DIALOG_TIMEOUT", 0.05)

    result = _run(wd.pick_files())

    assert result.unavailable
    assert "did not answer" in result.message


def test_save_without_a_suffix_gets_the_default_extension(monkeypatch):
    _use_window(monkeypatch, FakeWindow(answer=("/exports/logview-export",)))

    result = _run(
        wd.pick_save_path("/exports", "logview-export.csv", (("CSV files", "*.csv"),))
    )

    assert result.paths == ("/exports/logview-export.csv",)


def test_save_without_filetypes_uses_the_default_extension(monkeypatch):
    _use_window(monkeypatch, FakeWindow(answer=("/exports/notes",)))

    assert _run(wd.pick_save_path()).paths == ("/exports/notes.log",)


def test_save_with_a_suffix_keeps_it(monkeypatch):
    _use_window(monkeypatch, FakeWindow(answer=("/exports/out.json",)))

    result = _run(wd.pick_save_path("/exports", "x.csv", (("CSV files", "*.csv"),)))

    assert result.paths == ("/exports/out.json",)


def test_save_cancel_stays_a_cancel(monkeypatch):
    _use_window(monkeypatch, FakeWindow(answer=None))

    result = _run(wd.pick_save_path("/exports", "x.csv", (("CSV files", "*.csv"),)))

    assert result.cancelled
