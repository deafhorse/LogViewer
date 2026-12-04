# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Starting the app: one LogSession, one web server on this PC only.

``logview [FILE ...] [--workspace NAME] [--port 8080] [--browser] [--window]``.
On Windows the app opens in its own desktop window (NiceGUI native mode,
pywebview); on Linux the browser tab is the default and ``--window`` asks for
a desktop window when GTK/WebKit2GTK (or Qt) is installed.  ``--browser``
opens a browser tab everywhere.  The server listens on 127.0.0.1 only, so
nothing outside this computer can reach it.  NiceGUI has no telemetry; the
page loads no scripts from the internet.

Only one LogView runs per data folder.  A second start (``LogView.exe
a.log``, "Open with LogView") hands its paths to the running window over an
authenticated loopback request (``logview.services.handoff``) and exits 0.
"""

import argparse
import importlib.util
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse
from nicegui import app, ui

from logview.core import paths
from logview.services import handoff
from logview.services.events import Event, EventHub
from logview.services.session import AlreadyRunningError, LogSession
from logview.services.workspaces import NamedWorkspaceStore
from logview.ui import logic
from logview.ui.main_page import register_pages

DEFAULT_PORT = 8080
WINDOW_SIZE = (1400, 900)

APP_LOG_NAME = "logview-app.log"
"""Print, log and unhandled-error output goes here (in the app's data folder)."""

APP_LOG_MAX_BYTES = 2 * 1024 * 1024
"""Rotate the app log at 2 MB."""

APP_LOG_BACKUPS = 2
"""Keep two old app logs (``.1`` and ``.2``)."""

APP_LOGGER_NAME = "logview"
"""The app's own logger; its records go to the rotating file, not the screen."""

PORTABLE_MARKER = "portable.txt"
"""A file beside ``LogView.exe`` that asks for data in ``<exe folder>/data``."""

WINDOWS_APP_ID = "LogView.Desktop"
"""Taskbar identity of the Windows build (groups its windows under one icon)."""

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

GUI_TOOLKITS = ("gi", "PyQt6", "PySide6", "qtpy")
"""Linux desktop window back-ends pywebview can use (WebKit2GTK via gi, or Qt)."""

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


def _install_unhandled_hook(logger):
    """Log uncaught exceptions to the app log, then let the old hook run."""
    current = sys.excepthook

    if getattr(current, "_logview_hook", False):
        return

    def hook(exc_type, exc, traceback):
        try:
            logger.critical("Unhandled error", exc_info=(exc_type, exc, traceback))
        except Exception:  # logging must never hide the real error
            pass

        if current is not None:
            current(exc_type, exc, traceback)

    hook._logview_hook = True
    sys.excepthook = hook


def setup_app_logging(log_path):
    """Send the app's warnings and uncaught errors to a rotating file.

    This does not depend on ``sys.stdout``: PyInstaller 6 sometimes leaves the
    streams non-None in a windowed .exe, and then the old redirect never wrote
    anything (HANDOFF open point (a)).  The file is rotated at 2 MB with two
    old copies, so it can never grow without bound.  Returns the handler, or
    None when the folder cannot be written.
    """
    log_path = Path(log_path)
    logger = logging.getLogger(APP_LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            log_path,
            maxBytes=APP_LOG_MAX_BYTES,
            backupCount=APP_LOG_BACKUPS,
            encoding="utf-8",
        )
    except OSError:
        return None

    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    handler._logview_handler = True

    for existing in list(logger.handlers):
        if getattr(existing, "_logview_handler", False):
            logger.removeHandler(existing)
            try:
                existing.close()
            except Exception:
                pass

    logger.addHandler(handler)
    _install_unhandled_hook(logger)
    return handler


def redirect_streams_without_console(log_path):
    """Give sys.stdout / sys.stderr a file when the process has none.

    In a windowed .exe both are None, so any print or log line would crash the
    app.  They are sent to ``log_path`` instead; if that file cannot be opened
    they are sent nowhere.  Returns True when the streams were replaced.

    This stays as a safety net next to :func:`setup_app_logging`: it catches
    prints from NiceGUI and from libraries that do not use the app logger.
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
    The message also goes to the rotating app log when logging is set up.
    """
    logger = logging.getLogger(APP_LOGGER_NAME)

    if logger.handlers:
        logger.error("%s", message)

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


def _module_available(name):
    """True when ``name`` can be imported here (without importing it)."""
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError, OSError):
        return False


def window_mode_available():
    """True when a desktop window can open on this computer.

    Windows: pywebview must load and the Edge WebView2 Runtime must be
    installed (read from the registry).  Without the runtime NiceGUI would end
    the app with no message, so the app checks first and falls back to the
    browser (ADR-0004, step 6.2).

    Linux / Debian: pywebview needs a display (``DISPLAY`` or
    ``WAYLAND_DISPLAY``) and a GUI toolkit (WebKit2GTK through ``gi``, or Qt
    through ``PyQt6`` / ``PySide6`` / ``qtpy``).  Debian 13 without WebKit2GTK
    is exactly the case the browser default avoids, so this stays opt-in.
    """
    if _on_windows():
        try:
            import webview  # noqa: F401
        except (ImportError, OSError, RuntimeError):
            return False

        return webview2_runtime_installed()

    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False

    if not _module_available("webview"):
        return False

    return any(_module_available(name) for name in GUI_TOOLKITS)


def set_windows_app_id():
    """Give Windows a stable taskbar identity ("LogView.Desktop").

    Without it the .exe's window can sit under the generic Python icon and a
    second window is not grouped with the first.  Best effort: other systems
    and locked-down PCs simply keep the default.  Returns True when it was set.
    """
    if not _on_windows():
        return False

    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            WINDOWS_APP_ID
        )
        return True
    except (AttributeError, ImportError, OSError):
        return False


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


def resolve_app_dir(args_data_dir=None, exe_path=None):
    """Where the database, workspace and instance note live.

    Priority: an explicit ``--data-dir``, then ``LOGVIEW_DATA_DIR``, then a
    portable .exe (``portable.txt`` or a ``data`` folder beside the .exe ->
    ``<exe folder>/data``), then the normal per-user folder.
    """
    if args_data_dir:
        return Path(args_data_dir).expanduser()

    from_env = os.environ.get(paths.DATA_DIR_ENV, "").strip()

    if from_env:
        return Path(from_env).expanduser()

    if getattr(sys, "frozen", False):
        executable = Path(exe_path if exe_path is not None else sys.executable)
        exe_dir = executable.parent

        if (exe_dir / PORTABLE_MARKER).is_file() or (exe_dir / "data").is_dir():
            return exe_dir / "data"

    return paths.default_app_dir()


def use_window_mode(args, platform=None):
    """Whether this start should open the desktop window instead of a tab.

    Windows defaults to the window; Linux defaults to the browser tab and
    only uses the window with ``--window``.  ``--browser`` always wins.
    """
    platform = sys.platform if platform is None else platform

    if getattr(args, "browser", False):
        return False

    if platform == "win32":
        return True

    return bool(getattr(args, "window", False))


def parse_args(argv=None):
    """Command line: paths to open, ``--workspace``, ``--window``,
    ``--port`` (1-65535), ``--browser``, ``--no-browser`` and ``--data-dir``
    (application data folder; ``LOGVIEW_DATA_DIR`` does the same from the
    environment)."""
    parser = argparse.ArgumentParser(
        prog="logview",
        description=(
            "Log viewer: a desktop window on Windows (a browser tab on Linux; "
            "use --window there for a desktop window)."
        ),
    )
    parser.add_argument(
        "paths",
        nargs="*",
        default=[],
        metavar="PATH",
        help="log files or folders to open at start-up",
    )
    parser.add_argument(
        "--workspace",
        default="",
        metavar="NAME",
        help="open this saved Workspace at start-up",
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
        "--window",
        action="store_true",
        help=(
            "Linux: open the desktop window when a GUI toolkit is installed "
            "(Windows always uses its window unless --browser is given)"
        ),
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


def activate_named_workspace(session, name):
    """Switch the session to the saved Workspace called ``name`` before the
    first page opens.  Returns True when it was opened; never raises."""
    name = (name or "").strip()

    if not name:
        return False

    try:
        store = NamedWorkspaceStore(session.app_dir)
        match = next(
            (
                summary
                for summary in store.list_workspaces()
                if summary.name.casefold() == name.casefold()
            ),
            None,
        )

        if match is None:
            return False

        loaded = store.load_workspace(match.id)

        if loaded is None:
            return False

        state, db_path = loaded
        return bool(session.switch_log_store(db_path, state))
    except Exception:
        return False


def bound_port(requested=None):
    """The port the server really listens on.

    NiceGUI puts the chosen port (also when it picked a free one itself) into
    ``NICEGUI_PORT`` before the server starts; the requested port is the
    fallback.  None means "not known yet".
    """
    value = os.environ.get("NICEGUI_PORT", "").strip()

    if value:
        try:
            port = int(value)
        except ValueError:
            port = None

        if port is not None and 1 <= port <= 65535:
            return port

    return requested


def _bearer_token(header_value):
    """The token of an ``Authorization: Bearer TOKEN`` header ("" if absent)."""
    if not isinstance(header_value, str):
        return ""

    scheme, _, token = header_value.partition(" ")

    if scheme.lower() != "bearer":
        return ""

    return token.strip()


def bring_window_to_front():
    """Best effort: restore and raise the desktop window (no window: False)."""
    try:
        window = app.native.main_window
    except Exception:
        return False

    if window is None:
        return False

    for name in ("restore", "show"):
        try:
            action = getattr(window, name, None)
            if callable(action):
                action()
        except Exception:
            pass

    try:
        # NiceGUI's window proxy offers set_always_on_top; a plain pywebview
        # window uses the on_top property.
        set_top = getattr(window, "set_always_on_top", None)

        if callable(set_top):
            set_top(True)
            set_top(False)
        else:
            on_top = getattr(window, "on_top", None)

            if callable(on_top):
                on_top(True)
                on_top(False)

        return True
    except Exception:
        return False


def register_handoff_route(server_app, hub, token):
    """Accept a second instance's paths on ``/api/internal/handoff``.

    The bearer token is checked in constant time; a mismatch is HTTP 403, so
    another local program cannot make this window open files.  A matching
    request pushes normal events into the hub, which means the page uses its
    usual checks (missing path, whole-drive refusal, 2,000-file question).
    """

    @server_app.post(handoff.HANDOFF_PATH)
    async def handoff_endpoint(request: Request):
        provided = _bearer_token(request.headers.get("authorization", ""))

        if not handoff.verify_token(provided, token):
            return JSONResponse(
                {"ok": False, "error": "forbidden"}, status_code=403
            )

        try:
            payload = await request.json()
        except Exception:
            payload = None

        wanted, workspace = handoff.validate_handoff_payload(payload)

        if workspace:
            hub.put(Event("open_workspace", text=workspace))

        if wanted:
            hub.put(Event("open_paths", paths=tuple(wanted)))

        bring_window_to_front()
        return {"ok": True, "count": len(wanted)}

    return handoff_endpoint


def main(argv=None):
    """Run the app.  Returns the exit code (0 fine, 1 could not start)."""
    # First of all: a windowed .exe has no console, and argparse, NiceGUI and
    # our own messages all write to stdout/stderr.  The data folder is read
    # from the arguments without argparse so even a bad argument is logged.
    early_data_dir = _data_dir_from_argv(argv)
    early_app_dir = resolve_app_dir(early_data_dir)
    app_log = early_app_dir / APP_LOG_NAME
    setup_app_logging(app_log)
    redirect_streams_without_console(app_log)

    args = parse_args(argv)
    app_dir = resolve_app_dir(args.data_dir)

    use_window = use_window_mode(args)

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
        # Another LogView owns this data folder: hand the paths to it instead
        # of showing an error.  When that fails (older version, stale note),
        # the old message is still shown.
        if handoff.send_handoff(
            app_dir, args.paths, workspace=args.workspace or ""
        ):
            return 0

        report_startup_error(str(exc))
        return 1
    except OSError as exc:
        report_startup_error(
            "logview could not prepare its data folder "
            f"({exc.strerror or exc}). Check that your user folder is "
            "writable and try again."
        )
        return 1

    if args.workspace and not activate_named_workspace(session, args.workspace):
        logging.getLogger(APP_LOGGER_NAME).warning(
            'Workspace "%s" was not found or could not be opened; '
            "using the saved workspace instead.",
            args.workspace,
        )

    if port is not None and not logic.port_is_free(port):
        session.close()
        report_startup_error(
            f"Port {port} is already in use (maybe logview is running "
            f"elsewhere). Close that program or start with another port, "
            f"for example: logview --port {port + 1}"
        )
        return 1

    token = handoff.generate_token()

    def write_instance():
        actual = bound_port(port)

        if actual is None:
            return

        try:
            handoff.write_instance_info(app_dir, actual, token)
        except (OSError, ValueError):
            logging.getLogger(APP_LOGGER_NAME).warning(
                "The instance note could not be written; a second LogView "
                "will not be able to hand files to this one."
            )

    def remove_instance():
        handoff.remove_instance_info(app_dir)

    app.on_shutdown(session.close)
    app.on_startup(write_instance)
    app.on_shutdown(remove_instance)
    register_handoff_route(app, hub, token)
    register_pages(session, hub, initial_paths=args.paths)
    set_windows_app_id()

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
