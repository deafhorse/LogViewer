# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Starting the app: one LogSession, one web server on this PC only.

``python -m logview [--port 8080] [--browser] [--no-browser]``.  By default the
app opens in its own desktop window (NiceGUI native mode, pywebview).
``--browser`` opens it in a browser tab instead, as before.  The server listens
on 127.0.0.1 only, so nothing outside this computer can reach it.  NiceGUI has
no telemetry; the page loads no scripts from the internet.
"""

import argparse
import sys

from nicegui import app, ui

from logview.services.events import EventHub
from logview.services.session import AlreadyRunningError, LogSession
from logview.ui import logic
from logview.ui.main_page import register_pages

DEFAULT_PORT = 8080
WINDOW_SIZE = (1400, 900)


def window_mode_available():
    """True when pywebview can be loaded, so a desktop window can open.

    Only the import is checked here.  A missing WebView2 runtime or GTK/Qt
    setup is NOT detected today: if the window cannot start, NiceGUI ends the
    app.  A start-up check with a plain message box is planned for step 6.2.
    """
    try:
        import webview  # noqa: F401
    except (ImportError, OSError, RuntimeError):
        return False

    return True


def parse_args(argv=None):
    """Command line: ``--port`` (1-65535), ``--browser`` and ``--no-browser``."""
    parser = argparse.ArgumentParser(
        prog="python -m logview",
        description="Log viewer: a desktop window (or a browser tab with --browser).",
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
    args = parse_args(argv)
    use_window = not args.browser

    if use_window and not window_mode_available():
        print(
            "The desktop window is not available on this PC (its window "
            "component could not be loaded). Opening logview in your browser "
            "instead.",
            file=sys.stderr,
        )
        use_window = False

    if args.port is not None:
        port = args.port
    else:
        port = None if use_window else DEFAULT_PORT

    hub = EventHub()

    try:
        session = LogSession.for_app(**hub.callbacks())
    except AlreadyRunningError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except OSError as exc:
        print(
            "logview could not prepare its data folder "
            f"({exc.strerror or exc}). Check that your user folder is "
            "writable and try again.",
            file=sys.stderr,
        )
        return 1

    if port is not None and not logic.port_is_free(port):
        session.close()
        print(
            f"Port {port} is already in use (maybe logview is running "
            f"elsewhere). Close that program or start with another port, "
            f"for example: python -m logview --port {port + 1}",
            file=sys.stderr,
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
