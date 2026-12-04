# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Tests of the start-up modes: desktop window (default) and ``--browser``.

``ui.run``, the session and the page registration are replaced by fakes, so no
server or window starts.
"""

import sys
from types import SimpleNamespace

import pytest

pytest.importorskip("nicegui")

from logview.ui import app as app_mod  # noqa: E402
from logview.ui import logic  # noqa: E402


class FakeSession:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


@pytest.fixture
def fake_start(monkeypatch):
    """Replace everything that would start a server; record what ui.run gets."""
    runs = []
    port_checks = []
    session = FakeSession()

    monkeypatch.setattr(app_mod.ui, "run", lambda **kwargs: runs.append(kwargs))
    monkeypatch.setattr(app_mod.LogSession, "for_app", lambda **kwargs: session)
    monkeypatch.setattr(app_mod, "register_pages", lambda *args: None)
    monkeypatch.setattr(
        app_mod, "app", SimpleNamespace(on_shutdown=lambda handler: None)
    )

    def port_is_free(port):
        port_checks.append(port)
        return True

    monkeypatch.setattr(logic, "port_is_free", port_is_free)

    return SimpleNamespace(runs=runs, port_checks=port_checks, session=session)


# ---- parse_args ------------------------------------------------------------


def test_parse_args_defaults_to_window_mode_and_no_port():
    args = app_mod.parse_args([])

    assert args.browser is False
    assert args.port is None
    assert args.no_browser is False


def test_parse_args_browser_flag():
    args = app_mod.parse_args(["--browser", "--port", "9000"])

    assert args.browser is True
    assert args.port == 9000


def test_parse_args_still_rejects_bad_explicit_ports():
    for bad in ("0", "65536", "abc"):
        with pytest.raises(SystemExit):
            app_mod.parse_args(["--port", bad])


# ---- main ------------------------------------------------------------------


def test_window_mode_calls_ui_run_with_native_window(monkeypatch, fake_start):
    monkeypatch.setattr(app_mod, "window_mode_available", lambda: True)

    assert app_mod.main([]) == 0

    (kwargs,) = fake_start.runs
    assert kwargs["native"] is True
    assert kwargs["host"] == "127.0.0.1"
    assert kwargs["port"] is None
    assert kwargs["window_size"] == (1400, 900)
    assert kwargs["title"] == "logview"
    assert kwargs["reload"] is False
    assert fake_start.port_checks == []  # NiceGUI picks the port itself
    assert fake_start.session.closed is True


def test_window_mode_with_an_explicit_port_checks_it(monkeypatch, fake_start):
    monkeypatch.setattr(app_mod, "window_mode_available", lambda: True)

    assert app_mod.main(["--port", "9100"]) == 0

    assert fake_start.port_checks == [9100]
    assert fake_start.runs[0]["port"] == 9100
    assert fake_start.runs[0]["native"] is True


def test_browser_mode_keeps_the_old_ui_run_call(monkeypatch, fake_start):
    monkeypatch.setattr(app_mod, "window_mode_available", lambda: True)

    assert app_mod.main(["--browser"]) == 0

    (kwargs,) = fake_start.runs
    assert "native" not in kwargs
    assert kwargs["host"] == "127.0.0.1"
    assert kwargs["port"] == 8080
    assert kwargs["show"] is True
    assert kwargs["show_welcome_message"] is False
    assert fake_start.port_checks == [8080]


def test_browser_mode_no_browser_flag_is_kept(monkeypatch, fake_start):
    assert app_mod.main(["--browser", "--no-browser"]) == 0

    assert fake_start.runs[0]["show"] is False


def test_no_browser_flag_is_ignored_in_window_mode(monkeypatch, fake_start):
    monkeypatch.setattr(app_mod, "window_mode_available", lambda: True)

    app_mod.main(["--no-browser"])

    assert fake_start.runs[0]["native"] is True
    assert "show" not in fake_start.runs[0]


def test_falls_back_to_browser_mode_when_the_window_is_unavailable(
    monkeypatch, fake_start, capsys
):
    monkeypatch.setattr(app_mod, "window_mode_available", lambda: False)

    assert app_mod.main([]) == 0

    kwargs = fake_start.runs[0]
    assert "native" not in kwargs
    assert kwargs["port"] == 8080
    assert kwargs["show"] is True
    err = capsys.readouterr().err
    assert "desktop window is not available" in err
    assert "Opening logview in your browser instead" in err


def test_a_busy_explicit_port_stops_start_up(monkeypatch, fake_start, capsys):
    monkeypatch.setattr(app_mod, "window_mode_available", lambda: True)
    monkeypatch.setattr(logic, "port_is_free", lambda port: False)

    assert app_mod.main(["--port", "9200"]) == 1

    assert fake_start.runs == []
    assert fake_start.session.closed is True
    assert "Port 9200 is already in use" in capsys.readouterr().err


def test_window_mode_available_is_false_without_pywebview(monkeypatch):
    monkeypatch.setitem(sys.modules, "webview", None)  # import raises ImportError

    assert app_mod.window_mode_available() is False


def test_window_mode_available_is_true_with_pywebview():
    pytest.importorskip("webview")

    assert app_mod.window_mode_available() is True
