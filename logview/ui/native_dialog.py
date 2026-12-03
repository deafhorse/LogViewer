# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""The native OS file, folder and save dialogs - one isolated adapter.

Why this module exists, in plain terms: a browser tab cannot ask Windows
Explorer (or KDE Dolphin, or GNOME Files) for a path, and uploading a huge log
file through the page would copy it for no reason.  This app runs a local
Python process, so that process can open the operating system's own picker and
hand the real local path back to the page.

The dialog itself blocks, so the page always runs these functions through
``run.io_bound`` (a worker thread), never on the event loop.

Contract
--------
Every operation returns a :class:`DialogResult` with one of three statuses:

* ``selected`` - the user picked something; ``paths`` holds real local paths.
* ``cancelled`` - the user closed the picker; callers do nothing.
* ``unavailable`` - this PC cannot show a native picker (headless Linux, no
  ``kdialog``/``zenity``, tkinter missing, ...).  Callers fall back to the
  in-app "Browse..." dialog, so the app never dead-ends.

The platform providers are isolated behind :class:`DialogProvider`; the
module-level ``set_provider`` seam lets automated tests simulate a selection,
a cancellation or an unavailable picker without ever opening a real window.

``tkinter`` is imported lazily inside the Windows provider only.  This is the
single module in ``logview`` where that import is allowed (ADR-0002); the
architecture test enforces it.
"""

import os
import posixpath
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

SELECTED = "selected"
CANCELLED = "cancelled"
UNAVAILABLE = "unavailable"

DEFAULT_FILETYPES = (("Log files", "*.log"), ("All files", "*"))
"""What the save picker offers when the caller names no file types."""


@dataclass(frozen=True)
class DialogResult:
    """What a native picker returned: paths, a cancellation, or no picker."""

    status: str
    paths: tuple[str, ...] = ()
    message: str = ""

    @classmethod
    def picked(cls, paths):
        """A selection.  An empty selection counts as a cancellation."""
        cleaned = tuple(str(path) for path in paths if str(path))

        if not cleaned:
            return cls(CANCELLED)

        return cls(SELECTED, cleaned)

    @classmethod
    def cancel(cls):
        """The user closed the picker without choosing anything."""
        return cls(CANCELLED)

    @classmethod
    def not_available(cls, message=""):
        """No native picker can be shown here; fall back to the in-app one."""
        return cls(UNAVAILABLE, (), message)

    @property
    def ok(self):
        """True when the user picked at least one path."""
        return self.status == SELECTED

    @property
    def cancelled(self):
        """True when the user closed the picker; callers stay silent."""
        return self.status == CANCELLED

    @property
    def unavailable(self):
        """True when no native picker is possible; callers use the in-app one."""
        return self.status == UNAVAILABLE

    @property
    def path(self):
        """The single path (folder / save pickers), or None."""
        return self.paths[0] if self.paths else None


def _load_tkinter():
    """Import tkinter, or return None when this Python has no usable copy."""
    try:
        import tkinter
    except (ImportError, RuntimeError, OSError):
        return None

    return tkinter


def _home_folder():
    try:
        return str(Path.home())
    except (OSError, RuntimeError):
        return ""


def _filetypes_or_default(filetypes):
    if not filetypes:
        return tuple(DEFAULT_FILETYPES)

    return tuple((str(label), str(pattern)) for label, pattern in filetypes)


def default_extension(filetypes):
    """``".log"`` from a ``("Log files", "*.log")`` entry, or ``""``.

    The Windows save dialog uses it to complete a typed name; other platforms
    only use the file-name filter.
    """
    for _label, pattern in _filetypes_or_default(filetypes):
        for part in str(pattern).split():
            if part.startswith("*.") and len(part) > 2:
                suffix = part[2:]

                if not any(char in suffix for char in "*?[]"):
                    return "." + suffix

    return ""


def _output_lines(text):
    """Paths from picker output, one per line, spaces kept exactly."""
    lines = (line.rstrip("\r") for line in (text or "").split("\n"))

    return tuple(line for line in lines if line)


def _result_from_process(completed):
    """Translate a finished ``kdialog`` / ``zenity`` call into a result."""
    code = getattr(completed, "returncode", 0)

    if code == 0:
        return DialogResult.picked(_output_lines(getattr(completed, "stdout", "")))

    if code == 1:
        return DialogResult.cancel()

    return DialogResult.not_available(
        f"The OS file picker stopped with exit code {code}."
    )


def _run_process(argv):
    """Run a picker command with a safe argument list (never a shell)."""
    return subprocess.run(
        argv,
        shell=False,
        capture_output=True,
        text=True,
        errors="surrogateescape",  # unusual file names must not crash us
        check=False,
    )


class DialogProvider:
    """The small interface every platform provider implements."""

    def pick_files(self, initial_dir=None, title="Open Log Files"):
        raise NotImplementedError

    def pick_folder(self, initial_dir=None, title="Open Log Folder"):
        raise NotImplementedError

    def pick_save_path(
        self, initial_dir=None, default_name="", filetypes=None, title="Export Logs"
    ):
        raise NotImplementedError


class UnavailableProvider(DialogProvider):
    """A platform without native pickers (or a test that wants none)."""

    def __init__(self, message="Native file dialogs are not available on this system."):
        self.message = message

    def pick_files(self, initial_dir=None, title="Open Log Files"):
        return DialogResult.not_available(self.message)

    def pick_folder(self, initial_dir=None, title="Open Log Folder"):
        return DialogResult.not_available(self.message)

    def pick_save_path(
        self, initial_dir=None, default_name="", filetypes=None, title="Export Logs"
    ):
        return DialogResult.not_available(self.message)


class WindowsProvider(DialogProvider):
    """Windows 11: ``tkinter.filedialog`` on a hidden, always-on-top root.

    ``tk_importer`` is the test seam: it must return a module-like object with
    ``Tk`` and ``filedialog`` (tkinter itself, or a fake).  It is called on the
    worker thread that shows the dialog, so one thread owns one root.
    """

    def __init__(self, tk_importer=None):
        self._import_tkinter = tk_importer or _load_tkinter

    def _ask(self, action):
        try:
            tk = self._import_tkinter()
        except (ImportError, RuntimeError, OSError):
            tk = None

        if tk is None:
            return DialogResult.not_available(
                "The native file picker is not available in this Python "
                "(tkinter could not be loaded)."
            )

        root = None

        try:
            root = tk.Tk()
            root.withdraw()

            try:
                root.attributes("-topmost", True)
            except Exception:  # topmost is a nicety, not a requirement
                pass

            root.update_idletasks()
            return action(tk.filedialog, root)
        except Exception as exc:
            # Any failure of the OS picker must lead to the in-app fallback,
            # never to a broken page.  The class name is enough for support.
            return DialogResult.not_available(
                f"The native file picker could not be opened ({exc.__class__.__name__})."
            )
        finally:
            if root is not None:
                try:
                    root.destroy()
                except Exception:
                    pass

    def _dir_kwargs(self, initial_dir):
        return {"initialdir": initial_dir} if initial_dir else {}

    def pick_files(self, initial_dir=None, title="Open Log Files"):
        def action(filedialog, root):
            chosen = filedialog.askopenfilenames(
                parent=root, title=title, **self._dir_kwargs(initial_dir)
            )

            if not chosen:
                return DialogResult.cancel()

            if isinstance(chosen, str):  # a single path from an unusual tkinter
                return DialogResult.picked((chosen,))

            return DialogResult.picked(tuple(chosen))

        return self._ask(action)

    def pick_folder(self, initial_dir=None, title="Open Log Folder"):
        def action(filedialog, root):
            chosen = filedialog.askdirectory(
                parent=root,
                title=title,
                mustexist=True,
                **self._dir_kwargs(initial_dir),
            )

            return DialogResult.picked((chosen,)) if chosen else DialogResult.cancel()

        return self._ask(action)

    def pick_save_path(
        self, initial_dir=None, default_name="", filetypes=None, title="Export Logs"
    ):
        types = list(_filetypes_or_default(filetypes))
        extension = default_extension(types)

        def action(filedialog, root):
            options = {
                "parent": root,
                "title": title,
                "filetypes": types,
                **self._dir_kwargs(initial_dir),
            }

            if default_name:
                options["initialfile"] = default_name

            if extension:
                options["defaultextension"] = extension

            chosen = filedialog.asksaveasfilename(**options)

            return DialogResult.picked((chosen,)) if chosen else DialogResult.cancel()

        return self._ask(action)


class LinuxProvider(DialogProvider):
    """Debian: ``kdialog`` under KDE, ``zenity`` under GNOME, whichever exists.

    ``env``, ``which``, ``runner`` and ``home`` are test seams.  Commands are
    always argument lists with ``shell=False``; spaces and special characters
    in paths therefore stay one argument and are returned unchanged.
    """

    def __init__(self, env=None, which=None, runner=None, home=None):
        self._env = env
        self._which = which or shutil.which
        self._runner = runner or _run_process
        self._home = home

    def _environment(self):
        return os.environ if self._env is None else self._env

    def _home_folder(self):
        return self._home if self._home is not None else _home_folder()

    def _start_folder(self, initial_dir):
        start = (initial_dir or "").strip() or self._home_folder() or "."

        if start.startswith("-"):
            # never let a folder name look like a command-line option
            start = "./" + start

        return start

    def choose_tool(self):
        """``(tool_path, None)``, or ``(None, why_not)``.

        No display means no picker at all; otherwise a desktop hint decides
        which tool is preferred, and the other one is the fallback.
        """
        env = self._environment()

        if not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
            return None, "There is no graphical display, so no native file picker can open."

        desktop = " ".join(
            filter(
                None,
                (
                    env.get("XDG_CURRENT_DESKTOP", ""),
                    env.get("KDE_FULL_SESSION", ""),
                    env.get("DESKTOP_SESSION", ""),
                ),
            )
        ).casefold()
        kdialog = self._which("kdialog")
        zenity = self._which("zenity")

        if "kde" in desktop or env.get("KDE_FULL_SESSION"):
            order = (kdialog, zenity)
        elif "gnome" in desktop:
            order = (zenity, kdialog)
        else:
            order = (zenity, kdialog)

        for tool in order:
            if tool:
                return tool, None

        return None, "Neither kdialog nor zenity is installed."

    def _run(self, argv):
        try:
            completed = self._runner(argv)
        except (OSError, ValueError, subprocess.SubprocessError):
            return DialogResult.not_available(
                "The OS file picker could not be started; is it installed?"
            )

        return _result_from_process(completed)

    def pick_files(self, initial_dir=None, title="Open Log Files"):
        tool, why_not = self.choose_tool()

        if tool is None:
            return DialogResult.not_available(why_not)

        start = self._start_folder(initial_dir)

        if _tool_name(tool) == "kdialog":
            argv = [
                tool,
                "--title",
                title,
                "--multiple",
                "--separate-output",
                "--getopenfilename",
                start,
            ]
        else:
            argv = [
                tool,
                "--file-selection",
                "--multiple",
                "--separator=\n",
                f"--title={title}",
                f"--filename={_zenity_folder(start)}",
            ]

        return self._run(argv)

    def pick_folder(self, initial_dir=None, title="Open Log Folder"):
        tool, why_not = self.choose_tool()

        if tool is None:
            return DialogResult.not_available(why_not)

        start = self._start_folder(initial_dir)

        if _tool_name(tool) == "kdialog":
            argv = [tool, "--title", title, "--getexistingdirectory", start]
        else:
            argv = [
                tool,
                "--file-selection",
                "--directory",
                f"--title={title}",
                f"--filename={_zenity_folder(start)}",
            ]

        return self._run(argv)

    def pick_save_path(
        self, initial_dir=None, default_name="", filetypes=None, title="Export Logs"
    ):
        tool, why_not = self.choose_tool()

        if tool is None:
            return DialogResult.not_available(why_not)

        start = self._start_folder(initial_dir)
        types = _filetypes_or_default(filetypes)

        if _tool_name(tool) == "kdialog":
            target = posixpath.join(start, default_name) if default_name else start
            argv = [tool, "--title", title, "--getsavefilename", target]
            text = _kdialog_filter(types)

            if text:
                argv.append(text)
        else:
            target = (
                posixpath.join(start, default_name)
                if default_name
                else _zenity_folder(start)
            )
            argv = [
                tool,
                "--file-selection",
                "--save",
                "--confirm-overwrite",
                f"--title={title}",
                f"--filename={target}",
            ]

            for label, pattern in types:
                argv.append(f"--file-filter={label} | {pattern}")

        return self._run(argv)


def _tool_name(tool):
    return os.path.basename(str(tool)).casefold()


def _zenity_folder(path):
    """Zenity wants a folder selection to end with a slash."""
    if not path:
        return ""

    return path if path.endswith("/") else path + "/"


def _kdialog_filter(filetypes):
    """KDialog filter text: one ``patterns|label`` line per file type."""
    return "\n".join(f"{pattern}|{label}" for label, pattern in filetypes)


def default_provider(platform=None, **kwargs):
    """The provider for this OS; ``platform`` and ``kwargs`` are test seams."""
    platform = sys.platform if platform is None else platform

    if platform == "win32":
        return WindowsProvider(**kwargs)

    if platform.startswith("linux"):
        return LinuxProvider(**kwargs)

    return UnavailableProvider(
        f"Native file dialogs are not supported on this system ({platform})."
    )


_provider = None


def get_provider():
    """The active provider (the real one until a test replaces it)."""
    global _provider

    if _provider is None:
        _provider = default_provider()

    return _provider


def set_provider(provider):
    """Replace the provider; ``None`` goes back to the real one."""
    global _provider
    _provider = provider


def reset_provider():
    """Forget an injected provider (tests call this when they are done)."""
    set_provider(None)


def pick_files(initial_dir=None, title="Open Log Files"):
    """Let the user pick one or more log files (or report why not)."""
    return get_provider().pick_files(initial_dir=initial_dir, title=title)


def pick_folder(initial_dir=None, title="Open Log Folder"):
    """Let the user pick a folder (or report why not)."""
    return get_provider().pick_folder(initial_dir=initial_dir, title=title)


def pick_save_path(
    initial_dir=None, default_name="", filetypes=None, title="Export Logs"
):
    """Let the user choose where to save an export (ready for issue #8)."""
    return get_provider().pick_save_path(
        initial_dir=initial_dir,
        default_name=default_name,
        filetypes=filetypes,
        title=title,
    )
