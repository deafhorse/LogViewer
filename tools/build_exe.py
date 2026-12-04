# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Build the Windows app: ``dist/LogView/LogView.exe`` (one folder, no console).

Run with the project venv on Windows::

    python tools/build_exe.py

PyInstaller writes the output to ``dist/`` and its work files to ``build/``
(both ignored by git).  The arguments come from :func:`build_args`, a pure
function, so the tests can check them without building anything.

Why these flags (ADR-0004, step 6.2):

* ``--windowed`` - no console window; start-up errors use a message box.
* ``--onedir`` - a folder with the .exe and its DLLs, starts faster than one file.
* ``--add-data nicegui`` - NiceGUI needs its own static files (as ``nicegui-pack``
  does).
* ``--collect-all webview`` - pywebview's own hook adds its DLLs and JavaScript
  files; collecting the whole package makes sure no back-end module is missed
  (the back-ends are imported inside functions).
* ``--exclude-module tkinter`` - the app only uses tkinter in browser mode on
  Windows, and it imports it lazily, so the .exe works without it.
"""

import importlib.util
import os
import sys
from pathlib import Path

APP_NAME = "LogView"
ENTRY_SCRIPT = Path("packaging") / "launch_logview.py"


def installed_nicegui_dir():
    """Folder of the installed nicegui package, found without importing it."""
    spec = importlib.util.find_spec("nicegui")
    if spec is None or not spec.submodule_search_locations:
        raise SystemExit(
            "nicegui is not installed in this Python. Install the project "
            "requirements first: pip install -r requirements.txt"
        )
    return Path(list(spec.submodule_search_locations)[0])


def build_args(repo_root, nicegui_dir=None):
    """The PyInstaller arguments for the Windows one-folder build."""
    repo_root = Path(repo_root)
    if nicegui_dir is None:
        nicegui_dir = installed_nicegui_dir()

    return [
        "--name", APP_NAME,
        "--windowed",
        "--onedir",
        "--noconfirm",
        "--clean",
        "--distpath", str(repo_root / "dist"),
        "--workpath", str(repo_root / "build"),
        "--specpath", str(repo_root / "build"),
        "--paths", str(repo_root),
        "--add-data", f"{nicegui_dir}{os.pathsep}nicegui",
        "--collect-all", "webview",
        "--exclude-module", "tkinter",
        str(repo_root / ENTRY_SCRIPT),
    ]


def main():
    """Run PyInstaller on the entry script of this repository."""
    import PyInstaller.__main__

    repo_root = Path(__file__).resolve().parent.parent
    args = build_args(repo_root)

    print("PyInstaller arguments:")
    for arg in args:
        print(" ", arg)

    PyInstaller.__main__.run(args)

    print(f"Done. The app is in: {repo_root / 'dist' / APP_NAME}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
