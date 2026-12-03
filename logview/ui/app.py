# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Starting the app: one LogSession, one web server on this PC only.

``python -m logview [--port 8080] [--no-browser]``.  The server listens on
127.0.0.1 only, so nothing outside this computer can reach it.  NiceGUI has no
telemetry; the page loads no scripts from the internet.
"""

import argparse
import sys

from nicegui import app, ui

from logview.services.events import EventHub
from logview.services.session import AlreadyRunningError, LogSession
from logview.ui import logic
from logview.ui.main_page import register_pages

DEFAULT_PORT = 8080


def parse_args(argv=None):
    """Command line: ``--port`` (1-65535) and ``--no-browser``."""
    parser = argparse.ArgumentParser(
        prog="python -m logview", description="Log viewer in your web browser."
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"port to listen on, on this PC only (default {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="do not open a browser tab automatically",
    )
    args = parser.parse_args(argv)

    if not 1 <= args.port <= 65535:
        parser.error("--port must be a number between 1 and 65535")

    return args


def main(argv=None):
    """Run the app.  Returns the exit code (0 fine, 1 could not start)."""
    args = parse_args(argv)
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

    if not logic.port_is_free(args.port):
        session.close()
        print(
            f"Port {args.port} is already in use (maybe logview is running "
            f"elsewhere). Close that program or start with another port, "
            f"for example: python -m logview --port {args.port + 1}",
            file=sys.stderr,
        )
        return 1

    app.on_shutdown(session.close)
    register_pages(session, hub)

    try:
        ui.run(
            host=logic.LISTEN_HOST,
            port=args.port,
            reload=False,
            show=not args.no_browser,
            title="logview",
            show_welcome_message=False,
        )
    finally:
        session.close()

    return 0
