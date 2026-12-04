# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Starting the app: one LogSession, one web server on this PC only.

``python -m logview [--port 8080] [--browser] [--no-browser] [--data-dir DIR]``.  By default the
app opens in its own desktop window (NiceGUI native mode, pywebview).
``--browser`` opens it in a browser tab instead, as before.  The server listens
on 127.0.0.1 only, so nothing outside this computer can reach it.  NiceGUI has
no telemetry; the page loads no scripts from the internet.
"""

import argparse
import os
import sys
from pathlib import Path

from nicegui import app, ui

from logview.core import paths
from logview.services.events import EventHub
from logview.services.session import AlreadyRunningError, LogSession
from logview.ui import logic
from logview.ui.main_page import register_pages

DEFAULT_PORT = 8080
WINDOW_SIZE = (1400, 900)

APP_LOG_NAME = "logview-app.log"
"""Print and log output of a windowed .exe goes here (in the app's data folder)."""

MESSAGE_BOX_TITLE = "logview"
MB_ICONERROR = 0x10

WEBVIEW2_REGISTRY_PATHS = (
    # (hive, key, value name): the Edge WebView2 Runtime's version ("pv").
    # The WOW6432Node key is where the runtime normally registers itself.
    ("HKLM", r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
    ("HKLM", r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
    ("HKCU", r"Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
)
WEBVIEW2_VALUE_NAME = "pv"
WEBVIEW2_NO_VERSION = "0.0.0.0"  # written when the runtime entry is present but empty

# Read once, before any redirect: a windowed .exe has no console, so its
# sys.stdout / sys.stderr are None here.
_CONSOLE_AT_START = sys.stdout is not None and sys.stderr is not None


def _on_windows():
    return sys.platform == "win32"


def has_console():
    """True when messages can be printed in a console window.

    A frozen build (the .exe) counts as having no console, even when it was
    started from one, because its messages are shown in a message box.
    """
    return _CONSOLE_AT_START and not getattr(sys, "frozen", False)


def redirect_streams_without_console(log_path):
    """Give sys.stdout / sys.stderr a file when the process has none.

    In a windowed .exe both are None, so any print or log line would crash the
    app.  They are sent to ``log_path`` instead; if that file cannot be opened
    they are sent nowhere.  Returns True when the streams were replaced.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return False

    try:
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        stream = open(log_path, "a", encoding="utf-8", buffering=1)
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")

    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream
    return True


def _show_message_box(message):
    """Show a Windows error message box (the test seam for report_startup_error)."""
    import ctypes

    ctypes.windll.user32.MessageBoxW(None, message, MESSAGE_BOX_TITLE, MB_ICONERROR)


def report_startup_error(message):
    """Tell the person what went wrong at start-up, in plain words.

    With a console the message is printed there.  Without one (the windowed
    .exe) it is shown in a Windows message box, because nobody would see a print.
    """
    if has_console() or not _on_windows():
        if sys.stderr is not None:
            print(message, file=sys.stderr)
        return

    try:
        _show_message_box(message)
    except (AttributeError, OSError):  # no user32 here: at least keep the text
        if sys.stderr is not None:
            print(message, file=sys.stderr)


def _registry_value(hive, subkey, name):
    """One value from the Windows registry, or None when it is not there."""
    try:
        import winreg
    except ImportError:  # not Windows
        return None

    roots = {"HKLM": winreg.HKEY_LOCAL_MACHINE, "HKCU": winreg.HKEY_CURRENT_USER}
    try:
        with winreg.OpenKey(roots[hive], subkey) as key:
            value, _kind = winreg.QueryValueEx(key, name)
    except OSError:
        return None
    return str(value)


def webview2_runtime_version():
    """Version of the Edge WebView2 Runtime, or None when it is not installed.

    Checks each registry entry in turn; an empty or 0.0.0.0 entry does not count.
    """
    for hive, subkey in WEBVIEW2_REGISTRY_PATHS:
        version = (_registry_value(hive, subkey, WEBVIEW2_VALUE_NAME) or "").strip()
        if version and version != WEBVIEW2_NO_VERSION:
            return version
    return None


def webview2_runtime_installed():
    """True when the WebView2 Runtime is installed, or when this is not Windows."""
    if not _on_windows():
        return True
    return webview2_runtime_version() is not None


def window_mode_available():
    """True when a desktop window can open.

    Two things are checked: pywebview can be loaded, and on Windows the Edge
    WebView2 Runtime is installed (read from the registry).  Without the
    runtime NiceGUI would end the app with no message, so the app checks first
    and falls back to the browser (ADR-0004, step 6.2).
    """
    try:
        import webview  # noqa: F401
    except (ImportError, OSError, RuntimeError):
        return False

    return webview2_runtime_installed()


def _data_dir_from_argv(argv=None):
    """The ``--data-dir`` value before argparse runs (for the log redirect).

    A windowed .exe has no stdout/stderr, and argparse would crash while
    reporting a bad argument if the streams were not sent to a file first.
    """
    items = list(sys.argv[1:] if argv is None else argv)

    for index, item in enumerate(items):
        if item == "--data-dir" and index + 1 < len(items):
            return items[index + 1]

        if item.startswith("--data-dir="):
            return item.split("=", 1)[1]

    return None


def parse_args(argv=None):
    """Command line: ``--port`` (1-65535), ``--browser``, ``--no-browser``,
    ``--data-dir`` (application data folder; ``LOGVIEW_DATA_DIR`` does the
    same from the environment)."""
    parser = argparse.ArgumentParser(
        prog="python -m logview",
        description="Log viewer: a desktop window (or a browser tab with --browser).",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help=(
            "folder for the database, workspace and settings "
            "(default: the LOGVIEW_DATA_DIR variable, else "
            "~/.local/share/logp)"
        ),
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=(
            "port to listen on, on this PC only (default: a free port in the "
            f"desktop window, {DEFAULT_PORT} in the browser)"
        ),
    )
    parser.add_argument(
        "--browser",
        action="store_true",
        help="open in a browser tab instead of a desktop window",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="browser mode only: do not open a browser tab automatically",
    )
    args = parser.parse_args(argv)

    if args.port is not None and not 1 <= args.port <= 65535:
        parser.error("--port must be a number between 1 and 65535")

    return args


def main(argv=None):
    """Run the app.  Returns the exit code (0 fine, 1 could not start)."""
    # First of all: a windowed .exe has no console, and argparse, NiceGUI and
    # our own messages all write to stdout/stderr.  The data folder is read
    # from the arguments without argparse so even a bad argument is logged.
    early_data_dir = _data_dir_from_argv(argv)
    early_dir = Path(early_data_dir).expanduser() if early_data_dir else None
    redirect_streams_without_console(
        (early_dir if early_dir is not None else paths.default_app_dir())
        / APP_LOG_NAME
    )

    args = parse_args(argv)
    app_dir = Path(args.data_dir).expanduser() if args.data_dir else None

    use_window = not args.browser

    if use_window and not window_mode_available():
        report_startup_error(
            "The desktop window is not available on this PC (its window "
            "component could not be loaded, or the Microsoft Edge WebView2 "
            "Runtime is missing). Opening logview in your browser instead."
        )
        use_window = False

    if args.port is not None:
        port = args.port
    else:
        port = None if use_window else DEFAULT_PORT

    hub = EventHub()

    try:
        session = LogSession.for_app(app_dir=app_dir, **hub.callbacks())
    except AlreadyRunningError as exc:
        report_startup_error(str(exc))
        return 1
    except OSError as exc:
        report_startup_error(
            "logview could not prepare its data folder "
            f"({exc.strerror or exc}). Check that your user folder is "
            "writable and try again."
        )
        return 1

    if port is not None and not logic.port_is_free(port):
        session.close()
        report_startup_error(
            f"Port {port} is already in use (maybe logview is running "
            f"elsewhere). Close that program or start with another port, "
            f"for example: python -m logview --port {port + 1}"
        )
        return 1

    app.on_shutdown(session.close)
    register_pages(session, hub)

    try:
        if use_window:
            ui.run(
                host=logic.LISTEN_HOST,
                port=port,  # None: NiceGUI picks a free port
                reload=False,
                native=True,
                window_size=WINDOW_SIZE,
                title="logview",
                show_welcome_message=False,
            )
        else:
            ui.run(
                host=logic.LISTEN_HOST,
                port=port,
                reload=False,
                show=not args.no_browser,
                title="logview",
                show_welcome_message=False,
            )
    finally:
        session.close()

    return 0
