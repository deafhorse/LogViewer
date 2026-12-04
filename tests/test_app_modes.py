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


class FakeApp:
    """The parts of NiceGUI's FastAPI app that ``main`` uses."""

    def __init__(self):
        self.startup = []
        self.shutdown = []
        self.routes = {}

    def on_startup(self, handler):
        self.startup.append(handler)

    def on_shutdown(self, handler):
        self.shutdown.append(handler)

    def post(self, path):
        def register(handler):
            self.routes[path] = handler
            return handler

        return register


@pytest.fixture
def fake_start(monkeypatch):
    """Replace everything that would start a server; record what ui.run gets."""
    runs = []
    port_checks = []
    app_dirs = []
    session = FakeSession()
    fake_app = FakeApp()

    def for_app(app_dir=None, **kwargs):
        app_dirs.append(app_dir)
        return session

    # The user's own settings must never leak into these tests.
    monkeypatch.delenv(app_mod.paths.DATA_DIR_ENV, raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(app_mod.ui, "run", lambda **kwargs: runs.append(kwargs))
    monkeypatch.setattr(app_mod.LogSession, "for_app", for_app)
    monkeypatch.setattr(app_mod, "register_pages", lambda *args, **kwargs: None)
    monkeypatch.setattr(app_mod, "app", fake_app)
    monkeypatch.setattr(app_mod, "set_windows_app_id", lambda: False)

    def port_is_free(port):
        port_checks.append(port)
        return True

    monkeypatch.setattr(logic, "port_is_free", port_is_free)

    return SimpleNamespace(
        runs=runs,
        port_checks=port_checks,
        app_dirs=app_dirs,
        session=session,
        app=fake_app,
    )


# ---- parse_args ------------------------------------------------------------


def test_parse_args_defaults_to_window_mode_and_no_port():
    args = app_mod.parse_args([])

    assert args.browser is False
    assert args.port is None
    assert args.no_browser is False
    assert args.data_dir is None


def test_parse_args_accepts_a_data_dir():
    args = app_mod.parse_args(["--data-dir", "D:/logview data"])

    assert args.data_dir == "D:/logview data"


def test_data_dir_is_found_before_argparse_for_the_log_redirect():
    assert app_mod._data_dir_from_argv(["--data-dir", "D:/logs"]) == "D:/logs"
    assert app_mod._data_dir_from_argv(["--data-dir=D:/logs"]) == "D:/logs"
    assert app_mod._data_dir_from_argv(["--browser"]) is None
    assert app_mod._data_dir_from_argv([]) is None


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


def test_data_dir_is_passed_to_the_session(monkeypatch, fake_start, tmp_path):
    monkeypatch.setattr(app_mod, "window_mode_available", lambda: True)
    data_dir = tmp_path / "portable-data"

    assert app_mod.main(["--data-dir", str(data_dir)]) == 0

    assert fake_start.app_dirs == [data_dir]


def test_without_data_dir_the_session_gets_the_default_folder(
    monkeypatch, fake_start
):
    monkeypatch.setattr(app_mod, "window_mode_available", lambda: True)

    assert app_mod.main([]) == 0

    # main resolves the folder itself so the single-instance note, the app log
    # and the session all agree (portable .exe included)
    assert fake_start.app_dirs == [app_mod.paths.default_app_dir()]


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


# ---- start-up messages and the windowed .exe (ADR-0004, step 6.2) ---------

WOW_WEBVIEW2 = (
    "HKLM",
    r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
)
HKCU_WEBVIEW2 = (
    "HKCU",
    r"Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
)


@pytest.fixture
def fake_registry(monkeypatch):
    """Replace the registry read: values maps (hive, key) to a version string."""

    def install(values):
        reads = []

        def read(hive, subkey, name):
            reads.append((hive, subkey, name))
            return values.get((hive, subkey))

        monkeypatch.setattr(app_mod, "_registry_value", read)
        return reads

    return install


# ---- the stream redirect (no console in the .exe) ---------------------------


def test_redirect_gives_streams_a_log_file_when_there_is_no_console(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    log_file = tmp_path / "data" / "logview-app.log"

    assert app_mod.redirect_streams_without_console(log_file) is True

    print("first line", file=sys.stdout)
    print("second line", file=sys.stderr)
    sys.stderr.close()
    assert log_file.read_text(encoding="utf-8").splitlines() == [
        "first line",
        "second line",
    ]


def test_redirect_does_nothing_when_the_streams_exist(tmp_path):
    log_file = tmp_path / "logview-app.log"

    assert app_mod.redirect_streams_without_console(log_file) is False
    assert not log_file.exists()


def test_redirect_sends_output_nowhere_when_the_log_cannot_be_written(
    monkeypatch, tmp_path
):
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("a file, so no folder can be made here", encoding="utf-8")
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    assert app_mod.redirect_streams_without_console(blocker / "x.log") is True

    print("still no crash", file=sys.stderr)  # must not raise
    sys.stderr.close()


# ---- report_startup_error ---------------------------------------------------


def test_report_startup_error_prints_when_there_is_a_console(monkeypatch, capsys):
    boxes = []
    monkeypatch.setattr(app_mod, "_CONSOLE_AT_START", True)
    monkeypatch.setattr(app_mod, "_on_windows", lambda: True)
    monkeypatch.setattr(app_mod, "_show_message_box", boxes.append)

    app_mod.report_startup_error("Port 9000 is already in use.")

    assert capsys.readouterr().err == "Port 9000 is already in use.\n"
    assert boxes == []


def test_report_startup_error_shows_a_box_when_frozen(monkeypatch, capsys):
    boxes = []
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_mod, "_on_windows", lambda: True)
    monkeypatch.setattr(app_mod, "_show_message_box", boxes.append)

    app_mod.report_startup_error("logview is already running.")

    assert boxes == ["logview is already running."]
    assert capsys.readouterr().err == ""


def test_report_startup_error_shows_a_box_without_a_console(monkeypatch, capsys):
    boxes = []
    monkeypatch.setattr(app_mod, "_CONSOLE_AT_START", False)
    monkeypatch.setattr(app_mod, "_on_windows", lambda: True)
    monkeypatch.setattr(app_mod, "_show_message_box", boxes.append)

    app_mod.report_startup_error("No console here.")

    assert boxes == ["No console here."]


def test_report_startup_error_prints_when_the_box_cannot_open(monkeypatch, capsys):
    def no_user32(message):
        raise AttributeError("ctypes has no windll here")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_mod, "_on_windows", lambda: True)
    monkeypatch.setattr(app_mod, "_show_message_box", no_user32)

    app_mod.report_startup_error("Keep this text.")

    assert "Keep this text." in capsys.readouterr().err


# ---- the WebView2 Runtime check ---------------------------------------------


def test_webview2_version_is_read_from_the_wow6432_key(monkeypatch, fake_registry):
    monkeypatch.setattr(app_mod, "_on_windows", lambda: True)
    reads = fake_registry({WOW_WEBVIEW2: "158.0.4370.45"})

    assert app_mod.webview2_runtime_version() == "158.0.4370.45"
    assert app_mod.webview2_runtime_installed() is True
    assert reads[0] == (WOW_WEBVIEW2[0], WOW_WEBVIEW2[1], "pv")


def test_webview2_missing_means_not_installed(monkeypatch, fake_registry):
    monkeypatch.setattr(app_mod, "_on_windows", lambda: True)
    fake_registry({})

    assert app_mod.webview2_runtime_version() is None
    assert app_mod.webview2_runtime_installed() is False


def test_webview2_zero_version_does_not_count(monkeypatch, fake_registry):
    monkeypatch.setattr(app_mod, "_on_windows", lambda: True)
    fake_registry({WOW_WEBVIEW2: "0.0.0.0"})

    assert app_mod.webview2_runtime_installed() is False


def test_webview2_empty_value_does_not_count(monkeypatch, fake_registry):
    monkeypatch.setattr(app_mod, "_on_windows", lambda: True)
    fake_registry({WOW_WEBVIEW2: "   "})

    assert app_mod.webview2_runtime_installed() is False


def test_webview2_later_registry_key_is_used_when_the_first_is_zero(
    monkeypatch, fake_registry
):
    monkeypatch.setattr(app_mod, "_on_windows", lambda: True)
    fake_registry({WOW_WEBVIEW2: "0.0.0.0", HKCU_WEBVIEW2: "121.0.2277.83"})

    assert app_mod.webview2_runtime_version() == "121.0.2277.83"


def test_webview2_is_not_checked_outside_windows(monkeypatch, fake_registry):
    monkeypatch.setattr(app_mod, "_on_windows", lambda: False)
    reads = fake_registry({})

    assert app_mod.webview2_runtime_installed() is True
    assert reads == []


def test_window_mode_is_off_when_webview2_is_missing(monkeypatch, fake_registry):
    monkeypatch.setattr(app_mod, "_on_windows", lambda: True)
    fake_registry({})

    assert app_mod.window_mode_available() is False


def test_window_mode_is_on_when_webview2_is_present(monkeypatch, fake_registry):
    pytest.importorskip("webview")
    monkeypatch.setattr(app_mod, "_on_windows", lambda: True)
    fake_registry({WOW_WEBVIEW2: "158.0.4370.45"})

    assert app_mod.window_mode_available() is True


def test_missing_webview2_falls_back_to_browser_mode_with_a_message(
    monkeypatch, fake_start, fake_registry, capsys
):
    monkeypatch.setattr(app_mod, "_on_windows", lambda: True)
    fake_registry({})

    assert app_mod.main([]) == 0

    kwargs = fake_start.runs[0]
    assert "native" not in kwargs
    assert kwargs["port"] == 8080
    err = capsys.readouterr().err
    assert "WebView2 Runtime is missing" in err
    assert "Opening logview in your browser instead" in err
