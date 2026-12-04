# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Tests for the desktop-polish step (Lane F, S11).

Covered here, with no real window, no real Debian desktop and no build:

* ``logview/services/handoff.py`` - the instance note, the constant-time
  token check, payload limits, and a real loopback HTTP round trip (valid
  token accepted, wrong token 403, system proxy ignored);
* ``logview/ui/app.py`` - CLI file arguments, platform window defaults,
  portable data folder, the rotating app log, the Linux window check, the
  FastAPI hand-off route and ``AlreadyRunningError`` -> hand-off -> exit 0;
* packaging assets and launchers - the .ico/.svg, the FreeDesktop entry,
  ``pyproject.toml``, the PyInstaller icon/--zip, the HKCU "Open with"
  scripts and the Debian installer.

Everything uses synthetic names and temporary folders.
"""

import asyncio
import importlib.util
import json
import logging
import os
import stat
import struct
import sys
import threading
import tomllib
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("nicegui")

from logview.services import handoff  # noqa: E402
from logview.services.events import EventHub  # noqa: E402
from logview.ui import app as app_mod  # noqa: E402
from logview.ui import dnd  # noqa: E402
from logview.ui.main_page import MainPage  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BUILD_SCRIPT = ROOT / "tools" / "build_exe.py"


# ---- the rotating app log (HANDOFF open point (a)) -------------------------


@pytest.fixture(autouse=True)
def _close_app_log_handlers():
    """Do not leak a file handler into the next test (its folder may be gone)."""
    yield
    logger = logging.getLogger(app_mod.APP_LOGGER_NAME)

    for handler in list(logger.handlers):
        if getattr(handler, "_logview_handler", False):
            logger.removeHandler(handler)
            handler.close()


# ---- instance note ---------------------------------------------------------


def test_instance_info_round_trip(tmp_path):
    path = handoff.write_instance_info(tmp_path, 8123, "secret-token")

    assert path == tmp_path / handoff.INSTANCE_FILE
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "pid": os.getpid(),
        "port": 8123,
        "token": "secret-token",
    }
    assert handoff.read_instance_info(tmp_path) == {
        "pid": os.getpid(),
        "port": 8123,
        "token": "secret-token",
    }
    assert list(tmp_path.glob(".instance-*")) == []  # atomic write left nothing


def test_instance_info_keeps_an_explicit_pid(tmp_path):
    handoff.write_instance_info(tmp_path, 8123, "t", pid=4242)

    assert handoff.read_instance_info(tmp_path)["pid"] == 4242


def test_instance_info_write_creates_the_folder(tmp_path):
    folder = tmp_path / "nested" / "data"

    handoff.write_instance_info(folder, 1, "t")

    assert handoff.read_instance_info(folder)["port"] == 1


def test_instance_info_rejects_a_bad_port_or_empty_token(tmp_path):
    for port, token in ((0, "t"), (65536, "t"), (1, "")):
        with pytest.raises(ValueError):
            handoff.write_instance_info(tmp_path, port, token)


@pytest.mark.skipif(os.name != "posix", reason="POSIX file permissions only")
def test_instance_info_is_private_on_posix(tmp_path):
    path = handoff.write_instance_info(tmp_path, 8123, "t")

    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_read_instance_info_is_none_when_missing_or_corrupt(tmp_path):
    assert handoff.read_instance_info(tmp_path) is None

    (tmp_path / handoff.INSTANCE_FILE).write_text("{not json", encoding="utf-8")
    assert handoff.read_instance_info(tmp_path) is None


@pytest.mark.parametrize(
    "payload",
    [
        {"port": 0, "token": "t"},
        {"port": 65536, "token": "t"},
        {"port": 8080, "token": ""},
        {"port": 8080, "token": "   "},
        {"port": None, "token": "t"},
        {"port": [8080], "token": "t"},
        {"port": 8080},
        [],
        "text",
    ],
)
def test_read_instance_info_validates_the_contents(tmp_path, payload):
    (tmp_path / handoff.INSTANCE_FILE).write_text(
        json.dumps(payload), encoding="utf-8"
    )

    assert handoff.read_instance_info(tmp_path) is None


def test_remove_instance_info_is_best_effort(tmp_path):
    handoff.write_instance_info(tmp_path, 8123, "t")

    assert handoff.remove_instance_info(tmp_path) is True
    assert not (tmp_path / handoff.INSTANCE_FILE).exists()
    assert handoff.remove_instance_info(tmp_path) is False


# ---- token and payload -----------------------------------------------------


def test_generate_token_is_unpredictable_and_not_empty():
    first = handoff.generate_token()
    second = handoff.generate_token()

    assert first and second
    assert first != second
    assert len(first) >= 32


def test_verify_token_compares_safely():
    assert handoff.verify_token("abc", "abc") is True
    assert handoff.verify_token("abc", "abd") is False
    assert handoff.verify_token("", "") is False
    assert handoff.verify_token("abc", "") is False
    assert handoff.verify_token(None, "abc") is False
    assert handoff.verify_token(b"abc", "abc") is False
    # non-ASCII never makes the constant-time call raise
    assert handoff.verify_token("tök", "tök") is True


def test_validate_payload_keeps_good_paths_and_strips_text():
    paths, workspace = handoff.validate_handoff_payload(
        {
            "paths": [
                "  C:/logs/a.log  ",
                "",
                "   ",
                "C:/logs/b\x00c.log",
                "C:/logs/c.log",
                42,
                None,
                "C:/logs/" + "x" * 4096,
            ],
            "workspace": "  Ops  ",
        }
    )

    assert paths == ["C:/logs/a.log", "C:/logs/c.log"]
    assert workspace == "Ops"


def test_validate_payload_caps_the_path_count():
    many = [f"C:/logs/file-{index}.log" for index in range(600)]

    paths, _workspace = handoff.validate_handoff_payload({"paths": many})

    assert len(paths) == handoff.MAX_PATHS == 500
    assert paths[-1] == many[499]


def test_validate_payload_tolerates_anything():
    assert handoff.validate_handoff_payload(None) == ([], "")
    assert handoff.validate_handoff_payload(["a"]) == ([], "")
    assert handoff.validate_handoff_payload({"paths": "a.log"}) == ([], "")
    assert handoff.validate_handoff_payload({"workspace": 7}) == ([], "")


# ---- a real loopback HTTP round trip ---------------------------------------


class HandoffHandler(BaseHTTPRequestHandler):
    """A tiny stand-in for the running LogView's FastAPI route."""

    expected_token = "test-token"
    received = []

    def do_POST(self):  # noqa: N802 (http.server's spelling)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        type(self).received.append(
            {
                "path": self.path,
                "authorization": self.headers.get("Authorization"),
                "body": body,
            }
        )

        if self.headers.get("Authorization") != f"Bearer {type(self).expected_token}":
            self.send_response(403)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok": false, "error": "forbidden"}')
            return

        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok": true, "count": 1}')

    def log_message(self, *_args):
        pass


@pytest.fixture
def loopback_server():
    HandoffHandler.expected_token = "test-token"
    HandoffHandler.received = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), HandoffHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_send_handoff_posts_the_paths_with_the_token(
    monkeypatch, tmp_path, loopback_server
):
    # Even a broken system proxy must not be used for 127.0.0.1.
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "")
    port = loopback_server.server_address[1]
    handoff.write_instance_info(tmp_path, port, "test-token")
    wanted = ["C:/logs/a.log", "C:/logs/b.log"]

    assert (
        handoff.send_handoff(tmp_path, wanted, workspace="Ops") is True
    )

    (request,) = HandoffHandler.received
    assert request["path"] == handoff.HANDOFF_PATH
    assert request["authorization"] == "Bearer test-token"
    assert json.loads(request["body"]) == {
        "paths": wanted,
        "workspace": "Ops",
        "focus": True,
    }


def test_send_handoff_rejects_a_wrong_token(tmp_path, loopback_server):
    port = loopback_server.server_address[1]
    handoff.write_instance_info(tmp_path, port, "not-the-token")

    assert handoff.send_handoff(tmp_path, ["C:/logs/a.log"]) is False
    assert len(HandoffHandler.received) == 1  # the request was made and refused


def test_send_handoff_is_false_without_an_instance_note(tmp_path):
    assert handoff.send_handoff(tmp_path, ["C:/logs/a.log"]) is False


def test_send_handoff_is_false_when_the_port_is_closed(tmp_path):
    # A valid note for a port that nobody listens on (a crashed old instance).
    probe = ThreadingHTTPServer(("127.0.0.1", 0), HandoffHandler)
    port = probe.server_address[1]
    probe.server_close()
    handoff.write_instance_info(tmp_path, port, "test-token")

    assert handoff.send_handoff(tmp_path, ["C:/logs/a.log"]) is False


def test_send_handoff_accepts_one_string_path(tmp_path, loopback_server):
    port = loopback_server.server_address[1]
    handoff.write_instance_info(tmp_path, port, "test-token")

    assert handoff.send_handoff(tmp_path, "C:/logs/one.log") is True
    assert json.loads(HandoffHandler.received[0]["body"])["paths"] == [
        "C:/logs/one.log"
    ]


# ---- CLI, platform defaults, portable folder ------------------------------


def test_parse_args_defaults():
    args = app_mod.parse_args([])

    assert args.paths == []
    assert args.browser is False
    assert args.port is None
    assert args.no_browser is False
    assert args.data_dir is None
    assert args.workspace == ""
    assert args.window is False


def test_parse_args_accepts_files_folders_and_a_workspace():
    args = app_mod.parse_args(
        ["C:/logs/a.log", "/var/log/syslog", "--workspace", "Ops", "--window"]
    )

    assert args.paths == ["C:/logs/a.log", "/var/log/syslog"]
    assert args.workspace == "Ops"
    assert args.window is True


def test_parse_args_keeps_the_old_flags():
    args = app_mod.parse_args(["--browser", "--no-browser", "--port", "9000"])

    assert args.browser is True
    assert args.no_browser is True
    assert args.port == 9000


def test_use_window_mode_defaults_per_platform():
    plain = app_mod.parse_args([])

    assert app_mod.use_window_mode(plain, "win32") is True
    assert app_mod.use_window_mode(plain, "linux") is False
    assert app_mod.use_window_mode(plain, "darwin") is False


def test_use_window_mode_is_opt_in_on_linux_and_browser_wins():
    assert app_mod.use_window_mode(app_mod.parse_args(["--window"]), "linux") is True
    assert (
        app_mod.use_window_mode(
            app_mod.parse_args(["--window", "--browser"]), "linux"
        )
        is False
    )
    assert app_mod.use_window_mode(app_mod.parse_args(["--browser"]), "win32") is False


def test_resolve_app_dir_priority(monkeypatch, tmp_path):
    explicit = tmp_path / "explicit"
    from_env = tmp_path / "from-env"
    exe_dir = tmp_path / "exe"
    exe_dir.mkdir()
    (exe_dir / app_mod.PORTABLE_MARKER).write_text("portable", encoding="utf-8")
    exe = exe_dir / "LogView.exe"

    monkeypatch.setenv(app_mod.paths.DATA_DIR_ENV, str(from_env))
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    assert app_mod.resolve_app_dir(str(explicit), exe) == explicit
    assert app_mod.resolve_app_dir(None, exe) == from_env

    monkeypatch.delenv(app_mod.paths.DATA_DIR_ENV)
    assert app_mod.resolve_app_dir(None, exe) == exe_dir / "data"


def test_portable_marker_or_data_folder_beside_the_exe(monkeypatch, tmp_path):
    monkeypatch.delenv(app_mod.paths.DATA_DIR_ENV, raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    exe = tmp_path / "LogView.exe"

    (tmp_path / "data").mkdir()
    assert app_mod.resolve_app_dir(None, exe) == tmp_path / "data"

    (tmp_path / "data").rmdir()
    assert app_mod.resolve_app_dir(None, exe) == app_mod.paths.default_app_dir()

    (tmp_path / app_mod.PORTABLE_MARKER).write_text("", encoding="utf-8")
    assert app_mod.resolve_app_dir(None, exe) == tmp_path / "data"


def test_portable_markers_are_ignored_when_not_frozen(monkeypatch, tmp_path):
    monkeypatch.delenv(app_mod.paths.DATA_DIR_ENV, raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    (tmp_path / app_mod.PORTABLE_MARKER).write_text("", encoding="utf-8")
    (tmp_path / "data").mkdir()

    assert (
        app_mod.resolve_app_dir(None, tmp_path / "LogView.exe")
        == app_mod.paths.default_app_dir()
    )


# ---- Linux window check ----------------------------------------------------


def test_linux_window_mode_needs_a_display_webview_and_toolkit(monkeypatch):
    monkeypatch.setattr(app_mod, "_on_windows", lambda: False)
    available = set()
    monkeypatch.setattr(
        app_mod, "_module_available", lambda name: name in available
    )
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)

    assert app_mod.window_mode_available() is False

    monkeypatch.setenv("DISPLAY", ":0")
    assert app_mod.window_mode_available() is False  # no webview/toolkit yet

    available.update({"webview", "gi"})
    assert app_mod.window_mode_available() is True

    available.difference_update({"gi"})
    assert app_mod.window_mode_available() is False  # webview without a toolkit

    available.add("qtpy")
    assert app_mod.window_mode_available() is True

    available.clear()
    available.update({"webview", "PyQt6"})
    monkeypatch.delenv("DISPLAY")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert app_mod.window_mode_available() is True


def test_linux_window_mode_is_off_without_wayland_or_x11(monkeypatch):
    monkeypatch.setattr(app_mod, "_on_windows", lambda: False)
    monkeypatch.setattr(app_mod, "_module_available", lambda name: True)
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)

    assert app_mod.window_mode_available() is False


def test_set_windows_app_id_is_a_no_op_off_windows(monkeypatch):
    monkeypatch.setattr(app_mod, "_on_windows", lambda: False)

    assert app_mod.set_windows_app_id() is False


def test_set_windows_app_id_uses_the_stable_id(monkeypatch):
    calls = []
    shell32 = SimpleNamespace(
        SetCurrentProcessExplicitAppUserModelID=calls.append
    )
    monkeypatch.setitem(
        sys.modules, "ctypes", SimpleNamespace(windll=SimpleNamespace(shell32=shell32))
    )
    monkeypatch.setattr(app_mod, "_on_windows", lambda: True)

    assert app_mod.set_windows_app_id() is True
    assert calls == ["LogView.Desktop"]


# ---- rotating app log ------------------------------------------------------


def test_setup_app_logging_writes_and_rotates(tmp_path):
    log_path = tmp_path / "data" / app_mod.APP_LOG_NAME

    handler = app_mod.setup_app_logging(log_path)

    assert handler is not None
    assert handler.maxBytes == 2 * 1024 * 1024
    assert handler.backupCount == 2
    assert (handler.encoding or "").lower().replace("-", "") == "utf8"
    assert log_path.exists()

    logger = logging.getLogger(app_mod.APP_LOGGER_NAME)
    logger.warning("sample warning %s", 7)
    handler.flush()

    text = log_path.read_text(encoding="utf-8")
    assert "sample warning 7" in text
    assert "WARNING" in text


def test_setup_app_logging_replaces_its_old_handler(tmp_path):
    first = app_mod.setup_app_logging(tmp_path / "first.log")
    second = app_mod.setup_app_logging(tmp_path / "second.log")

    assert second is not None
    logger = logging.getLogger(app_mod.APP_LOGGER_NAME)
    ours = [
        item
        for item in logger.handlers
        if getattr(item, "_logview_handler", False)
    ]
    assert len(ours) == 1
    assert first not in logger.handlers


def test_setup_app_logging_survives_an_unwritable_folder(tmp_path):
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("file", encoding="utf-8")

    assert app_mod.setup_app_logging(blocker / "x.log") is None


def test_bound_port_prefers_nicegui_environment(monkeypatch):
    monkeypatch.delenv("NICEGUI_PORT", raising=False)
    assert app_mod.bound_port(8123) == 8123

    monkeypatch.setenv("NICEGUI_PORT", "9001")
    assert app_mod.bound_port(8123) == 9001

    monkeypatch.setenv("NICEGUI_PORT", "nonsense")
    assert app_mod.bound_port(8123) == 8123

    monkeypatch.setenv("NICEGUI_PORT", "0")
    assert app_mod.bound_port(8123) == 8123


# ---- FastAPI hand-off route ------------------------------------------------


class RouteApp:
    """Collects one POST route without starting FastAPI."""

    def __init__(self):
        self.path = None
        self.handler = None

    def post(self, path):
        def register(handler):
            self.path = path
            self.handler = handler
            return handler

        return register


class FakeRequest:
    def __init__(self, token=None, payload=None):
        self.headers = (
            {"authorization": f"Bearer {token}"} if token is not None else {}
        )
        self.payload = payload

    async def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


def test_handoff_route_pushes_the_paths_and_workspace(monkeypatch):
    monkeypatch.setattr(app_mod, "bring_window_to_front", lambda: False)
    route_app = RouteApp()
    hub = EventHub()
    queue = hub.register()
    handler = app_mod.register_handoff_route(route_app, hub, "right-token")

    answer = asyncio.run(
        handler(
            FakeRequest(
                token="right-token",
                payload={"paths": ["C:/logs/a.log", "C:/logs/b.log"], "workspace": "Ops"},
            )
        )
    )

    assert route_app.path == handoff.HANDOFF_PATH
    assert answer == {"ok": True, "count": 2}
    events = queue.drain()
    assert [event.kind for event in events] == ["open_workspace", "open_paths"]
    assert events[0].text == "Ops"
    assert events[1].paths == ("C:/logs/a.log", "C:/logs/b.log")


def test_handoff_route_returns_403_for_a_wrong_token(monkeypatch):
    monkeypatch.setattr(app_mod, "bring_window_to_front", lambda: False)
    route_app = RouteApp()
    hub = EventHub()
    queue = hub.register()
    handler = app_mod.register_handoff_route(route_app, hub, "right-token")

    response = asyncio.run(
        handler(FakeRequest(token="wrong", payload={"paths": ["a.log"]}))
    )

    assert response.status_code == 403
    assert len(queue) == 0


def test_handoff_route_ignores_a_missing_or_bad_body(monkeypatch):
    monkeypatch.setattr(app_mod, "bring_window_to_front", lambda: False)
    route_app = RouteApp()
    hub = EventHub()
    queue = hub.register()
    handler = app_mod.register_handoff_route(route_app, hub, "t")

    answer = asyncio.run(
        handler(FakeRequest(token="t", payload=ValueError("not json")))
    )

    assert answer == {"ok": True, "count": 0}
    assert len(queue) == 0


# ---- AlreadyRunningError -> authenticated hand-off ------------------------


def test_already_running_hands_paths_over_and_exits_zero(monkeypatch, tmp_path):
    def already_running(**kwargs):
        raise app_mod.AlreadyRunningError("logview is already running.")

    calls = []
    errors = []
    monkeypatch.setattr(app_mod.LogSession, "for_app", already_running)
    monkeypatch.setattr(
        app_mod.handoff,
        "send_handoff",
        lambda app_dir, paths, workspace="": calls.append(
            (app_dir, paths, workspace)
        )
        or True,
    )
    monkeypatch.setattr(app_mod, "report_startup_error", errors.append)

    code = app_mod.main(
        ["--data-dir", str(tmp_path), "a.log", "b.log", "--workspace", "Ops"]
    )

    assert code == 0
    assert calls == [(tmp_path, ["a.log", "b.log"], "Ops")]
    assert errors == []  # no error box: the running window got the files


def test_already_running_falls_back_to_the_error_when_handoff_fails(
    monkeypatch, tmp_path
):
    def already_running(**kwargs):
        raise app_mod.AlreadyRunningError("logview is already running.")

    errors = []
    monkeypatch.setattr(app_mod.LogSession, "for_app", already_running)
    monkeypatch.setattr(app_mod.handoff, "send_handoff", lambda *a, **k: False)
    monkeypatch.setattr(app_mod, "report_startup_error", errors.append)

    code = app_mod.main(["--data-dir", str(tmp_path), "a.log"])

    assert code == 1
    assert errors == ["logview is already running."]


# ---- the page uses the normal open pipeline -------------------------------


def test_handed_paths_go_through_open_path(tmp_path):
    page = object.__new__(MainPage)
    opened = []

    class Input:
        value = ""

        def set_value(self, value):
            self.value = value

    async def open_path():
        opened.append(page.path_input.value)

    page.path_input = Input()
    page.open_path = open_path

    asyncio.run(page.open_handed_paths(["C:/logs/a.log", "", "C:/logs/b.log"]))

    assert opened == ["C:/logs/a.log", "C:/logs/b.log"]


# ---- native drag-and-drop (spike-gated) -----------------------------------


def test_dnd_reads_nicegui_native_drop_paths():
    event = SimpleNamespace(
        type="drop",
        args={"files": ["C:/logs/a.log", "", "  C:/logs/b.log  ", "C:/x\x00y.log"]},
    )

    assert dnd.paths_from_drop(event) == ["C:/logs/a.log", "C:/logs/b.log"]


def test_dnd_reads_a_direct_dom_drop_and_needs_full_paths():
    event = {
        "dataTransfer": {
            "files": [
                {"pywebviewFullPath": "C:/logs/a.log"},
                {"name": "b.log"},  # no full path: never guess it
                {"pywebviewFullPath": ""},
            ]
        }
    }

    assert dnd.paths_from_drop(event) == ["C:/logs/a.log"]
    assert dnd.paths_from_drop({}) == []
    assert dnd.paths_from_drop({"files": "not-a-list"}) == []
    assert dnd.paths_from_drop(None) == []


def test_open_paths_event_accepts_the_short_positional_spelling():
    from logview.services.events import Event

    event = Event("open_paths", ["C:/a.log", "C:/b.log"])

    assert event.paths == ("C:/a.log", "C:/b.log")
    assert event.text == ""


def test_dnd_handle_drop_pushes_normal_open_paths_events():
    hub = EventHub()
    queue = hub.register()

    assert dnd.handle_drop({"files": ["C:/a.log", "C:/b.log"]}, hub) == 2

    (event,) = queue.drain()
    assert event.kind == "open_paths"
    assert event.paths == ("C:/a.log", "C:/b.log")
    assert dnd.handle_drop({"files": []}, hub) == 0


def test_dnd_attach_does_nothing_in_browser_mode(monkeypatch):
    dnd._ATTACHED.clear()
    registered = []
    monkeypatch.setattr(
        dnd.app,
        "native",
        SimpleNamespace(
            main_window=None,
            on=lambda event, handler: registered.append(event),
        ),
    )

    assert dnd.attach_native_drop(EventHub()) is False
    assert registered == []


def test_dnd_attach_uses_the_nicegui_bridge_once(monkeypatch):
    dnd._ATTACHED.clear()
    registered = []
    monkeypatch.setattr(
        dnd.app,
        "native",
        SimpleNamespace(
            main_window=object(),
            on=lambda event, handler: registered.append((event, handler)),
        ),
    )
    hub = EventHub()
    queue = hub.register()

    assert dnd.attach_native_drop(hub) is True
    assert dnd.attach_native_drop(hub) is False  # one listener only
    ((event_name, handler),) = registered
    assert event_name == "drop"

    handler(SimpleNamespace(args={"files": ["C:/dropped.log"]}))
    assert queue.drain()[0].paths == ("C:/dropped.log",)


def test_dnd_attach_supports_a_real_pywebview_window():
    dnd._ATTACHED.clear()
    handlers = []

    class Element:
        def on(self, event, handler):
            handlers.append((event, handler))

    window = SimpleNamespace(dom=SimpleNamespace(document=Element()))

    assert dnd.attach_native_drop(EventHub(), window=window) is True
    assert handlers[0][0] == "drop"


# ---- packaging assets ------------------------------------------------------


def load_build_module():
    spec = importlib.util.spec_from_file_location("build_exe", BUILD_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_windows_icon_is_a_valid_multi_size_ico():
    data = (ROOT / "packaging" / "assets" / "logview.ico").read_bytes()
    reserved, kind, count = struct.unpack("<HHH", data[:6])

    assert (reserved, kind) == (0, 1)
    assert count == 4

    sizes = []
    offset = 6

    for _index in range(count):
        width, height, _colors, _reserved, planes, depth, size, image_at = (
            struct.unpack("<BBBBHHII", data[offset:offset + 16])
        )
        offset += 16
        sizes.append(256 if width == 0 else width)

        assert width == height
        assert (planes, depth) == (1, 32)
        assert image_at + size <= len(data)
        assert data[image_at:image_at + 8] == b"\x89PNG\r\n\x1a\n"

        image_width, image_height = struct.unpack(
            ">II", data[image_at + 16:image_at + 24]
        )
        assert (image_width, image_height) == (
            256 if width == 0 else width,
            256 if width == 0 else width,
        )

    assert sorted(sizes) == [16, 32, 48, 256]


def test_vector_icon_is_a_normal_svg():
    text = (ROOT / "packaging" / "assets" / "logview.svg").read_text(
        encoding="utf-8"
    )

    assert "<svg" in text
    assert 'viewBox="0 0 256 256"' in text
    assert text.rstrip().endswith("</svg>")


def test_desktop_entry_has_the_required_keys():
    text = (ROOT / "packaging" / "linux" / "logview.desktop").read_text(
        encoding="utf-8"
    )
    entries = {}

    for line in text.splitlines():
        line = line.strip()

        if not line or line.startswith("#") or line.startswith("["):
            continue

        key, _, value = line.partition("=")
        entries[key] = value

    assert entries["Type"] == "Application"
    assert entries["Name"] == "LogView"
    assert entries["Exec"] == "logview %F"
    assert entries["Icon"] == "logview"
    assert entries["Terminal"] == "false"

    categories = entries["Categories"].split(";")

    for wanted in ("Development", "Utility", "System"):
        assert wanted in categories

    mime = entries["MimeType"].split(";")
    assert "text/plain" in mime
    assert "text/x-log" in mime
    assert "application/gzip" in mime


def test_pyproject_is_valid_and_matches_requirements():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]

    assert project["name"] == "logview"
    assert project["requires-python"] == ">=3.13"
    assert project["license"]["text"] == "MIT"
    assert project["scripts"]["logview"] == "logview.ui.app:main"

    requirements = {
        line.strip()
        for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    }
    assert set(project["dependencies"]) == requirements


def test_build_args_include_the_icon_when_it_exists():
    build = load_build_module()
    args = build.build_args(ROOT, nicegui_dir=ROOT / "fake-nicegui")
    icon = args[args.index("--icon") + 1]

    assert Path(icon) == ROOT / "packaging" / "assets" / "logview.ico"
    assert Path(icon).is_file()
    assert args[-1] == str(ROOT / build.ENTRY_SCRIPT)


def test_portable_zip_contains_the_folder_and_marker(tmp_path):
    build = load_build_module()
    app_dir = tmp_path / "dist" / build.APP_NAME
    app_dir.mkdir(parents=True)
    (app_dir / "LogView.exe").write_text("fake exe", encoding="utf-8")
    (app_dir / "data").mkdir()
    (app_dir / "data" / "keep.txt").write_text("data", encoding="utf-8")

    zip_path = build.create_portable_zip(tmp_path)

    assert zip_path == tmp_path / "dist" / build.PORTABLE_ZIP_NAME
    assert (app_dir / build.PORTABLE_MARKER).is_file()

    with zipfile.ZipFile(zip_path) as archive:
        names = set(archive.namelist())
        marker = archive.read(
            f"{build.APP_NAME}/{build.PORTABLE_MARKER}"
        ).decode("utf-8")

    assert names == {
        f"{build.APP_NAME}/LogView.exe",
        f"{build.APP_NAME}/data/keep.txt",
        f"{build.APP_NAME}/{build.PORTABLE_MARKER}",
    }
    assert "data folder next to" in marker


def test_build_zip_flag_is_optional():
    build = load_build_module()
    source = BUILD_SCRIPT.read_text(encoding="utf-8")

    assert "create_portable_zip" in source
    assert '"--zip"' in source
    assert build.create_portable_zip  # the helper exists for the flag


def test_open_with_scripts_use_hkcu_and_the_file_argument():
    register = (ROOT / "tools" / "register_open_with.ps1").read_text(
        encoding="utf-8"
    )
    unregister = (ROOT / "tools" / "unregister_open_with.ps1").read_text(
        encoding="utf-8"
    )

    assert r"HKCU:\Software\Classes" in register
    assert '"%1"' in register
    assert "MUIVerb" in register
    assert "Open with LogView" in register

    for extension in (".log", ".txt", ".jsonl", ".gz"):
        assert extension in register
        assert extension in unregister

    assert r"HKCU:\Software\Classes" in unregister
    assert "Remove-ItemProperty" in unregister


def test_debian_installer_is_user_level_and_checks_python():
    text = (ROOT / "tools" / "install_debian.sh").read_text(encoding="utf-8")

    assert "MIN_PYTHON_MINOR=13" in text
    assert 'VENV="$APP_DIR/venv"' in text
    assert 'BIN_DIR="$HOME/.local/bin"' in text
    assert "logview.desktop" in text
    assert "logview.svg" in text
    assert "pip install" in text
    assert "XDG_DATA_HOME" in text
